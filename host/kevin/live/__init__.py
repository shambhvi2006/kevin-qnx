"""Live mode (CLAUDE.md §7 Tier 2): rolling-window detectors over a stream of KEVIN JSONL events.

Sources: ``ssh <target> /data/kevin/live.sh`` (tracelogger in back-to-back slices, each exported as it
finishes: libtraceparser can't read a pipe on QNX 8.0), stdin, or a recorded
.jsonl replayed at its original pace (for demos without a target). Every ``tick()`` rebuilds the model
from the last ``window_ms`` of trace time and runs the same deterministic detectors as `kevin analyze`.
A finding is announced the first time its (kind, threads) appears; later windows only update it.

Rolling-window caveat: state that began before the window (a lock taken earlier, a thread already
blocked) is invisible to that window, so live mode can miss what `kevin analyze` on the full capture
finds. It never invents evidence: every idx it cites is an event it received.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import IO, Any

from ..analysis import Analysis, analyze
from ..findings import Finding
from ..ingest.events import Event, event_from_dict
from ..ingest.jsonl import make_trace


@dataclass
class LiveFinding:
    finding: Finding
    first_seen_ns: int          # trace time of the tick that first raised it
    first_seen_wall: float
    last_seen_ns: int
    windows: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {**self.finding.to_dict(), "first_seen_ms": round(self.first_seen_ns / 1e6, 3),
                "last_seen_ms": round(self.last_seen_ns / 1e6, 3), "windows": self.windows}


@dataclass
class LiveSession:
    cfg: dict[str, Any]
    window_ms: float = 2000.0
    header: dict[str, Any] = field(default_factory=dict)
    events: deque[Event] = field(default_factory=deque)
    findings: dict[tuple[str, tuple[str, ...]], LiveFinding] = field(default_factory=dict)
    received: int = 0
    last: Analysis | None = None
    _next_idx: int = 0
    _idx_off: int = 0
    _new_slice: bool = False
    start_ns: int | None = None  # trace time of the first event received
    gaps: list[tuple[int, int]] = field(default_factory=list)  # unrecorded time between slices
    _last_t: int | None = None

    def feed_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        obj = json.loads(line)
        if obj.get("header"):
            names = {**self.header.get("names", {}), **obj.get("names", {})}
            self.header.update(obj)
            self.header["names"] = names
            if "exporter" in obj:
                self._new_slice = True  # live.sh: each slice starts with its own header and idx 0
            return
        self.feed(event_from_dict(obj, default_idx=self._next_idx))

    def feed(self, e: Event) -> None:
        if self._new_slice or e.idx + self._idx_off < self._next_idx:
            # a new slice numbers from 0 again: keep idx unique and increasing across slices
            self._idx_off = self._next_idx - e.idx
            self._new_slice = False
            if self._last_t is not None and e.t_ns > self._last_t:
                self.gaps.append((self._last_t, e.t_ns))  # nothing was recorded in between
        self._last_t = e.t_ns
        if self._idx_off:
            e = replace(e, idx=e.idx + self._idx_off)
        if self.start_ns is None:
            self.start_ns = e.t_ns
        self.events.append(e)
        self._next_idx = max(self._next_idx, e.idx + 1)
        self.received += 1

    @property
    def coverage(self) -> float:
        """Share of the streamed time that was actually recorded (slices leave gaps)."""
        if self.start_ns is None or self._last_t is None or self._last_t <= self.start_ns:
            return 1.0
        lost = sum(b - a for a, b in self.gaps)
        return 1.0 - lost / (self._last_t - self.start_ns)

    @property
    def now_ns(self) -> int:
        return self.events[-1].t_ns if self.events else 0

    def _trim(self) -> None:
        horizon = self.now_ns - int(self.window_ms * 1e6)
        while self.events and self.events[0].t_ns < horizon:
            self.events.popleft()

    def tick(self) -> list[LiveFinding]:
        """Analyse the current window; return findings seen for the first time."""
        self._trim()
        if not self.events:
            return []
        t0 = self.events[0].t_ns
        gaps = [g for g in self.gaps if g[1] > t0]
        trace = make_trace(list(self.events), {**self.header, "header": True, "gaps": gaps},
                           source="<live>")
        self.last = a = analyze(trace, self.cfg, offline=True)
        new = []
        now = self.now_ns
        for f in a.findings:
            key = f.group_key()
            lf = self.findings.get(key)
            if lf is None:
                lf = self.findings[key] = LiveFinding(f, now, time.time(), now)
                new.append(lf)
            else:
                if (f.sev_rank, f.score) >= (lf.finding.sev_rank, lf.finding.score):
                    lf.finding = f
                lf.last_seen_ns = now
                lf.windows += 1
        return new

    def snapshot(self, lanes_ms: float = 500.0) -> dict[str, Any]:
        """JSON for the live page: the last ``lanes_ms`` of thread states plus all findings so far."""
        out: dict[str, Any] = {"now_ms": round(self.now_ns / 1e6, 3), "received": self.received,
                               "window_ms": self.window_ms, "lanes_ms": lanes_ms, "lanes": [],
                               "synthetic": bool(self.header.get("synthetic"))}
        a = self.last
        if a is not None:
            t1 = a.trace.t_end
            t0 = max(a.trace.t_start, t1 - int(lanes_ms * 1e6))
            for th in a.model.timeline.threads():
                segs = [[round((iv.t0 - t0) / 1e6, 3), round((min(iv.t1, t1) - iv.t0) / 1e6, 3), iv.state]
                        for iv in a.model.timeline.between(th, t0, t1)]
                for s in segs:  # clip intervals that began before the lane window
                    if s[0] < 0:
                        s[1] += s[0]
                        s[0] = 0.0
                out["lanes"].append({"thread": a.model.label(th), "segs": segs})
        order = sorted(self.findings.values(), key=lambda lf: (-lf.finding.sev_rank, lf.first_seen_ns))
        out["findings"] = [lf.to_dict() for lf in order]
        return out


def replay_lines(f: IO[str], speed: float = 1.0) -> Iterator[str]:
    """Yield JSONL lines from a recorded trace at ``speed`` x real time (0 = as fast as possible)."""
    start_wall: float | None = None
    start_t = 0
    for line in f:
        if speed > 0 and '"t_ns"' in line:
            t_ns = json.loads(line)["t_ns"]
            if start_wall is None:
                start_wall, start_t = time.monotonic(), t_ns
            delay = (t_ns - start_t) / 1e9 / speed - (time.monotonic() - start_wall)
            if delay > 0:
                time.sleep(delay)
        yield line


def run(session: LiveSession, lines: Iterable[str], every_s: float = 0.5,
        on_new: Any = None, on_tick: Any = None) -> None:
    """Feed lines, ticking every ``every_s`` wall seconds (and once at the end of the stream).

    The interval stretches to twice the last tick's duration, and is counted from the end of that
    tick: on a busy real target a tick can take longer than ``every_s``, and timing from its start
    made every following line trigger another full analysis (seen on the first real live run)."""
    last, gap = time.monotonic(), every_s
    for line in lines:
        session.feed_line(line)
        if time.monotonic() - last >= gap:
            t0 = time.monotonic()
            _tick(session, on_new, on_tick)
            last = time.monotonic()
            gap = max(every_s, 2 * (last - t0))
    _tick(session, on_new, on_tick)


def _tick(session: LiveSession, on_new: Any, on_tick: Any) -> None:
    for lf in session.tick():
        if on_new:
            on_new(lf)
    if on_tick:
        on_tick(session)
