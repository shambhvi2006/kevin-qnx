"""Loader for the JSONL format written by target/exporter/kevin_export.c (schema: CLAUDE.md §6)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import IO, Any

from .events import Event, Trace, event_from_dict


def parse_lines(lines: Iterable[str], source: str = "") -> Trace:
    header: dict[str, Any] = {}
    events: list[Event] = []
    for lineno, line in enumerate(lines, start=1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{source or '<input>'}:{lineno}: invalid JSON: {exc}") from exc
        if obj.get("header"):
            names = {**header.get("names", {}), **obj.get("names", {})}
            header.update(obj)
            header["names"] = names
            continue
        events.append(event_from_dict(obj, default_idx=len(events)))
    return make_trace(events, header, source)


def make_trace(events: list[Event], header: dict[str, Any], source: str = "") -> Trace:
    events.sort(key=lambda e: (e.t_ns, e.idx))
    seen: set[int] = set()
    for e in events:
        if e.idx in seen:
            raise ValueError(f"duplicate event idx {e.idx} in {source or '<input>'}")
        seen.add(e.idx)
    meta = {k: v for k, v in header.items() if k not in ("header", "names", "ncpu")}
    return Trace(
        events=events,
        ncpu=int(header.get("ncpu", 1)),
        names={str(k): str(v) for k, v in header.get("names", {}).items()},
        meta=meta,
        source=source,
    )


def load_jsonl(path: str | Path) -> Trace:
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        return parse_lines(f, source=str(p))


def write_jsonl(trace: Trace, out: IO[str]) -> None:
    header = {"header": True, "ncpu": trace.ncpu, "names": trace.names, **trace.meta}
    out.write(json.dumps(header, separators=(",", ":")) + "\n")
    for e in trace.events:
        out.write(json.dumps(e.to_dict(), separators=(",", ":")) + "\n")
