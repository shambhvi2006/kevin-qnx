# YouTube upload details

**Title:** KEVIN: an AI-assisted debugger for QNX 8.0 kernel traces (QNX Hackathon 2026)

**Description:**

System Profiler shows you everything. KEVIN tells you what's wrong.

KEVIN reads QNX 8.0 kernel event traces (tracelogger + libtraceparser) and finds the real-time bugs that are hardest to reproduce:
- priority inversions
- QNX message-passing deadlocks
- missed deadlines and jitter
- slow IPC, starvation and interrupt latency

Each finding comes with a plain-English explanation in which every claim cites trace event numbers, a timeline, and a C fix snippet. Then KEVIN proves the fix by comparing traces from before and after it.

On 17 real QNX 8.0 captures, KEVIN found all 14 expected bugs with zero false positives. On the real robot-arm trace, the fix took the worst-case response from 8.1 ms to 0.5 ms and deadline misses from 23 to 0.

Detectors decide, the LLM only explains.

Code: https://github.com/shambhvi2006/kevin-qnx
Codelab: https://github.com/shambhvi2006/kevin-qnx/blob/main/docs/codelab.md

Built for the QNX Global Hackathon 2026.

0:00 The problem
0:20 How it works
0:39 Finding a priority inversion
1:03 The report and validated explanations
1:20 A QNX message-passing deadlock
1:39 What-if simulation
1:54 Proving the fix
2:14 Results vs a general LLM
2:36 Interrupt latency, live mode, kevin ask
