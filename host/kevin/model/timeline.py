"""Per-thread state intervals rebuilt from THREAD events."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ..ingest.events import STATE_CAUSE, Trace

RUNNABLE = frozenset({"RUNNING", "READY"})
# A gap the trace cannot explain (events were lost): never counted as running, ready or blocked.
UNKNOWN = "UNKNOWN"
_NOT_A_BLOCK = frozenset({"RUNNING", "READY", "DEAD", "STOPPED", UNKNOWN})
# States where the thread waits on another thread (edges in the wait-for graph).
WAIT_ON_OTHER = frozenset({"MUTEX", "SEM", "CONDVAR", "SEND", "REPLY", "JOIN"})
# States a thread can be woken from to start a new unit of work.
WAKE_STATES = ("NANOSLEEP", "RECEIVE", "INTR", "SEM", "CONDVAR")

_CAUSE_KEYS = ("sync", "owner", "owner_raw", "coid", "chid", "server_pid", "server_tid", "target")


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


def is_idle_thread(e: Any) -> bool:
    """procnto's per-CPU idle threads (pid 1 at priority 0) are the CPU being idle, not work."""
    return e.pid == 1 and e.prio == 0


def build_timeline(trace: Trace) -> Timeline:
    """Per-thread intervals. Impossible sequences mean the trace lost events (tracelogger buffer
    overruns); the unexplained stretch becomes an UNKNOWN interval instead of a guess:

    * a thread starts RUNNING on a CPU another thread is still RUNNING on: the earlier one must have
      left, so its RUNNING ends there and it is UNKNOWN until its next event;
    * a READY thread blocks without having run: that READY stretch is UNKNOWN;
    * the same state with the same priority logged twice in a row: the first one is UNKNOWN (the
      transitions in between were lost);
    * a thread is preempted (RUNNING -> READY) but nothing else runs on that CPU while it waits: an
      idle CPU would have run it, so it really blocked at some unseen point and its RUNNING stretch
      is UNKNOWN.

    Things real QNX 8.0 traces do that are *not* lost events (seen on real captures):

    * a preempted thread's READY logged a few us after its preemptor's RUNNING;
    * RUNNING -> READY -> RUNNING with its CPU otherwise idle, right after the thread's own kernel
      call or message (or a quick move to another CPU): a requeue or a migration;

    * THRUNNING re-logged for a thread already RUNNING on the same CPU (a re-dispatch): merged;
    * the kernel's per-CPU idle threads (procnto, pid 1, priority 0) never log READY when
      preempted: they are left out, so an idle CPU is one with no thread RUNNING (as in KEVIN's
      synthetic traces).

    TODO(verify): on QNX 8.0 SMP, the cpu of a THRUNNING event is the CPU the thread runs on.
    """
    out: dict[str, list[Interval]] = {}
    open_: dict[str, Interval] = {}
    on_cpu: dict[int, str] = {}
    last_prio: dict[str, int] = {}
    last_kcall: dict[str, Any] = {}
    kc_times: dict[str, list[int]] = {}

    for e in trace.events:
        th = e.thread
        if e.prio is not None:
            last_prio[th] = e.prio
            cur = open_.get(th)
            if cur is not None and (cur.max_prio is None or e.prio > cur.max_prio):
                cur.max_prio = e.prio
        if e.cls in ("KER_CALL", "KER_EXIT", "COMM"):
            kc_times.setdefault(th, []).append(e.t_ns)  # proof the thread was executing then
            if e.cls == "KER_CALL":
                last_kcall[th] = e
            continue
        if e.cls != "THREAD" or not e.ev.startswith("TH"):
            continue
        if is_idle_thread(e):
            continue
        state = e.ev[2:]
        if state == "CREATE":
            continue
        if state == "RUNNING":
            cur = open_.get(th)
            if cur is not None and cur.state == "RUNNING" and cur.cpu == e.cpu:
                on_cpu[e.cpu] = th  # QNX re-logged the dispatch: same RUNNING stretch
                continue
        if state == "DESTROY":
            state = "DEAD"
        if state == "RUNNING":
            other = on_cpu.get(e.cpu)
            ocur = open_.get(other) if other is not None and other != th else None
            if ocur is not None and ocur.state == "RUNNING" and ocur.cpu == e.cpu and ocur.t0 < e.t_ns:
                ocur.t1 = e.t_ns
                out.setdefault(other, []).append(ocur)
                open_[other] = Interval(other, UNKNOWN, e.t_ns, e.t_ns, ocur.prio, ocur.prio, e.cpu,
                                        e.idx, {"lost_events": True})
            on_cpu[e.cpu] = th
        cur = open_.pop(th, None)
        if cur is not None:
            cur.t1 = e.t_ns
            if cur.state == "READY" and state not in _NOT_A_BLOCK and cur.t1 > cur.t0:
                cur.state = UNKNOWN  # it must have run in between: the RUNNING event was lost
                cur.args = {**cur.args, "lost_events": True}
            if cur.state == "RUNNING" and on_cpu.get(cur.cpu) == th:
                del on_cpu[cur.cpu]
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
    for th, ivs in out.items():
        ivs.sort(key=lambda iv: (iv.t0, iv.idx))
        out[th] = [iv for iv in ivs if not (iv.state == UNKNOWN and iv.t1 <= iv.t0)]
    _mark_lost(out, kc_times)
    _apply_gaps(out, trace.meta.get("gaps") or [])
    return Timeline(out, trace.t_start, t_end)


def _apply_gaps(out: dict[str, list[Interval]], gaps: list[tuple[int, int]]) -> None:
    """Unrecorded stretches (live mode records in slices): any state that spans one is unknown
    from the gap's start until the thread's next event, so no timing claim crosses a gap."""
    for g0, g1 in gaps:
        for th, ivs in out.items():
            new: list[Interval] = []
            for iv in ivs:
                if iv.state != UNKNOWN and iv.t0 < g0 < iv.t1 and iv.t1 >= g1:
                    new.append(Interval(th, iv.state, iv.t0, g0, iv.prio, iv.max_prio, iv.cpu, iv.idx,
                                        iv.args, iv.cause_idx))
                    new.append(Interval(th, UNKNOWN, g0, iv.t1, iv.prio, iv.prio, iv.cpu, iv.idx,
                                        {"lost_events": True, "unrecorded": True}))
                else:
                    new.append(iv)
            out[th] = new


_LATE_READY_NS = 20_000   # QNX may log a preempted thread's READY this long after the preemptor ran
_REQUEUE_NS = 100_000     # evidence window: the thread's own kernel call / message this close before
_REQUEUE_MAX_NS = 1_000_000  # ...and back RUNNING within this: a requeue (or migration), not loss


def _mark_lost(out: dict[str, list[Interval]], kc_times: dict[str, list[int]] | None = None) -> None:
    # Real QNX 8.0 logs a preempted thread's READY a few us *after* the preemptor's RUNNING: the
    # short UNKNOWN the overlap rule left in between is that READY, not lost events.
    for th, ivs in out.items():
        merged: list[Interval] = []
        for iv in ivs:
            if (merged and merged[-1].state == UNKNOWN and merged[-1].args.get("lost_events")
                    and iv.state == "READY" and merged[-1].t1 - merged[-1].t0 <= _LATE_READY_NS):
                u = merged.pop()
                iv = Interval(th, "READY", u.t0, iv.t1, iv.prio, iv.max_prio, iv.cpu, iv.idx,
                              iv.args, iv.cause_idx)
            merged.append(iv)
        out[th] = merged
    for ivs in out.values():  # same state twice in a row, same priority
        for a, b in zip(ivs, ivs[1:], strict=False):
            # (a priority change re-logs the same state with a new priority: that one is legal)
            if a.state == b.state and a.state != UNKNOWN and a.prio == b.prio and a.t1 > a.t0:
                a.state = UNKNOWN
    # Per-CPU RUNNING intervals (zero-length ones too: an instant preemption is still a preemption),
    # to ask "did anything else run on this CPU then?"
    runs: dict[int, list[tuple[int, int, str]]] = {}
    for th, ivs in out.items():
        for iv in ivs:
            if iv.state == "RUNNING":
                runs.setdefault(iv.cpu, []).append((iv.t0, iv.t1, th))
    starts = {c: sorted(v) for c, v in runs.items()}
    keys = {c: [r[0] for r in v] for c, v in starts.items()}
    longest = {c: max((t1 - t0 for t0, t1, _ in v), default=0) for c, v in starts.items()}
    for th, ivs in out.items():
        for k, (r, q) in enumerate(zip(ivs, ivs[1:], strict=False)):
            if r.state != "RUNNING" or q.state != "READY":
                continue
            nxt = ivs[k + 2] if k + 2 < len(ivs) else None
            if nxt is not None and nxt.state == "RUNNING" and q.t1 - q.t0 <= _REQUEUE_MAX_NS:
                # RUNNING -> READY -> RUNNING right after the thread's own kernel call or message
                # (COMM): a requeue on the same CPU or a move to another CPU (SMP), normal on real
                # QNX 8.0. That activity is the proof it really was running; without it, the same
                # shape is a lost sleep (it blocked, and the block and wake events were dropped).
                if nxt.cpu != r.cpu and q.t1 - q.t0 <= _REQUEUE_NS:
                    continue  # moved to another CPU: a dropped sleep can't fake that
                kt = (kc_times or {}).get(th, [])
                j = bisect_right(kt, q.t0) - 1
                if j >= 0 and q.t0 - kt[j] <= _REQUEUE_NS:
                    continue
            # (a zero-length READY with nobody else running is a wake while running: impossible; the
            # one legal case, sched_yield() with nobody to yield to, only loses timing data)
            lst, ks = starts.get(r.cpu, []), keys.get(r.cpu, [])
            i = bisect_right(ks, q.t0 - longest.get(r.cpu, 0) - 1)
            busy = False
            while i < len(lst) and lst[i][0] <= q.t1:
                t0, t1, other = lst[i]
                if other != th and ((t0 < q.t1 and t1 > q.t0) if q.t1 > q.t0 else t0 <= q.t0 <= t1):
                    busy = True
                    break
                i += 1
            if not busy:
                r.state = UNKNOWN
