"""Who holds the mutex / semaphore / condvar a blocked thread is waiting for?

Resolution order (CLAUDE.md principle 4, honest confidence):
1. ``owner`` on the block (from the SyncMutexLock args or the state event) -> observed
2. the next thread that releases the same object (unlock / post / signal) -> inferred
   For a contended QNX mutex this is the owner almost by definition; semaphores and condvars
   have no owner, so the poster/signaller is the best available answer.
   A semaphore counts as a *lock* only if the poster had itself taken it (its last call on that
   semaphore was a wait). A thread that only posts it is signalling an event (a "go" semaphore):
   the waiter is waiting for work, not for a resource, so there is no holder. Found on the first
   real QNX capture, where a signalling semaphore otherwise looked like an inversion.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

from ..ingest.events import KC_CV_SIGNAL, KC_MUTEX_UNLOCK, KC_SEM_POST, KC_SEM_WAIT, Trace
from .timeline import Interval

_RELEASE = {"MUTEX": KC_MUTEX_UNLOCK, "SEM": KC_SEM_POST, "CONDVAR": KC_CV_SIGNAL}
_SLACK_NS = 1_000


@dataclass
class Holder:
    thread: str
    confidence: str  # "observed" | "inferred"
    evidence: list[int] = field(default_factory=list)
    how: str = ""


def parse_owner(owner: object, default_pid: int) -> str | None:
    if owner is None:
        return None
    if isinstance(owner, dict):
        return f"{owner.get('pid', default_pid)}/{owner['tid']}"
    if isinstance(owner, int):
        return f"{default_pid}/{owner}"
    s = str(owner)
    if "/" in s:
        return s
    try:
        return f"{default_pid}/{int(s, 0)}"
    except ValueError:
        return None


def decode_owner_raw(raw: object, waiter_pid: int, pids: set[int]) -> str | None:
    """QNX 8.0 mutex ``__owner`` word (from the contending SyncMutexLock): bit 31 = waiters,
    bits 16..30 = the owner's pid & 0x7fff, bits 0..15 = its tid. Checked on real captures
    (pid 0xc5016 tid 2 -> 0x50160002; pid 0x1f00c tid 19 -> 0xf00c0013)."""
    try:
        v = int(str(raw), 0) & 0x7FFFFFFF
    except ValueError:
        return None
    lo, tid = v >> 16, v & 0xFFFF
    if tid == 0:
        return None
    if (waiter_pid & 0x7FFF) == lo:
        return f"{waiter_pid}/{tid}"
    match = [p for p in pids if (p & 0x7FFF) == lo]
    return f"{match[0]}/{tid}" if len(match) == 1 else None


class SyncIndex:
    def __init__(self, trace: Trace):
        self._pids = {e.pid for e in trace.events if e.cls == "THREAD"}
        self._rel: dict[tuple[str, str], list[tuple[int, str, int]]] = {}
        for e in trace.events:
            if e.cls != "KER_CALL" or "sync" not in e.args:
                continue
            for state, fam in _RELEASE.items():
                if e.ev in fam:
                    self._rel.setdefault((state, str(e.args["sync"])), []).append(
                        (e.t_ns, e.thread, e.idx)
                    )
        self._rel_t = {k: [r[0] for r in v] for k, v in self._rel.items()}
        # per (semaphore, thread): times of its waits (+1) and posts (-1), to tell locks from signals
        self._sem_ops: dict[tuple[str, str], list[tuple[int, int]]] = {}
        for e in trace.events:
            if e.cls == "KER_CALL" and "sync" in e.args and (e.ev in KC_SEM_WAIT or e.ev in KC_SEM_POST):
                self._sem_ops.setdefault((str(e.args["sync"]), e.thread), []).append(
                    (e.t_ns, 1 if e.ev in KC_SEM_WAIT else -1))

    def _took_it(self, sync: str, thread: str, t: int) -> bool:
        """Was `thread`'s last call on semaphore `sync` before `t` a wait (it holds it as a lock)?"""
        ops = self._sem_ops.get((sync, thread), [])
        i = bisect_left(ops, (t, -2))
        return i > 0 and ops[i - 1][1] == 1

    def holder(self, iv: Interval) -> Holder | None:
        pid = int(iv.thread.split("/")[0])
        ev0 = iv.cause_idx if iv.cause_idx is not None else iv.idx
        if iv.state == "JOIN":
            tgt = parse_owner(iv.args.get("target"), pid)
            return Holder(tgt, "observed", [ev0], "join target") if tgt else None
        owner = parse_owner(iv.args.get("owner"), pid)
        if owner and owner != iv.thread:
            return Holder(owner, "observed", [ev0], "owner recorded in trace")
        if iv.state == "MUTEX" and "owner_raw" in iv.args:
            owner = decode_owner_raw(iv.args["owner_raw"], pid, self._pids)
            if owner and owner != iv.thread:
                return Holder(owner, "observed", [ev0], "mutex owner word in the SyncMutexLock call")
        sync = iv.args.get("sync")
        if sync is None:
            return None
        key = (iv.state, str(sync))
        rel = self._rel.get(key)
        if not rel:
            return None
        i = bisect_left(self._rel_t[key], iv.t0)
        for t, th, idx in rel[i:]:
            if t > iv.t1 + _SLACK_NS:
                break
            if th != iv.thread:
                if iv.state == "SEM" and not self._took_it(str(sync), th, t):
                    return None  # a signalling semaphore: nobody holds it
                verb = {"MUTEX": "unlocked", "SEM": "posted", "CONDVAR": "signalled"}[iv.state]
                return Holder(th, "inferred", [idx], f"next thread that {verb} it")
        return None
