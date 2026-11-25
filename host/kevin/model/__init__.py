from __future__ import annotations

from dataclasses import dataclass, field

from ..ingest.events import Trace
from .ipc import IpcModel, build_ipc
from .irq import IrqSample, build_irq
from .sync import SyncIndex
from .timeline import Timeline, build_timeline
from .waitgraph import Edge, build_waitgraph


@dataclass
class Model:
    trace: Trace
    timeline: Timeline
    sync: SyncIndex
    ipc: IpcModel
    edges: list[Edge]
    irq: list[IrqSample] = field(default_factory=list)
    _pid_threads: dict[int, list[str]] = field(default_factory=dict, repr=False)

    def label(self, key: str) -> str:
        return self.trace.thread_label(key)

    def threads_of_pid(self, pid: int) -> list[str]:
        if not self._pid_threads:
            for th in self.timeline.threads():
                self._pid_threads.setdefault(int(th.split("/")[0]), []).append(th)
        return self._pid_threads.get(pid, [])

    def find_thread(self, name: str) -> list[str]:
        """Match a config/user thread name: '4100/3', 'armctl/control_loop' or 'control_loop'."""
        out = []
        for th in self.timeline.threads():
            label = self.label(th)
            if name in (th, label, label.split("/", 1)[1]):
                out.append(th)
        return out


def build_model(trace: Trace) -> Model:
    tl = build_timeline(trace)
    sync = SyncIndex(trace)
    ipc = build_ipc(trace)
    return Model(trace, tl, sync, ipc, build_waitgraph(tl, sync, ipc), build_irq(trace, tl))
