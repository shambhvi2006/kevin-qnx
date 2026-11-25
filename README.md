# KEVIN: Kernel EVent INterpreter

> **System Profiler shows you everything. KEVIN tells you what's wrong.**

KEVIN reads QNX 8.0 kernel event traces (`tracelogger` → `.kev`) and automatically finds the
real-time bugs that are hardest to reproduce: **priority inversions, lock deadlocks, QNX
message-passing deadlocks, missed deadlines / jitter, starvation, slow IPC and interrupt latency**. Each finding
comes with a plain-English explanation that cites exact trace event numbers, a swimlane timeline,
a C fix snippet, and `kevin diff` proves the fix worked.

**Detectors decide, explanations only explain.** Every finding is produced by deterministic code
from trace evidence; anything reconstructed rather than observed is marked `confidence: inferred`.

## Status (Nov 25 2026)

| Piece | State |
|---|---|
| Host pipeline: ingest → timeline → wait-for graph → IPC transactions | ✅ working, tested |
| Detectors: inversion (+ healthy-inheritance info), lock deadlock, msg deadlock, missed deadline, jitter, starvation, slow IPC, interrupt latency | ✅ working, tested |
| `kevin analyze` (terminal / JSON / self-contained HTML timeline + IPC map) | ✅ |
| `kevin diff` (before/after, terminal + HTML), `kevin check` (CI exit codes) | ✅ |
| Offline template explanations + evidence validator, C fix snippets | ✅ |
| LLM explanations (Claude, validator-gated, cached, template fallback) | ✅ tested offline with a fake provider; not yet run against the live API |
| LLM-alone vs KEVIN benchmark (`eval/llm_baseline.py`) | ✅ harness; LLM column needs one run with `ANTHROPIC_API_KEY` |
| `kevin live` (ssh / stdin / replay, rolling detectors, live page), `kevin ask`, IRQ latency, per-CPU view | ✅ host side, tested; live over ssh not yet tried on a target |
| `kevin whatif` priority simulator (Tier 3, approximate) | ✅ unchanged replay reproduces all 15 sample traces |
| Eval harness (`eval/run_eval.py`) | ✅ on **synthetic** traces only |
| Target side: `kevin-export` (libtraceparser), `armctl`, bug zoo, `capture.sh` | ✍️ written, **not yet compiled on QNX** (no SDP on this machine yet); every unverified API detail is marked `TODO(verify)` |

Until real captures exist, `traces/` holds **synthetic** traces from KEVIN's own priority-scheduler
simulator (`host/kevin/synth/`), which models the same `armctl` system and bug zoo. They are labelled
`synthetic: true` everywhere (trace header, `labels.yaml`, reports).

## Quickstart (Mac or Linux, no QNX needed)

```bash
cd host && python3.12 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]" && cd ..
# optional, for Claude explanations / kevin ask / the LLM baseline:  pip install -e "host[llm]"
kevin synth --all --out traces                       # regenerate the synthetic traces
kevin analyze traces/armctl-inversion -c kevin.example.yaml --html out/inversion.html
kevin diff traces/armctl-inversion traces/armctl-fixed -c kevin.example.yaml --html out/diff.html
kevin check traces/armctl-fixed -c kevin.example.yaml --fail-on high   # exit 0 = pass
kevin whatif traces/armctl-inversion --set telemetry.prio=8 -c kevin.example.yaml  # simulation
kevin ask traces/armctl-inversion "why was control_loop late at 350 ms?" -c kevin.example.yaml
kevin live --replay traces/armctl-inversion/trace.jsonl --speed 0.25 --web -c kevin.example.yaml
python eval/run_eval.py --config kevin.example.yaml
python eval/llm_baseline.py --config kevin.example.yaml   # LLM column needs ANTHROPIC_API_KEY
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

## Eval (synthetic traces, 15 scenarios)

| detector | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|
| deadlock | 1 | 0 | 0 | 1.00 | 1.00 |
| irq_latency | 1 | 0 | 0 | 1.00 | 1.00 |
| jitter | 1 | 0 | 0 | 1.00 | 1.00 |
| missed_deadline | 4 | 0 | 0 | 1.00 | 1.00 |
| msg_deadlock | 2 | 0 | 0 | 1.00 | 1.00 |
| priority_inversion | 2 | 0 | 0 | 1.00 | 1.00 |
| slow_ipc | 2 | 0 | 0 | 1.00 | 1.00 |
| starvation | 1 | 0 | 0 | 1.00 | 1.00 |
| **all** | 14 | 0 | 0 | 1.00 | 1.00 |

These traces come from the same simulator the scenarios were designed in, so this table shows that the
pipeline is wired correctly. It is **not** evidence of accuracy on real QNX captures. The real table
replaces it once `target/scripts/capture.sh` has run on a QNX 8.0 target. Performance: 1.01 M events
analysed in about 2.6 s on a laptop (target: under 10 s).

## How it works

```
QNX 8.0 target                                   Host (pure Python, macOS OK)
tracelogger -> trace.kev -> kevin-export -> .jsonl --> ingest -> timeline / wait-for graph / IPC txns
                 (fallback: traceprinter .txt)        -> detectors -> findings (+ evidence idx)
                                                      -> explain (templates, or Claude + validator)
                                                      -> report: terminal | JSON | HTML | diff | check
```

See [docs/architecture.md](docs/architecture.md), the codelab
[docs/codelab.md](docs/codelab.md) and [CLAUDE.md](CLAUDE.md) (scope and conventions).

## Repo layout

```
host/kevin/      ingest, model, detectors, explain, diff, check, report, live, agent (ask),
                 sim (what-if), synth (simulator)
target/          exporter (libtraceparser), armctl demo system, bug zoo, capture scripts
traces/          small sample traces + labels.yaml (currently synthetic)
eval/            run_eval.py (precision/recall), llm_baseline.py (LLM alone vs KEVIN), results/
examples/ci/     GitHub Actions workflow using `kevin check`
tests/           pytest, synthetic fixtures, no QNX needed
```
