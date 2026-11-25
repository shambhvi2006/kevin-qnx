"""`kevin demo`: the whole story in one command, no QNX needed.

Generates the synthetic armctl and bug-zoo traces, analyses them, proves the inversion fix with a
before/after diff, predicts the same fix with the what-if simulator, and writes an index page that
links every report. Everything is offline and labelled synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from .analysis import Analysis, analyze
from .check import check
from .config import load_config
from .diff import diff
from .ingest import write_jsonl
from .report.diff_html import render_diff_html
from .report.html import _asset, render_html
from .synth.scenarios import SCENARIOS

DEMO_CONFIG: dict[str, Any] = {
    "threads": {"control_loop": {"period_ms": 1.0, "deadline_ms": 1.0, "max_latency_ms": 0.5}},
    "servers": {"motor_server": {"max_reply_ms": 0.5}},
}

STORY = [
    ("armctl-inversion", "The robot arm misses its 1 ms deadline",
     "control_loop waits on a semaphore held by logger while telemetry hogs the CPU."),
    ("armctl-msg-deadlock", "A deadlock only a microkernel can have",
     "motor_server and safety_monitor MsgSend to each other: neither can ever reply."),
    ("armctl-slow-ipc", "A slow server stalls its clients",
     "motor_server does slow work before MsgReply; control_loop sits REPLY-blocked."),
    ("zoo-irq", "An interrupt handler that runs too late",
     "The IST thread sits below a CPU-heavy worker, so IRQ 9 waits up to 1.3 ms."),
    ("armctl-fixed", "After the fix",
     "Inheritance mutex, pulses, timeouts and corrected priorities: nothing to report."),
]


@dataclass
class Card:
    name: str
    title: str
    blurb: str
    href: str
    verdict: str
    good: bool


def run_demo(out: Path, config: str | None = None) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    cfg = load_config(config) if config else load_config(overrides=DEMO_CONFIG)
    analyses: dict[str, Analysis] = {}
    cards: list[Card] = []
    for name, title, blurb in STORY:
        build, labels = SCENARIOS[name]
        trace = build()
        tdir = out / "traces" / name
        tdir.mkdir(parents=True, exist_ok=True)
        with (tdir / "trace.jsonl").open("w", encoding="utf-8") as fh:
            write_jsonl(trace, fh)
        trace.source = f"traces/{name}/trace.jsonl"
        a = analyses[name] = analyze(trace, cfg)
        (out / f"{name}.html").write_text(render_html(a, title=f"KEVIN - {title}"), encoding="utf-8")
        bugs = [f for f in a.findings if f.severity != "info"]
        verdict = (f"{len(bugs)} finding(s); top: {bugs[0].title}" if bugs else "No real-time bugs found")
        cards.append(Card(name, title, blurb, f"{name}.html", verdict, not bugs))

    before, after = analyses["armctl-inversion"], analyses["armctl-fixed"]
    d = diff(before, after)
    (out / "diff.html").write_text(render_diff_html(before, after, d), encoding="utf-8")
    cards.append(Card("diff", "Prove the fix", "kevin diff: the inversion trace vs the fixed build.",
                      "diff.html", "Fix verified" if d.improved else "Not verified", d.improved))

    from .sim import whatif

    w = whatif(before, ["telemetry.prio=8"])
    faithful = sorted({f.kind for f in before.findings if f.severity != "info"}) == \
        sorted({f.kind for f in w.baseline.findings if f.severity != "info"})
    (out / "whatif.html").write_text(render_diff_html(w.baseline, w.after, w.result, simulation={
        "changes": w.changes, "faithful": faithful, "notes": w.notes}), encoding="utf-8")
    cards.append(Card("whatif", "Try a fix before rebuilding",
                      "kevin whatif --set telemetry.prio=8 (simulation, approximate).", "whatif.html",
                      "Predicted to fix" if w.result.improved else "No improvement predicted",
                      w.result.improved))

    gate = check(after, "high")
    cards.append(Card("check", "Keep it fixed in CI",
                      "kevin check --fail-on high on the fixed trace (exit code 0 = pass).",
                      "armctl-fixed.html", "PASS" if gate.passed else "FAIL", gate.passed))

    index = out / "index.html"
    index.write_text(_index(cards), encoding="utf-8")
    return index


def _index(cards: list[Card]) -> str:
    items = "".join(
        f"<a class='card' href='{escape(c.href)}'><div class='n'>{i}</div><div><h3>{escape(c.title)}</h3>"
        f"<p>{escape(c.blurb)}</p><p class='v {'good' if c.good else 'bad'}'>{escape(c.verdict)}</p></div></a>"
        for i, c in enumerate(cards, 1))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>KEVIN demo</title>
<style>{_asset("report.css")}
.wrap{{max-width:900px;margin:0 auto;padding:20px 16px 40px}} .lead{{color:var(--muted);font-size:15px}}
.card{{display:flex;gap:14px;background:var(--panel);border:1px solid var(--line);border-radius:10px;
padding:14px 16px;margin:12px 0;color:inherit;text-decoration:none}} .card:hover{{border-color:var(--accent)}}
.card h3{{margin:0 0 4px;font-size:16px}} .card p{{margin:2px 0}} .n{{font-weight:800;color:var(--accent);font-size:20px;min-width:22px}}
.v{{font-size:13px;font-weight:600}} .v.good{{color:var(--info)}} .v.bad{{color:var(--high)}}</style></head>
<body><header><div class="brand"><span class="logo">KEVIN</span><span class="tag">Kernel EVent INterpreter</span></div>
<div class="summary"><span class="badge synth">synthetic traces from KEVIN's scheduler simulator</span></div></header>
<div class="wrap"><p class="lead">System Profiler shows you everything. KEVIN tells you what's wrong.
Each report below was generated offline by <code>kevin demo</code>; open one and click a finding.</p>
{items}</div></body></html>"""
