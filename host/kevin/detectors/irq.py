"""Interrupt latency: interrupt entry -> IST thread RUNNING above budget (``irq_latency_us`` or
``irqs: {<n>: {max_latency_us}}`` in kevin.yaml). The IRQ -> IST link is inferred from timing."""

from __future__ import annotations

from typing import Any

from ..findings import Finding
from ..model import Model
from .common import ms, runners_during, us

_HINTS = [
    "Raise the IST thread's priority above the threads that preempted it (it is the interrupt's deadline)",
    "Keep the ISR minimal and hand work to the IST with InterruptAttachEvent + a pulse/event",
    "Move CPU-heavy work at or above the IST's priority to a lower priority or SCHED_SPORADIC",
]


def _budget_us(cfg: dict[str, Any], irq: int) -> int:
    per = (cfg.get("irqs") or {}).get(irq) or (cfg.get("irqs") or {}).get(str(irq)) or {}
    return int(per.get("max_latency_us", cfg.get("irq_latency_us", 500)))


def detect(model: Model, cfg: dict[str, Any]) -> list[Finding]:
    out = []
    for s in model.irq:
        lat = s.latency_ns
        if lat is None or s.ist is None or s.t_ready is None:
            continue
        budget = _budget_us(cfg, s.irq)
        if lat <= budget * 1000:
            continue
        ist = model.label(s.ist)
        runners = runners_during(model, s.t_ready, s.t_run or s.t_ready, exclude={s.ist})
        out.append(Finding(
            kind="irq_latency",
            severity="high" if lat > 2 * budget * 1000 else "medium",
            window=(s.t_enter, s.t_run or s.t_enter),
            threads=[ist] + [model.label(r) for r, _, _ in runners[:2]],
            evidence=s.evidence + [x for _, _, idx in runners[:2] for x in idx[:2]],
            metrics={
                "irq": s.irq,
                "latency_us": us(lat),
                "latency_ms": ms(lat),
                "budget_us": budget,
                "isr_us": us(s.isr_ns or 0),
                "ready_to_run_us": us((s.t_run or s.t_ready) - s.t_ready),
                "preempted_by": [{"thread": model.label(r), "us": us(ns)} for r, ns, _ in runners[:3]],
                "ist_found_by": "INTR->READY transition right after the interrupt (timing)",
            },
            confidence="inferred",
            fix_hints=_HINTS,
            title=f"Interrupt latency: IRQ {s.irq} took {ms(lat)} ms to reach its handler thread {ist} "
                  f"(budget {budget} us)",
            score=lat,
        ))
    return out
