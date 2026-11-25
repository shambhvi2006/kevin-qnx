"""Live mode: rolling-window detection over a stream (no target, no network)."""

from __future__ import annotations

import io
import json
import urllib.request

from kevin.config import load_config
from kevin.ingest import write_jsonl
from kevin.live import LiveSession, replay_lines, run
from kevin.live.server import StateBox, serve
from kevin.synth.scenarios import armctl

CFG = load_config(overrides={"threads": {"control_loop": {"period_ms": 1.0}}})


def _lines(trace) -> list[str]:
    buf = io.StringIO()
    write_jsonl(trace, buf)
    return buf.getvalue().splitlines()


def test_inversion_is_raised_once_from_the_stream():
    s = LiveSession(CFG, window_ms=200)
    new = []
    for i, line in enumerate(_lines(armctl("inversion"))):
        s.feed_line(line)
        if i % 3000 == 2999:
            new += s.tick()
    new += s.tick()
    kinds = [lf.finding.kind for lf in new]
    assert kinds.count("priority_inversion") == 1  # announced once, then only updated
    inv = s.findings[next(k for k in s.findings if k[0] == "priority_inversion")]
    assert inv.windows >= 2
    assert inv.first_seen_ns < s.now_ns  # raised before the stream ended


def test_window_is_bounded_and_evidence_is_real():
    trace = armctl("inversion")
    s = LiveSession(CFG, window_ms=100)
    for line in _lines(trace):
        s.feed_line(line)
    s.tick()
    assert s.events[-1].t_ns - s.events[0].t_ns <= 100e6
    assert s.received == len(trace.events)
    for lf in s.findings.values():
        assert all(trace.event(i) is not None for i in lf.finding.evidence)


def test_fixed_stream_raises_no_bugs():
    s = LiveSession(CFG, window_ms=200)
    for i, line in enumerate(replay_lines(io.StringIO("\n".join(_lines(armctl(None)))), speed=0)):
        s.feed_line(line)
        if i % 3000 == 2999:
            s.tick()
    s.tick()
    assert [lf for lf in s.findings.values() if lf.finding.severity != "info"] == []


def test_snapshot_and_web_state():
    s = LiveSession(CFG, window_ms=200)
    run(s, _lines(armctl("inversion")), every_s=10)
    snap = s.snapshot(lanes_ms=50)
    assert snap["lanes"] and snap["findings"] and snap["synthetic"]
    for lane in snap["lanes"]:
        for t0, dur, _state in lane["segs"]:
            assert t0 >= 0 and t0 + dur <= 50.001
    box = StateBox()
    box.set(snap)
    httpd = serve(box, port=0)
    try:
        port = httpd.server_address[1]
        got = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/state.json").read())
        assert got["received"] == s.received
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "<title>KEVIN live</title>" in page and "http" not in page.split("<script>")[1]
    finally:
        httpd.shutdown()
