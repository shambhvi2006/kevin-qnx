# Codelab: find and fix a priority inversion on QNX in 15 minutes

You will run a robot-arm controller on QNX 8.0 that misses its 1 ms deadline, let KEVIN find out
why, try a fix in a simulator, apply the real fix, prove it worked, and keep it fixed in CI.

Every output below is from a real run: QNX 8.0 (`procnto-smp-instr`) in QEMU on an Apple-Silicon
Mac, 4 emulated CPUs, the scenario pinned to cpu0. Your numbers will differ a little; the findings
won't.

## 0. What you need

* A Mac or Linux host with Python 3.11+.
* For steps 1–3: a QNX 8.0 target and the QNX SDP 8.0 (free for non-commercial use,
  [qnx.com/getqnx](https://www.qnx.com/getqnx)). On a Mac, [setup-qnx-mac.md](setup-qnx-mac.md)
  sets up both in about an hour with `target/vm/qnx.sh`: an x86_64 build container and a QEMU
  aarch64 target.
* No target? Skip to step 4. The repo ships the real captures these steps produce, in
  `traces/real/`.

## 1. Build and deploy the target programs

On a Mac with the setup above:

```bash
target/vm/qnx.sh build          # qcc in the container: kevin-export, armctl, the bug zoo
target/vm/qnx.sh run -h         # boot the QNX target headless (ssh on 127.0.0.1:2222)
target/vm/qnx.sh deploy         # copy them to /data/kevin on the target
```

On a Linux host with the SDP and any QNX 8.0 target:

```bash
source ~/qnx800/qnxsdp-env.sh && make -C target
scp target/build/aarch64le/* root@<target>:/data/kevin/
```

## 2. Capture the buggy run

```bash
target/vm/qnx.sh capture armctl-inversion 3
```

This runs `tracelogger` for 3 seconds while `armctl --bug inversion` runs (pinned to cpu0, like a
single-core controller), converts the `.kev` file with `kevin-export` on the target, and saves
`traces/real/armctl-inversion/trace.jsonl.gz`. Without `qnx.sh`:
`ssh root@<target> 'cd /dev/shmem && /data/kevin/capture.sh armctl-inversion 3'`, then copy
`armctl-inversion.jsonl` back.

## 3. Capture the fixed run

```bash
target/vm/qnx.sh capture armctl-fixed 3
```

`armctl --fixed` is the same program with the fix applied (step 6).

## 4. Install KEVIN on the host

```bash
cd host && python3 -m venv .venv && source .venv/bin/activate && pip install -e . && cd ..
```

## 5. Ask KEVIN what's wrong

```bash
kevin analyze traces/real/armctl-inversion -c kevin.example.yaml --html out/inversion.html
```

Expected:

```
trace: traces/real/armctl-inversion/trace.jsonl.gz  (107976 events, 149 threads in 27 processes, 3000.677 ms, 4 cpu)
3 finding(s): 2 high, 1 medium

[1] HIGH   Priority inversion: armctl/control_loop blocked 6.115 ms on SEM held by armctl/logger,
           which was preempted by armctl/telemetry
[2] HIGH   Missed deadline: armctl/control_loop took 8.141 ms (deadline 1.0 ms), 23/1874 activations late
```

108,000 kernel events from 149 threads, and KEVIN points at one cause. Open `out/inversion.html`:
the first finding is selected, the `control_loop` lane is red (blocked on the semaphore), `logger`
is amber (READY but not running) and `telemetry` is green (running). The ▼ markers are the evidence
events cited in the explanation; click one to jump to it.

Why: `logger` (priority 10) holds a **semaphore** that `control_loop` (priority 40) needs.
Semaphores have no owner, so QNX can't boost `logger`, and `telemetry` (priority 20) runs instead.
The missed deadline is linked to the inversion as its likely cause.

## 5b. Optional: try a fix before you rebuild

`kevin whatif` replays the recorded CPU demand with new priorities on a strict-priority scheduler
model (honouring each thread's recorded CPUs) and predicts which findings go away. It first checks
that an unchanged replay reproduces the recorded bug, and it always says it is a simulation.

```bash
kevin whatif traces/real/armctl-inversion --set telemetry.prio=8 -c kevin.example.yaml
```

Expected (abridged):

```
KEVIN what-if: SIMULATION, APPROXIMATE (replays recorded CPU demand on a 4-CPU strict-priority model)
replay fidelity: unchanged replay reproduces the recorded root causes / configured findings (...)
Unchanged (2)
  = [high] Priority inversion: armctl/control_loop blocked 2.153 ms on SEM held by armctl/logger,
           which was preempted by armctl/sensor_reader  (occurrences 8 -> 2)
No improvement predicted
```

Lowering `telemetry` is not enough: `sensor_reader` (priority 30) also preempts `logger` while it
holds the semaphore. Lower both and the simulator predicts the inversion goes, but
`sensor_reader` starts missing its own deadlines:

```bash
kevin whatif traces/real/armctl-inversion --set telemetry.prio=8 --set sensor_reader.prio=9 -c kevin.example.yaml
```

Priority tweaks move the problem around. The real fix removes the cause.

## 6. Apply the fix

KEVIN's fix snippet: use a `PTHREAD_PRIO_INHERIT` mutex and keep the critical section short. In
`target/armctl/armctl.c` that's the `--fixed` path in `log_append()` and `logger()`: `logger` copies
the buffer under the lock and writes outside it, and while it holds the mutex QNX raises it to
`control_loop`'s priority. You captured that build in step 3.

## 7. Prove it

```bash
kevin diff traces/real/armctl-inversion traces/real/armctl-fixed -c kevin.example.yaml --html out/diff.html
```

Expected:

```
Resolved (3)
  ✓ [high] Priority inversion: armctl/control_loop blocked 6.115 ms on SEM held by armctl/logger, ...
  ✓ [high] Missed deadline: armctl/control_loop took 8.141 ms (deadline 1.0 ms), 23/1874 activations late
  ✓ [medium] Wake-up jitter: armctl/sensor_reader waited 1.478 ms to run after waking (budget 1.202 ms)
New (0)
...
  armctl/control_loop
      worst response (us): 8141 -> 516 ↓
      deadline misses: 23 -> 0 ↓
FIX VERIFIED: findings resolved, nothing new
```

## 8. Keep it fixed in CI

```bash
kevin check traces/real/armctl-fixed -c kevin.example.yaml --fail-on high; echo $?   # 0
kevin check traces/real/armctl-inversion -c kevin.example.yaml --fail-on high; echo $?   # 1
```

For CI dashboards add `--junit kevin-junit.xml` (one test case per detector) and
`--summary "$GITHUB_STEP_SUMMARY"` (a Markdown table on the GitHub Actions run page). Copy
`examples/ci/kevin-check.yml` into `.github/workflows/`.

## 9. Extras

Watch it live: stream the target's kernel events into KEVIN while the bug happens (findings appear
within seconds; on an emulated CPU `kevin live` records about 1-second slices and says how much of
the time it saw):

```bash
target/vm/qnx.sh live -c kevin.example.yaml --hide-info -- 'sleep 8; on -C 0 ./zoo_inversion'
```

Ask a question. Answers cite event numbers; without `ANTHROPIC_API_KEY` you get the matching
findings:

```bash
kevin ask traces/real/armctl-inversion "why was control_loop late?" -c kevin.example.yaml
```

The other real captures in `traces/real/` cover a lock deadlock (`zoo-abba`), QNX message-passing
deadlocks (`zoo-msg-deadlock`, `armctl-msg-deadlock`), slow IPC, jitter, starvation, interrupt
latency (`zoo-irq`) and two unpinned 4-CPU runs. `python eval/run_eval.py traces/real` scores KEVIN
on all of them against their `labels.yaml`.

Everything as reports with an index page, from KEVIN's synthetic twin of this system (no QNX needed):

```bash
kevin demo --open
```
