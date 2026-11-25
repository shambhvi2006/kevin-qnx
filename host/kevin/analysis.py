"""One call from a trace to explained findings: used by the CLI, diff, check and eval."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .detectors import run_all
from .explain import explain_findings
from .findings import Finding
from .ingest import Trace
from .model import Model, build_model
from .model.cpu import cpu_stats
from .model.irq import irq_stats
from .model.stats import thread_stats


@dataclass
class Analysis:
    trace: Trace
    model: Model
    findings: list[Finding]
    stats: dict[str, dict[str, Any]]
    config: dict[str, Any]
    cpus: dict[str, Any] = field(default_factory=dict)
    irqs: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        tr = self.trace
        return {
            "source": tr.source,
            "events": len(tr.events),
            "threads": len(self.model.timeline.threads()),
            "processes": len({th.split("/")[0] for th in self.model.timeline.threads()}),
            "duration_ms": round((tr.t_end - tr.t_start) / 1e6, 3),
            "ncpu": tr.ncpu,
            "synthetic": bool(tr.meta.get("synthetic")),
            "lost_event_gaps": sum(1 for iv in self.model.timeline.all_intervals() if iv.state == "UNKNOWN"),
            "scenario": tr.meta.get("scenario"),
        }


def analyze(trace: Trace, cfg: dict[str, Any], offline: bool = True) -> Analysis:
    model = build_model(trace)
    def lookup(idx: int) -> dict[str, Any] | None:
        e = trace.event(idx)
        if e is None:
            return None
        d = e.to_dict()
        d["thread"] = trace.thread_label(e.thread)
        return d

    findings = explain_findings(run_all(model, cfg), offline=offline, lookup=lookup)
    return Analysis(trace, model, findings, thread_stats(model, cfg), cfg,
                    cpu_stats(model), irq_stats(model.irq, model.label))
