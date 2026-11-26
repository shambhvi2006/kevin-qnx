"""Fixture DSL for host tests (no QNX needed). Times are microseconds.

    b = builder()
    b.thread("H", 40); b.thread("L", 10); b.thread("M", 20)
    b.run("L", 0); b.kcall("L", 1, "SyncSemWait", sync="s1")
    ...
    model = analyze_model(b.build(end_us=...))
"""

from __future__ import annotations

from typing import Any

from kevin.config import load_config
from kevin.detectors import run_all
from kevin.findings import Finding
from kevin.ingest import Trace
from kevin.model import Model, build_model
from kevin.synth.builder import TraceBuilder


def builder() -> TraceBuilder:
    return TraceBuilder()


def cfg(**over: Any) -> dict[str, Any]:
    return load_config(overrides=over)


def model_of(trace: Trace) -> Model:
    return build_model(trace)


def findings_of(trace: Trace, kinds: set[str] | None = None, **over: Any) -> list[Finding]:
    fs = run_all(build_model(trace), cfg(**over))
    return [f for f in fs if kinds is None or f.kind in kinds]


def inversion_trace(blocker: str = "SEM", boost: bool = False, mid_prio: int = 20,
                    hold_us: int = 3000) -> Trace:
    """L(10) takes the object, H(40) blocks on it, M runs, L releases, H runs."""
    b = builder()
    b.thread("H", 40)
    b.thread("L", 10)
    b.thread("M", mid_prio)
    b.block("H", "NANOSLEEP", 0)
    b.block("M", "NANOSLEEP", 0)
    b.run("L", 0)
    wait, post = ("SyncSemWait", "SyncSemPost") if blocker == "SEM" else ("SyncMutexLock", "SyncMutexUnlock")
    b.kcall("L", 50, wait, sync="s1")  # L takes it (uncontended; real QNX traces log this call too)
    # H wakes at 100 and preempts L
    b.ready("L", 100)
    b.run("H", 100)
    b.kcall("H", 110, wait, sync="s1")
    b.block("H", blocker, 110, sync="s1")
    lp = 40 if boost else 10
    b.run("L", 110, prio=lp)
    if not boost:
        b.ready("L", 200)
        b.run("M", 200)  # M wakes and preempts L
        b.block("M", "NANOSLEEP", 200 + hold_us)
        b.run("L", 200 + hold_us)
    end = 200 + hold_us + 100
    b.kcall("L", end, post, sync="s1")
    b.ready("L", end, prio=10)
    b.ready("H", end)
    b.run("H", end)
    b.block("H", "NANOSLEEP", end + 50)
    b.run("L", end + 50)
    return b.build(end_us=end + 1000)
