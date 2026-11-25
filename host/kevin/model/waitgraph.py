"""Time-varying wait-for graph: one edge per blocked interval, pointing at whoever it waits for.

* MUTEX / SEM / CONDVAR -> holder (observed owner, or inferred next releaser)
* JOIN                  -> target thread
* REPLY                 -> the server thread that received the message (observed)
* SEND                  -> ``proc:<pid>`` of the server; a process node waits on its threads only
                           while none of them can receive (expanded at query time).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .ipc import IpcModel
from .sync import SyncIndex
from .timeline import Timeline


@dataclass(slots=True)
class Edge:
    src: str
    dst: str
    kind: str
    t0: int
    t1: int
    evidence: list[int] = field(default_factory=list)
    confidence: str = "observed"
    how: str = ""


def proc_node(pid: int) -> str:
    return f"proc:{pid}"


def build_waitgraph(timeline: Timeline, sync: SyncIndex, ipc: IpcModel) -> list[Edge]:
    edges: list[Edge] = []
    for iv in timeline.all_intervals():
        if iv.dur <= 0:
            continue
        if iv.state in ("MUTEX", "SEM", "CONDVAR", "JOIN"):
            h = sync.holder(iv)
            if h is None:
                continue
            ev = [iv.idx] + [i for i in h.evidence if i != iv.idx]
            edges.append(Edge(iv.thread, h.thread, iv.state, iv.t0, iv.t1, ev, h.confidence, h.how))
        elif iv.state in ("SEND", "REPLY"):
            txn = ipc.txn_at(iv.thread, iv.t0)
            ev = [iv.idx] + (txn.evidence if txn else [])
            if iv.state == "REPLY" and txn is not None and txn.server is not None:
                edges.append(Edge(iv.thread, txn.server, "REPLY", iv.t0, iv.t1, ev, txn.confidence,
                                  "server thread that received the message"))
                continue
            spid = txn.server_pid if txn is not None else iv.args.get("server_pid")
            if spid is None:
                continue
            edges.append(Edge(iv.thread, proc_node(int(spid)), iv.state, iv.t0, iv.t1, ev,
                              "observed", "server process of the connection"))
    edges.sort(key=lambda e: (e.t0, e.src))
    return edges
