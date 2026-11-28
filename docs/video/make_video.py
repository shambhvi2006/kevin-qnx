#!/usr/bin/env python3
"""Build the KEVIN demo video: animated split-screen scenes, real outputs, neural narration.

Every terminal in the video is the real output of the command it shows, run now on the real QNX 8.0
captures in traces/real/. Report panes are real KEVIN reports. Animations (docs/video/scenes.html)
explain each step; Chrome renders them frame by frame (via Playwright), so scrolling is smooth.
Narration: Kokoro-82M (Apache-2.0) when docs/video/setup.sh has installed it, else macOS `say`.

    docs/video/setup.sh                                   # once: venv + Kokoro model (about 350 MB)
    out/tts/venv/bin/python docs/video/make_video.py      # -> out/video/kevin-demo.mp4
    KEVIN_VOICE=am_michael ... make_video.py              # another Kokoro voice
"""

from __future__ import annotations

import gzip
import html
import json
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out" / "video"
WORK = OUT / "work"
MODELS = ROOT / "out" / "tts" / "models"
FPS = 30
SR = 24000
VOICE = os.environ.get("KEVIN_VOICE", "af_heart")
SPEED = float(os.environ.get("KEVIN_SPEED", "1.18"))
REPO = "github.com/shambhvi2006/kevin-qnx"
CFG = ["-c", "kevin.example.yaml"]
CHAPTERS = ["Problem", "Pipeline", "Find", "Explain", "Microkernel", "What-if", "Proof", "Results", "More"]
GAP = 0.32    # silence between narrated sentences
LEAD = 0.35   # silence before the first sentence of a scene

# scene, chapter index, narration (one caption per sentence group), extra seconds after the last cue
SCRIPT: list[tuple[str, int, list[str], float]] = [
    ("hook", 0, ["This robot arm controller runs on QNX 8, with a one millisecond deadline.",
                 "But every few seconds, it's late.",
                 "The kernel trace has the answer, buried in a hundred and eight thousand events.",
                 "Where do you even start?"], 0.6),
    ("logo", 0, ["Meet KEVIN, the Kernel Event Interpreter.", "System Profiler shows you everything.",
                 "KEVIN tells you what's wrong."], 0.5),
    ("pipeline", 1, ["On the target, tracelogger records every scheduling decision, kernel call and message.",
                     "Our exporter, built on QNX's trace parser library, turns it into JSON.",
                     "On your laptop, KEVIN rebuilds every thread's state.",
                     "Detectors find the bugs. An LLM only explains them, and a validator checks every claim."], 0.6),
    ("find", 2, ["One command.", "KEVIN finds a high-severity priority inversion, and links the missed deadlines to it.",
                 "Here's what happened. The logger, at priority ten, takes a semaphore.",
                 "Telemetry, at priority twenty, preempts it.",
                 "Then the control loop, at priority forty, needs the same semaphore, and blocks.",
                 "The logger never gets the CPU back, so the control loop waits six milliseconds.",
                 "Semaphores have no owner, so QNX can't apply priority inheritance."], 0.8),
    ("explain", 3, ["The report shows it on a timeline: blocked in red, running in green, waiting in amber.",
                    "Every sentence of the explanation cites real trace events.",
                    "If an LLM rewrites it, a validator rejects anything not in the evidence, and KEVIN falls back to its template.",
                    "And the fix comes as C code: a priority inheritance mutex."], 0.8),
    ("msg", 4, ["This next bug only exists on a microkernel.",
                "In QNX, message send is synchronous: the client blocks until the server replies.",
                "The motor server sends to the safety monitor, which sends back to the motor server.",
                "Now each waits for the other. Forever. And the control loop stalls behind them.",
                "KEVIN understands QNX messaging, and draws the cycle in red."], 0.8),
    ("whatif", 5, ["Before you rebuild, try a fix in simulation.",
                   "What if telemetry ran at priority eight? KEVIN replays the recorded CPU demand with the new priority.",
                   "The inversion drops from eight times to two, but the sensor reader still preempts the logger.",
                   "Priority tweaks move the problem around. Inheritance fixes it."], 0.8),
    ("proof", 6, ["So apply the real fix, capture a new trace, and diff the two.",
                  "Worst response time falls from eight point one milliseconds to half a millisecond.",
                  "Deadline misses: twenty-three, down to zero.",
                  "Fix verified. And kevin check fails your CI build if the bug ever comes back."], 3.6),
    ("results", 7, [], 0.8),   # filled in main(): depends on whether the LLM benchmark has run
    ("more", 8, ["It also measures interrupt latency on QNX 8's interrupt threads.",
                 "It watches a live target, and reports the bug as it happens.",
                 "And you can ask it questions. Every answer cites its events."], 1.2),
    ("outro", 8, ["KEVIN is open source, with a fifteen-minute codelab.", "Find the bug. Prove the fix."], 1.6),
]

SAY = [(r"\bQNX 8\b", "Q N X eight"), (r"\bQNX\b", "Q N X"), (r"\bLLM\b", "L L M"), (r"\bCI\b", "C I"),
       (r"\bJSON\b", "jason"), (r"\bKEVIN\b", "Kevin"), (r"kevin check", "Kevin check")]


def spoken(text: str) -> str:
    for a, b in SAY:
        text = re.sub(a, b, text)
    return text


def sh(cmd: list[str]) -> str:
    kevin = shutil.which("kevin") or str(ROOT / "host" / ".venv" / "bin" / "kevin")
    if cmd[0] == "kevin":
        cmd = [kevin, *cmd[1:]]
    elif cmd[0] == "python":
        cmd = [str(ROOT / "host" / ".venv" / "bin" / "python"), *cmd[1:]]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""})
    return re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr), r.returncode


# ---------------------------------------------------------------- data from real runs
def gather() -> dict:
    inv, fixed = "traces/real/armctl-inversion", "traces/real/armctl-fixed"
    print("running KEVIN on the real traces...")
    analyze, _ = sh(["kevin", "analyze", inv, *CFG, "--offline"])
    lines = analyze.splitlines()
    # show finding [1] in full and the header of [2]: what fits on screen
    cut = next((i + 2 for i, ln in enumerate(lines) if ln.startswith("[2]")), len(lines))
    fix = next((i for i, ln in enumerate(lines[:cut]) if ln.strip().startswith("How to fix")), None)
    two = next((i for i, ln in enumerate(lines) if ln.startswith("[2]")), None)
    if fix is not None and two is not None and fix < two:  # the C snippet is shown in the report scene
        lines = lines[:fix + 2] + ["           … plus a C fix snippet", ""] + lines[two:]
        cut = fix + 4 + 2
    lines = [ln for ln in lines if not ln.strip().startswith(
        ("window:", "threads:", "evidence:", "metrics:", "holder_found_by", "inverting_thread", "note:"))]
    cut = next((i + 2 for i, ln in enumerate(lines) if ln.startswith("[2]")), len(lines))
    whatif, _ = sh(["kevin", "whatif", inv, "--set", "telemetry.prio=8", *CFG])
    diff, _ = sh(["kevin", "diff", inv, fixed, *CFG])
    dl_ = diff.splitlines()
    keep, on = [], False
    for ln in dl_:
        if ln.startswith(("Resolved", "New")):
            on = True
        elif ln.startswith(("Unchanged", "Per-thread")):
            on = False
        if on:
            keep.append(ln)
    if "  armctl/control_loop" in dl_:
        ci = dl_.index("  armctl/control_loop")
        keep += ["", "Per-thread timing, before -> after", dl_[ci]] + [x for x in dl_[ci + 1:ci + 6] if x.startswith("      ")]
    keep += ["", next((ln for ln in dl_ if "FIX VERIFIED" in ln), "")]
    chk, rc_ok = sh(["kevin", "check", fixed, *CFG, "--fail-on", "high"])
    _, rc_bad = sh(["kevin", "check", inv, *CFG, "--fail-on", "high"])
    ask, _ = sh(["kevin", "ask", inv, "why was control_loop late?", *CFG, "--offline"])
    ask = "\n".join([ln for ln in ask.splitlines() if ln.strip() and not ln.startswith("[offline")][:2])
    with gzip.open(ROOT / inv / "trace.jsonl.gz", "rt") as fh:
        raw = [ln.rstrip() for i, ln in zip(range(60400), fh, strict=False) if i >= 60000]
    live = []
    for m in re.finditer(r"<text[^>]*>(.*?)</text>", (ROOT / "docs/img/terminal-live.svg").read_text()):
        live.append(html.unescape(re.sub(r"<[^>]+>", "", m.group(1))))
    ev, _ = sh(["python", "eval/run_eval.py", "traces/real", "--config", "kevin.example.yaml"])
    names = {"priority_inversion": "priority inversion", "msg_deadlock": "QNX message-passing deadlock",
             "deadlock": "lock deadlock", "missed_deadline": "missed deadline / skipped periods",
             "jitter": "jitter", "slow_ipc": "slow IPC", "starvation": "starvation", "irq_latency": "interrupt latency"}
    rows = []
    for k, label in names.items():
        m = re.search(rf"^\| {k} \| (\d+) \| (\d+) \| (\d+) \|", ev, re.M)
        if m:
            rows.append([label, int(m.group(1)), int(m.group(2)), int(m.group(3))])
    return {"analyze": "\n".join(lines[:cut]).rstrip(), "whatif": whatif.rstrip(), "diff": "\n".join(keep),
            "check_ok": chk.splitlines()[0] + f"\n{rc_ok}", "rc_bad": rc_bad, "ask": ask, "raw": raw,
            "live": "\n".join(live[1:]), "eval": rows, "repo": REPO, "llm": llm_results()}


def llm_results() -> dict | None:
    """Totals from the cached Gemini/Claude baseline run, if one exists."""
    for path in (ROOT / "eval/results/llm_baseline.md", ROOT / "out/llm_baseline_gemini.md"):
        if not path.exists():
            continue
        txt = path.read_text()
        head = re.search(r"## LLM alone \(([^,]+),", txt)
        llm = re.search(r"\*\*LLM \((\d+)/(\d+) run\)\*\*: precision ([\d.n/a]+), recall ([\d.n/a]+), "
                        r"hallucinated claims (\d+)", txt)
        if not (head and llm) or llm.group(1) == "0":
            continue
        tp = fp = fn = ktp = 0
        # zoo-irq is left out: the LLM's bug list has no interrupt-latency kind (see the note in the file)
        for m in re.finditer(r"^\| ([^|]+) \| (\d+)/(\d+)/(\d+) \| \d+ \| (\d+)/(\d+)/(\d+) \|", txt, re.M):
            if "irq" in m.group(1):
                continue
            k_tp, _, _, l_tp, l_fp, l_fn = (int(m.group(i)) for i in range(2, 8))
            ktp, tp, fp, fn = ktp + k_tp, tp + l_tp, fp + l_fp, fn + l_fn
        model = head.group(1)
        short = "Gemini" if "gemini" in model else "Claude" if "claude" in model else model
        return {"model": model, "short": short, "tp": tp, "fp": fp, "expected": tp + fn, "kevin_tp": ktp,
                "halluc": int(llm.group(5))}
    return None


# ---------------------------------------------------------------- report screenshots
def shots(page) -> dict:
    out = {}
    specs = {"inv": ("traces/real/armctl-inversion", {"tl": "#tlwrap", "expl": "#detail .expl",
                                                      "ev": "#detail .grid2", "fix": "#detail pre"}),
             "dl": ("traces/real/armctl-msg-deadlock", {"title": "#detail h3", "ipc": "svg.ipcmap"}),
             "irq": ("traces/real/zoo-irq", {"tl": "#tlwrap", "title": "#detail h3"})}
    for name, (trace, sel) in specs.items():
        rep = WORK / f"{name}.html"
        sh(["kevin", "analyze", trace, *CFG, "--offline", "--html", str(rep)])
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(rep.as_uri())
        page.wait_for_timeout(800)
        boxes = {}
        for k, s in sel.items():
            b = page.eval_on_selector(s, "e => {const r = e.getBoundingClientRect();"
                                         " return [r.x + scrollX, r.y + scrollY, r.width, r.height]}")
            boxes[k] = [round(v * 1.5) for v in b]
        height = min(3400, page.evaluate("document.documentElement.scrollHeight"))
        png = WORK / f"shot_{name}.png"
        page.screenshot(path=str(png), clip={"x": 0, "y": 0, "width": 1280, "height": height}, full_page=True)
        out[name] = {"src": png.name, "w": 1920, "h": round(height * 1.5), "boxes": boxes}
    return out


# ---------------------------------------------------------------- narration
class Voice:
    def __init__(self) -> None:
        self.k = None
        try:
            from kokoro_onnx import Kokoro
            self.k = Kokoro(str(MODELS / "kokoro-v1.0.onnx"), str(MODELS / "voices-v1.0.bin"))
            print(f"narration: Kokoro-82M, voice {VOICE}")
        except Exception as exc:  # noqa: BLE001 - any problem -> macOS say
            print(f"narration: macOS say (Kokoro unavailable: {exc})")

    def __call__(self, text: str, path: Path) -> list[float]:
        import numpy as np
        if self.k is not None:
            samples, sr = self.k.create(spoken(text), voice=VOICE, speed=SPEED, lang="en-us")
            if sr != SR:
                raise RuntimeError(f"unexpected sample rate {sr}")
            return list(np.asarray(samples, dtype=np.float32))
        aiff = path.with_suffix(".aiff")
        subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), spoken(text)], check=True)
        wav = path.with_suffix(".tmp.wav")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-ar", str(SR), "-ac", "1",
                        "-f", "f32le", str(wav)], check=True)
        return list(np.frombuffer(wav.read_bytes(), dtype=np.float32))


def write_wav(path: Path, samples) -> None:
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


# ---------------------------------------------------------------- main
def main() -> int:
    from playwright.sync_api import sync_playwright

    WORK.mkdir(parents=True, exist_ok=True)
    data = gather()
    L = data["llm"]
    res = [i for i, s in enumerate(SCRIPT) if s[0] == "results"][0]
    cues = ["Does it work on real systems? We captured seventeen real traces on QNX 8.",
            "KEVIN found all fourteen bugs, with zero false positives."]
    if L:
        cues += [f"We also gave {L['short']} the raw trace around each bug.",
                 f"It found {L['tp']} of the {L['expected']} bugs, and raised {L['fp']} false alarms. "
                 f"KEVIN found all {L['kevin_tp']}, with none.",
                 "LLMs are great at explaining. KEVIN does the proving."]
    SCRIPT[res] = ("results", 7, cues, 1.0)

    voice = Voice()
    print("narrating...")
    audio, plan, total = [], [], 0.0
    for si, (name, chap, lines, tail) in enumerate(SCRIPT):
        buf, t, cs = [0.0] * int(LEAD * SR), LEAD, []
        for ci, text in enumerate(lines):
            s = voice(text, WORK / f"v{si:02d}_{ci}")
            cs.append({"t": round(t, 3), "text": text})
            buf += s + [0.0] * int(GAP * SR)
            t += len(s) / SR + GAP
        dur = t + tail
        nframes = int(round(dur * FPS))
        buf = (buf + [0.0] * (int(nframes / FPS * SR) - len(buf)))[: int(nframes / FPS * SR)]
        audio += buf
        plan.append((name, chap, cs, nframes, total))
        total += nframes / FPS
        print(f"  {name:9s} {nframes / FPS:5.1f} s")
    write_wav(WORK / "narration.wav", audio)
    print(f"total {total:.1f} s")

    page_src = (Path(__file__).parent / "scenes.html").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", args=["--force-color-profile=srgb"])
        page = browser.new_page(device_scale_factor=1.5)
        data["shots"] = shots(page)
        page.close()
        scene_file = WORK / "scenes.html"
        scene_file.write_text(page_src.replace("<body>", "<body><script>window.DATA=" + json.dumps(data)
                                               + "</script>", 1))
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page.goto(scene_file.as_uri())
        page.wait_for_timeout(500)
        video = WORK / "video.mp4"
        stills = bool(os.environ.get("KEVIN_STILLS"))
        ff = None if stills else subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", str(FPS),
                               "-c:v", "mjpeg", "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                               "-pix_fmt", "yuv420p", str(video)], stdin=subprocess.PIPE)
        only = os.environ.get("KEVIN_ONLY")  # render one scene (others black) for quick checks
        print("rendering frames...")
        for name, chap, cs, nframes, start in plan:
            page.evaluate("([n,c,d,ch,chs,g,tot]) => setup(n,c,d,ch,chs,g,tot)",
                          [name, cs, nframes / FPS, chap, CHAPTERS, start, total])
            page.wait_for_timeout(250)  # images decode
            if os.environ.get("KEVIN_STILLS"):  # review mode: a few stills per scene, no video
                for j, tt in enumerate([c["t"] + 1.8 for c in cs] + [nframes / FPS - .1]):
                    page.evaluate(f"frame({min(tt, nframes / FPS - .1)})")
                    page.screenshot(path=str(WORK / f"still_{name}_{j}.png"))
                continue
            for f in range(nframes):
                if only and name != only:
                    ff.stdin.write(BLACK)
                    continue
                page.evaluate(f"frame({f / FPS})")
                ff.stdin.write(page.screenshot(type="jpeg", quality=92))
            print(f"  {name} done")
        if ff is not None:
            ff.stdin.close()
            ff.wait()
        browser.close()
    if os.environ.get("KEVIN_STILLS"):
        print("stills written to out/video/work/still_*.png")
        return 0
    final = OUT / "kevin-demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(WORK / "narration.wav"),
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
                    str(final)], check=True)
    (WORK / "plan.json").write_text(json.dumps([{"scene": p[0], "start": p[4], "frames": p[3]} for p in plan],
                                               indent=1))
    print(f"wrote {final.relative_to(ROOT)} ({total:.0f} s)")
    return 0


BLACK = b""  # set at startup: a black 1920x1080 JPEG for scenes skipped by KEVIN_ONLY


def _black() -> bytes:
    p = WORK / "black.jpg"
    if not p.exists():
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1920x1080",
                        "-frames:v", "1", str(p)], check=True)
    return p.read_bytes()


if __name__ == "__main__":
    WORK.mkdir(parents=True, exist_ok=True)
    BLACK = _black()
    sys.exit(main())
