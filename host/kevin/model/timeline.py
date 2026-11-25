"""Per-thread state intervals rebuilt from THREAD events."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..ingest.events import STATE_CAUSE, Trace

RUNNABLE = frozenset({"RUNNING", "READY"})
# States where the thread waits on another thread (edges in the wait-for graph).
WAIT_ON_OTHER = frozenset({"MUTEX", "SEM", "CONDVAR", "SEND", "REPLY", "JOIN"})
# States a thread can be woken from to start a new unit of work.
WAKE_STATES = ("NANOSLEEP", "RECEIVE", "INTR", "SEM", "CONDVAR")

_CAUSE_KEYS = ("sync", "owner", "coid", "chid", "server_pid", "server_tid", "target")


@dataclass(slots=True)
class Interval:
    thread: str
    state: str
    t0: int
    t1: int
    prio: int | None
    max_prio: int | None
    cpu: int
    idx: int
    args: dict[str, Any] = field(default_factory=dict)
    cause_idx: int | None = None

    @property
    def dur(self) -> int:
        return self.t1 - self.t0


class Timeline:
    def __init__(self, intervals: dict[str, list[Interval]], t_start: int, t_end: int):
        self.intervals = intervals
        self.t_start = t_start
        self.t_end = t_end
        self._starts = {k: [iv.t0 for iv in v] for k, v in intervals.items()}

    def threads(self) -> list[str]:
        return sorted(self.intervals)

    def at(self, thread: str, t: int) -> Interval | None:
        starts = self._starts.get(thread)
        if not starts:
            return None
        i = bisect_right(starts, t) - 1
        if i < 0:
            return None
        iv = self.intervals[thread][i]
        return iv if iv.t0 <= t < iv.t1 or (iv.t0 == iv.t1 == t) else None

    def between(self, thread: str, t0: int, t1: int) -> Iterator[Interval]:
        starts = self._starts.get(thread)
        if not starts:
            return
        ivs = self.intervals[thread]
        i = max(0, bisect_right(starts, t0) - 1)
        while i < len(ivs) and ivs[i].t0 < t1:
            if ivs[i].t1 > t0:
                yield ivs[i]
            i += 1

    def prio_at(self, thread: str, t: int) -> int | None:
        iv = self.at(thread, t)
        return iv.prio if iv else None

    def all_intervals(self) -> Iterator[Interval]:
        for ivs in self.intervals.values():
            yield from ivs


def build_timeline(trace: Trace) -> Timeline:
    out: dict[str, list[Interval]] = {}
    open_: dict[str, Interval] = {}
    last_prio: dict[str, int] = {}
    last_kcall: dict[str, Any] = {}

    for e in trace.events:
        th = e.thread
        if e.prio is not None:
            last_prio[th] = e.prio
            cur = open_.get(th)
            if cur is not None and (cur.max_prio is None or e.prio > cur.max_prio):
                cur.max_prio = e.prio
        if e.cls == "KER_CALL":
            last_kcall[th] = e
            continue
        if e.cls != "THREAD" or not e.ev.startswith("TH"):
            continue
        state = e.ev[2:]
        if state == "CREATE":
            continue
        if state == "DESTROY":
            state = "DEAD"
        cur = open_.pop(th, None)
        if cur is not None:
            cur.t1 = e.t_ns
            out.setdefault(th, []).append(cur)
        if state == "DEAD":
            continue
        args = dict(e.args)
        cause_idx = None
        kc = last_kcall.get(th)
        fam = STATE_CAUSE.get(state)
        if fam is not None and kc is not None and kc.ev in fam:
            cause_idx = kc.idx
            for k in _CAUSE_KEYS:
                if k not in args and k in kc.args:
                    args[k] = kc.args[k]
        prio = e.prio if e.prio is not None else last_prio.get(th)
        open_[th] = Interval(th, state, e.t_ns, e.t_ns, prio, prio, e.cpu, e.idx, args, cause_idx)

    t_end = trace.t_end
    for th, cur in open_.items():
        cur.t1 = max(t_end, cur.t0)
        out.setdefault(th, []).append(cur)
    for ivs in out.values():
        ivs.sort(key=lambda iv: (iv.t0, iv.idx))
    return Timeline(out, trace.t_start, t_end)
