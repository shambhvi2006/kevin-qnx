"""Missed deadlines and wake-up jitter for periodic threads.

Period/deadline come from kevin.yaml (``threads: {control_loop: {period_ms: 1}}``), otherwise
they are inferred from regular activations (confidence ``inferred``). Threads whose wake-ups
are mostly incoming messages are servers, not periodic tasks, and are skipped unless configured.
"""

from __future__ import annotations

from typing import Any

from ..config import thread_budget
from ..findings import Finding
from ..model import Model
from ..model.activations import Activation, analyze_thread, percentile
from .common import ms, runners_during, us

_MISS_HINTS = [
    "Find what the thread was waiting on in the worst window (see blocked_on / preempted_by)",
    "Check priorities: nothing non-critical should run above the control thread",
]
_JITTER_HINTS = [
    "A higher-priority thread delayed the wake-up: lower its priority or split its work",
    "Pin the real-time thread to a dedicated core (runmask) on multicore targets",
]


def _blame(model: Model, th: str, a: Activation, t_end: int) -> tuple[list, list, list[int]]:
    t1 = a.t_done if a.t_done is not None else t_end
    blocked = []
    ev: list[int] = []
    for iv in model.timeline.between(th, a.t_wake, t1):
        if iv.state not in ("RUNNING", "READY") and iv.dur > 0:
            edge = next((e for e in model.edges if e.src == th and e.t0 == iv.t0), None)
            blocked.append(
                {"state": iv.state, "us": us(min(iv.t1, t1) - max(iv.t0, a.t_wake)),
                 "waiting_for": model.label(edge.dst) if edge else None}
            )
            ev.append(iv.idx)
    runners = runners_during(model, a.t_wake, t1, exclude={th})
    pre = [{"thread": model.label(r), "us": us(ns)} for r, ns, _ in runners[:3]]
    for _, _, idxs in runners[:2]:
        ev.extend(idxs[:1])
    return blocked, pre, ev


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    tl = model.timeline
    per = cfg.get("periodic", {})
    servers = {t.server for t in model.ipc.txns if t.kind == "msg" and t.server}
    out: list[Finding] = []
    for th in tl.threads():
        label = model.label(th)
        budget = thread_budget(cfg, label)
        act = analyze_thread(tl, th, per.get("min_activations", 20), per.get("max_cv", 0.25))
        if act is None or not act.activations:
            continue
        if budget is None:
            if not act.periodic:
                continue
            if th in servers:
                n_req = sum(1 for t in model.ipc.txns if t.server == th)
                if n_req >= len(act.activations) // 2:
                    continue
        budget = budget or {}
        configured = "period_ms" in budget or "deadline_ms" in budget
        period = int(budget["period_ms"] * 1e6) if "period_ms" in budget else act.period_ns
        if not period:
            continue
        deadline = int(budget["deadline_ms"] * 1e6) if "deadline_ms" in budget else period
        max_lat = (int(budget["max_latency_ms"] * 1e6) if "max_latency_ms" in budget
                   else period // 2)
        conf = "observed" if configured else "inferred"
        src = "configured" if configured else "inferred"
        acts = [a for a in act.activations if not a.uncertain]  # lost events: no timing claims
        skipped = len(act.activations) - len(acts)
        if not acts:
            continue
        lats = [a.latency for a in acts if a.latency is not None]
        common = {
            "period_us": us(period),
            "period_source": src,
            "activations": len(acts),
            "p99_latency_us": us(percentile(lats, 99)),
            "worst_latency_us": us(max(lats, default=0)),
            **({"unverifiable_activations": skipped} if skipped else {}),
        }

        misses = [a for a in acts if a.response(tl.t_end) > deadline]
        if misses:
            w = max(misses, key=lambda a: a.response(tl.t_end))
            resp = w.response(tl.t_end)
            blocked, pre, ev = _blame(model, th, w, tl.t_end)
            others = [p["thread"] for p in pre[:1]] + [
                b["waiting_for"] for b in blocked if b["waiting_for"]][:1]
            threads = [label] + [o for o in dict.fromkeys(others) if o and o != label]
            out.append(
                Finding(
                    kind="missed_deadline",
                    severity="high" if configured else "medium",
                    window=(w.t_wake, w.t_wake + resp),
                    threads=threads,
                    evidence=[w.idx_wake, w.idx_run, *ev, w.idx_done],
                    metrics={
                        **common,
                        "deadline_us": us(deadline),
                        "misses": len(misses),
                        "miss_rate_pct": round(100 * len(misses) / len(acts), 2),
                        "worst_response_us": us(resp),
                        "worst_response_ms": ms(resp),
                        "completed": w.t_done is not None,
                        "blocked_on": blocked[:3],
                        "preempted_by": pre,
                    },
                    confidence=conf,
                    fix_hints=_MISS_HINTS,
                    title=f"Missed deadline: {label} took {ms(resp)} ms (deadline "
                    f"{ms(deadline)} ms), {len(misses)}/{len(acts)} activations late",
                    occurrences=len(misses),
                    score=resp,
                    occurrence_windows=[(a.t_wake, a.t_wake + a.response(tl.t_end)) for a in misses],
                )
            )

        late = [a for a in acts if a.latency is not None and a.latency > max_lat]
        if late:
            w = max(late, key=lambda a: a.latency or 0)
            lat = w.latency or 0
            runners = runners_during(model, w.t_wake, w.t_wake + lat, exclude={th})
            pre = [{"thread": model.label(r), "us": us(ns)} for r, ns, _ in runners[:3]]
            ev = [i for _, _, idxs in runners[:2] for i in idxs[:2]]
            threads = [label] + [p["thread"] for p in pre[:1]]
            out.append(
                Finding(
                    kind="jitter",
                    severity="high" if "max_latency_ms" in budget else "medium",
                    window=(w.t_wake, w.t_wake + lat),
                    threads=threads,
                    evidence=[w.idx_wake, *ev, w.idx_run],
                    metrics={
                        **common,
                        "max_latency_us": us(max_lat),
                        "late_wakeups": len(late),
                        "worst_wake_latency_ms": ms(lat),
                        "preempted_by": pre,
                    },
                    confidence=conf,
                    fix_hints=_JITTER_HINTS,
                    title=f"Wake-up jitter: {label} waited {ms(lat)} ms to run after waking "
                    f"(budget {ms(max_lat)} ms)",
                    occurrences=len(late),
                    score=lat,
                    occurrence_windows=[(a.t_wake, a.t_wake + (a.latency or 0)) for a in late],
                )
            )
    return out
