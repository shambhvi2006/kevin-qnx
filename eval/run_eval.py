"""Precision / recall of KEVIN's detectors over labelled traces (CLAUDE.md §8.2).

Usage:  python eval/run_eval.py [traces_dir] [--config kevin.example.yaml] [--markdown]

Each scenario directory holds trace.jsonl (or trace.txt) and labels.yaml:

    expected:
      - kind: priority_inversion
        threads: [zoo_inv/high, zoo_inv/low]   # must all appear in the finding's threads
    also_ok: [missed_deadline]                 # consequences that are not false positives

A finding is a true positive if it matches an expected entry, a false positive if its kind is
neither expected nor in also_ok; an expected entry nobody matched is a false negative.
Info findings (healthy inheritance) are never counted.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import yaml

from kevin.analysis import analyze
from kevin.config import load_config
from kevin.ingest import load_trace


def evaluate(traces: Path, cfg: dict) -> tuple[dict, list[dict]]:
    per_kind: dict[str, dict[str, int]] = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    rows = []
    for lab in sorted(traces.glob("**/labels.yaml")):  # traces/<s>/ (synthetic) and traces/real/<s>/
        labels = yaml.safe_load(lab.read_text()) or {}
        a = analyze(load_trace(lab.parent), cfg)
        bugs = [f for f in a.findings if f.severity != "info"]
        expected = labels.get("expected") or []
        allowed = {e["kind"] for e in expected} | set(labels.get("also_ok") or [])
        matched: set[int] = set()
        tp = fn = 0
        for e in expected:
            hit = next((i for i, f in enumerate(bugs)
                        if f.kind == e["kind"] and set(e.get("threads", [])) <= set(f.threads)), None)
            if hit is None:
                per_kind[e["kind"]]["fn"] += 1
                fn += 1
            else:
                matched.add(hit)
                per_kind[e["kind"]]["tp"] += 1
                tp += 1
        fp = 0
        for i, f in enumerate(bugs):
            if i not in matched and f.kind not in allowed:
                per_kind[f.kind]["fp"] += 1
                fp += 1
        rows.append({"scenario": str(lab.parent.relative_to(traces)), "synthetic": bool(labels.get("synthetic")),
                     "expected": len(expected), "tp": tp, "fp": fp, "fn": fn,
                     "findings": ", ".join(sorted({f.kind for f in bugs})) or "-"})
    return per_kind, rows


def _ratio(a: int, b: int) -> str:
    return f"{a / b:.2f}" if b else "n/a"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("traces", nargs="?", default="traces")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    cfg = load_config(args.config)
    per_kind, rows = evaluate(Path(args.traces), cfg)
    if not rows:
        print(f"no labelled traces under {args.traces} (run: kevin synth --all)", file=sys.stderr)
        return 1
    synth = sum(r["synthetic"] for r in rows)
    print(f"## KEVIN eval: {len(rows)} labelled traces ({synth} synthetic, {len(rows) - synth} real QNX captures)\n")
    print("| detector | TP | FP | FN | precision | recall |")
    print("|---|---:|---:|---:|---:|---:|")
    T = {"tp": 0, "fp": 0, "fn": 0}
    for kind in sorted(per_kind):
        k = per_kind[kind]
        for x in T:
            T[x] += k[x]
        print(f"| {kind} | {k['tp']} | {k['fp']} | {k['fn']} | {_ratio(k['tp'], k['tp'] + k['fp'])} "
              f"| {_ratio(k['tp'], k['tp'] + k['fn'])} |")
    print(f"| **all** | {T['tp']} | {T['fp']} | {T['fn']} | {_ratio(T['tp'], T['tp'] + T['fp'])} "
          f"| {_ratio(T['tp'], T['tp'] + T['fn'])} |\n")
    print("| scenario | expected | TP | FP | FN | finding kinds |")
    print("|---|---:|---:|---:|---:|---|")
    for r in rows:
        print(f"| {r['scenario']}{' (synthetic)' if r['synthetic'] else ''} | {r['expected']} | "
              f"{r['tp']} | {r['fp']} | {r['fn']} | {r['findings']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
