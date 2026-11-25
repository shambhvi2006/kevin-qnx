"""Interrupt latency (CLAUDE.md §7 Tier 2): interrupt entry -> ISR exit -> IST thread running.

For each INT_ENTR/INT_EXIT pair we measure the ISR, then find the interrupt-service thread (IST): the
thread whose INTR (InterruptWait) interval ends inside [entry, exit + ``match_us``]. That link is
made by timing, not observed, so every IST measurement is ``confidence: inferred``.

TODO(verify): QNX 8.0 INT_ENTR/INT_EXIT args (irq / vector number) as emitted by kevin_export.c.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..ingest.events import Trace
from .activations import percentile
from .timeline import Timeline

HIST_EDGES_US = (50, 100, 250, 500, 1000, 2500)


@dataclass
class IrqSample:
    irq: int
    cpu: int
    t_enter: int
    idx_enter: int
    t_exit: int | None = None
    idx_exit: int | None = None
    ist: str | None = None        # thread key
    t_ready: int | None = None
    idx_ready: int | None = None
    t_run: int | None = None
    idx_run: int | None = None

    @property
    def isr_ns(self) -> int | None:
        return None if self.t_exit is None else self.t_exit - self.t_enter

    @property
    def latency_ns(self) -> int | None:
        """Interrupt entry -> IST thread RUNNING."""
        return None if self.t_run is None else self.t_run - self.t_enter

    @property
    def evidence(self) -> list[int]:
        return [i for i in (self.idx_enter, self.idx_exit, self.idx_ready, self.idx_run) if i is not None]


def _irq_of(args: dict[str, Any]) -> int:
    v = args.get("irq", args.get("vector", -1))
    try:
        return int(v, 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        return -1


def build_irq(trace: Trace, tl: Timeline, match_us: int = 200) -> list[IrqSample]:
    # Ends of INTR intervals, by time: (t_end, thread, interval index)
    ends: list[tuple[int, str, int]] = []
    for th, ivs in tl.intervals.items():
        for i, iv in enumerate(ivs):
            if iv.state == "INTR" and i + 1 < len(ivs):
                ends.append((iv.t1, th, i))
    ends.sort()
    keys = [e[0] for e in ends]
    used: set[tuple[str, int]] = set()

    open_: dict[tuple[int, int], IrqSample] = {}
    out: list[IrqSample] = []
    for e in trace.events:
        if e.cls != "INT":
            continue
        irq = _irq_of(e.args)
        if e.ev.startswith("INT_ENT"):
            s = IrqSample(irq, e.cpu, e.t_ns, e.idx)
            open_[(e.cpu, irq)] = s
            out.append(s)
        elif e.ev.startswith("INT_EX"):
            s = open_.pop((e.cpu, irq), None)
            if s is not None:
                s.t_exit, s.idx_exit = e.t_ns, e.idx
    for s in out:
        if s.t_exit is None:
            continue
        j = bisect_left(keys, s.t_enter)
        while j < len(ends) and ends[j][0] <= s.t_exit + match_us * 1000:
            _, th, i = ends[j]
            if (th, i) not in used:
                used.add((th, i))
                ivs = tl.intervals[th]
                s.ist, s.t_ready, s.idx_ready = th, ivs[i + 1].t0, ivs[i + 1].idx
                run = None
                for iv in ivs[i + 1:]:
                    if iv.state == "UNKNOWN":
                        break  # events were lost before it ran: no latency claim
                    if iv.state == "RUNNING":
                        run = iv
                        break
                if run is not None:
                    s.t_run, s.idx_run = run.t0, run.idx
                break
            j += 1
    return out


def irq_stats(samples: list[IrqSample], label: Any = str) -> list[dict[str, Any]]:
    """Per-IRQ summary: count, ISR time, IST thread, entry->IST-running latency and a histogram."""
    by: dict[int, list[IrqSample]] = {}
    for s in samples:
        by.setdefault(s.irq, []).append(s)
    out = []
    for irq, ss in sorted(by.items()):
        isr = [s.isr_ns for s in ss if s.isr_ns is not None]
        lat = [s.latency_ns for s in ss if s.latency_ns is not None]
        ists = Counter(s.ist for s in ss if s.ist)
        hist = [0] * (len(HIST_EDGES_US) + 1)
        for v in lat:
            k = next((i for i, edge in enumerate(HIST_EDGES_US) if v < edge * 1000), len(HIST_EDGES_US))
            hist[k] += 1
        worst = max((s for s in ss if s.latency_ns is not None), key=lambda s: s.latency_ns or 0, default=None)
        out.append({
            "irq": irq,
            "count": len(ss),
            "ist": label(ists.most_common(1)[0][0]) if ists else None,
            "isr_max_us": max(isr) // 1000 if isr else None,
            "isr_p99_us": percentile(isr, 99) // 1000 if isr else None,
            "latency_p50_us": percentile(lat, 50) // 1000 if lat else None,
            "latency_p99_us": percentile(lat, 99) // 1000 if lat else None,
            "latency_max_us": max(lat) // 1000 if lat else None,
            "worst_at_ms": round(worst.t_enter / 1e6, 3) if worst else None,
            "worst_evidence": worst.evidence if worst else [],
            "hist_edges_us": list(HIST_EDGES_US),
            "hist": hist,
            "confidence": "inferred",
        })
    return out
