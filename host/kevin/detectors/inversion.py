"""Priority inversion (CLAUDE.md §7, Tier 0).

H is blocked (MUTEX/SEM/CONDVAR) longer than ``min_block_us`` on an object held by L
(prio L < H). Inversion = while L was READY (could have released it) a thread M with
L < prio(M) < H was RUNNING for at least ``min_inversion_us``.

If L was boosted to >= H during the block, QNX priority inheritance worked: report it as
``priority_inheritance`` at severity info, not as a bug.
"""

from __future__ import annotations

from typing import Any

from ..findings import Finding
from ..model import Model
from .common import ms, us

FIX_HINTS = {
    "SEM": [
        "Semaphores have no owner, so QNX cannot boost the holder: protect the shared data with a "
        "mutex using PTHREAD_PRIO_INHERIT instead",
        "Shorten the critical section (copy the buffer under the lock, do slow I/O outside it)",
    ],
    "MUTEX": [
        "Set the mutex protocol to PTHREAD_PRIO_INHERIT (or PTHREAD_PRIO_PROTECT with a ceiling)",
        "Shorten the critical section held by the low-priority thread",
    ],
    "CONDVAR": [
        "Condvar waits don't inherit priority: raise the signalling thread's priority or hand the "
        "work over with a pulse at the waiter's priority",
    ],
}


def _cpus_all_busy(tl: Any, a: int, b: int, above: int, exclude: set[str],
                   cpus: set[int]) -> list[tuple[int, int]]:
    """Sub-windows of [a, b] in which every CPU L may use (``cpus``: those it ran on in the trace,
    i.e. its runmask as recorded) ran a thread with priority > ``above``: only then could L (READY at
    ``above``) not run anywhere. With an idle or lower-priority CPU, QNX would have
    run L there; a READY blip on SMP is the scheduler placing it, not an inversion (real QNX 8.0
    capture: low READY 116 us while cpu2 sat idle)."""
    per_cpu: dict[int, list[tuple[int, int]]] = {c: [] for c in cpus}
    for th in tl.threads():
        if th in exclude:
            continue
        for m in tl.between(th, a, b):
            if m.state == "RUNNING" and m.prio is not None and m.prio > above and m.cpu in per_cpu:
                s, e = max(m.t0, a), min(m.t1, b)
                if e > s:
                    per_cpu[m.cpu].append((s, e))
    windows = [(a, b)]
    for spans in per_cpu.values():
        spans.sort()
        nxt = []
        for wa, wb in windows:
            for s, e in spans:
                lo, hi = max(wa, s), min(wb, e)
                if hi > lo:
                    nxt.append((lo, hi))
        windows = nxt
        if not windows:
            break
    return windows


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    tl = model.timeline
    min_block = int(cfg["min_block_us"]) * 1000
    min_inv = int(cfg["min_inversion_us"]) * 1000
    high = int(cfg["high_block_us"]) * 1000
    out: list[Finding] = []
    for iv in tl.all_intervals():
        if iv.state not in ("MUTEX", "SEM", "CONDVAR") or iv.dur < min_block or iv.prio is None:
            continue
        h_prio = iv.prio
        holder = model.sync.holder(iv)
        if holder is None or holder.thread == iv.thread:
            continue
        L = holder.thread
        l_ivs = list(tl.between(L, iv.t0, iv.t1))
        if not l_ivs:
            continue
        # base priority = lowest priority L ever had (boosts only ever raise it)
        l_base = min((x.prio for x in tl.intervals[L] if x.prio is not None), default=None)
        if l_base is None or l_base >= h_prio:
            continue
        boosted = any((x.max_prio or -1) >= h_prio for x in l_ivs)

        preempt_ns = 0
        by_m: dict[str, int] = {}
        m_idx: dict[str, list[int]] = {}
        l_ready_idx: list[int] = []
        for lr in l_ivs:
            if lr.state != "READY":
                continue
            lp = lr.max_prio if lr.max_prio is not None else lr.prio
            if lp is None or lp >= h_prio:
                continue
            a, b = max(lr.t0, iv.t0), min(lr.t1, iv.t1)
            if b <= a:
                continue
            l_cpus = {x.cpu for x in tl.intervals[L] if x.state == "RUNNING"} or {lr.cpu}
            spans = (_cpus_all_busy(tl, a, b, lp, {iv.thread, L}, l_cpus) if len(l_cpus) > 1
                     else [(a, b)])
            if not spans:
                continue
            l_ready_idx.append(lr.idx)
            for th in tl.threads():
                if th in (iv.thread, L):
                    continue
                for m in tl.between(th, a, b):
                    if m.state != "RUNNING" or m.prio is None or not (lp < m.prio < h_prio):
                        continue
                    ov = sum(max(0, min(m.t1, sb) - max(m.t0, sa)) for sa, sb in spans)
                    if ov > 0:
                        preempt_ns += ov
                        by_m[th] = by_m.get(th, 0) + ov
                        if len(m_idx.setdefault(th, [])) < 3:
                            m_idx[th].append(m.idx)

        H, Lb = model.label(iv.thread), model.label(L)
        sync_kind = iv.state
        base_metrics = {
            "blocked_us": us(iv.dur),
            "blocked_on": sync_kind,
            "sync": iv.args.get("sync"),
            "holder": Lb,
            "holder_found_by": holder.how,
            "h_prio": h_prio,
            "l_prio": l_base,
        }
        if preempt_ns >= min_inv:
            M = max(by_m, key=lambda k: by_m[k])
            Mb = model.label(M)
            m_prio = next((x.prio for x in tl.between(M, iv.t0, iv.t1) if x.state == "RUNNING"), None)
            evidence = (
                [iv.cause_idx, iv.idx] + holder.evidence[:1] + l_ready_idx[:2] + m_idx[M][:3]
            )
            out.append(
                Finding(
                    kind="priority_inversion",
                    severity="high" if iv.dur >= high else "medium",
                    window=(iv.t0, iv.t1),
                    threads=[H, Lb, Mb],
                    evidence=[e for e in evidence if e is not None],
                    metrics={
                        **base_metrics,
                        "inverting_thread": Mb,
                        "m_prio": m_prio,
                        "preempted_us": us(preempt_ns),
                        "blocked_ms": ms(iv.dur),
                        "holder_boosted": boosted,
                    },
                    confidence=holder.confidence,
                    fix_hints=FIX_HINTS.get(sync_kind, []),
                    title=f"Priority inversion: {H} blocked {ms(iv.dur)} ms on {sync_kind} held "
                    f"by {Lb}, which was preempted by {Mb}",
                    score=iv.dur,
                )
            )
        elif boosted:
            out.append(
                Finding(
                    kind="priority_inheritance",
                    severity="info",
                    window=(iv.t0, iv.t1),
                    threads=[H, Lb],
                    evidence=[e for e in [iv.cause_idx, iv.idx, *holder.evidence[:1], l_ivs[0].idx]
                              if e is not None],
                    metrics={**base_metrics, "boosted_to": max(x.max_prio or 0 for x in l_ivs)},
                    confidence=holder.confidence,
                    fix_hints=[],
                    title=f"Healthy priority inheritance: {Lb} was boosted while {H} waited",
                    score=iv.dur,
                )
            )
    return out
