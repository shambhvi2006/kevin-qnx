"""How KEVIN degrades when a trace loses events (CLAUDE.md §4: honest confidence).

Real captures lose events when tracelogger's buffers overflow. This drops a random share of events
from every labelled trace (event idx values stay as recorded, so evidence still points at real
events) and re-runs the eval. Precision should stay high (no invented bugs); recall may fall.

Usage:  python eval/robustness.py [traces_dir] [--config kevin.example.yaml] [--rates 0,1,5,10,20]
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

import yaml

from kevin.analysis import analyze
from kevin.config import load_config
from kevin.ingest import load_trace
from kevin.ingest.jsonl import make_trace


def score(traces: Path, cfg: dict, rate: float, seeds: int) -> dict[str, int]:
    tot = {"tp": 0, "fp": 0, "fn": 0}
    for lab in sorted(traces.glob("*/labels.yaml")):
        labels = yaml.safe_load(lab.read_text()) or {}
        expected = labels.get("expected") or []
        allowed = {e["kind"] for e in expected} | set(labels.get("also_ok") or [])
        base = load_trace(lab.parent)
        for seed in range(seeds):
            rng = random.Random(seed)
            kept = [e for e in base.events if rng.random() >= rate]
            tr = make_trace(kept, {"ncpu": base.ncpu, "names": base.names, **base.meta}, base.source)
            bugs = [f for f in analyze(tr, cfg).findings if f.severity != "info"]
            matched: set[int] = set()
            for e in expected:
                hit = next((i for i, f in enumerate(bugs) if i not in matched and f.kind == e["kind"]
                            and set(e.get("threads", [])) <= set(f.threads)), None)
                if hit is None:
                    tot["fn"] += 1
                else:
                    matched.add(hit)
                    tot["tp"] += 1
            tot["fp"] += sum(1 for i, f in enumerate(bugs) if i not in matched and f.kind not in allowed)
    return tot


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("traces", nargs="?", default="traces")
    ap.add_argument("--config", default=None)
    ap.add_argument("--rates", default="0,1,5,10,20", help="percent of events dropped")
    ap.add_argument("--seeds", type=int, default=3, help="random drops per trace and rate")
    args = ap.parse_args()
    cfg = load_config(args.config)
    traces = Path(args.traces)
    if not list(traces.glob("*/labels.yaml")):
        print(f"no labelled traces under {traces}", file=sys.stderr)
        return 1
    print(f"## Robustness: events dropped at random ({args.seeds} seeds per trace)\n")
    print("| events dropped | TP | FP | FN | precision | recall |")
    print("|---:|---:|---:|---:|---:|---:|")
    for pct in (float(x) for x in args.rates.split(",")):
        t = score(traces, cfg, pct / 100, args.seeds)
        p = f"{t['tp'] / (t['tp'] + t['fp']):.2f}" if t["tp"] + t["fp"] else "n/a"
        r = f"{t['tp'] / (t['tp'] + t['fn']):.2f}" if t["tp"] + t["fn"] else "n/a"
        print(f"| {pct:g}% | {t['tp']} | {t['fp']} | {t['fn']} | {p} | {r} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
