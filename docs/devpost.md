# Devpost submission draft: KEVIN

> Paste each section into the matching Devpost field. Replace every `TODO` (the video link and the
> AI-assistance wording). Every number below is from this repo's real QNX 8.0
> captures (`traces/real/`) and can be regenerated with `python eval/run_eval.py traces/real`.

## Project name

KEVIN: Kernel EVent INterpreter

## Tagline (Devpost "elevator pitch", 200 characters max)

System Profiler shows you everything. KEVIN tells you what's wrong: it reads QNX 8.0 kernel traces,
finds priority inversions, IPC deadlocks and missed deadlines, and proves your fix worked.

## Links

* Code: https://github.com/shambhvi2006/kevin-qnx
* Demo video: https://youtu.be/h7tNoIYo_BQ
* Codelab (bonus prize field): https://github.com/shambhvi2006/kevin-qnx/blob/main/docs/codelab.md
* Category: Developer Tooling & Host Tools (also: Best use of QNX-specific Technologies, Best Codelab)

---

## Inspiration

Real-time bugs are the ones you can't reproduce. A robot arm misses its 1 ms deadline twice a
minute, the bug disappears when you add logging, and the evidence is buried in a kernel trace of
100,000+ events from 150 threads. QNX gives you the perfect instrument for this: `tracelogger` and
the Momentics System Profiler record everything. But you still have to know what pattern to look
for, and find it by hand.

We wanted the first pass to be automatic: point a tool at a trace and have it say "this semaphore,
held by this thread, preempted by that one, made your control loop late, here are the event
numbers, here is the fix", then prove the fix with a second trace.

## What it does

KEVIN reads QNX 8.0 kernel event traces and finds the real-time bugs that are hardest to
reproduce:

* **Priority inversions**, including the ones QNX can't fix for you (semaphores have no owner, so
  there is no priority inheritance), and it reports *healthy* inheritance as info, not as a bug.
* **QNX message-passing deadlocks**: two servers that `MsgSend()` to each other, SEND- and
  REPLY-blocked forever. A bug that only exists on a microkernel.
* **Lock deadlocks**, decoding QNX's mutex owner word so the cycle is *observed*, not guessed.
* **Missed deadlines, jitter and skipped periods**, with the thread that took the CPU named.
* **Slow IPC**, **starvation** and **interrupt latency** (QNX 8.0 interrupt service threads).

For every finding it gives a plain-English explanation in which every claim cites trace event
numbers, a swimlane timeline zoomed to the problem, an IPC map with the deadlock cycle in red, and
a C fix snippet. Then:

* `kevin diff before after` proves a fix: on the real robot-arm captures, worst response
  **8,141 µs → 516 µs, deadline misses 23 → 0, FIX VERIFIED**.
* `kevin whatif --set telemetry.prio=8` replays the recorded CPU demand with new priorities
  *before* you rebuild. It is labelled a simulation and first checks that an unchanged replay
  reproduces the bug. On the real trace it showed that lowering `telemetry` alone only cuts the
  inversion from 8 to 2 occurrences, because a second thread also preempts the lock holder:
  priority tweaks move the problem, inheritance fixes it.
* `kevin check --fail-on high` gates CI with exit codes, JUnit XML and a GitHub job summary.
* `kevin live` streams a running target's kernel events and reports the bug while it happens.
* `kevin ask "why was control_loop late?"` answers questions, citing only events it was shown.

**Detectors decide, the LLM only explains.** Every finding comes from deterministic code. Claude or
Gemini (optional) rewrites the explanation, and a validator rejects any text that cites an event
or a thread not in the finding's evidence, falling back to the built-in template. Everything works
offline without an API key.

## How we built it

**On the QNX 8.0 target (C11, `qcc`):**

* `kevin-export`, built on QNX's `libtraceparser`, converts `.kev` traces to JSON lines: thread
  states with priorities, kernel calls with their arguments decoded (64-bit sync addresses, mutex
  owner words, connection ids), message passing (the COMM class), interrupts, names.
* `armctl`, a small robot-arm controller (sensor reader, 1 ms control loop, motor server, safety
  monitor, telemetry, logger), with `--bug inversion|msg-deadlock|slow-ipc|jitter` and `--fixed`, so
  one binary gives before and after traces. Plus a bug zoo: one tiny program per bug, with
  ground-truth labels.
* `capture.sh` and `live.sh` around `tracelogger`.

**On the host (Python, pure, runs on macOS):** a pipeline from events to per-thread state
timelines, a time-varying wait-for graph, message transactions, then deterministic detectors,
explanations, and reports (terminal, JSON, a single self-contained HTML file).

**A QNX lab on a Mac.** The QNX 8.0 host tools run on Linux, so `target/vm/qnx.sh` runs QNX
Software Center and `qcc` in an x86_64 Linux container (colima + Rosetta), builds a QEMU aarch64
image with `mkqnximage`, and boots QNX 8.0 on the Mac in about a minute.

**Calibrated on real traces.** Every detector was written first against a scheduler simulator,
then corrected against real QNX 8.0 captures. That is where most of the learning happened (below).

## Challenges we ran into

The first real trace corrected KEVIN in more than a dozen places. A few:

* **The trace format.** Kernel-call entries and exits arrive through one callback; the event code
  tells them apart (bit `0x80` = exit, `0x200` = 64-bit arguments). Header values are decimal
  strings. The interrupt class only registers over its full range. `libtraceparser` cannot read a
  pipe, so live mode records one-second slices and marks the unrecorded gaps between them as
  unknown.
* **QNX 8.0 has no ISRs.** Interrupts are delivered to service threads (one `INT_DELIVER` event),
  the clock interrupt refuses a second handler, and the timer, IPIs and device interrupts land
  within the same few hundred microseconds. KEVIN learns which thread serves which IRQ from the
  trace itself.
* **Things that look impossible but aren't.** QNX re-logs a running thread, logs a preempted
  thread's READY a few µs after its preemptor runs, requeues threads after kernel calls, and its idle
  threads never log READY. KEVIN's lost-event rules first flagged 40–58 "impossible" stretches per
  real trace; calibrated, 7–17, with no finding changed.
* **Who owns a lock?** Uncontended QNX mutex locks never enter the kernel. The only owner
  information is the `__owner` word in the *contending* `SyncMutexLock`:
  `((pid & 0x7fff) << 16) | tid`.
* **QEMU's timer.** Sub-millisecond offsets that made a bug happen in theory were rounded to the
  same tick on the emulator, so the bugs never happened. The test programs now trigger their bugs
  by handshake.
* **Multicore honesty.** On an unpinned 4-CPU run, KEVIN first reported an inversion while one CPU
  sat idle. Now it only counts the time when every CPU the low-priority thread may use is busy with
  higher-priority work.

## Accomplishments that we're proud of

* **17 real QNX 8.0 captures, every expected bug found, zero false positives:**

| detector | found | false positives | missed |
|---|---:|---:|---:|
| priority inversion | 2 | 0 | 0 |
| QNX message-passing deadlock | 2 | 0 | 0 |
| lock deadlock | 1 | 0 | 0 |
| missed deadline / skipped periods | 4 | 0 | 0 |
| jitter | 1 | 0 | 0 |
| slow IPC | 2 | 0 | 0 |
| starvation | 1 | 0 | 0 |
| interrupt latency | 1 | 0 | 0 |
| **all** | **14** | **0** | **0** |

  The clean runs (a fixed controller, a healthy inheritance mutex, an interrupt thread at the right
  priority, two unpinned 4-CPU runs) report no bugs. Caveats, stated in the README: 17 traces is
  small, and we wrote every scenario.
* **The fix is proven, not claimed**: 8,141 µs → 516 µs and 23 → 0 deadline misses, from two real
  captures.
* **A general LLM is not enough.** Given the raw trace window around each bug (the best case for it),
  gemini-3.8-flash found 8 of 13 bugs and raised 3 false alarms on the same 17 real captures; KEVIN
  found 13/13 with none. (Interrupt latency isn't scored: it's not in the LLM's bug list.) The LLM is
  good at explaining, so that's the only job KEVIN gives it.
* **It degrades honestly.** Dropping events at random from the labelled synthetic traces keeps
  precision at 0.96 at 1% loss and 0.84 at 5%: impossible state sequences become "unknown", never
  guesses.
* **A codelab a stranger can follow**: build, capture, analyse, try a fix, prove it, gate CI, all
  with outputs from real runs. A test runs every command in it.
* 167 tests, all offline; 1 M events analysed in about 3 s on a laptop.

## What we learned

* A real trace is the only specification that matters: a microkernel's event stream has rules the
  documentation doesn't spell out, and each one showed up as a false positive first.
* "Detectors decide, the LLM explains" is the right split for debugging tools: the model is good at
  turning evidence into an explanation, and a validator keeps it from inventing evidence.
* Honest uncertainty is a feature. Marking what's inferred, refusing to make claims across lost
  events, and saying "simulation, approximate" made the tool more trustworthy, not less useful.

## What's next

* Run on physical hardware (a Raspberry Pi with QNX 8.0) and larger real systems.
* A VS Code panel next to the QNX Toolkit: click a finding, jump to the timeline.
* `kev2json`: the exporter as a standalone open-source tool.
* More detectors: sporadic-server budget overruns, adaptive-partitioning starvation, IPC priority
  floating across chains of servers.

## Built with

`qnx-8.0`, `c`, `libtraceparser`, `tracelogger`, `qnx-software-center`, `mkqnximage`, `qemu`,
`python`, `gemini` / `claude` (optional explanations: Gemini 3.8 Flash or Claude Opus 5.5), `faster-whisper` (aligning the recorded narration), `docker` (colima), `github-actions`

## AI assistance (if the rules ask)

TODO (in your own words): built solo, with Claude Code as a coding assistant. Every result in this
submission comes from real QNX 8.0 traces captured on a QNX 8.0 target and is reproducible from the
repo.
