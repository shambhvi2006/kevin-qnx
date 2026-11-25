"""Activations of (periodic) threads: wake -> first run -> back to the wait state.

wake latency  = first RUNNING - end of the wait state (time spent READY)
response time = return to the wait state - wake
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from statistics import median

from .timeline import RUNNABLE, UNKNOWN, WAKE_STATES, Timeline


@dataclass(slots=True)
class Activation:
    t_wake: int
    idx_wake: int
    t_run: int | None = None
    idx_run: int | None = None
    t_done: int | None = None
    idx_done: int | None = None
    uncertain: bool = False  # the trace lost events inside this activation: no timing claims

    @property
    def latency(self) -> int | None:
        return None if self.t_run is None else self.t_run - self.t_wake

    def response(self, t_end: int) -> int:
        return (self.t_done if self.t_done is not None else t_end) - self.t_wake


@dataclass
class ThreadActivity:
    thread: str
    wait_state: str
    activations: list[Activation]
    period_ns: int | None
    periodic: bool


def analyze_thread(
    tl: Timeline, thread: str, min_activations: int = 20, max_cv: float = 0.25
) -> ThreadActivity | None:
    ivs = tl.intervals.get(thread, [])
    counts: Counter[str] = Counter()
    for prev, nxt in zip(ivs, ivs[1:], strict=False):
        if prev.state in WAKE_STATES and nxt.state in RUNNABLE:
            counts[prev.state] += 1
    if not counts:
        return None
    ws = counts.most_common(1)[0][0]
    acts: list[Activation] = []
    n = len(ivs)
    for i in range(n - 1):
        if ivs[i].state != ws or ivs[i + 1].state not in RUNNABLE:
            continue
        a = Activation(t_wake=ivs[i].t1, idx_wake=ivs[i + 1].idx)
        j = i + 1
        while j < n and ivs[j].state != ws:
            if ivs[j].state == UNKNOWN:
                a.uncertain = True
            if a.t_run is None and ivs[j].state == "RUNNING":
                a.t_run, a.idx_run = ivs[j].t0, ivs[j].idx
            j += 1
        if j < n:
            a.t_done, a.idx_done = ivs[j].t0, ivs[j].idx
        acts.append(a)
    period = None
    periodic = False
    if len(acts) >= 2:
        diffs = [b.t_wake - a.t_wake for a, b in zip(acts, acts[1:], strict=False)]
        med = median(diffs)
        if med > 0:
            mad = median(abs(d - med) for d in diffs)
            period = int(med)
            periodic = len(acts) >= min_activations and mad / med <= max_cv
    return ThreadActivity(thread, ws, acts, period, periodic)


def percentile(values: list[int], p: float) -> int:
    if not values:
        return 0
    s = sorted(values)
    k = min(len(s) - 1, max(0, int(round(p / 100 * (len(s) - 1)))))
    return s[k]
