"""Per-CPU view (CLAUDE.md §7 Tier 2): utilisation per core, top threads, idle gaps, migrations."""

from __future__ import annotations

from typing import Any

from . import Model


def cpu_stats(model: Model, top: int = 3) -> dict[str, Any]:
    tl = model.timeline
    span = max(1, tl.t_end - tl.t_start)
    ncpu = max(1, model.trace.ncpu)
    busy: dict[int, list[tuple[int, int]]] = {c: [] for c in range(ncpu)}
    per_thread: dict[int, dict[str, int]] = {c: {} for c in range(ncpu)}
    migrations: dict[str, int] = {}
    for th, ivs in tl.intervals.items():
        last_cpu = None
        for iv in ivs:
            if iv.state != "RUNNING" or iv.dur <= 0:
                continue
            busy.setdefault(iv.cpu, []).append((iv.t0, iv.t1))
            per_thread.setdefault(iv.cpu, {})
            per_thread[iv.cpu][th] = per_thread[iv.cpu].get(th, 0) + iv.dur
            if last_cpu is not None and iv.cpu != last_cpu:
                migrations[th] = migrations.get(th, 0) + 1
            last_cpu = iv.cpu
    cpus = []
    for c in sorted(busy):
        ivs = sorted(busy[c])
        total, gap, gap_at, cursor = 0, 0, tl.t_start, tl.t_start
        for t0, t1 in ivs:
            if t0 > cursor and t0 - cursor > gap:
                gap, gap_at = t0 - cursor, cursor
            total += max(0, t1 - max(t0, cursor))
            cursor = max(cursor, t1)
        if tl.t_end - cursor > gap:
            gap, gap_at = tl.t_end - cursor, cursor
        tops = sorted(per_thread.get(c, {}).items(), key=lambda kv: -kv[1])[:top]
        cpus.append({
            "cpu": c,
            "util_pct": round(100.0 * total / span, 1),
            "busy_ms": round(total / 1e6, 3),
            "longest_idle_ms": round(gap / 1e6, 3),
            "longest_idle_at_ms": round(gap_at / 1e6, 3),
            "top_threads": [{"thread": model.label(th), "pct": round(100.0 * ns / span, 1)} for th, ns in tops],
        })
    mig = sorted(migrations.items(), key=lambda kv: -kv[1])
    return {
        "ncpu": ncpu,
        "cpus": cpus,
        "migrations_total": sum(migrations.values()),
        "migrations": [{"thread": model.label(th), "count": n} for th, n in mig[:10]],
    }
