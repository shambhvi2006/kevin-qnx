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
   The LLM provider (Tier 1) goes through the same validator and falls back to the template.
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

## Synthetic traces

`host/kevin/synth/sim.py` is a single-CPU strict-priority scheduler that runs generator-based
thread programs and emits the same JSONL KEVIN reads from QNX. It models semaphores (no
inheritance), mutexes with optional PTHREAD_PRIO_INHERIT (no kernel event for uncontended locks,
like QNX), synchronous message passing with server priority inheritance, pulses and timers. It
unblocks host development before the QNX target is up, and it is the base for the Tier 3 what-if
simulator.
