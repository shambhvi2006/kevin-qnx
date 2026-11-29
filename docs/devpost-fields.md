# Devpost form fields (paste as-is)

## Category

Developer Tooling & Host Tools

## Build and run instructions: QNX version, target (hardware or QEMU), and toolchain used

**QNX version:** QNX SDP 8.0 (QNX OS 8.0, `procnto-smp-instr`, the instrumented kernel `mkqnximage` boots by default).

**Target:** QEMU `qemu-system-aarch64` (`virt` machine, cortex-a57 under TCG, 4 CPUs), running an aarch64le image built with `mkqnximage --type=qemu --arch=aarch64le`. Captures were made on this target.

**Toolchain:**
- `qcc` from SDP 8.0 (C11, `-Wall -Wextra -Werror`), targets `aarch64le` and `x86_64`.
- `libtraceparser` and `tracelogger` on the target.
- On macOS, the SDP host tools run in an x86_64 Linux container (colima + Rosetta).
- Host analysis: Python 3.11+, pure Python, runs on macOS or Linux.

**Build and run (Mac, full loop):**
```
target/vm/qnx.sh build                         # qcc: kevin-export, armctl, bug zoo
target/vm/qnx.sh run -h                        # boot QNX 8.0 in QEMU (ssh on 127.0.0.1:2222)
target/vm/qnx.sh deploy                        # copy binaries to /data/kevin on the target
target/vm/qnx.sh capture armctl-inversion 3    # tracelogger + kevin-export on the target
target/vm/qnx.sh capture armctl-fixed 3
```

**Linux host with SDP 8.0 and any QNX 8.0 target:**
```
source ~/qnx800/qnxsdp-env.sh && make -C target
scp target/build/aarch64le/* root@<target>:/data/kevin/
ssh root@<target> 'cd /dev/shmem && /data/kevin/capture.sh armctl-inversion 3'
```

**Analyse (no QNX needed; real captures ship in `traces/real/`):**
```
cd host && python3 -m venv .venv && source .venv/bin/activate && pip install -e . && cd ..
kevin analyze traces/real/armctl-inversion -c kevin.example.yaml --html out/inversion.html
kevin diff traces/real/armctl-inversion traces/real/armctl-fixed -c kevin.example.yaml
kevin check traces/real/armctl-fixed -c kevin.example.yaml --fail-on high
```

The full step-by-step guide is in `docs/codelab.md`, and the Mac setup is in `docs/setup-qnx-mac.md`.

## Explain how your project meets the main technology requirement

KEVIN is a host-based tool for QNX 8.0 development, and it also runs on QNX 8.0. All results in the submission come from real kernel traces captured on QNX 8.0 under QEMU (`traces/real/`, 17 captures).

QNX products and technologies used:

- **QNX SDP 8.0 + `qcc`**: builds the target-side C code: the exporter, the `armctl` demo system and the bug zoo (`target/Makefile`, `target/vm/qnx.sh build`).
- **`mkqnximage` + QEMU**: builds and boots the QNX 8.0 aarch64 target on a Mac (`target/vm/qnx.sh`, `docs/setup-qnx-mac.md`).
- **`tracelogger` (System Analysis Toolkit)**: records kernel events in wide mode during each scenario (`target/scripts/capture.sh`, live slices in `target/scripts/live.sh`).
- **`libtraceparser`**: `target/exporter/kevin_export.c` uses `traceparser_init`, `traceparser_cs_range`, `traceparser_get_info` and `traceparser_sort` to decode every event class into JSON lines. It decodes:
  - thread states with priorities;
  - 64-bit kernel-call arguments;
  - the mutex `__owner` word;
  - the COMM message-passing events;
  - interrupts.
- **Neutrino message passing**: `armctl`'s `motor_server` and `safety_monitor` (`target/armctl/motor_server.c`, `safety_monitor.c`) use `MsgSend`, `MsgReceive`, `MsgReply` and `MsgSendPulse`. `--bug msg-deadlock` creates a send-to-send cycle; `--fixed` replaces it with a pulse. KEVIN's message-passing deadlock detector (`host/kevin/detectors/deadlock.py`) and IPC model (`host/kevin/model/ipc.py`) understand SEND- and REPLY-blocked states.
- **QNX scheduling and priority inheritance**: the inversion detector (`host/kevin/detectors/inversion.py`) knows that QNX mutexes inherit priority and semaphores don't. It reports healthy inheritance as info.
- **QNX 8.0 interrupt service threads**: interrupt-latency analysis learns which thread serves each IRQ from `INT_DELIVER` events.

**Where to look in the demo video:**
- **0:20**: the pipeline: `tracelogger`, then `kevin-export` with `libtraceparser`, then the host.
- **0:39**: a priority inversion found in a real QNX 8.0 trace.
- **1:20**: the QNX message-passing deadlock.
- **1:54**: `kevin diff` proving the fix.

## Link to your codelab (Best Codelab / Tutorial)

https://github.com/shambhvi2006/kevin-qnx/blob/main/docs/codelab.md

## Which AI tools have you leveraged while working on this project?

- **Claude Code (Claude Opus)**: my coding assistant for the Python host tool, the C target code, the tests and the docs. I directed the design, ran every capture on QNX 8.0 myself, and checked results against real traces.
- **Gemini (gemini-3.8-flash)**:
  - Inside the product, it rewrites finding explanations as an optional feature. A validator rejects any text that cites events or threads not in the evidence.
  - As the baseline in our "LLM alone vs KEVIN" benchmark (`eval/results/llm_baseline.md`).
- **faster-whisper** (open-source speech-to-text): lines up my recorded narration with the video script.

KEVIN's bug findings come from deterministic detectors, not from AI. Everything works offline without an API key.
