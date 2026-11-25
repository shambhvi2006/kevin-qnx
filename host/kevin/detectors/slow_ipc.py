"""Slow IPC: a server takes longer than its budget between MsgReceive and MsgReply."""

from __future__ import annotations

from typing import Any

from ..findings import Finding
from ..model import Model
from ..model.timeline import WAIT_ON_OTHER
from .common import ms, us

_HINTS = [
    "Reply first, then do slow work (or hand it to a worker thread)",
    "Clients: bound the call with TimerTimeout(_NTO_TIMEOUT_REPLY) so a slow server can't stall them",
]


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    servers_cfg = cfg.get("servers") or {}
    default = int(cfg["slow_ipc_us"]) * 1000
    out = []
    for txn in model.ipc.txns:
        lat = txn.server_latency
        if txn.kind != "msg" or lat is None or txn.server is None:
            continue
        proc = model.trace.proc_name(txn.server.split("/")[0])
        sc = servers_cfg.get(proc) or servers_cfg.get(model.label(txn.server)) or {}
        budget = int(sc["max_reply_ms"] * 1e6) if "max_reply_ms" in sc else default
        if lat <= budget:
            continue
        server, client = model.label(txn.server), model.label(txn.client)
        assert txn.t_recv is not None
        blocked = [
            {"state": iv.state, "us": us(iv.dur)}
            for iv in model.timeline.between(txn.server, txn.t_recv, txn.t_recv + lat)
            if iv.state in WAIT_ON_OTHER
        ]
        out.append(
            Finding(
                kind="slow_ipc",
                severity="high" if lat > 4 * budget else "medium",
                window=(txn.t_send, txn.t_reply or txn.t_recv + lat),
                threads=[server, client],
                evidence=txn.evidence,
                metrics={
                    "server": server,
                    "client": client,
                    "reply_latency_us": us(lat),
                    "reply_latency_ms": ms(lat),
                    "budget_us": us(budget),
                    "round_trip_us": us(txn.rtt or lat),
                    "server_blocked": blocked[:3],
                },
                confidence=txn.confidence,
                fix_hints=_HINTS,
                title=f"Slow IPC: {server} took {ms(lat)} ms to reply to {client} "
                f"(budget {ms(budget)} ms)",
                score=lat,
            )
        )
    return out
