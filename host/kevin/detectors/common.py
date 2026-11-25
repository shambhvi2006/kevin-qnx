from __future__ import annotations

from ..model import Model


def runners_during(
    model: Model, t0: int, t1: int, exclude: set[str], min_prio: int | None = None,
    max_prio: int | None = None,
) -> list[tuple[str, int, list[int]]]:
    """Threads RUNNING inside [t0, t1): (thread, ns run, first interval idxs), most CPU first.

    min_prio / max_prio are exclusive bounds on the runner's priority.
    """
    out = []
    for th in model.timeline.threads():
        if th in exclude:
            continue
        total = 0
        idxs: list[int] = []
        for iv in model.timeline.between(th, t0, t1):
            if iv.state != "RUNNING":
                continue
            p = iv.prio
            if min_prio is not None and (p is None or p <= min_prio):
                continue
            if max_prio is not None and (p is None or p >= max_prio):
                continue
            total += min(iv.t1, t1) - max(iv.t0, t0)
            if len(idxs) < 3:
                idxs.append(iv.idx)
        if total > 0:
            out.append((th, total, idxs))
    out.sort(key=lambda x: -x[1])
    return out


def us(ns: int | float) -> int:
    return int(round(ns / 1000))


def ms(ns: int | float) -> float:
    return round(ns / 1e6, 3)
