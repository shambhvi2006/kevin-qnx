"""LLM alone vs KEVIN (CLAUDE.md §7 Tier 1): can a raw LLM find the bug in a trace excerpt?

Usage:  python eval/llm_baseline.py [traces_dir] [--config kevin.example.yaml] [--refresh]

For every labelled scenario the LLM gets a raw excerpt of the trace (at most --max-events events,
rendered like traceprinter output) and is asked to list the real-time bugs, with the thread names
and the event numbers that prove each one. This is the **best case for the LLM**: the excerpt is
centred on the window where KEVIN found the labelled bug, so the evidence is always inside it.
A human pasting a trace into a chat would usually not know where to look.

Scoring uses the same labels and matching rules as run_eval.py, plus:
  hallucinated claims = cited events not in the excerpt + thread names not in the trace.

Providers: Claude (ANTHROPIC_API_KEY) or Gemini (GEMINI_API_KEY, the free tier works); pick one with
--provider, otherwise whichever key is set (Anthropic first). Responses are cached in
eval/results/llm_baseline/[gemini/]<scenario>.json (keyed by model, prompt version and excerpt hash),
so the table is reproducible and re-running costs nothing. Without a key only cached scenarios are
scored; the rest are reported as "not run".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from kevin.analysis import Analysis, analyze
from kevin.config import load_config
from kevin.ingest import Trace, load_trace

MODEL = "claude-opus-5-5"
PRICE_IN, PRICE_OUT = 4.00, 20.00   # USD per million tokens (claude-opus-5-5, Nov 2026); thinking bills as output
MAX_TOKENS = 8000                    # the answer is a short JSON list; caps the worst-case cost per call
GEMINI_MAX_TOKENS = 16000            # Gemini's thinking counts against maxOutputTokens
GEMINI_PACE_S = 6.0                  # stay under the free tier's requests-per-minute limit

# The active provider; main() switches it to Gemini with --provider gemini.
ACTIVE = {"name": "anthropic", "model": MODEL, "price_in": PRICE_IN, "price_out": PRICE_OUT}


def use_provider(name: str) -> None:
    if name == "gemini":
        from kevin.explain.llm import gemini_model
        # Free tier: $0. (Paid Gemini pricing differs by model; the table then says "free tier".)
        ACTIVE.update(name="gemini", model=gemini_model(), price_in=0.0, price_out=0.0)
    else:
        ACTIVE.update(name="anthropic", model=MODEL, price_in=PRICE_IN, price_out=PRICE_OUT)
PROMPT_VERSION = 1
CACHE = Path(__file__).parent / "results" / "llm_baseline"

KINDS = ["priority_inversion", "deadlock", "msg_deadlock", "missed_deadline", "jitter",
         "starvation", "slow_ipc"]

SYSTEM = """\
You are an expert in QNX 8.0 real-time systems. You are given a raw excerpt of a QNX kernel event
trace (as from tracelogger + traceprinter). Find the real-time bugs it shows. Use only these kinds:
priority_inversion, deadlock (mutex/lock cycle), msg_deadlock (MsgSend/Reply cycle between servers),
missed_deadline, jitter (late wake-up), starvation (READY for a long time without running),
slow_ipc (a server slow to MsgReply). Report a bug only if the excerpt shows it. For each bug give the
exact thread names involved (as written in the excerpt, e.g. app/worker) and the #event numbers that
prove it. If there is no bug, return an empty list.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "bugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": KINDS},
                    "threads": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "integer"}},
                    "explanation": {"type": "string"},
                },
                "required": ["kind", "threads", "evidence", "explanation"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["bugs"],
    "additionalProperties": False,
}


# ---- excerpt ------------------------------------------------------------------------------------

def render_event(trace: Trace, e: Any) -> str:
    args = " ".join(f"{k}={v}" for k, v in sorted(e.args.items()))
    prio = f" prio={e.prio}" if e.prio is not None else ""
    return (f"#{e.idx} t={e.t_ns / 1e6:.3f}ms cpu{e.cpu} {trace.thread_label(e.thread)}{prio} "
            f"{e.cls} {e.ev}{(' ' + args) if args else ''}")


def excerpt(a: Analysis, labels: dict[str, Any], max_events: int) -> tuple[list[str], set[int]]:
    """Events around the labelled bug (best case for the LLM), else from the start of the trace."""
    ev = a.trace.events
    centre = 0
    for e in labels.get("expected") or []:
        f = next((f for f in a.findings if f.kind == e["kind"]), None)
        if f is not None and f.evidence:
            centre = next((i for i, x in enumerate(ev) if x.idx == f.evidence[0]), 0)
            break
    lo = max(0, centre - max_events // 2)
    chunk = ev[lo:lo + max_events]
    return [render_event(a.trace, e) for e in chunk], {e.idx for e in chunk}


def build_prompt(trace: Trace, lines: list[str]) -> str:
    return (f"Trace: {trace.ncpu} CPU(s), {len(lines)} events shown "
            f"(#{lines[0].split()[0][1:]} .. #{lines[-1].split()[0][1:]}).\n\n"
            + "\n".join(lines) + "\n\nList the real-time bugs this excerpt shows.")


# ---- LLM call + cache ---------------------------------------------------------------------------

def call_gemini(prompt: str) -> dict[str, Any]:
    from kevin.explain.llm import gemini_generate

    r = gemini_generate(SYSTEM, prompt, model=ACTIVE["model"], max_tokens=GEMINI_MAX_TOKENS,
                        json_schema=SCHEMA)
    base = {"stop_reason": r["finish"], "usage": r["usage"], "model": r["model"]}
    if r["finish"] != "STOP":
        return {"bugs": [], **base}
    try:
        return {**json.loads(r["text"]), **base}
    except json.JSONDecodeError:
        return {"bugs": [], **base, "stop_reason": "invalid_json"}


def call_llm(prompt: str) -> dict[str, Any]:
    if ACTIVE["name"] == "gemini":
        return call_gemini(prompt)
    import anthropic  # optional dependency: pip install -e "host[llm]"

    from kevin.explain.llm import create_message

    client = anthropic.Anthropic()
    resp = create_message(
        client,
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
    if resp.stop_reason in ("refusal", "max_tokens"):
        return {"bugs": [], "stop_reason": resp.stop_reason, "usage": usage, "model": resp.model}
    text = next(b.text for b in resp.content if b.type == "text")
    return {**json.loads(text), "stop_reason": resp.stop_reason, "usage": usage, "model": resp.model}


def cache_key(prompt: str) -> str:
    return hashlib.sha256(f"{ACTIVE['model']}|{PROMPT_VERSION}|{SYSTEM}|{prompt}".encode()).hexdigest()[:16]


class Budget:
    """Hard spending cap: a call is made only if its *worst case* (full prompt + max_tokens of
    output) still fits under the cap, so the real total can never exceed it."""

    def __init__(self, max_usd: float, dry_run: bool):
        self.max_usd, self.dry_run, self.spent, self.planned = max_usd, dry_run, 0.0, 0.0

    @staticmethod
    def worst_case(prompt: str) -> float:
        tokens_in = (len(SYSTEM) + len(prompt)) / 3.0  # conservative: ~3.3 chars/token measured
        return tokens_in * ACTIVE["price_in"] / 1e6 + MAX_TOKENS * ACTIVE["price_out"] / 1e6

    def allow(self, scenario: str, prompt: str) -> bool:
        w = self.worst_case(prompt)
        if self.spent + self.planned + w > self.max_usd:
            print(f"{scenario}: skipped, worst case ${w:.2f} would pass the ${self.max_usd:.2f} cap "
                  f"(spent ${self.spent:.2f})", file=sys.stderr)
            return False
        if self.dry_run:
            self.planned += w
            print(f"{scenario}: would call, worst case ${w:.2f}", file=sys.stderr)
            return False
        return True


_last_call = [0.0]


def cache_dir() -> Path:
    return CACHE / "gemini" if ACTIVE["name"] == "gemini" else CACHE


def get_answer(scenario: str, prompt: str, refresh: bool, online: bool,
               budget: Budget | None = None) -> dict[str, Any] | None:
    path = cache_dir() / f"{scenario}.json"
    key = cache_key(prompt)
    if not refresh and path.exists():
        cached = json.loads(path.read_text())
        if cached.get("key") == key:
            return cached["answer"]  # cached: costs nothing
    if not online and not (budget and budget.dry_run):
        return None
    if budget is not None and not budget.allow(scenario, prompt):
        return None
    if ACTIVE["name"] == "gemini" and _last_call[0]:
        time.sleep(max(0.0, GEMINI_PACE_S - (time.monotonic() - _last_call[0])))
    answer = call_llm(prompt)
    _last_call[0] = time.monotonic()
    if budget is not None:
        budget.spent += cost_usd(answer.get("usage", {}))
    cache_dir().mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key, "scenario": scenario, "answer": answer}, indent=2))
    return answer


# ---- scoring ------------------------------------------------------------------------------------

def score(bugs: list[dict[str, Any]], labels: dict[str, Any], known_threads: set[str],
          shown_idx: set[int]) -> dict[str, int]:
    """Same matching as run_eval.py; plus hallucinated citations/threads."""
    expected = labels.get("expected") or []
    allowed = {e["kind"] for e in expected} | set(labels.get("also_ok") or [])
    matched: set[int] = set()
    tp = fn = 0
    for e in expected:
        hit = next((i for i, b in enumerate(bugs) if i not in matched and b.get("kind") == e["kind"]
                    and set(e.get("threads", [])) <= set(b.get("threads", []))), None)
        if hit is None:
            fn += 1
        else:
            matched.add(hit)
            tp += 1
    fp = sum(1 for i, b in enumerate(bugs) if i not in matched and b.get("kind") not in allowed)
    halluc = 0
    for b in bugs:
        halluc += sum(1 for i in b.get("evidence", []) if i not in shown_idx)
        halluc += sum(1 for t in b.get("threads", []) if t not in known_threads)
        for m in re.finditer(r"#(\d+)", b.get("explanation", "")):
            halluc += int(m.group(1)) not in shown_idx
    return {"tp": tp, "fp": fp, "fn": fn, "hallucinated": halluc}


def kevin_score(a: Analysis, labels: dict[str, Any]) -> dict[str, int]:
    bugs = [{"kind": f.kind, "threads": f.threads, "evidence": f.evidence}
            for f in a.findings if f.severity != "info"]
    known = {a.trace.thread_label(th) for th in a.model.timeline.threads()}
    return score(bugs, labels, known, {e.idx for e in a.trace.events})


def cost_usd(usage: dict[str, int]) -> float:
    return (usage.get("input_tokens", 0) * ACTIVE["price_in"] / 1e6
            + usage.get("output_tokens", 0) * ACTIVE["price_out"] / 1e6)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("traces", nargs="?", default="traces")
    ap.add_argument("--config", default=None)
    ap.add_argument("--max-events", type=int, default=1200)
    ap.add_argument("--refresh", action="store_true", help="ignore cached answers")
    ap.add_argument("--max-usd", type=float, default=3.0,
                    help="hard cap on new API spend for this run (cached answers are free)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the worst-case cost of every uncached call, call nothing")
    ap.add_argument("--provider", choices=["anthropic", "gemini"], default=None,
                    help="LLM to test (default: whichever key is set, Anthropic first)")
    args = ap.parse_args()
    from kevin.explain.llm import gemini_key, provider_name
    name = args.provider or provider_name() or "anthropic"
    use_provider(name)
    budget = Budget(args.max_usd, args.dry_run)
    cfg = load_config(args.config)
    online = bool(gemini_key() if name == "gemini" else os.environ.get("ANTHROPIC_API_KEY"))

    rows = []
    for lab in sorted(Path(args.traces).glob("**/labels.yaml")):
        labels = yaml.safe_load(lab.read_text()) or {}
        a = analyze(load_trace(lab.parent), cfg)
        lines, shown = excerpt(a, labels, args.max_events)
        prompt = build_prompt(a.trace, lines)
        try:
            ans = get_answer(str(lab.parent.relative_to(args.traces)).replace("/", "_"), prompt,
                             args.refresh, online, budget)
        except Exception as exc:  # noqa: BLE001 - one failed scenario must not end the benchmark
            print(f"{lab.parent.name}: LLM call failed: {exc!r}", file=sys.stderr)
            ans = None
        known = {a.trace.thread_label(th) for th in a.model.timeline.threads()}
        llm = score(ans["bugs"], labels, known, shown) if ans is not None else None
        rows.append({"scenario": str(lab.parent.relative_to(args.traces)), "events": len(lines), "kevin": kevin_score(a, labels),
                     "llm": llm, "cost": cost_usd(ans.get("usage", {})) if ans else 0.0})
    if not rows:
        print(f"no labelled traces under {args.traces} (run: kevin synth --all)", file=sys.stderr)
        return 1

    ran = [r for r in rows if r["llm"] is not None]
    if budget.dry_run:
        print(f"dry run: worst case for all uncached calls ${budget.planned:.2f} "
              f"(cap ${budget.max_usd:.2f}); nothing was called", file=sys.stderr)
    print(f"## LLM alone ({ACTIVE['model']}, raw excerpt <= {args.max_events} events, best-case window) vs KEVIN\n")
    if not ran:
        print("_No cached LLM answers and no API key: only KEVIN's column can be shown._\n")
    print("| scenario | KEVIN TP/FP/FN | KEVIN hallucinated | LLM TP/FP/FN | LLM hallucinated | LLM cost |")
    print("|---|---|---:|---|---:|---:|")
    for r in rows:
        k, m = r["kevin"], r["llm"]
        llm = f"{m['tp']}/{m['fp']}/{m['fn']}" if m else "not run"
        cost = ("free tier" if ACTIVE["name"] == "gemini" else f"${r['cost']:.3f}") if m else "-"
        print(f"| {r['scenario']} | {k['tp']}/{k['fp']}/{k['fn']} | {k['hallucinated']} | {llm} | "
              f"{m['hallucinated'] if m else '-'} | {cost} |")

    def tot(key: str, col: str, sel: list[dict[str, Any]]) -> int:
        return sum(r[col][key] for r in sel if r[col] is not None)

    for name, col, sel in (("KEVIN", "kevin", rows), (f"LLM ({len(ran)}/{len(rows)} run)", "llm", ran)):
        tp, fp, fn = tot("tp", col, sel), tot("fp", col, sel), tot("fn", col, sel)
        p = f"{tp / (tp + fp):.2f}" if tp + fp else "n/a"
        rc = f"{tp / (tp + fn):.2f}" if tp + fn else "n/a"
        print(f"\n**{name}**: precision {p}, recall {rc}, hallucinated claims {tot('hallucinated', col, sel)}"
              + (f", cost ${sum(r['cost'] for r in ran):.2f}" if col == "llm" else ", cost $0 (no LLM)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
