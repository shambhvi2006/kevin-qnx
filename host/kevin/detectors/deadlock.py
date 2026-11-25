"""Deadlocks: cycles in the wait-for graph that last at least ``min_cycle_ms``.

* only lock edges (MUTEX/SEM/CONDVAR/JOIN)   -> ``deadlock``
* any SEND/REPLY edge in the cycle            -> ``msg_deadlock`` (the QNX-specific one: e.g.
  two servers that MsgSend to each other while both are single-threaded)

A ``proc:<pid>`` node (SEND-blocked on a server process) is expanded at the moment the cycle
closes: the process waits on its threads only if none of them is RECEIVE-blocked or runnable.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..findings import Finding
from ..model import Model
from ..model.waitgraph import Edge
from .common import ms

_CAN_SERVICE = frozenset({"RECEIVE", "READY", "RUNNING"})
_LOCK_HINTS = [
    "Acquire locks in one global order everywhere (lock ordering)",
    "Use pthread_mutex_timedlock() and back off instead of blocking forever",
]
_MSG_HINTS = [
    "Never let two servers MsgSend() to each other: make one direction asynchronous "
    "(MsgSendPulse) so the send graph stays acyclic",
    "Bound blocking sends with TimerTimeout() (_NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY)",
    "Give the server a thread pool so one blocked handler can't stop it receiving",
]


def _succ(node: str, adj: dict[str, list[Edge]], model: Model, t: int) -> list[Edge]:
    if not node.startswith("proc:"):
        return adj.get(node, [])
    pid = int(node[5:])
    states = []
    for th in model.threads_of_pid(pid):
        iv = model.timeline.at(th, t)
        if iv is not None and iv.state != "DEAD":
            states.append((th, iv))
    if not states or any(iv.state in _CAN_SERVICE for _, iv in states):
        return []
    return [Edge(node, th, "PROC", t, iv.t1, [iv.idx], "observed") for th, iv in states]


def _path(start: str, target: str, adj: dict[str, list[Edge]], model: Model, t: int) -> list[Edge] | None:
    stack: list[tuple[str, list[Edge]]] = [(start, [])]
    seen = {start}
    while stack:
        node, path = stack.pop()
        if node == target:
            return path
        for e in _succ(node, adj, model, t):
            if e.dst == target:
                return path + [e]
            if e.dst not in seen:
                seen.add(e.dst)
                stack.append((e.dst, path + [e]))
    return None


def find_cycles(model: Model, min_ns: int) -> list[tuple[list[Edge], int, int]]:
    active: list[Edge] = []
    reported: list[tuple[frozenset[str], int]] = []
    found = []
    for e in model.edges:
        if e.t1 <= e.t0:
            continue
        t = e.t0
        active = [a for a in active if a.t1 > t]
        active.append(e)
        adj: dict[str, list[Edge]] = defaultdict(list)
        for a in active:
            adj[a.src].append(a)
        if e.dst == e.src:
            continue
        rest = _path(e.dst, e.src, adj, model, t)
        if rest is None:
            continue
        cyc = [e] + rest
        nodes = frozenset(x.src for x in cyc)
        t_break = min(x.t1 for x in cyc)
        if any(n == nodes and t < tb for n, tb in reported):
            continue
        reported.append((nodes, t_break))
        if t_break - t >= min_ns:
            found.append((cyc, t, t_break))
    return found


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    min_ns = int(float(cfg["min_cycle_ms"]) * 1e6)
    out = []
    for cyc, t0, t1 in find_cycles(model, min_ns):
        kinds = {x.kind for x in cyc}
        is_msg = bool(kinds & {"SEND", "REPLY"})
        threads_k = [x.src for x in cyc if not x.src.startswith("proc:")]
        threads = [model.label(k) for k in threads_k]
        in_cycle = {x.src for x in cyc}
        dependents = sorted(
            {model.label(a.src) for a in model.edges
             if a.dst in in_cycle and a.src not in in_cycle and a.t0 <= t1 and a.t1 > t0}
        )
        evidence: list[int] = []
        for x in cyc:
            evidence.extend(x.evidence[:3])
        to_end = t1 >= model.timeline.t_end
        hops = [
            {"from": model.label(x.src), "to": model.label(x.dst), "state": x.kind,
             "confidence": x.confidence}
            for x in cyc
        ]
        procs = sorted({model.trace.proc_name(k.split("/")[0]) for k in threads_k})
        conf = "inferred" if any(x.confidence == "inferred" for x in cyc) else "observed"
        if is_msg:
            title = "Message-passing deadlock: " + " -> ".join(threads + threads[:1])
        else:
            title = "Deadlock: " + " -> ".join(threads + threads[:1])
        out.append(
            Finding(
                kind="msg_deadlock" if is_msg else "deadlock",
                severity="high",
                window=(t0, t1),
                threads=threads,
                evidence=evidence,
                metrics={
                    "cycle": hops,
                    "processes": procs,
                    "stuck_ms": ms(t1 - t0),
                    "persists_to_trace_end": to_end,
                    "blocked_dependents": dependents,
                },
                confidence=conf,
                fix_hints=_MSG_HINTS if is_msg else _LOCK_HINTS,
                title=title,
                score=t1 - t0,
            )
        )
    return out
