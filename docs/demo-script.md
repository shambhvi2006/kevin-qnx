# Demo script (3 minutes)

Everything below runs offline. `kevin demo` builds the synthetic story; the same scenarios captured on
real QNX 8.0 are in `traces/real/` (use them on screen: `kevin analyze traces/real/armctl-inversion ...`). Each line says what to show
and what to say.

## Generated version

`docs/video/setup.sh` once, then `out/tts/venv/bin/python docs/video/make_video.py`, builds a narrated
~3-minute version of this script into `out/video/kevin-demo.mp4`: animated split-screen scenes
(`docs/video/scenes.html`, rendered frame by frame in Chrome) beside real outputs from the real QNX 8.0
traces, with Kokoro-82M narration and captions. Needs Chrome and ffmpeg.

## Before recording

```bash
kevin demo --out out/demo --open        # every report below + an index page
kevin live --replay traces/armctl-inversion/trace.jsonl --speed 0.25 --web -c kevin.example.yaml
```

Use a large terminal font. Have `out/demo/index.html` and http://127.0.0.1:8765/ in browser tabs.

## 1. The problem (0:00–0:20)

- Show: System Profiler (or the raw `trace.jsonl`: 15,748 events in 0.5 s).
- Say: "A robot-arm controller on QNX misses its 1 ms deadline a few times a second. The trace has
  everything, but where do you even start?"

## 2. KEVIN finds it (0:20–1:10)

```bash
kevin analyze traces/armctl-inversion -c kevin.example.yaml
```

- Show: one HIGH priority inversion at the top, the missed deadline linked to it as its likely cause.
- Open `armctl-inversion.html`, click the finding: `control_loop` blocked on a semaphore (red),
  `telemetry` running (green), `logger` READY (amber) and starved. Click an `[#idx]` citation: the
  timeline jumps to that event.
- Say: "Detectors decide, the LLM only explains. Every sentence cites trace events, and a validator
  rejects anything that cites an event that isn't in the evidence." Point at the C fix snippet.

## 3. The microkernel bug (1:10–1:40)

- Open `armctl-msg-deadlock.html`, scroll to the IPC map: the cycle between `motor_server` and
  `safety_monitor` in red.
- Say: "This bug only exists on a microkernel: two servers MsgSend to each other and neither can
  reply. KEVIN understands QNX message passing: SEND-blocked, REPLY-blocked, who received what."

## 4. Try the fix, then prove it (1:40–2:20)

```bash
kevin whatif traces/real/armctl-inversion --set telemetry.prio=8 -c kevin.example.yaml
kevin diff traces/real/armctl-inversion traces/real/armctl-fixed -c kevin.example.yaml
kevin check traces/real/armctl-fixed -c kevin.example.yaml --fail-on high; echo $?
```

- Say: "Before rebuilding, the what-if simulator replays the recorded CPU demand with new priorities.
  It says it's a simulation, and checks first that an unchanged replay reproduces the bug. Lowering
  telemetry alone only cuts the inversion 8 → 2: sensor_reader preempts logger too. Priority tweaks
  move the problem; inheritance fixes it." Then the diff of the real traces after the real fix:
  worst response 8,141 us → 516 us, deadline misses 23 → 0, FIX VERIFIED. Then
  `kevin check` exits 0 and gives CI a JUnit file and a job summary.

## 5. Honest numbers (2:20–2:45)

- Show: the eval table on **17 real QNX 8.0 captures** (14/14 found, 0 false positives; the clean
  runs stay clean, and unpinned 4-CPU runs show no false inversion) and the robustness table (events dropped at
  random: precision stays 0.96 at 1% loss, because impossible state sequences become "unknown"
  instead of guesses). Then the LLM-alone vs KEVIN table: the raw LLM gets a 1,200-event excerpt
  centred on the bug; KEVIN gets the whole trace and cites only real events.
- Say: "The raw LLM guesses. KEVIN proves."

## 6. Live, multicore, and what's next (2:45–3:00)

- Show: the live page as findings pop up while the trace streams (`kevin live --target root@<ip>` on
  a real board), and the interrupt latency section of `zoo-irq.html`.
- Say: the codelab URL, then the roadmap: real-capture eval, VS Code panel, Raspberry Pi demo.
