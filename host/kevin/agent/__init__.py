"""`kevin ask` (CLAUDE.md §7 Tier 2): answer questions about a trace with tools over the event store.

Claude gets read-only tools (threads, findings, states, ipc, events) on the analysed trace and a manual
tool-use loop. The final answer must cite ``[#idx]``, and every cited idx must be one a tool actually
returned in this conversation; thread names must exist in the trace (same rule as
``explain/validate.py``). A rejected answer gets one chance to be corrected, then KEVIN falls back to
the deterministic offline answer. Offline (no key / --offline) the offline answer is used directly:
the findings whose threads or window match the question, with their template explanations.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..analysis import Analysis
from ..explain.validate import validate
from ..findings import Finding

MODEL = "claude-opus-5-5"
MAX_TURNS = 12
MAX_ROWS = 200

SYSTEM = """\
You answer questions about one QNX 8.0 kernel event trace that KEVIN has already analysed.
Use the tools to look at the data before answering; never guess.
- KEVIN's findings were produced by deterministic detectors. Do not contradict them, re-rank them or
  invent new bugs; you may explain them and point at more events.
- Cite every factual claim with trace events as [#idx]. Cite only idx values a tool returned to you.
- Use exact thread names as the tools print them (process/thread). Times are in ms of trace time.
- Answer in at most 8 sentences of plain prose. No code blocks. Do not propose code fixes: KEVIN shows
  its own fix snippets.
"""

TOOLS: list[dict[str, Any]] = [
    {"name": "threads", "description": "List every thread with priority and total running / ready / "
     "blocked time and, for periodic threads, period and worst response.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "findings", "description": "KEVIN's deterministic findings: id, kind, severity, title, "
     "threads, window (ms), evidence idx and key metrics.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "states", "description": "State intervals of one thread between t0_ms and t1_ms "
     f"(at most {MAX_ROWS}). Each row has the idx of the event that started it.",
     "input_schema": {"type": "object", "properties": {
         "thread": {"type": "string", "description": "process/thread, or just the thread name"},
         "t0_ms": {"type": "number"}, "t1_ms": {"type": "number"}},
         "required": ["thread", "t0_ms", "t1_ms"], "additionalProperties": False}},
    {"name": "ipc", "description": "Message-passing transactions from process src to process dst "
     f"(names or pids), at most {MAX_ROWS}, slowest first, with send/receive/reply idx and latencies.",
     "input_schema": {"type": "object", "properties": {
         "src": {"type": "string"}, "dst": {"type": "string"}},
         "required": ["src", "dst"], "additionalProperties": False}},
    {"name": "events", "description": f"Raw events with idx in [idx_from, idx_to] (at most {MAX_ROWS}).",
     "input_schema": {"type": "object", "properties": {
         "idx_from": {"type": "integer"}, "idx_to": {"type": "integer"}},
         "required": ["idx_from", "idx_to"], "additionalProperties": False}},
]


@dataclass
class Toolbox:
    """The read-only event store. Records every idx it hands out (the answer's allowed evidence)."""

    a: Analysis
    seen: set[int] = field(default_factory=set)

    def call(self, name: str, args: dict[str, Any]) -> Any:
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            raise ValueError(f"unknown tool {name!r}")
        return fn(**args)

    def _th(self, name: str) -> str:
        hits = self.a.model.find_thread(name)
        if not hits:
            raise ValueError(f"no thread named {name!r}; call threads() for the list")
        return hits[0]

    def _pid(self, name: str) -> int:
        if name.isdigit():
            return int(name)
        for pid, pname in self.a.trace.names.items():
            if "/" not in pid and pname == name:
                return int(pid)
        raise ValueError(f"no process named {name!r}")

    def t_threads(self) -> list[dict[str, Any]]:
        keep = ("thread", "prio", "running_us", "ready_us", "blocked_us", "period_us",
                "worst_response_us", "deadline_misses")
        return [{k: st[k] for k in keep if k in st} for st in self.a.stats.values()]

    def t_findings(self) -> list[dict[str, Any]]:
        out = []
        for f in self.a.findings:
            self.seen.update(f.evidence)
            out.append({"id": f.digest(), "kind": f.kind, "severity": f.severity, "title": f.title,
                        "threads": f.threads, "confidence": f.confidence,
                        "window_ms": [round(f.window[0] / 1e6, 3), round(f.window[1] / 1e6, 3)],
                        "evidence": f.evidence,
                        "metrics": {k: v for k, v in f.metrics.items() if not isinstance(v, list | dict)}})
        return out

    def t_states(self, thread: str, t0_ms: float, t1_ms: float) -> list[dict[str, Any]]:
        th = self._th(thread)
        rows = []
        for iv in self.a.model.timeline.between(th, int(t0_ms * 1e6), int(t1_ms * 1e6)):
            rows.append({"idx": iv.idx, "state": iv.state, "t0_ms": round(iv.t0 / 1e6, 4),
                         "dur_us": round(iv.dur / 1e3, 1), "prio": iv.prio,
                         **({"args": iv.args} if iv.args else {})})
            if len(rows) >= MAX_ROWS:
                break
        self.seen.update(r["idx"] for r in rows)
        return rows

    def t_ipc(self, src: str, dst: str) -> list[dict[str, Any]]:
        s, d = self._pid(src), self._pid(dst)
        txns = [t for t in self.a.model.ipc.txns
                if int(t.client.split("/")[0]) == s and t.server_pid == d]
        txns.sort(key=lambda t: -(t.rtt or 0))
        rows = []
        for t in txns[:MAX_ROWS]:
            rows.append({"client": self.a.model.label(t.client),
                         "server": self.a.model.label(t.server) if t.server else str(t.server_pid),
                         "kind": t.kind, "t_send_ms": round(t.t_send / 1e6, 4),
                         "server_latency_us": None if t.server_latency is None else t.server_latency // 1000,
                         "rtt_us": None if t.rtt is None else t.rtt // 1000,
                         "idx_send": t.idx_send, "idx_recv": t.idx_recv, "idx_reply": t.idx_reply})
            self.seen.update(t.evidence)
        return rows

    def t_events(self, idx_from: int, idx_to: int) -> list[dict[str, Any]]:
        rows = []
        for i in range(idx_from, min(idx_to, idx_from + MAX_ROWS - 1) + 1):
            e = self.a.trace.event(i)
            if e is not None:
                rows.append({**e.to_dict(), "thread": self.a.trace.thread_label(e.thread)})
        self.seen.update(r["idx"] for r in rows)
        return rows


def check_answer(a: Analysis, box: Toolbox, text: str) -> list[str]:
    """validate() against everything the tools returned, plus: must cite, no code blocks."""
    known = sorted({a.trace.thread_label(th) for th in a.model.timeline.threads()})
    proxy = Finding(kind="answer", severity="info", window=(0, 0), threads=known, evidence=[])
    proxy.evidence = sorted(box.seen)  # not capped: everything the agent was shown is citable
    problems = validate(proxy, text)
    if "[#" not in text:
        problems.append("the answer cites no events")
    if "```" in text:
        problems.append("the answer contains a code block")
    return problems


# ---- offline answer -----------------------------------------------------------------------------

_TIME = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|us|µs|s)\b", re.I)


def offline_answer(a: Analysis, question: str) -> str:
    q = question.lower()
    times = [float(n) * {"s": 1e9, "ms": 1e6, "us": 1e3, "µs": 1e3}[u.lower()] for n, u in _TIME.findall(q)]
    names = {a.model.label(th).split("/", 1)[1].lower() for th in a.model.timeline.threads()}
    named = {n for n in names if n in q}

    def relevant(f: Finding) -> bool:
        hit_thread = any(t.split("/", 1)[-1].lower() in named for t in f.threads)
        hit_time = any(f.window[0] - 5e6 <= t <= f.window[1] + 5e6 for t in times)
        return (hit_thread or not named) and (hit_time or not times or f.occurrences > 1)

    fs = [f for f in a.findings if f.severity != "info" and relevant(f)] or \
         [f for f in a.findings if f.severity != "info"]
    if not fs:
        return "KEVIN found no real-time bugs in this trace, so there is nothing to tie the question to."
    lines = ["Offline answer (no LLM): the KEVIN findings that match your question."]
    for f in fs[:3]:
        lines.append(f"- {f.title}: {f.explanation}")
    return "\n".join(lines)


# ---- the agent loop -----------------------------------------------------------------------------

class Client(Protocol):
    def create(self, **kwargs: Any) -> Any: ...


class AnthropicClient:
    def __init__(self) -> None:
        import anthropic  # optional dependency: pip install -e ".[llm]"

        self._c = anthropic.Anthropic(timeout=120.0, max_retries=2)

    def create(self, **kwargs: Any) -> Any:
        return self._c.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)


@dataclass
class Answer:
    text: str
    source: str  # "llm" | "offline" | "offline-fallback"
    tool_calls: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    cited: list[int] = field(default_factory=list)


def ask(a: Analysis, question: str, client: Client | None = None, offline: bool = False) -> Answer:
    if offline or (client is None and not os.environ.get("ANTHROPIC_API_KEY")):
        return Answer(offline_answer(a, question), "offline")
    try:
        client = client or AnthropicClient()
        return _loop(a, question, client)
    except Exception as exc:  # noqa: BLE001 - any API/tool failure -> deterministic answer
        return Answer(offline_answer(a, question), "offline-fallback", problems=[f"LLM failed: {exc!r}"])


def _loop(a: Analysis, question: str, client: Client) -> Answer:
    box = Toolbox(a)
    sm = a.summary()
    intro = (f"Trace: {sm['events']} events, {sm['threads']} threads, {sm['duration_ms']} ms, "
             f"{sm['ncpu']} CPU(s){', synthetic' if sm['synthetic'] else ''}.\n\nQuestion: {question}")
    messages: list[dict[str, Any]] = [{"role": "user", "content": intro}]
    calls: list[str] = []
    retried = False
    for _ in range(MAX_TURNS):
        resp = client.create(model=MODEL, max_tokens=16000, system=SYSTEM, tools=TOOLS,
                             messages=messages, output_config={"effort": "medium"})
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "refusal":
            raise RuntimeError("the model declined the question")
        uses = [b for b in resp.content if b.type == "tool_use"]
        if uses:
            results = []
            for u in uses:
                calls.append(f"{u.name}({json.dumps(u.input, sort_keys=True)})")
                try:
                    out = json.dumps(box.call(u.name, dict(u.input)), default=str)
                    results.append({"type": "tool_result", "tool_use_id": u.id, "content": out})
                except (ValueError, TypeError) as exc:
                    results.append({"type": "tool_result", "tool_use_id": u.id,
                                    "content": f"Error: {exc}", "is_error": True})
            messages.append({"role": "user", "content": results})
            continue
        if resp.stop_reason == "pause_turn":
            continue
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        problems = check_answer(a, box, text)
        if not problems:
            cited = sorted({int(m) for m in re.findall(r"#(\d+)", text)})
            return Answer(text, "llm", calls, cited=cited)
        if retried:
            return Answer(offline_answer(a, question), "offline-fallback", calls, problems)
        retried = True
        messages.append({"role": "user", "content": "Your answer was rejected by KEVIN's validator: "
                         + "; ".join(problems[:5]) + ". Fix it: cite only idx values the tools returned "
                         "and use exact thread names."})
    return Answer(offline_answer(a, question), "offline-fallback", calls, ["too many tool turns"])
