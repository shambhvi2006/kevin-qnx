# KEVIN: Kernel EVent INterpreter

> **System Profiler shows you everything. KEVIN tells you what's wrong.**

KEVIN reads QNX 8.0 kernel event traces (`tracelogger` → `.kev`) and automatically finds the
real-time bugs that are hardest to reproduce: **priority inversions, lock deadlocks, QNX
message-passing deadlocks, missed deadlines / jitter, starvation and slow IPC**. Each finding
comes with a plain-English explanation that cites exact trace event numbers, a swimlane timeline,
a C fix snippet, and `kevin diff` proves the fix worked.

**Detectors decide, explanations only explain.** Every finding is produced by deterministic code
from trace evidence; anything reconstructed rather than observed is marked `confidence: inferred`.

## Status (Nov 25 2026)

| Piece | State |
|---|---|
| Host pipeline: ingest → timeline → wait-for graph → IPC transactions | ✅ working, tested |
| Detectors: inversion (+ healthy-inheritance info), lock deadlock, msg deadlock, missed deadline, jitter, starvation, slow IPC | ✅ working, tested |
| `kevin analyze` (terminal / JSON / self-contained HTML timeline + IPC map) | ✅ |
| `kevin diff` (before/after, terminal + HTML), `kevin check` (CI exit codes) | ✅ |
| Offline template explanations + evidence validator, C fix snippets | ✅ |
| Eval harness (`eval/run_eval.py`) | ✅ on **synthetic** traces only |
| Target side: `kevin-export` (libtraceparser), `armctl`, bug zoo, `capture.sh` | ✍️ written, **not yet compiled on QNX** (no SDP on this machine yet); every unverified API detail is marked `TODO(verify)` |
| LLM explanations, LLM-vs-KEVIN benchmark, live mode, `kevin ask` | ⏳ next (Tier 1/2) |

Until real captures exist, `traces/` holds **synthetic** traces from KEVIN's own priority-scheduler
simulator (`host/kevin/synth/`), which models the same `armctl` system and bug zoo. They are labelled
`synthetic: true` everywhere (trace header, `labels.yaml`, reports).

## Quickstart (Mac or Linux, no QNX needed)

```bash
cd host && python3.12 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]" && cd ..
kevin synth --all --out traces                       # regenerate the synthetic traces
kevin analyze traces/armctl-inversion -c kevin.example.yaml --html out/inversion.html
kevin diff traces/armctl-inversion traces/armctl-fixed -c kevin.example.yaml --html out/diff.html
kevin check traces/armctl-fixed -c kevin.example.yaml --fail-on high   # exit 0 = pass
python eval/run_eval.py --config kevin.example.yaml
(cd host && pytest -q) && ruff check host tests eval
```

What `kevin analyze` says about the inversion trace:

```
[1] HIGH   Priority inversion: armctl/control_loop blocked 6.651 ms on SEM held by armctl/logger,
           which was preempted by armctl/telemetry
    armctl/control_loop (priority 40) was blocked for 6.651 ms on a semaphore held by armctl/logger
    (priority 10). armctl/logger was ready to run and release it, but armctl/telemetry (priority 20),
    lower than armctl/control_loop and higher than armctl/logger, kept the CPU for 6434 us. ...
    Semaphores have no owner, so QNX cannot apply priority inheritance to the holder.
    Evidence: [#11034] [#11035] [#11133] ...
```

and `kevin diff` after the fix: `control_loop` worst response **8005 us → 216 us**, deadline misses
**5 → 0**, `FIX VERIFIED`.

## Eval (synthetic traces, 13 scenarios)

| detector | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|
| deadlock | 1 | 0 | 0 | 1.00 | 1.00 |
| jitter | 1 | 0 | 0 | 1.00 | 1.00 |
| missed_deadline | 4 | 0 | 0 | 1.00 | 1.00 |
| msg_deadlock | 2 | 0 | 0 | 1.00 | 1.00 |
| priority_inversion | 2 | 0 | 0 | 1.00 | 1.00 |
| slow_ipc | 2 | 0 | 0 | 1.00 | 1.00 |
| starvation | 1 | 0 | 0 | 1.00 | 1.00 |

These traces come from the same simulator the scenarios were designed in, so this table shows that the
pipeline is wired correctly. It is **not** evidence of accuracy on real QNX captures. The real table
replaces it once `target/scripts/capture.sh` has run on a QNX 8.0 target. Performance: 1.01 M events
analysed in about 2.2 s on a laptop (target: under 10 s).

## How it works

```
QNX 8.0 target                                   Host (pure Python, macOS OK)
tracelogger -> trace.kev -> kevin-export -> .jsonl --> ingest -> timeline / wait-for graph / IPC txns
                 (fallback: traceprinter .txt)        -> detectors -> findings (+ evidence idx)
                                                      -> explain (templates; LLM later, validated)
                                                      -> report: terminal | JSON | HTML | diff | check
```

See [docs/architecture.md](docs/architecture.md), the codelab
[docs/codelab.md](docs/codelab.md) and [CLAUDE.md](CLAUDE.md) (scope and conventions).

## Repo layout

```
host/kevin/      ingest, model, detectors, explain, diff, check, report, synth (simulator)
target/          exporter (libtraceparser), armctl demo system, bug zoo, capture scripts
traces/          small sample traces + labels.yaml (currently synthetic)
eval/            run_eval.py (precision/recall), results/
examples/ci/     GitHub Actions workflow using `kevin check`
tests/           pytest, synthetic fixtures, no QNX needed
```
