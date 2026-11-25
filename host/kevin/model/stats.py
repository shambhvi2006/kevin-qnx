"""Per-thread timing statistics (used by `kevin diff`, the reports and the deadline detector)."""

from __future__ import annotations

from typing import Any

from ..config import thread_budget
from . import Model
from .activations import analyze_thread, percentile
from .timeline import WAIT_ON_OTHER


def thread_stats(model: Model, cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    tl = model.timeline
    per = cfg.get("periodic", {})
    out: dict[str, dict[str, Any]] = {}
    for th in tl.threads():
        label = model.label(th)
        ivs = tl.intervals[th]
        st: dict[str, Any] = {
            "thread": label,
            "prio": next((iv.prio for iv in ivs if iv.prio is not None), None),
            "running_us": sum(iv.dur for iv in ivs if iv.state == "RUNNING") // 1000,
            "ready_us": sum(iv.dur for iv in ivs if iv.state == "READY") // 1000,
            "blocked_us": sum(iv.dur for iv in ivs if iv.state in WAIT_ON_OTHER) // 1000,
        }
        act = analyze_thread(tl, th, per.get("min_activations", 20), per.get("max_cv", 0.25))
        sure = [a for a in act.activations if not a.uncertain] if act else []
        if act and sure:
            lats = [a.latency for a in sure if a.latency is not None]
            resp = [a.response(tl.t_end) for a in sure]
            budget = thread_budget(cfg, label) or {}
            period = int(budget["period_ms"] * 1e6) if "period_ms" in budget else (
                act.period_ns if act.periodic else None)
            deadline = int(budget["deadline_ms"] * 1e6) if "deadline_ms" in budget else period
            st.update(
                activations=len(sure),
                wait_state=act.wait_state,
                period_us=period // 1000 if period else None,
                worst_latency_us=max(lats) // 1000 if lats else 0,
                p99_latency_us=percentile(lats, 99) // 1000,
                worst_response_us=max(resp) // 1000,
                p99_response_us=percentile(resp, 99) // 1000,
                deadline_misses=sum(1 for r in resp if deadline and r > deadline),
            )
        out[label] = st
    return out
