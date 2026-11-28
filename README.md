# KEVIN: Kernel EVent INterpreter

> **System Profiler shows you everything. KEVIN tells you what's wrong.**

**▶ [Watch the 3-minute demo](https://youtu.be/nnwuFfyfNLc)** · [Codelab: find and fix a priority inversion in 15 minutes](docs/codelab.md)

KEVIN reads QNX 8.0 kernel event traces (`tracelogger` → `.kev`) and automatically finds the
real-time bugs that are hardest to reproduce: **priority inversions, lock deadlocks, QNX
message-passing deadlocks, missed deadlines / jitter, starvation, slow IPC and interrupt latency**. Each finding
comes with a plain-English explanation that cites exact trace event numbers, a swimlane timeline,
a C fix snippet, and `kevin diff` proves the fix worked.

**Detectors decide, explanations only explain.** Every finding is produced by deterministic code
from trace evidence; anything reconstructed rather than observed is marked `confidence: inferred`.

<p align="center"><img src="docs/img/terminal-analyze.svg" alt="kevin analyze on a real QNX 8.0 trace finds a priority inversion; kevin diff proves the fix" width="900"></p>

Everything on this page comes from **real QNX 8.0 traces** (QNX 8.0 in QEMU on a Mac, captured with
`tracelogger`), not mock-ups: 108,000 kernel events from 149 threads, and KEVIN points at the one
semaphore that makes a robot-arm controller miss its 1 ms deadline.

## What it looks like

**One self-contained HTML report per trace** (no CDN, works offline and as a CI artifact): findings
on the left, a swimlane timeline zoomed to the selected finding (red = blocked on the semaphore,
amber = ready but not running, green = running, ▼ = cited evidence), the plain-English explanation
with clickable event numbers, the evidence table and a C fix.

![KEVIN HTML report on a real priority inversion](docs/img/report-inversion.png)

<table>
<tr>
<td width="50%"><b>QNX message-passing deadlock</b>: the IPC map draws the
<code>MsgSend</code> cycle between two servers in red (6 of 27 processes shown: the ones in findings
and their busiest partners).<br><img src="docs/img/ipc-map-deadlock.png" alt="IPC map with a red send-to-send deadlock cycle"></td>
<td width="50%"><b>Proof the fix worked</b>: <code>kevin diff</code> on the real before/after
captures, worst response 8,141 → 516 us, deadline misses 23 → 0.<br><img src="docs/img/diff-fix-verified.png" alt="kevin diff: fix verified"></td>
</tr>
<tr>
<td colspan="2"><b>Interrupt latency</b>: QNX 8.0 has no ISRs, only interrupt service threads.
KEVIN learns which thread serves which IRQ and flags the one a CPU-heavy worker made late
(2.08 ms on the shared disk IRQ), while the driver's own handler on the same IRQ stays fast.<br>
<img src="docs/img/interrupts.png" alt="Per-IRQ handler latency table with histograms"></td>
</tr>
</table>

**Live**: stream a running target's kernel events and see the bug reported while it happens.

<p align="center"><img src="docs/img/terminal-live.svg" alt="kevin live reports a priority inversion on a running QNX target" width="900"></p>

## Status (Nov 26 2026)

| Piece | State |
|---|---|
| Host pipeline: ingest → timeline → wait-for graph → IPC transactions | ✅ working, tested |
| Detectors: inversion (+ healthy-inheritance info), lock deadlock, msg deadlock, missed deadline, jitter, starvation, slow IPC, interrupt latency | ✅ working, tested |
| `kevin analyze` (terminal / JSON / self-contained HTML: timeline, IPC map, per-CPU, interrupts) | ✅ |
| `kevin diff` (before/after, terminal + HTML), `kevin check` (exit codes, JUnit XML, job summary) | ✅ |
| Lost-event hardening: impossible state sequences become "unknown" gaps, never guesses | ✅ see robustness table |
| Multicore: N-CPU simulator, SMP-aware inversion detector, per-CPU view, what-if with recorded CPU affinity | ✅ synthetic + 2 real unpinned 4-CPU captures |
| `kevin demo`: every report from one command, with an index page | ✅ |
| Offline template explanations + evidence validator, C fix snippets | ✅ |
| LLM explanations (Claude or Gemini, validator-gated, cached, template fallback) | ✅ run live with Gemini (`gemini-3.8-flash`, free tier) on the real captures: every explanation passed the validator; Claude path tested offline |
| LLM-alone vs KEVIN benchmark (`eval/llm_baseline.py`) | ✅ run on the 17 real captures with gemini-3.8-flash: **LLM 8/13 found, 3 false alarms; KEVIN 13/13, 0** ([results](eval/results/llm_baseline.md)) |
| `kevin live` (ssh / stdin / replay, rolling detectors, live page), `kevin ask`, IRQ latency, per-CPU view | ✅ live run against QNX 8.0 on QEMU (`target/vm/qnx.sh live`): reports the inversion as it happens; IRQ latency found on a real capture |
| `kevin whatif` priority simulator (Tier 3, approximate, terminal + HTML) | ✅ unchanged replay reproduces all 17 sample traces |
| Eval harness (`eval/run_eval.py`) | ✅ **17 real QNX 8.0 captures: 14/14 found, 0 false positives**, plus 17 synthetic |
| Target side: `kevin-export` (libtraceparser), `armctl`, bug zoo, `capture.sh` | ✅ built with `qcc`, running on QNX 8.0 (QEMU aarch64 on a Mac: `target/vm/qnx.sh`, [setup](docs/setup-qnx-mac.md)); exporter calibrated against real traces |

`traces/real/` holds **real QNX 8.0 captures** (`procnto-smp-instr` on QEMU aarch64, 4 CPUs, each
scenario pinned to cpu0), compressed as `trace.jsonl.gz`. `traces/<scenario>/` holds **synthetic**
traces from KEVIN's own priority-scheduler simulator (`host/kevin/synth/`), labelled `synthetic: true`
everywhere (trace header, `labels.yaml`, reports); `kevin demo` and the robustness eval use those.

## Quickstart (Mac or Linux, no QNX needed)

```bash
cd host && python3.12 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]" && cd ..
# optional LLM explanations: export GEMINI_API_KEY=... (free tier, no extra package) or
# ANTHROPIC_API_KEY=... with pip install -e "host[llm]" (Claude; also needed for kevin ask)
kevin demo --open                                    # the whole story: every report + an index page
kevin synth --all --out traces                       # regenerate the synthetic traces
kevin analyze traces/armctl-inversion -c kevin.example.yaml --html out/inversion.html
kevin analyze traces/real/armctl-inversion -c kevin.example.yaml   # a real QNX 8.0 capture
kevin diff traces/armctl-inversion traces/armctl-fixed -c kevin.example.yaml --html out/diff.html
kevin check traces/armctl-fixed -c kevin.example.yaml --fail-on high   # exit 0 = pass
kevin check traces/armctl-inversion -c kevin.example.yaml --junit out/junit.xml --summary out/summary.md
kevin whatif traces/armctl-inversion --set telemetry.prio=8 -c kevin.example.yaml --html out/whatif.html
kevin ask traces/armctl-inversion "why was control_loop late at 350 ms?" -c kevin.example.yaml
kevin live --replay traces/armctl-inversion/trace.jsonl --speed 0.25 --web -c kevin.example.yaml
python eval/run_eval.py --config kevin.example.yaml
python eval/robustness.py --config kevin.example.yaml    # events dropped at random
python eval/llm_baseline.py traces/real --config kevin.example.yaml   # LLM column: ANTHROPIC_API_KEY or GEMINI_API_KEY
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

and `kevin diff` after the fix, on **real QNX 8.0 captures**
(`kevin diff traces/real/armctl-inversion traces/real/armctl-fixed`): `control_loop` worst response
**8141 us → 516 us**, deadline misses **23 → 0**, the inversion resolved, `FIX VERIFIED`.

`kevin whatif` on the same real trace (an approximate replay that first checks it reproduces the
recorded bug) shows why the fix must be inheritance rather than priority tweaks: lowering `telemetry`
alone only cuts the inversion from 8 to 2 occurrences, because `sensor_reader` also preempts `logger`;
lowering both resolves it but makes `sensor_reader` miss its own deadlines.

## Eval on real QNX 8.0 captures (17 scenarios)

Captured with `target/vm/qnx.sh capture <scenario> 3` on QNX 8.0 under QEMU, exported by `kevin-export`,
each labelled with its ground truth (`traces/real/*/labels.yaml`). `python eval/run_eval.py traces/real`:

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

The clean runs (`zoo-clean`, `zoo-inherit-ok`, `zoo-irq-ok`, `armctl-fixed`) report no bugs;
`zoo-inherit-ok` reports the healthy priority inheritance as info. Two scenarios were also captured
**unpinned on 4 CPUs** (`*-smp`): there `low` can run on a free CPU, so KEVIN correctly reports no
inversion (it only counts time when every CPU `low` may use is busy with higher-priority work), while
`armctl` on 4 CPUs misses deadlines as `control_loop` migrates (7,000 migrations in 3 s). Honest caveats: 17 traces is small, every scenario
was written by us, and QEMU's coarse timer meant several scenarios had to trigger their bug by a
handshake rather than by timing (see the comments in `target/zoo/*.c`). The first real captures also
corrected KEVIN in a dozen places (kernel-call encoding, mutex owner words, COMM message events, idle
threads, signalling semaphores...): see CLAUDE.md §14. The interrupt scenario attaches its own handler
thread to the disk's interrupt (QNX 8.0 refuses a second attach to the clock).

## Eval (synthetic traces, 17 scenarios)

| detector | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|
| deadlock | 1 | 0 | 0 | 1.00 | 1.00 |
| irq_latency | 1 | 0 | 0 | 1.00 | 1.00 |
| jitter | 1 | 0 | 0 | 1.00 | 1.00 |
| missed_deadline | 4 | 0 | 0 | 1.00 | 1.00 |
| msg_deadlock | 2 | 0 | 0 | 1.00 | 1.00 |
| priority_inversion | 3 | 0 | 0 | 1.00 | 1.00 |
| slow_ipc | 2 | 0 | 0 | 1.00 | 1.00 |
| starvation | 1 | 0 | 0 | 1.00 | 1.00 |
| **all** | 15 | 0 | 0 | 1.00 | 1.00 |

These traces come from the same simulator the scenarios were designed in, so this table shows that the
pipeline is wired correctly; the real-capture table above is the one that counts. Performance: 1.01 M events
analysed in about 2.7 s on a laptop (target: under 10 s).

## Robustness: what happens when the trace loses events

Real captures lose events when tracelogger's buffers overflow. `eval/robustness.py` drops a random share
of every labelled trace's events (3 seeds each) and re-runs the eval. KEVIN's timeline spots impossible
state sequences (two threads RUNNING on one CPU, a READY thread blocking without running, a thread
"preempted" while its CPU sat idle) and turns the unexplained stretch into an **unknown** gap: no
timing claims are made across it, and reports say how many gaps there were.

| events dropped | TP | FP | FN | precision | recall |
|---:|---:|---:|---:|---:|---:|
| 0% | 45 | 0 | 0 | 1.00 | 1.00 |
| 1% | 44 | 2 | 1 | 0.96 | 0.98 |
| 5% | 41 | 8 | 4 | 0.84 | 0.91 |
| 10% | 39 | 12 | 6 | 0.76 | 0.87 |
| 20% | 34 | 29 | 11 | 0.54 | 0.76 |

Before this hardening, 1% loss already cut precision to 0.66. The rules were then calibrated on real
QNX 8.0 traces, which do several things that look impossible but are not (a re-logged RUNNING, a
READY logged a few us after its preemptor, requeues and CPU moves right after a kernel call, idle
threads that never log READY): real captures went from 40-58 "unknown" gaps to 7-17, with every
real finding unchanged. Remaining false positives at higher
loss are near-threshold missed deadlines on threads whose period KEVIN had to infer.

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
traces/          synthetic sample traces + labels.yaml; traces/real/: real QNX 8.0 captures (.jsonl.gz)
eval/            run_eval.py (precision/recall), llm_baseline.py (LLM alone vs KEVIN), results/
examples/ci/     GitHub Actions workflow using `kevin check`
tests/           pytest, synthetic fixtures, no QNX needed
```

## License

MIT, see [LICENSE](LICENSE). QNX, the QNX SDP and `libtraceparser` are not included and are covered by
QNX's own licence terms.
