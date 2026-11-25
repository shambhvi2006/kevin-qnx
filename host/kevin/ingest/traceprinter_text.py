"""Fallback parser for `traceprinter -f x.kev -o x.txt` output.

This is our insurance if the libtraceparser exporter can't be built. The text format below is
reconstructed from memory of traceprinter output and MUST be checked against a real capture:

    t:0x463ae3bd CPU:00 THREAD  :THRUNNING     pid:1 tid:1
    t:0x00002e3a CPU:00 KER_CALL:MSG_SENDV/11 coid:0x00000003 ...
    t:0x463ad541 CPU:01 PROCESS :PROCCREATE_NAME
                          ppid:0
                           pid:1
                          name:proc/boot/procnto-smp-instr

TODO(verify): exact traceprinter 8.0 line layout, continuation lines, header keys
(CYCLES_PER_SEC, NUM_CPUS), and how thread names are printed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .events import Event, canon_cls, canon_ev
from .jsonl import make_trace

_LINE = re.compile(
    r"^t:(?P<t>0x[0-9a-fA-F]+|\d+)\s+CPU:(?P<cpu>\d+)\s+(?P<cls>[A-Z_]+)\s*:\s*(?P<ev>\S+)\s*(?P<rest>.*)$"
)
_KV = re.compile(r"([A-Za-z_][\w]*):(\S+)")
_HDR = re.compile(r"^\s*([A-Z_]+)::\s*(.*)$")


def _num(v: str) -> int | str:
    try:
        return int(v, 0)
    except ValueError:
        return v


def parse_text(lines: Iterable[str], source: str = "") -> Any:
    header: dict[str, Any] = {"names": {}, "ingest": "traceprinter_text"}
    raw: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in lines:
        line = line.rstrip("\n")
        if not line.strip():
            continue
        m = _LINE.match(line)
        if m:
            cur = {
                "t": int(m["t"], 0),
                "cpu": int(m["cpu"]),
                "cls": m["cls"],
                "ev": m["ev"],
                "args": {k: _num(v) for k, v in _KV.findall(m["rest"])},
            }
            raw.append(cur)
            continue
        h = _HDR.match(line)
        if h:
            header.setdefault("tp_header", {})[h[1]] = h[2].strip()
            continue
        if cur is not None and line.startswith((" ", "\t")):
            cur["args"].update({k: _num(v) for k, v in _KV.findall(line)})

    tp = header.get("tp_header", {})
    cps = int(tp.get("CYCLES_PER_SEC", "0") or 0)
    ncpu = int(tp.get("NUM_CPUS", tp.get("TRACE_NUM_CPUS", "1")) or 1)
    header["ncpu"] = ncpu
    if not cps:
        header["time_units"] = "cycles (CYCLES_PER_SEC missing; treated as ns)"

    events: list[Event] = []
    running: dict[int, tuple[int, int]] = {}  # cpu -> (pid, tid) currently running
    hi = 0
    last_t = -1
    for i, r in enumerate(raw):
        t = r["t"] + hi
        if last_t >= 0 and t < last_t and last_t - t > 1 << 31:
            hi += 1 << 32  # 32-bit timestamp wrap
            t += 1 << 32
        last_t = t
        t_ns = t * 1_000_000_000 // cps if cps else t
        cls = canon_cls(r["cls"])
        args = dict(r["args"])
        pid = args.pop("pid", None)
        tid = args.pop("tid", None)
        prio = args.pop("priority", args.pop("prio", None))
        if cls == "PROCESS" and "name" in args and pid is not None:
            header["names"][str(pid)] = str(args["name"]).rsplit("/", 1)[-1]
        if r["ev"].upper() == "THNAME" and pid is not None and tid is not None and "name" in args:
            header["names"][f"{pid}/{tid}"] = str(args["name"])
        if pid is None or tid is None:
            pid, tid = running.get(r["cpu"], (0, 0))
        ev = canon_ev(cls, r["ev"])
        if cls == "THREAD" and ev == "THRUNNING":
            running[r["cpu"]] = (int(pid), int(tid))
        events.append(
            Event(idx=i, t_ns=t_ns, cpu=r["cpu"], cls=cls, ev=ev, pid=int(pid), tid=int(tid),
                  prio=int(prio) if isinstance(prio, int) else None, args=args)
        )
    return make_trace(events, header, source)


def load_traceprinter_text(path: str | Path) -> Any:
    p = Path(path)
    with p.open("r", encoding="utf-8", errors="replace") as f:
        return parse_text(f, source=str(p))
