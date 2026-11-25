"""Who holds the mutex / semaphore / condvar a blocked thread is waiting for?

Resolution order (CLAUDE.md principle 4, honest confidence):
1. ``owner`` on the block (from the SyncMutexLock args or the state event) -> observed
2. the next thread that releases the same object (unlock / post / signal) -> inferred
   For a contended QNX mutex this is the owner almost by definition; semaphores and condvars
   have no owner, so the poster/signaller is the best available answer.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

from ..ingest.events import KC_CV_SIGNAL, KC_MUTEX_UNLOCK, KC_SEM_POST, Trace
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


class SyncIndex:
    def __init__(self, trace: Trace):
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

    def holder(self, iv: Interval) -> Holder | None:
        pid = int(iv.thread.split("/")[0])
        ev0 = iv.cause_idx if iv.cause_idx is not None else iv.idx
        if iv.state == "JOIN":
            tgt = parse_owner(iv.args.get("target"), pid)
            return Holder(tgt, "observed", [ev0], "join target") if tgt else None
        owner = parse_owner(iv.args.get("owner"), pid)
        if owner and owner != iv.thread:
            return Holder(owner, "observed", [ev0], "owner recorded in trace")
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
                verb = {"MUTEX": "unlocked", "SEM": "posted", "CONDVAR": "signalled"}[iv.state]
                return Holder(th, "inferred", [idx], f"next thread that {verb} it")
        return None
