"""Event and Trace types shared by every ingest path, plus name canonicalisation.

Whatever the source (our JSONL exporter, traceprinter text, a live stream), events end up
with canonical class and event names so the model and detectors only see one vocabulary:

* class: THREAD, KER_CALL, KER_EXIT, INT, PROCESS, CONTROL, ...
* THREAD events: ``TH<STATE>`` (THRUNNING, THREADY, THMUTEX, THSEND, ...)
* kernel calls: upper case with underscores removed (``MsgSendv`` / ``MSG_SENDV`` -> ``MSGSENDV``)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

THREAD_STATES = frozenset(
    {
        "RUNNING", "READY", "MUTEX", "SEM", "CONDVAR", "SEND", "RECEIVE", "REPLY",
        "NANOSLEEP", "INTR", "JOIN", "WAITPAGE", "STOPPED", "DEAD", "STACK", "WAITTHREAD",
        "SIGSUSPEND", "SIGWAITINFO", "WAITCTX", "NET_SEND", "NET_REPLY",
    }
)

_CLS_ALIASES = {
    "THREAD": "THREAD",
    "VTHREAD": "THREAD",
    "KER_CALL": "KER_CALL",
    "KERCALL": "KER_CALL",
    "KERCALLENTER": "KER_CALL",
    "KER_ENTER": "KER_CALL",
    "KER_EXIT": "KER_EXIT",
    "KERCALLEXIT": "KER_EXIT",
    "INT": "INT",
    "INTERRUPT": "INT",
    "INT_ENTR": "INT",
    "INT_EXIT": "INT",
    "PROCESS": "PROCESS",
    "CONTROL": "CONTROL",
    "USER": "USER",
    "COMM": "COMM",
    "SYSTEM": "SYSTEM",
}

# Kernel-call families (canonical names). TODO(verify): complete list against QNX 8.0 <sys/kercalls.h>.
KC_SEND = frozenset(
    {"MSGSEND", "MSGSENDV", "MSGSENDNC", "MSGSENDVNC", "MSGSENDSV", "MSGSENDVS",
     "MSGSENDSVNC", "MSGSENDVSNC"}
)
KC_RECEIVE = frozenset({"MSGRECEIVE", "MSGRECEIVEV", "MSGRECEIVEPULSE", "MSGRECEIVEPULSEV"})
KC_REPLY = frozenset({"MSGREPLY", "MSGREPLYV", "MSGERROR"})
KC_PULSE = frozenset({"MSGSENDPULSE", "MSGSENDPULSER"})
KC_MUTEX_LOCK = frozenset({"SYNCMUTEXLOCK"})
KC_MUTEX_UNLOCK = frozenset({"SYNCMUTEXUNLOCK"})
KC_SEM_WAIT = frozenset({"SYNCSEMWAIT"})
KC_SEM_POST = frozenset({"SYNCSEMPOST"})
KC_CV_WAIT = frozenset({"SYNCCONDVARWAIT"})
KC_CV_SIGNAL = frozenset({"SYNCCONDVARSIGNAL"})
KC_CONNECT = frozenset({"CONNECTATTACH"})

# Which kernel call puts a thread into which blocked state (used to attach sync/coid to a block).
STATE_CAUSE: dict[str, frozenset[str]] = {
    "MUTEX": KC_MUTEX_LOCK,
    "SEM": KC_SEM_WAIT,
    "CONDVAR": KC_CV_WAIT,
    "SEND": KC_SEND,
    "REPLY": KC_SEND,
    "RECEIVE": KC_RECEIVE,
}


def canon_cls(cls: str) -> str:
    key = cls.strip().upper().removeprefix("_NTO_TRACE_")
    return _CLS_ALIASES.get(key, key)


def canon_kcall(name: str) -> str:
    n = name.strip().upper().split("/")[0]
    for prefix in ("__KER_", "_NTO_TRACE_", "KER_"):
        n = n.removeprefix(prefix)
    return n.replace("_", "")


def canon_thread_ev(name: str) -> str:
    n = name.strip().upper().removeprefix("_NTO_TRACE_")
    if n in THREAD_STATES:
        return "TH" + n
    return n


def canon_ev(cls: str, ev: str) -> str:
    if cls == "THREAD":
        return canon_thread_ev(ev)
    if cls in ("KER_CALL", "KER_EXIT"):
        return canon_kcall(ev)
    return ev.strip().upper()


@dataclass(slots=True)
class Event:
    idx: int
    t_ns: int
    cpu: int
    cls: str
    ev: str
    pid: int
    tid: int
    prio: int | None = None
    args: dict[str, Any] = field(default_factory=dict)

    @property
    def thread(self) -> str:
        return f"{self.pid}/{self.tid}"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "idx": self.idx, "t_ns": self.t_ns, "cpu": self.cpu, "cls": self.cls,
            "ev": self.ev, "pid": self.pid, "tid": self.tid,
        }
        if self.prio is not None:
            d["prio"] = self.prio
        if self.args:
            d["args"] = self.args
        return d


def event_from_dict(d: dict[str, Any], default_idx: int) -> Event:
    cls = canon_cls(str(d.get("cls", "UNKNOWN")))
    raw_ev = d.get("ev")
    ev = canon_ev(cls, str(raw_ev)) if raw_ev is not None else f"UNKNOWN_{default_idx}"
    prio = d.get("prio")
    return Event(
        idx=int(d.get("idx", default_idx)),
        t_ns=int(d["t_ns"]),
        cpu=int(d.get("cpu", 0)),
        cls=cls,
        ev=ev,
        pid=int(d.get("pid", 0)),
        tid=int(d.get("tid", 0)),
        prio=int(prio) if prio is not None else None,
        args=dict(d.get("args") or {}),
    )


@dataclass
class Trace:
    events: list[Event]
    ncpu: int = 1
    names: dict[str, str] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    _by_idx: dict[int, Event] | None = field(default=None, repr=False)

    @property
    def t_start(self) -> int:
        return self.events[0].t_ns if self.events else 0

    @property
    def t_end(self) -> int:
        return self.events[-1].t_ns if self.events else 0

    def event(self, idx: int) -> Event | None:
        if self._by_idx is None:
            self._by_idx = {e.idx: e for e in self.events}
        return self._by_idx.get(idx)

    def proc_name(self, pid: int | str) -> str:
        return self.names.get(str(pid)) or f"pid{pid}"

    def thread_label(self, key: str) -> str:
        """'4100/3' -> 'armctl/control_loop' (falls back to 'armctl/t3')."""
        if key.startswith("proc:"):
            return self.proc_name(key[5:])
        pid, _, tid = key.partition("/")
        return f"{self.proc_name(pid)}/{self.names.get(key) or 't' + tid}"
