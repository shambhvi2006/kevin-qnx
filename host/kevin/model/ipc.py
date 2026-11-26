"""QNX message-passing transactions (MsgSend -> MsgReceive -> MsgReply) and the process graph.

Sources, best first: the COMM class events QNX 8.0 logs for every message (checked on real
captures: SND_MESSAGE = [rcvid, server pid] logged by the client, REC_MESSAGE = the same two words logged
by the receiving server thread (matched on rcvid + server pid: it does not name the client), REPLY_MESSAGE = [client tid, client pid] logged by the
replying server thread), then kernel-call events (MsgSendv / MsgReceivev exit / MsgReplyv), then
the ``server_pid`` / ``server_tid`` args on THSEND / THREPLY state events.

TODO(verify): which MsgReceivev exit args identify the client (rcvid -> pid/tid) in QNX 8.0
wide-mode traces; the exporter is expected to emit ``client_pid`` / ``client_tid`` / ``rcvid``.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field

from ..ingest.events import KC_CONNECT, KC_PULSE, KC_RECEIVE, KC_REPLY, KC_SEND, Trace


@dataclass
class Txn:
    client: str
    server_pid: int | None
    kind: str  # "msg" | "pulse"
    t_send: int
    idx_send: int
    server: str | None = None
    t_recv: int | None = None
    idx_recv: int | None = None
    t_reply: int | None = None
    idx_reply: int | None = None
    t_done: int | None = None
    idx_done: int | None = None
    rcvid: int | None = None
    confidence: str = "observed"
    blocked: bool = False

    @property
    def server_latency(self) -> int | None:
        if self.t_recv is None or self.t_reply is None:
            return None
        return self.t_reply - self.t_recv

    @property
    def rtt(self) -> int | None:
        end = self.t_done if self.t_done is not None else self.t_reply
        return None if end is None else end - self.t_send

    @property
    def evidence(self) -> list[int]:
        return [i for i in (self.idx_send, self.idx_recv, self.idx_reply) if i is not None]


@dataclass
class ProcEdge:
    src: int
    dst: int
    msgs: int = 0
    pulses: int = 0
    rtts: list[int] = field(default_factory=list)

    @property
    def rtt_max(self) -> int:
        return max(self.rtts) if self.rtts else 0

    @property
    def rtt_mean(self) -> float:
        return sum(self.rtts) / len(self.rtts) if self.rtts else 0.0


class IpcModel:
    def __init__(self, txns: list[Txn]):
        self.txns = txns
        self.by_client: dict[str, list[Txn]] = {}
        for t in txns:
            if t.kind == "msg":
                self.by_client.setdefault(t.client, []).append(t)
        self._starts = {k: [t.t_send for t in v] for k, v in self.by_client.items()}

    def txn_at(self, client: str, t: int) -> Txn | None:
        starts = self._starts.get(client)
        if not starts:
            return None
        i = bisect_right(starts, t) - 1
        if i < 0:
            return None
        txn = self.by_client[client][i]
        end = txn.t_done if txn.t_done is not None else txn.t_reply
        return txn if end is None or end >= t else None

    def proc_edges(self) -> dict[tuple[int, int], ProcEdge]:
        edges: dict[tuple[int, int], ProcEdge] = {}
        for t in self.txns:
            if t.server_pid is None:
                continue
            src = int(t.client.split("/")[0])
            pe = edges.setdefault((src, t.server_pid), ProcEdge(src, t.server_pid))
            if t.kind == "pulse":
                pe.pulses += 1
            else:
                pe.msgs += 1
                if t.rtt is not None:
                    pe.rtts.append(t.rtt)
        return edges


def _int(v: object) -> int | None:
    if v is None:
        return None
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 0)
    except ValueError:
        return None


def build_ipc(trace: Trace) -> IpcModel:
    connect: dict[tuple[int, int], int] = {}
    open_: dict[str, Txn] = {}
    by_rcvid: dict[tuple[int, int], Txn] = {}
    txns: list[Txn] = []

    def close(txn: Txn, t: int, idx: int) -> None:
        txn.t_done, txn.idx_done = t, idx
        if txn.t_reply is None:
            txn.t_reply = t

    def raw(a: dict, i: int) -> int | None:
        r = a.get("raw")
        return _int(r[i]) if isinstance(r, list) and len(r) > i else None

    for e in trace.events:
        th, a = e.thread, e.args
        if e.cls == "COMM":
            if e.ev == "SND_MESSAGE":
                txn = open_.get(th)
                if txn is None:  # no MsgSendv seen (e.g. the trace starts mid-call)
                    txn = Txn(th, None, "msg", e.t_ns, e.idx)
                    open_[th] = txn
                    txns.append(txn)
                txn.rcvid, txn.server_pid = raw(a, 0), raw(a, 1) or txn.server_pid
            elif e.ev == "REC_MESSAGE":
                rcvid = raw(a, 0)
                cands = [t for t in open_.values() if t.server is None and t.t_recv is None
                         and t.rcvid == rcvid and t.server_pid in (None, e.pid)]
                if cands:
                    txn = min(cands, key=lambda t: t.t_send)
                    txn.server, txn.t_recv, txn.idx_recv, txn.server_pid = th, e.t_ns, e.idx, e.pid
                    by_rcvid[(e.pid, rcvid or 0)] = txn
            elif e.ev == "REPLY_MESSAGE":
                ctid, cpid = raw(a, 0), raw(a, 1)
                txn = open_.get(f"{cpid}/{ctid}")
                if txn is not None and txn.t_reply is None:
                    txn.t_reply, txn.idx_reply = e.t_ns, e.idx
                    if txn.server is None:
                        txn.server = th
            continue
        if e.cls in ("KER_CALL", "KER_EXIT") and e.ev in KC_CONNECT:
            coid, spid = _int(a.get("coid")), _int(a.get("server_pid"))
            if coid is not None and spid is not None:
                connect[(e.pid, coid)] = spid
        elif e.cls == "KER_CALL" and e.ev in KC_SEND:
            spid = _int(a.get("server_pid"))
            coid = _int(a.get("coid"))
            if spid is None and coid is not None:
                spid = connect.get((e.pid, coid))
            txn = Txn(th, spid, "msg", e.t_ns, e.idx)
            open_[th] = txn
            txns.append(txn)
        elif e.cls == "KER_CALL" and e.ev in KC_PULSE:
            coid = _int(a.get("coid"))
            spid = _int(a.get("server_pid"))
            if spid is None and coid is not None:
                spid = connect.get((e.pid, coid))
            p = Txn(th, spid, "pulse", e.t_ns, e.idx, t_done=e.t_ns)
            txns.append(p)
        elif e.cls == "KER_EXIT" and e.ev in KC_RECEIVE:
            rcvid = _int(a.get("rcvid"))
            if a.get("pulse") is not None or rcvid == 0:
                continue
            cpid, ctid = _int(a.get("client_pid")), _int(a.get("client_tid"))
            txn = open_.get(f"{cpid}/{ctid}") if cpid is not None and ctid is not None else None
            if txn is None:
                cands = [t for t in open_.values() if t.server_pid == e.pid and t.server is None]
                txn = min(cands, key=lambda t: t.t_send) if cands else None
                if txn is not None:
                    txn.confidence = "inferred"
            if txn is not None:
                txn.server, txn.t_recv, txn.idx_recv, txn.rcvid = th, e.t_ns, e.idx, rcvid
                if txn.server_pid is None:
                    txn.server_pid = e.pid
                if rcvid is not None:
                    by_rcvid[(e.pid, rcvid)] = txn
        elif e.cls == "KER_CALL" and e.ev in KC_REPLY:
            rcvid = _int(a.get("rcvid"))
            txn = by_rcvid.pop((e.pid, rcvid), None) if rcvid is not None else None
            if txn is None:
                cands = [t for t in open_.values() if t.server == th and t.t_reply is None]
                txn = max(cands, key=lambda t: t.t_recv or 0) if cands else None
            if txn is not None and txn.t_reply is None:
                txn.t_reply, txn.idx_reply = e.t_ns, e.idx
        elif e.cls == "KER_EXIT" and e.ev in KC_SEND:
            txn = open_.pop(th, None)
            if txn is not None:
                close(txn, e.t_ns, e.idx)
        elif e.cls == "THREAD" and e.ev in ("THSEND", "THREPLY"):
            txn = open_.get(th)
            if txn is None and _int(a.get("server_pid")) is not None:
                txn = Txn(th, _int(a.get("server_pid")), "msg", e.t_ns, e.idx)
                open_[th] = txn
                txns.append(txn)
            if txn is None:
                continue
            txn.blocked = True
            stid = _int(a.get("server_tid"))
            if e.ev == "THREPLY" and txn.server is None and stid is not None and txn.server_pid:
                txn.server, txn.t_recv, txn.idx_recv = f"{txn.server_pid}/{stid}", e.t_ns, e.idx
        elif e.cls == "THREAD" and e.ev in ("THREADY", "THRUNNING"):
            txn = open_.get(th)
            if txn is not None and txn.blocked:
                open_.pop(th)
                close(txn, e.t_ns, e.idx)

    txns.sort(key=lambda t: t.t_send)
    return IpcModel(txns)
