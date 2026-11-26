# CLAUDE.md — KEVIN (Kernel EVent INterpreter)

> **System Profiler shows you everything. KEVIN tells you what's wrong.**

KEVIN is an AI-assisted debugger for QNX 8.0 real-time systems. It reads QNX kernel event traces (`.kev` files from `tracelogger`) and automatically finds real-time bugs: **priority inversions, deadlocks (including QNX message-passing deadlocks), missed deadlines/jitter, starvation and slow IPC**. It explains each bug in plain English, cites the exact trace events, shows it on a timeline, suggests a fix, and proves the fix worked with a before/after diff.

This file is the source of truth for scope, architecture and conventions. Read it fully before making changes.

---

## 0. Git rules (read first, follow always)

- **NEVER push.** No `git push`, ever, until the owner explicitly says the GitHub repo exists and asks you to push.
- **Never create a remote repo.** No `gh repo create`, no `git remote add`. The owner will create the GitHub repo herself and add the remote.
- **Local commits are fine and encouraged**: small, frequent, clear messages. Run `git init` locally if needed.
- Once the owner says "the repo is ready, you can push": confirm the remote with `git remote -v`, then push the current branch. Never force-push (`--force`), never rewrite published history, never push secrets.
- **Never commit** the QNX SDK, QNX licence keys or files, `.env`, API keys, or traces over 5 MB. Keep `.gitignore` up to date.

---

## 1. Hackathon context (do not lose sight of this)

- **Event:** QNX Global Hackathon 2026 (Devpost, qnx.devpost.com).
- **Deadline:** Dec 15 2026, 2:00 PM EST = **Dec 16, 00:30 IST**. Internal target: **submit by Dec 15, 8 PM IST**.
- **Primary category:** Developer Tooling & Host Tools ($4k winner / $2k runner-up). Also eligible for the Grand Prize ($10k), and the bonus prizes **Best use of QNX-specific Technologies**, **Best Codelab/Tutorial** (§11) and **Community Choice**.
- **Hard rules:** the project must run on or target QNX 8.0, and must be new or significantly updated during the hackathon period. KEVIN is a new build.
- **Judging:** technological implementation, design, potential impact, quality of idea.
- **Builder:** solo, on a Mac, with Claude Code, with other hackathons running in parallel. **The feature list (§7) is deliberately bigger than we can finish. Build in tier order, and keep `main` demo-ready at all times.** A polished Tier 1 beats a half-working Tier 3.

## 2. Background (so you reason correctly about QNX)

- QNX is a **microkernel RTOS**. The kernel (`procnto`) only does scheduling, message passing, interrupts and timers. Drivers, file systems and the network stack are ordinary user-space processes ("resource managers"), so a driver crash doesn't crash the system.
- **Synchronous message passing** is the core IPC. The client calls `MsgSend` and is **SEND-blocked** until the server calls `MsgReceive`, then **REPLY-blocked** until the server calls `MsgReply`. Pulses are the asynchronous alternative.
- **Strict priority scheduling**: priorities 0–255 with FIFO, round-robin and sporadic policies; the highest-priority READY thread always runs.
- **Priority inheritance:** QNX mutexes inherit priority by default; a server that receives a message runs at the client's priority. **Semaphores, condvars, mutexes set to `PTHREAD_PRIO_NONE`, and spin loops do not**, which is where real inversions happen. KEVIN must understand this: it reports *healthy* inheritance as info, not as a bug.
- Thread states that matter: `RUNNING, READY, MUTEX, SEM, CONDVAR, SEND, RECEIVE, REPLY, NANOSLEEP, INTR, JOIN, WAITPAGE, STOPPED`.

## 3. The problem we solve

QNX developers debug timing bugs with the Momentics System Profiler. It's powerful but manual: a few seconds of trace is hundreds of thousands of events, and you have to already know what pattern to look for. Timing bugs are also the hardest to reproduce, since they appear rarely and vanish when you add logging. KEVIN does the first pass automatically:

1. Rebuild every thread's state timeline from the raw kernel events.
2. Run **deterministic detectors** for known real-time failure patterns.
3. Use an LLM **only to explain** findings the detectors already proved, with every claim tied to event IDs.
4. **Prove fixes** by diffing before and after traces.

## 4. Core design principles (non-negotiable)

1. **Detectors decide, the LLM explains.** The LLM never creates, removes or re-ranks findings. A finding exists only if deterministic code produced it from trace evidence.
2. **Every claim cites evidence.** Findings carry event indices, timestamps, thread IDs and metrics. `explain/validate.py` rejects any explanation citing an event ID or thread that isn't in the finding's evidence; on rejection, fall back to the template.
3. **Works offline.** With no API key, KEVIN uses template explanations. The demo, the tests and the eval must all run with no network.
4. **Honest confidence.** When something is inferred rather than observed (e.g. a mutex owner reconstructed from earlier lock calls), mark it `confidence: inferred` and say so in the report.
5. **Host analysis is pure Python and runs on macOS.** QNX-specific decoding happens on the target (§5), because `traceprinter` runs only on QNX, Linux and Windows (not macOS) and checks for a licence.

## 5. Architecture

```
 QNX 8.0 target (QEMU VM or Raspberry Pi)                  Host (Mac)
┌─────────────────────────────────────────────┐      ┌───────────────────────────────────────┐
│ armctl demo system / bug zoo (C) ─┐         │      │ ingest/    JSONL (+ traceprinter text │
│                                   ▼         │      │            fallback, + live stream)   │
│ tracelogger ──► trace.kev  (or -f - stream) │      │ model/     timeline, waitgraph, ipc   │
│                      │                      │ scp/ │ detectors/ inversion, deadlock,       │
│ kevin-export (C, libtraceparser) ─► .jsonl ─┼─ssh─►│            msg-deadlock, deadline,    │
│ fallback: traceprinter ─► .txt              │      │            starvation, slow-ipc, irq  │
└─────────────────────────────────────────────┘      │ diff/      before/after comparison    │
                                                     │ check/     CI budgets + exit codes    │
                                                     │ explain/   LLM + templates + validator│
                                                     │ agent/     `kevin ask` tool-calling   │
                                                     │ sim/       what-if priority replay    │
                                                     │ report/    CLI, JSON, HTML, live UI   │
                                                     └───────────────────────────────────────┘
```

### 5.1 Target side (`target/`, C11, built with `qcc`)
- `scripts/capture.sh <scenario> <seconds>`: runs `tracelogger` (needs root) with the thread, kernel-call, interrupt and process/name event classes enabled while a scenario runs. Writes `<scenario>.kev`, then runs the exporter to make `<scenario>.jsonl`.
- `exporter/kevin_export.c`: links `-l traceparser`, walks the `.kev` file and writes one JSON object per event (schema §6), plus a header record. It also supports streaming from stdin, for live mode. **This is our showcase "QNX-specific technology" component.**
- **Fallback:** `traceprinter -f x.kev -o x.txt` on the target, parsed by `host/kevin/ingest/traceprinter_text.py`. Keep it working: it's our insurance.
- `armctl/`: the **realistic demo system** (§8.1).
- `zoo/`: minimal single-bug programs with ground-truth labels, used for eval (§8.2).

### 5.2 Host side (`host/kevin/`, Python ≥3.11)
- `ingest/`: the JSONL loader, the traceprinter text parser and the live-stream reader produce a list of `Event` dataclasses with stable `idx`.
- `model/timeline.py`: per-thread state intervals, priority over time and CPU assignment.
- `model/waitgraph.py`: time-varying wait-for graph. A thread blocked on a mutex points to the owner (observed or inferred); a SEND-blocked client points to the server; a REPLY-blocked client points to the server thread that received; JOIN points to the target thread.
- `model/ipc.py`: message transactions (send → receive → reply) with per-hop latencies; process-to-process communication graph.
- `detectors/`: pure functions `detect(model, config) -> list[Finding]`.
- `diff/`, `check/`, `explain/`, `agent/`, `sim/`, `report/`: see §7.

## 6. Event schema (JSONL)

```json
{"idx": 1042, "t_ns": 18234567, "cpu": 1, "cls": "THREAD", "ev": "THMUTEX",
 "pid": 4100, "tid": 3, "prio": 20, "args": {"sync": "0x7f..."}}
```
- `idx` is a stable integer in timestamp order. **All evidence references use `idx`.**
- Header line: `{"header": true, "ncpu": 2, "cycles_per_sec": ..., "names": {"4100": "armctl", "4100/3": "control_loop"}}`.
- Unknown events are kept as `"ev": "UNKNOWN_<n>"`. Never drop events silently.
- Finding shape:
```python
Finding(kind="priority_inversion", severity="high", window=(t0_ns, t1_ns),
        threads=["armctl/control_loop", ...], evidence=[1042, 1043, 1310],
        metrics={"blocked_us": 8400, "inverting_thread": "armctl/telemetry"},
        confidence="observed" | "inferred", fix_hints=["use PTHREAD_PRIO_INHERIT", ...])
```

## 7. Feature list by tier (build strictly in this order)

### Tier 0: core (must exist before anything else)
| Feature | Notes |
|---|---|
| Exporter + ingest + timeline + waitgraph | Includes the traceprinter fallback |
| **Priority inversion detector** | H blocked > `min_block_us` while a thread with prio between L and H is RUNNING and holder L is READY but not running. Report healthy inheritance as `info`. |
| **Lock deadlock detector** | Cycle in the wait-for graph lasting > `min_cycle_ms` |
| **Message-passing deadlock detector** | SEND/REPLY-blocked cycle across processes. **The QNX-specific showcase.** |
| **Missed deadline / jitter detector** | Wake-to-run latency or period deviation above threshold; period inferred or set in `kevin.yaml` |
| **Starvation detector** | READY > `max_ready_ms` without running |
| CLI + JSON report | `kevin analyze` |
| Offline template explanations | Always available |

### Tier 1: what wins (cheap, high impact)
| Feature | Notes |
|---|---|
| **`armctl` realistic demo system** | §8.1. Judges remember "the robot arm missed its deadline", not toy programs. |
| **Before/after diff: `kevin diff before.jsonl after.jsonl`** | Findings resolved / new / unchanged; per-thread worst-case latency, p99 jitter and blocked time, before vs after. Our demo's proven ending. |
| **HTML timeline report** | One self-contained file: swimlanes per thread coloured by state, findings highlighted, click a finding to zoom to its window, evidence events listed with `idx`. |
| **IPC map** | Process graph with edges weighted by message count and round-trip latency; the deadlock cycle drawn in red. Part of the HTML report. |
| **Slow-IPC detector** | Server reply latency above budget; names the slow server and the clients it stalls. |
| **CI mode: `kevin check`** | Reads budgets from `kevin.yaml` (e.g. `control_loop: {period_ms: 1, max_latency_ms: 1.2}`), and `--fail-on high` returns a non-zero exit code. Ship an example GitHub Actions workflow in `examples/ci/`. |
| **Eval harness + table** | §8.2: precision/recall across the zoo plus clean traces |
| **"LLM alone vs KEVIN" benchmark** | `eval/llm_baseline.py`: give a raw trace excerpt to an LLM and ask it to find the bug, then compare with KEVIN on the same traces (accuracy, hallucinated claims, cost). Results go in the README. Needs an API key; cache results to `eval/results/`. |
| **LLM explanations + validator** | Provider-pluggable, default Anthropic via `ANTHROPIC_API_KEY`; response cache keyed by finding hash |
| **Fix suggestions with code** | Per finding kind: a short C snippet of the fix (e.g. `pthread_mutexattr_setprotocol(&a, PTHREAD_PRIO_INHERIT)`, lock ordering, `TimerTimeout` on `MsgSend`, pulses instead of send-to-send). Templates first; the LLM may tailor them, but it can't change which fix kind is suggested. |

### Tier 2: wow factor (only if Tier 1 is done by ~Dec 10)
| Feature | Notes |
|---|---|
| **Live mode: `kevin live`** | Stream `tracelogger -f -` → exporter (stdin mode) → ssh → host. Rolling-window detectors raise findings within ~1 s. A tiny local web page (`report/live/`) shows lanes scrolling and findings popping up. |
| **`kevin ask "..."`** | Agent with tools over the event store (`threads()`, `states(thread, t0, t1)`, `findings()`, `ipc(src, dst)`, `events(idx_range)`). Answers must cite `idx`; the same validator applies. |
| **Interrupt latency analysis** | Interrupt entry → handler / IST thread running; histogram and worst case per IRQ. |
| **Per-CPU view** | Utilisation per core, thread migrations, idle gaps (QNX 8.0 is built for multicore). |

### Tier 3: stretch
| Feature | Notes |
|---|---|
| **What-if simulator: `kevin whatif --set telemetry.prio=12`** | Replay recorded CPU demand under a simple priority scheduler model and predict whether findings disappear. **Always labelled "simulation, approximate".** |
| **VS Code panel** | Shows KEVIN findings next to the official QNX Toolkit for VS Code; click to open the HTML timeline. |
| **Raspberry Pi hardware demo** | `armctl` drives an LED or servo through GPIO: visible stutter with the bug, smooth after the fix. Great for the video. |
| **Standalone `kev2json` release** | Publish the exporter as its own small open-source tool with docs. |

## 8. Demo system and bug zoo

### 8.1 `armctl`: the story system (`target/armctl/`)
A mini robot-arm controller with named threads (always use `pthread_setname_np`):
- `sensor_reader` (prio 30): reads a simulated encoder at 2 kHz and sends samples to `control_loop` via pulses.
- `control_loop` (prio 40, period 1 ms): computes the motor command; **this is the deadline that matters**.
- `motor_server` (prio 35): resource-manager-style server; `control_loop` does `MsgSend` to it.
- `telemetry` (prio 20): packs stats, sometimes CPU-heavy.
- `logger` (prio 10): writes logs while holding a shared lock.

Bugs are switched on with flags so the same binary gives before and after traces:
- `--bug inversion`: `logger` holds a **semaphore** that `control_loop` needs, while `telemetry` burns CPU.
- `--bug msg-deadlock`: `motor_server` sends to a `safety_monitor` process that sends back to `motor_server`.
- `--bug jitter`: a burst load above `control_loop`'s priority.
- `--bug slow-ipc`: `motor_server` does slow work before replying.
- `--fixed`: the same scenario with the fixes applied (inheritance mutex, pulses, timeouts, corrected priorities).

### 8.2 `zoo/`: ground truth for eval
One tiny program per bug (`inversion.c`, `inherit_ok.c`, `abba.c`, `msg_deadlock.c`, `jitter.c`, `starve.c`, `slow_ipc.c`) plus a few **clean** programs for false-positive testing. Each capture writes `labels.yaml` (bug kind, involved threads, approximate window). `eval/run_eval.py` prints the precision/recall table, which goes in the README and the video.

## 9. Repo layout

```
kevin/
├── CLAUDE.md
├── README.md                  # pitch, before/after GIF, eval + LLM-baseline tables, quickstart
├── kevin.example.yaml         # thresholds and budgets
├── target/
│   ├── Makefile               # qcc; aarch64le + x86_64 variants
│   ├── exporter/kevin_export.c
│   ├── armctl/*.c
│   ├── zoo/*.c
│   └── scripts/{capture.sh,live.sh}
├── host/
│   ├── pyproject.toml         # package "kevin", CLI entry point "kevin"
│   └── kevin/{ingest,model,detectors,diff,check,explain,agent,sim,report}/
├── traces/<scenario>/{trace.kev,trace.jsonl,labels.yaml}   # small samples only
├── eval/{run_eval.py,llm_baseline.py,results/}
├── examples/ci/kevin-check.yml
├── tests/                     # pytest; synthetic fixtures, no QNX needed
├── vscode/                    # Tier 3 only
└── docs/{codelab.md,architecture.md,demo-script.md}
```

## 10. Commands

```bash
# Host (Mac)
cd host && python -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"
pytest -q && ruff check .                              # must pass before every commit
kevin analyze traces/armctl-inversion/trace.jsonl      # terminal report
kevin analyze <trace> --html out.html --json out.json [--offline]
kevin diff traces/armctl-inversion/trace.jsonl traces/armctl-fixed/trace.jsonl --html diff.html
kevin check <trace> --config kevin.yaml --fail-on high # CI mode, exit code 1 on failure
kevin live --target root@<ip> --scenario armctl        # Tier 2
kevin ask <trace> "why was control_loop late at 3.2s?" # Tier 2
python eval/run_eval.py && python eval/llm_baseline.py

# Target build (QNX SDP 8.0 environment: Linux container on the Mac)
source ~/qnx800/qnxsdp-env.sh
make -C target
scp target/build/* root@<target>:/tmp/kevin/
ssh root@<target> /tmp/kevin/capture.sh armctl-inversion 5
scp root@<target>:/tmp/kevin/armctl-inversion.* traces/armctl-inversion/
```

## 11. Codelab (bonus prize)

`docs/codelab.md`: "Find and fix a priority inversion on QNX in 15 minutes". Steps: boot the QNX VM → build `armctl` → run `--bug inversion` and capture → `kevin analyze` → read the finding and the HTML timeline → apply the suggested fix (`--fixed` or the code change) → re-capture → `kevin diff` shows it resolved → add `kevin check` to CI. **Write it as features land, not at the end.** It must be followable by a stranger: exact commands and expected output.

## 12. Conventions for Claude Code

- **Don't guess QNX APIs, event names or utility flags.** Check the QNX 8.0 docs (qnx.com/developers/docs/8.0: Utilities Reference for `tracelogger`/`traceprinter`, C Library Reference for `traceparser*()`, System Analysis Toolkit guide, System Architecture guide). If you can't verify something, leave `// TODO(verify): ...` and add it to §14.
- **Host tests never need QNX.** Build events with the fixture DSL in `tests/fixtures.py` (e.g. `run("H", 0, 10); block("H", "MUTEX", 10, 90, sync="m1")`). Every detector needs a positive test, a negative test and an edge case. `diff` and `check` need tests too.
- Python: type hints, dataclasses, `ruff`, `pytest`. Detectors, diff and sim stay pure (no I/O, no LLM). Performance target: 1M events in < 10 s on a laptop.
- C: C11, check every return code, `-Wall -Wextra -Werror`, no allocation inside the export loop beyond fixed buffers, named threads everywhere.
- LLM calls get findings and small evidence excerpts only, never whole traces. Cap tokens and cache by finding hash so demos are repeatable.
- The HTML report must be a single self-contained file (inline JS/CSS, no CDN), so it works offline and as a CI artifact.
- Before starting a new tier, check that the previous tier's tests pass and the demo still runs end to end. Tell the owner if a tier is at risk, rather than silently cutting it.

## 13. Milestones (today = Nov 25 2026)

| # | Dates (IST) | Goal | Done when |
|---|---|---|---|
| 0 | Nov 26–28 | **Environment spike** | QNX licence + SDP 8.0 ready; target boots (QEMU or Pi); `tracelogger` + `traceprinter` work on `zoo/inversion`; §14 questions answered |
| 1 | Nov 29–Dec 3 | **Tier 0 core** | Exporter → JSONL; timeline + waitgraph; inversion, lock-deadlock and msg-deadlock detectors pass tests on real traces; CLI works offline |
| — | Dec 4 | Kiroween deadline: no KEVIN work | |
| 2 | Dec 5–8 | **Rest of Tier 0 + Tier 1 core** | Jitter + starvation; `armctl` with all bug flags; `kevin diff`; HTML timeline + IPC map; eval table |
| 3 | Dec 9–11 | **Tier 1 complete** | `kevin check` + CI example; slow-IPC; LLM explanations + validator; fix snippets; LLM-baseline benchmark |
| 4 | Dec 12–13 | **Tier 2 (as much as fits) + content** | Live mode / `kevin ask` / IRQ latency, in that order; README; codelab; demo video recorded |
| 5 | Dec 14–15 | **Buffer + submit** | Devpost page, video, codelab URL in the bonus field, repo public (owner pushes or approves the push). Submit by Dec 15, 8 PM IST |

**Cut order if behind:** Tier 3 → Tier 2 → LLM baseline → slow-IPC → CI example workflow → HTML (fall back to a terminal timeline). **Never cut:** inversion, msg-deadlock, `armctl`, `kevin diff`, eval table, codelab.

## 14. Open questions / verify on day 1

- [x] Is the QNX 8.0 kernel instrumented by default, or do we need an instrumented `procnto`? **mkqnximage images boot `procnto-smp-instr`; tracing works out of the box.**
- [x] Do thread-state events carry the thread's **priority**? **Yes, in wide mode (`-w`): words are `[pid, tid, prio, policy]`.**
- [x] Do `THMUTEX`/`THSEM` events, or the `SyncMutexLock`/`SyncSemWait` kernel-call events, carry the sync-object address? **The kernel-call entries do (64-bit: words 0+1). Uncontended `SyncSemWait`s are logged too, which tells locks from signalling semaphores.**
- [ ] Can `MsgSend`/`MsgReceive`/`MsgReply` events be matched into transactions (channel/connection IDs, rcvid)?
- [ ] Which interrupt events exist (entry/exit, IST handoff) for IRQ latency?
- [x] Does `tracelogger -f -` streaming work well enough for live mode over ssh? **tracelogger streams, but libtraceparser can't read a pipe ("Invalid argument"); live.sh records 1 s slices and exports each (gaps marked unknown).**
- [x] Is there a QNX 8.0 VM image that runs well on Apple Silicon? **Yes: `mkqnximage --type=qemu --arch=aarch64le` + `qemu-system-aarch64` under TCG (cortex-a57, GICv2). HVF doesn't boot it: QNX startup needs a GICv2 or GIC sysregs, Apple CPUs have neither. Note: on QEMU the timer tick coalesces sub-ms wakeups.**
- [ ] Devpost rules: AI-assisted code, demo-video length, the codelab submission field.
- [x] (partly) libtraceparser facts found on the target: header info (cycles/sec, ncpu) are decimal strings; kernel-call enter+exit share one callback, the code has bit 0x80 = exit and 0x200 = 64-bit args; INT class only registers over 0..0xffffffff and has only INT_DELIVER (no ISR entry/exit in 8.0); procnto idle threads (pid 1, prio 0) never log READY; THRUNNING is re-logged on re-dispatch. Still open below.
- [x] Message passing (real captures): the COMM class logs every message: SND_MESSAGE `[rcvid, server pid]` (client), REC_MESSAGE the same two words (server thread), REPLY_MESSAGE `[client tid, client pid]` (server). Coids carry `_NTO_SIDE_CHANNEL`; ConnectAttach entry has the server pid, its exit the coid. KEVIN's IPC model uses COMM first.
- [x] Mutex owner (real captures): the contending SyncMutexLock's 4th word is `__owner` = `((pid & 0x7fff) << 16) | tid`, bit 31 = waiters. Uncontended locks never reach the kernel.
- [ ] `kevin_export.c`: `traceparser_cs_range()` signature, `_TRACE_MAX_*_NUM` bounds, `traceparser_get_info()` keys (cycles/sec, ncpu), CONTROLTIME msb handling, `/dev/stdin` streaming.
- [ ] Kernel-call arg word offsets: `MsgSendv` coid, `MsgReceivev` exit (rcvid + client pid/tid), `MsgReplyv` rcvid, `ConnectAttach` pid/chid + coid on exit, `Sync*` sync address, and how to decode `sync->__owner` into `pid/tid` (exporter emits `owner_raw` for now; the host wants `owner`).
- [ ] PROCCREATE_NAME / thread-name event layouts; whether thread names set by `pthread_setname_np` appear in the trace.
- [ ] On SMP, is the `cpu` of a `THRUNNING` event the CPU the thread runs on? (The lost-event rules in `model/timeline.py` assume so.) Does tracelogger filtering (by pid/class) hide threads that preempt traced ones? (That would show up as "unknown" gaps.)
- [ ] Mac setup (`target/vm/qnx.sh`, docs/setup-qnx-mac.md): file names `mkqnximage --type=qemu --arch=aarch64le` writes, the QEMU machine/devices its virt startup expects, whether it boots under HVF (`-cpu host`) or needs TCG, where QSC on macOS stores the activated licence, and whether the image ships `tracelogger`.
- [ ] `tracelogger` flags used by `capture.sh` (`-w -s <secs> -f <file>`), `qcc -V` target names in the Makefile, traceprinter 8.0 text layout (fallback parser).

## 15. Demo script (3 min)

1. (20 s) "A robot arm controller on QNX misses its 1 ms deadline a few times a minute." Show System Profiler with 300k events: "where do you even start?"
2. (50 s) `kevin analyze`: one high-severity priority inversion. The HTML timeline shows `control_loop` blocked on a semaphore, `telemetry` hogging the CPU and `logger` ready but starved. The plain-English explanation cites event numbers, with a fix snippet.
3. (30 s) The message-passing deadlock in the IPC map, with the cycle in red. "This bug only exists on a microkernel. KEVIN understands QNX IPC."
4. (30 s) Apply the fix, re-capture, run `kevin diff`: resolved, worst-case latency 8.4 ms → 0.3 ms. Then `kevin check` passing in CI.
5. (25 s) The eval table plus "LLM alone vs KEVIN": the raw LLM guesses, KEVIN proves.
6. (25 s) Live mode or `kevin ask` if built; the codelab; the roadmap.
