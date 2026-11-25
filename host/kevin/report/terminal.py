"""Plain-text terminal report."""

from __future__ import annotations

import os
import sys
import textwrap
from typing import Any

from ..analysis import Analysis
from ..explain import fix_snippet
from ..findings import Finding

_SEV_COLOR = {"high": "31;1", "medium": "33;1", "low": "36", "info": "32"}


class Style:
    def __init__(self, enabled: bool | None = None):
        if enabled is None:
            enabled = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        self.on = enabled

    def __call__(self, text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.on else text


def _wrap(text: str, indent: str = "    ") -> str:
    return textwrap.fill(text, width=100, initial_indent=indent, subsequent_indent=indent)


def _fmt_metrics(m: dict[str, Any]) -> str:
    keep = []
    for k, v in m.items():
        if isinstance(v, list | dict) or v is None:
            continue
        keep.append(f"{k}={v}")
    return ", ".join(keep[:10])


def render_finding(i: int, f: Finding, s: Style, show_fix: bool = True) -> str:
    sev = s(f"{f.severity.upper():<6}", _SEV_COLOR.get(f.severity, "0"))
    lines = [f"{s(f'[{i}]', '1')} {sev} {s(f.title, '1')}"]
    t0, t1 = f.window
    occ = f"   occurrences: {f.occurrences}" if f.occurrences > 1 else ""
    lines.append(f"    window: {t0 / 1e6:.3f} ms -> {t1 / 1e6:.3f} ms   confidence: {f.confidence}{occ}")
    lines.append(f"    threads: {', '.join(f.threads)}")
    lines.append(f"    evidence: {' '.join('#' + str(e) for e in f.evidence)}")
    lines.append(_wrap("metrics: " + _fmt_metrics(f.metrics)))
    if f.explanation:
        lines.append("")
        lines.append(_wrap(f.explanation))
    if show_fix and f.fix_hints:
        lines.append("")
        lines.append(s("    How to fix:", "1"))
        for h in f.fix_hints:
            lines.append(textwrap.fill(h, width=100, initial_indent="      - ", subsequent_indent="        "))
        snip = fix_snippet(f)
        if snip:
            lines.append("")
            lines.extend(s("      " + ln, "2") for ln in snip.rstrip().splitlines())
    return "\n".join(lines)


def render_analysis(a: Analysis, style: Style | None = None, show_info: bool = True) -> str:
    s = style or Style()
    sm = a.summary()
    out = [
        s("KEVIN", "1;35") + " - Kernel EVent INterpreter",
        f"trace: {sm['source']}  ({sm['events']} events, {sm['threads']} threads in "
        f"{sm['processes']} processes, {sm['duration_ms']} ms, {sm['ncpu']} cpu)",
    ]
    if sm["synthetic"]:
        out.append(s("note: synthetic trace from kevin's scheduler simulator, not a QNX capture",
                     "33"))
    if sm.get("lost_event_gaps"):
        out.append(s(f"note: {sm['lost_event_gaps']} gap(s) where the trace lost events (impossible state "
                     "sequences); KEVIN makes no timing claims across them", "33"))
    findings = [f for f in a.findings if show_info or f.severity != "info"]
    bugs = [f for f in findings if f.severity != "info"]
    out.append("")
    if not bugs:
        out.append(s("No real-time bugs found.", "32;1"))
    else:
        counts: dict[str, int] = {}
        for f in bugs:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        out.append(s(f"{len(bugs)} finding(s): ", "1") + ", ".join(
            f"{n} {sev}" for sev, n in counts.items()))
    for i, f in enumerate(findings, 1):
        out.append("")
        out.append(render_finding(i, f, s))
    out.extend(render_system(a, s))
    return "\n".join(out) + "\n"


def render_system(a: Analysis, s: Style) -> list[str]:
    """Per-CPU utilisation and interrupt latency summary (Tier 2)."""
    out = ["", s("CPUs", "1")]
    for c in a.cpus.get("cpus", []):
        tops = ", ".join(f"{t['thread']} {t['pct']}%" for t in c["top_threads"])
        out.append(f"    cpu{c['cpu']}: {c['util_pct']}% busy, longest idle {c['longest_idle_ms']} ms "
                   f"(at {c['longest_idle_at_ms']} ms); top: {tops or '-'}")
    if a.cpus.get("ncpu", 1) > 1:
        mig = ", ".join(f"{m['thread']} x{m['count']}" for m in a.cpus.get("migrations", [])[:4])
        out.append(f"    migrations: {a.cpus.get('migrations_total', 0)}" + (f" ({mig})" if mig else ""))
    if a.irqs:
        out.append("")
        out.append(s("Interrupts", "1") + "  (entry -> handler thread running; IST matched by timing)")
        for q in a.irqs:
            lat = ("-" if q["latency_max_us"] is None else
                   f"p50 {q['latency_p50_us']} us, p99 {q['latency_p99_us']} us, "
                   f"max {q['latency_max_us']} us at {q['worst_at_ms']} ms")
            out.append(f"    IRQ {q['irq']}: {q['count']} fired, ISR max {q['isr_max_us']} us, "
                       f"handler {q['ist'] or '?'}: {lat}")
    return out
