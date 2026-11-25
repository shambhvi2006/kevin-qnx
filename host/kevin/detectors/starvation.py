"""Starvation: a thread stays READY longer than ``max_ready_ms`` without running."""

from __future__ import annotations

from typing import Any

from ..findings import Finding
from ..model import Model
from .common import ms, runners_during

_HINTS = [
    "A higher-priority thread is monopolising the CPU: make it block/yield, or lower its priority",
    "Use SCHED_SPORADIC to cap the budget of the CPU-heavy thread",
]


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    limit = int(float(cfg["max_ready_ms"]) * 1e6)
    out = []
    for th, ivs in model.timeline.intervals.items():
        i = 0
        while i < len(ivs):
            if ivs[i].state != "READY":
                i += 1
                continue
            j = i
            while j + 1 < len(ivs) and ivs[j + 1].state == "READY":
                j += 1
            t0, t1 = ivs[i].t0, ivs[j].t1
            if t1 - t0 > limit:
                runners = runners_during(model, t0, t1, exclude={th})
                label = model.label(th)
                hog = model.label(runners[0][0]) if runners else None
                out.append(
                    Finding(
                        kind="starvation",
                        severity="high" if t1 - t0 > 5 * limit else "medium",
                        window=(t0, t1),
                        threads=[label] + ([hog] if hog else []),
                        evidence=[ivs[i].idx] + [x for _, _, idx in runners[:2] for x in idx[:2]]
                        + ([ivs[j + 1].idx] if j + 1 < len(ivs) else []),
                        metrics={
                            "ready_ms": ms(t1 - t0),
                            "max_ready_ms": cfg["max_ready_ms"],
                            "prio": ivs[i].prio,
                            "ran_instead": [
                                {"thread": model.label(r), "ms": ms(ns)} for r, ns, _ in runners[:3]
                            ],
                        },
                        fix_hints=_HINTS,
                        title=f"Starvation: {label} was READY for {ms(t1 - t0)} ms without running"
                        + (f" while {hog} ran" if hog else ""),
                        score=t1 - t0,
                    )
                )
            i = j + 1
    return out
