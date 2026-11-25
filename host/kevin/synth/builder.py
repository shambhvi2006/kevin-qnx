"""Tiny DSL for building traces by hand (tests) — times are in microseconds.

    b = TraceBuilder()
    b.thread("H", prio=40)
    b.run("H", 0); b.block("H", "MUTEX", 10, sync="m1")
    b.kcall("L", 85, "SyncMutexUnlock", sync="m1")
    trace = b.build(end_us=200)

Each state call emits the TH<STATE> event at its start time; the state lasts until the next
state call for that thread (or the end of the trace).
"""

from __future__ import annotations

from typing import Any

from ..ingest.events import Event, Trace, canon_ev
from ..ingest.jsonl import make_trace


class TraceBuilder:
    def __init__(self, ncpu: int = 1):
        self.ncpu = ncpu
        self._raw: list[tuple[int, int, str, str, str, int | None, int, dict[str, Any]]] = []
        self._threads: dict[str, tuple[int, int, int]] = {}  # name -> (pid, tid, prio)
        self._procs: dict[str, int] = {}
        self._next_tid: dict[int, int] = {}
        self.names: dict[str, str] = {}
        self._seq = 0

    # -- setup -------------------------------------------------------------
    def process(self, name: str, pid: int | None = None) -> int:
        if name not in self._procs:
            pid = pid if pid is not None else 100 + len(self._procs) * 100
            self._procs[name] = pid
            self.names[str(pid)] = name
        return self._procs[name]

    def thread(self, name: str, prio: int, proc: str = "app", tid: int | None = None) -> str:
        pid = self.process(proc)
        if tid is None:
            tid = self._next_tid.get(pid, 1)
        self._next_tid[pid] = max(self._next_tid.get(pid, 1), tid + 1)
        self._threads[name] = (pid, tid, prio)
        self.names[f"{pid}/{tid}"] = name
        return f"{pid}/{tid}"

    def key(self, name: str) -> str:
        pid, tid, _ = self._threads[name]
        return f"{pid}/{tid}"

    def pid(self, proc_or_thread: str) -> int:
        if proc_or_thread in self._procs:
            return self._procs[proc_or_thread]
        return self._threads[proc_or_thread][0]

    # -- events ------------------------------------------------------------
    def emit(self, t_us: float, name: str, cls: str, ev: str, prio: int | None = None,
             cpu: int = 0, **args: Any) -> None:
        pid, tid, base = self._threads[name]
        self._raw.append((int(round(t_us * 1000)), self._seq, cls, ev, name,
                          base if prio is None else prio, cpu, args))
        self._seq += 1

    def state(self, name: str, state: str, t_us: float, prio: int | None = None, **args: Any) -> None:
        self.emit(t_us, name, "THREAD", "TH" + state, prio=prio, **args)

    def run(self, name: str, t_us: float, prio: int | None = None) -> None:
        self.state(name, "RUNNING", t_us, prio)

    def ready(self, name: str, t_us: float, prio: int | None = None) -> None:
        self.state(name, "READY", t_us, prio)

    def block(self, name: str, state: str, t_us: float, prio: int | None = None, **args: Any) -> None:
        self.state(name, state, t_us, prio, **args)

    def kcall(self, name: str, t_us: float, call: str, **args: Any) -> None:
        self.emit(t_us, name, "KER_CALL", call, **args)

    def kexit(self, name: str, t_us: float, call: str, **args: Any) -> None:
        self.emit(t_us, name, "KER_EXIT", call, **args)

    def irq(self, t_us: float, irq: int, ev: str = "INT_ENTR", on: str = "", cpu: int = 0) -> None:
        """An interrupt event, attributed (like the exporter does) to the thread running on that CPU."""
        self._raw.append((int(round(t_us * 1000)), self._seq, "INT", ev, on, None, cpu, {"irq": irq}))
        self._seq += 1

    def marker(self, t_us: float) -> None:
        """A CONTROL event that just extends the trace end."""
        self._raw.append((int(round(t_us * 1000)), self._seq, "CONTROL", "TIME", "", None, 0, {}))
        self._seq += 1

    # -- output ------------------------------------------------------------
    def build(self, end_us: float | None = None, meta: dict[str, Any] | None = None) -> Trace:
        if end_us is not None:
            self.marker(end_us)
        raw = sorted(self._raw, key=lambda r: (r[0], r[1]))
        events = []
        for i, (t, _, cls, ev, name, prio, cpu, args) in enumerate(raw):
            pid, tid = (self._threads[name][0], self._threads[name][1]) if name else (0, 0)
            events.append(Event(i, t, cpu, cls, canon_ev(cls, ev), pid, tid, prio, dict(args)))
        header = {"ncpu": self.ncpu, "names": dict(self.names), **(meta or {})}
        return make_trace(events, header, source="<synthetic>")
