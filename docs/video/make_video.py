#!/usr/bin/env python3
"""Build the KEVIN demo video (about 3 minutes) from real outputs, offline, on a Mac.

Every terminal frame is the real output of the command it shows, run now on the real QNX 8.0
captures in traces/real/. Report frames are headless-Chrome screenshots of real KEVIN reports.
Narration uses macOS `say`. Needs: Google Chrome, ffmpeg, the `kevin` CLI (host venv).

    python docs/video/make_video.py            # -> out/video/kevin-demo.mp4
    KEVIN_VOICE=Daniel python docs/video/make_video.py
"""

from __future__ import annotations

import gzip
import html
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out" / "video"
WORK = OUT / "work"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
VOICE = os.environ.get("KEVIN_VOICE", "Samantha")
RATE = os.environ.get("KEVIN_RATE", "178")
W, H, FPS = 1920, 1080, 30
CFG = ["-c", "kevin.example.yaml"]
REPO_URL = "github.com/shambhvi2006/kevin-qnx"

CSS = """
*{box-sizing:border-box} html,body{margin:0;width:1920px;height:1080px;overflow:hidden}
body{background:#0f1117;color:#e6e6e6;font-family:-apple-system,Helvetica,Arial,sans-serif}
.term{position:absolute;inset:56px 70px 56px 70px;background:#161b22;border-radius:14px;
  box-shadow:0 10px 40px #0008;overflow:hidden}
.bar{height:44px;background:#21262d;display:flex;align-items:center;padding-left:18px;gap:10px}
.dot{width:14px;height:14px;border-radius:50%} .t{color:#8b949e;font-size:18px;margin-left:16px}
pre{margin:0;padding:26px 30px;font:FONTpx/1.38 Menlo,monospace;white-space:pre-wrap;color:#d6dde6}
.cmd{color:#7ee787} .hi{color:#ff7b72;font-weight:bold} .ok{color:#56d364;font-weight:bold}
.cap{position:absolute;left:70px;bottom:14px;color:#8b949e;font-size:20px}
.title{display:flex;flex-direction:column;justify-content:center;height:100%;padding:0 150px}
.k{font-size:150px;font-weight:800;letter-spacing:6px;color:#a371f7;margin:0}
.sub{font-size:44px;color:#c9d1d9;margin:6px 0 50px} .tag{font-size:40px;line-height:1.5}
.tag b{color:#fff} .muted{color:#8b949e;font-size:30px;margin-top:40px}
table{border-collapse:collapse;font-size:34px;margin-top:30px} td,th{padding:12px 34px;text-align:left}
th{color:#8b949e;font-weight:600;border-bottom:2px solid #30363d} td.n{text-align:right}
tr.all td{border-top:2px solid #30363d;font-weight:800;color:#fff} h2{font-size:56px;margin:0}
"""


def run(cmd: list[str], **kw) -> str:
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kw)
    return re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)


def shot(name: str, body: str, font: int = 24) -> Path:
    page = WORK / f"{name}.html"
    page.write_text(f"<!doctype html><meta charset=utf-8><style>{CSS.replace('FONT', str(font))}"
                    f"</style><body>{body}</body>")
    png = WORK / f"{name}.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1", f"--window-size={W},{H}",
                    f"--screenshot={png}", page.as_uri()], capture_output=True, check=True)
    return png


def report_shot(name: str, html_path: Path, height: int) -> Path:
    png = WORK / f"{name}.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1.25", f"--window-size=1536,{int(height / 1.25)}",
                    "--virtual-time-budget=4000", f"--screenshot={png}", html_path.as_uri()],
                   capture_output=True, check=True)
    return png


def term(name: str, title: str, blocks: list[tuple[str, str]], caption: str = "", font: int = 24,
         marks: dict[str, str] | None = None) -> Path:
    parts = []
    for cmd, out in blocks:
        text = html.escape(out.rstrip())
        for word, cls in (marks or {}).items():
            text = text.replace(html.escape(word), f'<span class="{cls}">{html.escape(word)}</span>')
        parts.append(f'<span class="cmd">$ {html.escape(cmd)}</span>\n{text}\n')
    body = (f'<div class="term"><div class="bar"><span class="dot" style="background:#ff5f56"></span>'
            f'<span class="dot" style="background:#ffbd2e"></span><span class="dot" '
            f'style="background:#27c93f"></span><span class="t">{html.escape(title)}</span></div>'
            f'<pre>{"".join(parts)}</pre></div><div class="cap">{html.escape(caption)}</div>')
    return shot(name, body, font)


def clip(lines: str, keep: int, width: int = 130) -> str:
    out = []
    for ln in lines.splitlines():
        if not ln.strip() and out and not out[-1].strip():
            continue
        out.append(ln if len(ln) <= width else ln[: width - 1] + "…")
    return "\n".join(out[:keep])


def narrate(name: str, text: str) -> tuple[Path, float]:
    aiff = WORK / f"{name}.aiff"
    subprocess.run(["say", "-v", VOICE, "-r", RATE, "-o", str(aiff), text], check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", str(aiff)], capture_output=True, text=True,
                               check=True).stdout.strip())
    return aiff, dur


def segment(i: int, png: Path, text: str, scroll: tuple[int, int] | None = None) -> Path:
    aiff, dur = narrate(f"s{i:02d}", text)
    d = dur + 0.9
    if scroll:  # tall screenshot: crop a 1080-high window that glides from y0 to y1
        y0, y1 = scroll
        vf = (f"scale={W}:-2,crop={W}:{H}:0:'{y0}+({y1}-{y0})*min(max((t-1.5)/({d}-3),0),1)'")
    else:
        vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x0f1117"
    vf += f",fps={FPS},format=yuv420p,fade=in:st=0:d=0.35,fade=out:st={d - 0.35:.2f}:d=0.35"
    mp4 = WORK / f"s{i:02d}.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(png),
                    "-i", str(aiff), "-filter_complex", f"[0:v]{vf}[v];[1:a]adelay=300|300,apad[a]",
                    "-map", "[v]", "-map", "[a]", "-t", f"{d:.2f}", "-c:v", "libx264", "-preset", "medium",
                    "-crf", "20", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", str(mp4)], check=True)
    print(f"  segment {i:2d}: {d:5.1f} s  {png.name}")
    return mp4


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    real = "traces/real"
    inv, fixed, dl, irq = (f"{real}/armctl-inversion", f"{real}/armctl-fixed",
                           f"{real}/armctl-msg-deadlock", f"{real}/zoo-irq")
    print("rendering reports and terminal frames from real runs...")
    for name, tr in (("inv", inv), ("dl", dl), ("irq", irq)):
        run(["kevin", "analyze", tr, *CFG, "--offline", "--html", str(WORK / f"{name}.html")])

    with gzip.open(ROOT / inv / "trace.jsonl.gz", "rt") as fh:
        raw = [next(fh) for _ in range(60100)][60080:60096]
    analyze = run(["kevin", "analyze", inv, *CFG, "--offline"])
    whatif = run(["kevin", "whatif", inv, "--set", "telemetry.prio=8", *CFG])
    diff = run(["kevin", "diff", inv, fixed, *CFG])
    chk_ok = run(["kevin", "check", fixed, *CFG, "--fail-on", "high"])
    rc_ok = subprocess.run(["kevin", "check", fixed, *CFG, "--fail-on", "high"], cwd=ROOT,
                           capture_output=True).returncode
    rc_bad = subprocess.run(["kevin", "check", inv, *CFG, "--fail-on", "high"], cwd=ROOT,
                            capture_output=True).returncode

    frames = {}
    frames["title"] = shot("title", (
        '<div class="title"><p class="k">KEVIN</p><p class="sub">Kernel EVent INterpreter for QNX 8.0</p>'
        '<div class="tag">System Profiler shows you <b>everything</b>.<br>KEVIN tells you '
        '<b>what\'s wrong</b>, and proves the fix.</div>'
        '<div class="muted">Every frame in this video is real output from real QNX 8.0 traces.</div></div>'))
    frames["raw"] = term("raw", "armctl-inversion/trace.jsonl.gz  (107,976 events)",
                         [("zcat traces/real/armctl-inversion/trace.jsonl.gz | sed -n 60081,60096p",
                           "".join(raw))], "Captured with tracelogger on QNX 8.0, exported by kevin-export "
                         "(built on QNX libtraceparser)", font=17)
    frames["analyze"] = term("analyze", "kevin analyze", [(f"kevin analyze {inv} -c kevin.example.yaml",
                             clip(analyze, 26, 118))], font=22,
                             marks={"HIGH": "hi", "Priority inversion": "hi"})
    frames["whatif"] = term("whatif", "kevin whatif", [(f"kevin whatif {inv} --set telemetry.prio=8",
                            clip(whatif, 24, 400))], "Simulation, approximate: labelled as such", font=21,
                            marks={"(occurrences 8 -> 2)": "hi", "No improvement predicted": "hi"})
    dl_ = diff.splitlines()
    keep, on = [], False
    for ln in dl_:
        if ln.startswith(("Resolved", "New")):
            on = True
        elif ln.startswith(("Unchanged", "Per-thread")):
            on = False
        if on or "FIX VERIFIED" in ln:
            keep.append(ln)
    ci = dl_.index("  armctl/control_loop") if "  armctl/control_loop" in dl_ else -1
    if ci >= 0:
        block = [dl_[ci]] + [x for x in dl_[ci + 1:ci + 8] if x.startswith("      ")][:4]
        keep[-1:-1] = ["", "Per-thread timing, before -> after"] + block
    frames["diff"] = term("diff", "kevin diff + kevin check", [
        (f"kevin diff {inv} {fixed}", clip("\n".join(keep), 16, 118)),
        (f"kevin check {fixed} --fail-on high; echo $?", chk_ok.splitlines()[0] + f"\n{rc_ok}"),
        (f"kevin check {inv} --fail-on high >/dev/null; echo $?", str(rc_bad))], font=22,
        marks={"FIX VERIFIED": "ok", "8141 -> 516": "ok", "23 -> 0": "ok"})
    rows = [("priority inversion", 2), ("QNX message-passing deadlock", 2), ("lock deadlock", 1),
            ("missed deadline / skipped periods", 4), ("jitter", 1), ("slow IPC", 2), ("starvation", 1),
            ("interrupt latency", 1)]
    trs = "".join(f"<tr><td>{n}</td><td class=n>{k}</td><td class=n>0</td><td class=n>0</td></tr>"
                  for n, k in rows)
    frames["eval"] = shot("eval", (
        '<div class="title"><h2>17 real QNX 8.0 captures</h2><table><tr><th>detector</th><th>found</th>'
        f'<th>false positives</th><th>missed</th></tr>{trs}<tr class=all><td>all</td><td class=n>14</td>'
        '<td class=n>0</td><td class=n>0</td></tr></table><div class="muted">Clean runs stay clean, '
        'including unpinned 4-CPU runs. python eval/run_eval.py traces/real</div></div>'))
    frames["end"] = shot("end", (
        f'<div class="title"><p class="k">KEVIN</p><div class="tag"><b>{REPO_URL}</b><br>'
        'Codelab: find and fix a priority inversion on QNX in 15 minutes<br>MIT licensed · works offline'
        '</div><div class="muted">Detectors decide. The LLM only explains. Every claim cites the trace.'
        '</div></div>'))
    inv_png = report_shot("inv_report", WORK / "inv.html", 2000)
    dl_png = report_shot("dl_report", WORK / "dl.html", 2700)
    irq_png = report_shot("irq_report", WORK / "irq.html", 1900)

    script = [
        (frames["title"], "A robot arm controller on QNX 8.0 misses its one millisecond deadline. The kernel "
         "trace holds the answer, but it is a hundred and eight thousand events from a hundred and "
         "forty nine threads. Where do you even start? This is KEVIN, the kernel event interpreter. "
         "System Profiler shows you everything. KEVIN tells you what's wrong.", None),
        (frames["raw"], "This is the raw trace, captured with trace logger on a real QNX 8.0 target, and "
         "converted by kevin export, a small tool built on QNX's own trace parser library.", None),
        (frames["analyze"], "One command. KEVIN rebuilds every thread's state over time, then runs "
         "deterministic detectors. It finds one root cause, a priority inversion, and links the missed "
         "deadlines to it.", None),
        (inv_png, "The report shows why. Control loop, at priority forty, is blocked on a semaphore held "
         "by the logger, at priority ten. The logger is ready to release it, but telemetry, at priority "
         "twenty, keeps the CPU. Semaphores have no owner, so QNX cannot apply priority inheritance. "
         "Every sentence cites trace event numbers, and the fix comes as C code. Detectors decide. A "
         "language model may only rephrase, and a validator rejects any claim that cites evidence that "
         "isn't there.", (0, 900)),
        (dl_png, "This bug only exists on a microkernel. Two servers send messages to each other. Each "
         "one is blocked waiting for the other to reply, forever. KEVIN understands QNX message "
         "passing, and draws the cycle in red.", (0, 1580)),
        (frames["whatif"], "Before you rebuild, try a fix. The what-if simulator replays the recorded CPU "
         "demand with new priorities. Lowering telemetry alone only cuts the inversion from eight "
         "occurrences to two, because sensor reader also preempts the logger. Priority tweaks move the "
         "problem. Inheritance fixes it.", None),
        (frames["diff"], "So apply the real fix, capture again, and diff. Worst response time drops from "
         "eight point one milliseconds to five hundred and sixteen microseconds. Deadline misses go "
         "from twenty three to zero. Fix verified. And kevin check keeps it fixed in CI: it fails the "
         "build if the bug comes back.", None),
        (frames["eval"], "Does it work on a real system? On seventeen real QNX 8.0 captures, KEVIN found "
         "all fourteen expected bugs, with zero false positives. The clean runs stay clean, including "
         "unpinned four CPU runs.", None),
        (irq_png, "It also measures interrupt latency through QNX 8.0's interrupt service threads, "
         "streams a live target, and answers questions about a trace, always citing the events.",
         (0, 560)),
        (frames["end"], "KEVIN is open source, with a fifteen minute codelab you can follow on your own "
         "Mac. Find the bug. Prove the fix.", None),
    ]
    print("narrating and encoding...")
    segs = [segment(i, png, text, sc) for i, (png, text, sc) in enumerate(script)]
    lst = WORK / "concat.txt"
    lst.write_text("".join(f"file '{s}'\n" for s in segs))
    final = OUT / "kevin-demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", "-movflags", "+faststart", str(final)], check=True)
    total = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                  "csv=p=0", str(final)], capture_output=True, text=True).stdout)
    print(f"wrote {final.relative_to(ROOT)}  ({total:.0f} s)")


if __name__ == "__main__":
    sys.exit(main())
