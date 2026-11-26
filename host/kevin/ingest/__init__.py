from __future__ import annotations

import gzip
import sys
from pathlib import Path

from .events import Event, Trace
from .jsonl import load_jsonl, parse_lines, write_jsonl
from .traceprinter_text import load_traceprinter_text

__all__ = ["Event", "Trace", "load_trace", "load_jsonl", "parse_lines", "write_jsonl"]


def load_trace(path: str | Path) -> Trace:
    """Load a trace by extension: .jsonl/.json (exporter), .jsonl.gz (the same, compressed: real
    captures are kept that way), .txt (traceprinter), '-' (stdin JSONL)."""
    if str(path) == "-":
        return parse_lines(sys.stdin, source="<stdin>")
    p = Path(path)
    if p.is_dir():
        for name in ("trace.jsonl", "trace.jsonl.gz", "trace.txt"):
            if (p / name).exists():
                return load_trace(p / name)
        raise FileNotFoundError(f"no trace.jsonl, trace.jsonl.gz or trace.txt in {p}")
    if p.suffix == ".kev":
        raise ValueError(
            f"{p} is a raw .kev file. Convert it on the target first: "
            "kevin-export (JSONL) or `traceprinter -f x.kev -o x.txt`."
        )
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return parse_lines(fh, source=str(p))
    if p.suffix == ".txt":
        return load_traceprinter_text(p)
    return load_jsonl(p)
