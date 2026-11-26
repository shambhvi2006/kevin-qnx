"""Interrupt latency (CLAUDE.md §7 Tier 2): interrupt entry -> ISR exit -> IST thread running.

For each INT_ENTR/INT_EXIT pair we measure the ISR, then find the interrupt-service thread (IST): the
thread whose INTR (InterruptWait) interval ends inside [entry, exit + ``match_us``]. That link is
made by timing, not observed, so every IST measurement is ``confidence: inferred``.

QNX 8.0 has no ISRs, so its traces carry no INT_ENTR/INT_EXIT: each interrupt is one INT_DELIVER
event (word 0 = interrupt number, checked on real captures: 27 = the ARM generic timer, handled by
procnto's clock_cpu_N threads). An INT_DELIVER is both entry and exit (ISR time 0); latency is
delivery -> IST running. Older-style INT_ENTR/INT_EXIT pairs (synthetic traces) still work.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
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
    raw = args.get("raw")
    v = args.get("irq", args.get("vector", raw[0] if isinstance(raw, list) and raw else -1))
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
        if e.ev == "INT_DELIVER":
            out.append(IrqSample(irq, e.cpu, e.t_ns, e.idx, t_exit=e.t_ns, idx_exit=e.idx))
        elif e.ev.startswith("INT_ENT"):
            s = IrqSample(irq, e.cpu, e.t_ns, e.idx)
            open_[(e.cpu, irq)] = s
            out.append(s)
        elif e.ev.startswith("INT_EX"):
            s = open_.pop((e.cpu, irq), None)
            if s is not None:
                s.t_exit, s.idx_exit = e.t_ns, e.idx
    # Which interrupt does each IST serve? Timing alone is ambiguous on a real system (the timer,
    # IPIs and device interrupts land within the same few hundred us), so first learn it: a thread
    # serves IRQ n if most of its INTR exits follow an IRQ n delivery. A shared interrupt can have
    # several ISTs (on the real target devb-virtio's and zoo_irq's both serve IRQ 79).
    window = match_us * 1000
    exits_of: Counter[str] = Counter(th for _, th, _ in ends)
    # credit each INTR exit to the most recent delivery before it (within the window)
    pair: Counter[tuple[str, int]] = Counter()
    dels = sorted((s.t_exit, s.irq) for s in out if s.t_exit is not None)
    dts = [d[0] for d in dels]
    for t_end, th, _ in ends:
        k = bisect_right(dts, t_end) - 1
        if k >= 0 and t_end - dts[k] <= window:
            pair[(th, dels[k][1])] += 1
    serves: dict[int, set[str]] = {}
    best: dict[str, tuple[int, int]] = {}
    for (th, irq), n in pair.items():
        if n > best.get(th, (0, -1))[0]:
            best[th] = (n, irq)
    for th, (n, irq) in best.items():
        if n >= 3 and n * 2 >= exits_of[th]:
            serves.setdefault(irq, set()).add(th)

    extra: list[IrqSample] = []
    for s in out:
        if s.t_exit is None:
            continue
        mine = serves.get(s.irq, set())
        j = bisect_left(keys, s.t_enter)
        first, woken = True, set()
        while j < len(ends) and ends[j][0] <= s.t_exit + window:
            _, th, i = ends[j]
            j += 1
            if th not in mine or th in woken or (th, i) in used:
                continue
            used.add((th, i))
            woken.add(th)
            tgt = s if first else IrqSample(s.irq, s.cpu, s.t_enter, s.idx_enter, s.t_exit, s.idx_exit)
            if not first:
                extra.append(tgt)
            first = False
            ivs = tl.intervals[th]
            tgt.ist, tgt.t_ready, tgt.idx_ready = th, ivs[i + 1].t0, ivs[i + 1].idx
            for iv in ivs[i + 1:]:
                if iv.state == "UNKNOWN":
                    break  # events were lost before it ran: no latency claim
                if iv.state == "RUNNING":
                    tgt.t_run, tgt.idx_run = iv.t0, iv.idx
                    break
    return sorted(out + extra, key=lambda s: (s.t_enter, s.ist or ""))


def irq_stats(samples: list[IrqSample], label: Any = str) -> list[dict[str, Any]]:
    """Per-IRQ summary: count, ISR time, IST thread, entry->IST-running latency and a histogram."""
    # one row per (IRQ, handler thread): a shared interrupt has several ISTs
    by: dict[tuple[int, str], list[IrqSample]] = {}
    for s in samples:
        by.setdefault((s.irq, s.ist or ""), []).append(s)
    for k in [k for k in by if k[1] == "" and any(o[0] == k[0] and o[1] for o in by)]:
        by[next(o for o in by if o[0] == k[0] and o[1])].extend(by.pop(k))  # unmatched: first IST
    out = []
    for (irq, _), ss in sorted(by.items()):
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
