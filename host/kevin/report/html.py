"""Self-contained HTML report: swimlane timeline, findings, evidence, IPC map (no CDN, works offline)."""

from __future__ import annotations

import json
from html import escape
from importlib import resources
from typing import Any

from ..analysis import Analysis
from ..explain import fix_snippet
from .ipcmap import ipc_svg

STATES = ["RUNNING", "READY", "MUTEX", "SEM", "CONDVAR", "SEND", "REPLY", "RECEIVE",
          "NANOSLEEP", "INTR", "JOIN", "UNKNOWN", "OTHER"]
_SIDX = {s: i for i, s in enumerate(STATES)}
MAX_INTERVALS = 600_000


def _asset(name: str) -> str:
    return resources.files("kevin.report").joinpath("assets", name).read_text(encoding="utf-8")


def report_data(a: Analysis) -> dict[str, Any]:
    tl, tr = a.model.timeline, a.trace
    t0 = tl.t_start
    total = sum(len(v) for v in tl.intervals.values())
    min_ns = 0 if total <= MAX_INTERVALS else 2_000  # drop sub-2us slivers on huge traces
    lanes = []
    order = sorted(tl.threads(), key=lambda th: (th.split("/")[0] != _first_pid(a), a.model.label(th)))
    finding_threads = {t for f in a.findings for t in f.threads}
    for th in order:
        ivs = []
        for iv in tl.intervals[th]:
            if iv.dur < min_ns and iv.state != "RUNNING":
                continue
            ivs.extend([round((iv.t0 - t0) / 1000, 2), round((iv.t1 - t0) / 1000, 2),
                        _SIDX.get(iv.state, _SIDX["OTHER"]), iv.idx, iv.prio if iv.prio is not None else -1])
        label = a.model.label(th)
        lanes.append({"key": th, "label": label, "prio": a.stats.get(label, {}).get("prio"),
                      "hot": label in finding_threads, "iv": ivs})
    ev_ids = sorted({i for f in a.findings for i in f.evidence})
    events = {}
    for i in ev_ids:
        e = tr.event(i)
        if e is not None:
            events[i] = {"idx": e.idx, "t_us": round((e.t_ns - t0) / 1000, 3), "cpu": e.cpu,
                         "cls": e.cls, "ev": e.ev, "thread": tr.thread_label(e.thread),
                         "key": e.thread, "prio": e.prio, "args": e.args}
    findings = []
    for f in a.findings:
        d = f.to_dict()
        d["window_us"] = [round((f.window[0] - t0) / 1000, 2), round((f.window[1] - t0) / 1000, 2)]
        d["fix_snippet"] = fix_snippet(f)
        findings.append(d)
    irqs = []
    for q in a.irqs:
        worst_us = None if q["worst_at_ms"] is None else round(q["worst_at_ms"] * 1000 - t0 / 1000, 2)
        irqs.append({**q, "worst_us": worst_us})
    return {"summary": a.summary(), "states": STATES, "lanes": lanes, "events": events,
            "findings": findings, "stats": list(a.stats.values()),
            "cpus": a.cpus, "irqs": irqs, "dropped_slivers": min_ns > 0}


def _first_pid(a: Analysis) -> str:
    """Put the process of the most important finding first in the swimlanes."""
    for f in a.findings:
        if f.threads:
            th = a.model.find_thread(f.threads[0])
            if th:
                return th[0].split("/")[0]
    return ""


def render_html(a: Analysis, title: str | None = None) -> str:
    data = json.dumps(report_data(a), separators=(",", ":"), default=str).replace("</", "<\\/")
    sm = a.summary()
    page = _asset("report.html")
    return (
        page.replace("{{TITLE}}", escape(title or f"KEVIN report - {sm['source']}"))
        .replace("{{CSS}}", _asset("report.css"))
        .replace("{{JS}}", _asset("report.js"))
        .replace("{{IPC_SVG}}", ipc_svg(a.model, a.findings))
        .replace("{{DATA}}", data)
    )
