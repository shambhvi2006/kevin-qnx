## Inspiration

Real-time bugs are the ones you can't reproduce. A robot arm misses its $1\,\text{ms}$ deadline twice a minute, the bug disappears when you add logging, and the evidence is buried in a kernel trace of $100{,}000+$ events from 150 threads. QNX records everything (`tracelogger`, the Momentics System Profiler), but you still have to know which pattern to look for and find it by hand.

We wanted the first pass to be automatic. You point a tool at a trace and it says: *"this semaphore, held by this thread and preempted by that one, made your control loop late. Here are the event numbers, and here is the fix."* Then it proves the fix with a second trace.

## What it does

**KEVIN** (Kernel EVent INterpreter) reads QNX 8.0 kernel traces and finds the real-time bugs that are hardest to reproduce:

- **Priority inversions**, including the ones QNX can't fix for you: semaphores have no owner, so there is no priority inheritance. Healthy inheritance is reported as info, not as a bug.
- **QNX message-passing deadlocks**: two servers that `MsgSend()` to each other and stay SEND- and REPLY-blocked forever. This bug only exists on a microkernel.
- **Lock deadlocks**, **missed deadlines and jitter**, **slow IPC**, **starvation** and **interrupt latency**.

Every finding comes with:

- a plain-English explanation in which each claim cites trace event numbers;
- a swimlane timeline zoomed to the problem;
- an IPC map with the deadlock cycle drawn in red;
- a C fix snippet.

Then `kevin diff before after` proves the fix. On the real robot-arm captures:

$$
\text{worst response: } 8141\,\mu\text{s} \;\longrightarrow\; 516\,\mu\text{s}, \qquad \text{deadline misses: } 23 \;\longrightarrow\; 0
$$

Other commands:

- `kevin whatif` replays the recorded CPU demand with new priorities before you rebuild.
- `kevin check --fail-on high` gates CI.
- `kevin live` reports bugs while the target is running.
- `kevin ask` answers questions and cites only events it was shown.

**Detectors decide, the LLM only explains.** Every finding comes from deterministic code. Gemini or Claude (optional) rewrites the explanation, and a validator rejects any text that cites an event or thread that isn't in the evidence. Everything works offline.

## How we built it

**On the QNX 8.0 target (C11, `qcc`):**

- `kevin-export`, built on QNX's `libtraceparser`, turns `.kev` traces into JSON lines: thread states with priorities, decoded kernel-call arguments, message passing and interrupts.
- `armctl` is a small robot-arm controller with `--bug inversion|msg-deadlock|slow-ipc|jitter` and `--fixed` flags, so one binary gives both the before and the after trace.
- A bug zoo with ground-truth labels.

**On the host (pure Python, runs on macOS):** events become per-thread state timelines, a time-varying wait-for graph and message transactions. Deterministic detectors run on those, followed by explanations and the reports (terminal, JSON, and one self-contained HTML file).

**A QNX lab on a Mac:** the QNX tools run in a Linux container, and `mkqnximage` builds a QEMU aarch64 image that boots QNX 8.0 in about a minute.

## Challenges we ran into

The first real trace corrected KEVIN in more than a dozen places:

- **The trace format.** Kernel-call entry and exit share one callback; bit `0x80` marks the exit and `0x200` marks 64-bit arguments. `libtraceparser` can't read a pipe, so live mode records one-second slices.
- **Who owns a lock?** Uncontended QNX mutexes never enter the kernel. The only owner information is the `__owner` word of the *contending* `SyncMutexLock`:
  $$\texttt{owner} = \big((\texttt{pid} \,\&\, \texttt{0x7fff}) \ll 16\big) \;|\; \texttt{tid}$$
- **QNX 8.0 has no ISRs.** Interrupts are delivered to service threads, so KEVIN learns which thread serves which IRQ from the trace itself.
- **Events that look impossible but aren't.** At first KEVIN flagged 40–58 "impossible" stretches per trace. After calibrating against real QNX behaviour it flags 7–17, and no finding changed.
- **QEMU's timer** rounded sub-millisecond offsets to the same tick, so the bugs never happened. The test programs now trigger them by handshake.
- **Multicore honesty.** On a 4-CPU run, KEVIN at first reported an inversion while one CPU sat idle. Now it counts only the time when every CPU the low-priority thread may use is busy with higher-priority work.

## Accomplishments that we're proud of

- **17 real QNX 8.0 captures**: 14 of 14 expected bugs found, with 0 false positives and 0 missed.

$$
\text{precision} = \frac{TP}{TP+FP} = \frac{14}{14} = 1.00, \qquad \text{recall} = \frac{TP}{TP+FN} = \frac{14}{14} = 1.00
$$

- **A general LLM is not enough.** We gave gemini-3.8-flash the raw trace window around each bug, the best case for it. It found 8 of 13 bugs and raised 3 false alarms. KEVIN found 13 of 13 with none.
- **The fix is proven, not claimed**: $8141 \rightarrow 516\,\mu\text{s}$ and $23 \rightarrow 0$ misses, measured on two real captures.
- **It degrades honestly.** With random event loss, precision stays at $0.96$ at 1% loss and $0.84$ at 5%.
- 167 tests run fully offline, and 1M events are analysed in about 3 s on a laptop.
- **A codelab** a stranger can follow from capture to fix to CI gate.

## What we learned

- A real trace is the only specification that matters. A microkernel's event stream has rules the docs don't spell out, and each one showed up first as a false positive.
- "Detectors decide, the LLM explains" is the right split for debugging tools. The model is good at explanation, and a validator stops it from inventing evidence.
- Honest uncertainty is a feature. Marking what is inferred and labelling simulations "approximate" makes the tool more trustworthy.

## What's next

- Physical hardware (Raspberry Pi with QNX 8.0) and larger real systems.
- A VS Code panel next to the QNX Toolkit.
- `kev2json` as a standalone open-source exporter.
- More detectors: sporadic-server overruns, adaptive-partitioning starvation, and priority floating across chains of IPC servers.
