"""Deterministic detectors: pure functions ``detect(model, config) -> list[Finding]``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..findings import Finding, correlate, merge_occurrences, sort_findings
from ..model import Model
from . import deadline, deadlock, inversion, irq, slow_ipc, starvation

Detector = Callable[[Model, dict[str, Any]], list[Finding]]

DETECTORS: dict[str, Detector] = {
    "inversion": inversion.detect,
    "deadlock": deadlock.detect,
    "deadline": deadline.detect,
    "starvation": starvation.detect,
    "slow_ipc": slow_ipc.detect,
    "irq": irq.detect,
}


def run_all(model: Model, cfg: dict[str, Any], only: list[str] | None = None) -> list[Finding]:
    found: list[Finding] = []
    for name, det in DETECTORS.items():
        if only and name not in only:
            continue
        found.extend(det(model, cfg))
    merged = merge_occurrences(found)
    correlate(merged)
    return sort_findings(merged)
