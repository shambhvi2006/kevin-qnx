# KEVIN architecture

## Data flow

1. **Capture (target).** `tracelogger -w` records kernel events into a `.kev` file.
   `kevin-export` (C, libtraceparser) converts it to JSONL: one event per line with a stable `idx`.
   Fallback: `traceprinter` text, parsed by `host/kevin/ingest/traceprinter_text.py`.
2. **Ingest.** `kevin.ingest` canonicalises class and event names (`MSG_SENDV` / `MsgSendv` →
   `MSGSENDV`, `RUNNING` → `THRUNNING`) and sorts by time. Unknown events are kept as-is.
3. **Model.**
   * `model/timeline.py`: per-thread state intervals with priority (including boosts) and CPU. A
     blocked state picks up the `sync` / `coid` / `owner` of the kernel call that caused it.
   * Lost events: tracelogger drops events when its buffers overflow. Impossible sequences (a thread
     starts RUNNING on a CPU another thread is still RUNNING on; a READY thread blocks without having
     run; the same state and priority logged twice; a thread "preempted" while nothing else ran on its
     CPU) turn the unexplained stretch into an `UNKNOWN` interval. Activations that contain one are
     left out of every timing claim (`unverifiable_activations`), and reports count the gaps.
     `eval/robustness.py` measures the effect.
   * `model/sync.py`: who holds the object a thread waits on. An `owner` recorded in the trace counts
     as *observed*; otherwise KEVIN uses the next thread that unlocks / posts / signals it, marked
     *inferred*.
   * `model/ipc.py`: MsgSend → MsgReceive → MsgReply transactions (via `rcvid` / client pid/tid) and
     pulses, plus the process communication graph.
   * `model/waitgraph.py`: one wait-for edge per blocked interval. A SEND-blocked thread points to
     `proc:<pid>`; when a cycle is checked, a process node expands to its threads only if none of them
     can receive.
   * `model/activations.py`: wake → run → back-to-wait cycles, period inference.
4. **Detect.** Pure functions `detect(model, cfg) -> list[Finding]`. Repeated occurrences merge into
   one finding (the worst one is kept, plus a count). Symptom findings (missed deadline, jitter) are
   linked to an overlapping root-cause finding (`likely_cause`) and ranked below it.
5. **Explain.** Templates fill in plain English from the finding's metrics and cite `[#idx]`.
   `explain/validate.py` rejects any text that cites an event or names a thread not in the finding.
   With `ANTHROPIC_API_KEY` (and no `--offline`), `explain/llm.py` asks Claude to explain each finding
   from its evidence events only; the text must pass the same validator (plus: cites at least one
   event, no code), or the template is used. Answers are cached in `.kevin-cache/` by finding digest.
6. **Report.** Terminal, JSON, a self-contained HTML timeline (canvas swimlanes, evidence markers,
   inline-SVG IPC map), `kevin diff` (resolved / new / unchanged plus per-thread timing) and
   `kevin check` (exit codes for CI).

## Detector rules

| kind | rule |
|---|---|
| `priority_inversion` | H blocked on MUTEX/SEM/CONDVAR ≥ `min_block_us`, holder L has base prio < H, and while L was READY a thread M with L < M < H ran ≥ `min_inversion_us` |
| `priority_inheritance` (info) | same block, but L was boosted to ≥ H, so nothing could preempt it |
| `deadlock` | wait-for cycle of lock edges lasting ≥ `min_cycle_ms` |
| `msg_deadlock` | wait-for cycle containing SEND/REPLY edges (servers waiting on each other) |
| `missed_deadline` | activation response time > deadline (configured, or inferred period) |
| `jitter` | wake → first-run latency > `max_latency_ms` (default: half the period) |
| `starvation` | READY ≥ `max_ready_ms` without running |
| `slow_ipc` | MsgReceive → MsgReply > server budget |
| `irq_latency` | interrupt entry → its handler (IST) thread RUNNING > `irq_latency_us` (IST matched by timing: *inferred*) |

## Tier 2 / 3 tools

* **`kevin live`** (`kevin/live/`): reads JSONL from `ssh <target> live.sh`, stdin or a replayed file,
  keeps the last `--window-ms` of trace time and re-runs the same detectors every `--every-ms`. A
  finding is announced once per (kind, threads). `--web` serves a stdlib-only page on 127.0.0.1.
  Caveat: state that began before the window is invisible to it.
* **`kevin ask`** (`kevin/agent/`): a manual tool-use loop on the Messages API with read-only tools
  (`threads`, `findings`, `states`, `ipc`, `events`). Every idx a tool returns is recorded; the final
  answer may cite only those, and must name real threads. One correction round, then the offline answer
  (matching findings + templates).
* **Interrupts and CPUs** (`model/irq.py`, `model/cpu.py`): per-IRQ ISR time, entry → IST-running
  latency histogram; per-CPU utilisation, longest idle gap, migrations. Shown in the terminal and JSON.
* **`kevin demo`** (`kevin/demo.py`): generates the story traces and writes every report (analyze,
  diff, what-if) plus an index page, offline.
* **`kevin check` outputs**: exit code, `--json`, `--junit` (one test case per detector, failures carry
  the finding, its threads and evidence) and `--summary` (Markdown, appended to `$GITHUB_STEP_SUMMARY`).
* **`kevin whatif`** (`kevin/sim/`): turns each thread's recorded behaviour into a program (CPU bursts
  between kernel calls, sleeps to their recorded wake times, semaphores, message passing, pulses,
  interrupt waits; timer pulses and interrupts injected at recorded times), replays it on the simulator
  below (same CPU count as the trace) with new priorities, and diffs the findings (`--html` too). It first replays with no changes and reports
  whether that reproduces the recorded findings. Uncontended mutex locks are invisible, so lock spans
  are reconstructed from waiters' lock calls; always labelled "simulation, approximate".
* **`eval/llm_baseline.py`**: the LLM alone on a raw excerpt (best case: centred on the bug) vs KEVIN,
  scored on the same labels plus hallucinated citations. Cached in `eval/results/llm_baseline/`.

## Synthetic traces

`host/kevin/synth/sim.py` is an N-CPU global strict-priority scheduler (a preempted thread goes back
to its last CPU when it is free) that runs generator-based
thread programs and emits the same JSONL KEVIN reads from QNX. It models semaphores (no
inheritance), mutexes with optional PTHREAD_PRIO_INHERIT (no kernel event for uncontended locks,
like QNX), synchronous message passing with server priority inheritance, pulses, timers and
interrupts with IST threads. It
unblocks host development before the QNX target is up, and it is the base for the Tier 3 what-if
simulator.
