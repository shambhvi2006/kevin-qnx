# Codelab: find and fix a priority inversion on QNX in 15 minutes

> Draft, written as features land. Steps 1–3 (target build and capture) still need a real QNX 8.0
> run to confirm the exact commands; steps 4–7 work today on the bundled traces.

You will run a robot-arm controller that misses its 1 ms deadline, let KEVIN find out why, apply the
fix, and prove the fix worked.

## 0. What you need

* A Mac or Linux host with Python 3.11+
* A QNX 8.0 target (QEMU VM or Raspberry Pi) with SSH, and the QNX SDP 8.0 to build (steps 1–3).
  On a Mac, [setup-qnx-mac.md](setup-qnx-mac.md) sets up both with `target/vm/qnx.sh`.
  No target yet? Skip to step 4: the repo ships traces for the same scenarios.

## 1. Build the target programs

```bash
source ~/qnx800/qnxsdp-env.sh
make -C target                 # or ARCH=x86_64 for an x86 VM
scp target/build/aarch64le/* root@<target>:/tmp/kevin/
```

## 2. Capture the buggy run

```bash
ssh root@<target> 'cd /tmp/kevin && ./capture.sh armctl-inversion 3'
scp root@<target>:/tmp/kevin/armctl-inversion.jsonl traces/armctl-inversion/trace.jsonl
```

## 3. Capture the fixed run

```bash
ssh root@<target> 'cd /tmp/kevin && ./capture.sh armctl-fixed 3'
scp root@<target>:/tmp/kevin/armctl-fixed.jsonl traces/armctl-fixed/trace.jsonl
```

## 4. Install KEVIN on the host

```bash
cd host && python3 -m venv .venv && source .venv/bin/activate && pip install -e . && cd ..
```

## 5. Ask KEVIN what's wrong

```bash
kevin analyze traces/armctl-inversion -c kevin.example.yaml --html out/inversion.html
```

Expected (top finding):

```
[1] HIGH   Priority inversion: armctl/control_loop blocked 6.651 ms on SEM held by armctl/logger,
           which was preempted by armctl/telemetry
```

Open `out/inversion.html`. The first finding is selected: the `control_loop` lane is red (blocked on
the semaphore), `logger` is amber (READY but not running) and `telemetry` is solid green (running).
The ▼ markers are the evidence events cited in the explanation.

Why: `logger` (prio 10) holds a **semaphore** that `control_loop` (prio 40) needs. Semaphores have
no owner, so QNX can't boost `logger`, and `telemetry` (prio 20) runs instead.

## 5b. Optional: try a fix before you rebuild

`kevin whatif` replays the recorded CPU demand under new priorities on a simple 1-CPU scheduler model
and predicts which findings would go away. It is a simulation and says so; step 7 is the proof.

```bash
kevin whatif traces/armctl-inversion --set telemetry.prio=8 -c kevin.example.yaml
```

Expected (abridged):

```
KEVIN what-if: SIMULATION, APPROXIMATE (replays recorded CPU demand on a 1-CPU strict-priority model)
changes: armctl/telemetry.prio=8
replay fidelity: unchanged replay reproduces the recorded findings (...)
Resolved (4)
  ✓ [high] Priority inversion: armctl/control_loop blocked 6.651 ms on SEM held by armctl/logger, ...
PREDICTED TO FIX (simulation; re-capture on the target to verify)
```

Lowering `telemetry` would hide this inversion, but any other thread between 10 and 40 could cause it
again. The real fix removes the cause.

## 6. Apply the fix

KEVIN's fix snippet: use a `PTHREAD_PRIO_INHERIT` mutex and keep the critical section short. In
`target/armctl/armctl.c` that's the `--fixed` path (`log_append()` and `logger()`). Rebuild and
capture `armctl-fixed` (step 3).

## 7. Prove it

```bash
kevin diff traces/armctl-inversion traces/armctl-fixed -c kevin.example.yaml --html out/diff.html
```

Expected:

```
Resolved (4)
  ✓ [high] Priority inversion: armctl/control_loop blocked 6.651 ms on SEM held by armctl/logger, ...
  ✓ [high] Missed deadline: armctl/control_loop took 8.006 ms (deadline 1.0 ms), 5/469 activations late
...
  armctl/control_loop
      worst response (us): 8005 -> 216 ↓
      deadline misses: 5 -> 0 ↓
FIX VERIFIED: findings resolved, nothing new
```

## 8. Keep it fixed in CI

```bash
kevin check traces/armctl-fixed -c kevin.example.yaml --fail-on high; echo $?   # 0
kevin check traces/armctl-inversion -c kevin.example.yaml --fail-on high; echo $?   # 1
```

For CI dashboards add `--junit kevin-junit.xml` (one test case per detector) and
`--summary "$GITHUB_STEP_SUMMARY"` (a Markdown table on the GitHub Actions run page).

Copy `examples/ci/kevin-check.yml` into `.github/workflows/`.

## 9. Extras

Everything in this codelab, as reports with an index page, in one command:

```bash
kevin demo --open
```

Ask a question (answers cite event numbers; without `ANTHROPIC_API_KEY` you get the matching findings):

```bash
kevin ask traces/armctl-inversion "why was control_loop late at 350 ms?" -c kevin.example.yaml
```

Watch findings appear as the trace streams (`--target root@<ip>` for a live QNX target; `--replay` for
a recorded file), with a live page at http://127.0.0.1:8765/:

```bash
kevin live --replay traces/armctl-inversion/trace.jsonl --speed 0.25 --web -c kevin.example.yaml
```

(The numbers above come from the bundled synthetic traces. Real captures will differ slightly.)
