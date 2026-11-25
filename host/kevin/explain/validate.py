"""Reject explanations that cite evidence or threads the finding doesn't contain (principle 2)."""

from __future__ import annotations

import re
from typing import Any

from ..findings import Finding

_CITE = re.compile(r"#(\d+)")
_THREADISH = re.compile(r"\b([A-Za-z_][\w.-]*/[A-Za-z_][\w.-]*)\b")
_ALLOWED_SLASH = {"us/ms", "send/reply"}


def _strings(obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            out |= _strings(v)
    elif isinstance(obj, list | tuple):
        for v in obj:
            out |= _strings(v)
    return out


def validate(f: Finding, text: str) -> list[str]:
    """Return a list of problems (empty == valid)."""
    problems = []
    ev = set(f.evidence)
    for m in _CITE.finditer(text):
        if int(m.group(1)) not in ev:
            problems.append(f"cites event #{m.group(1)} which is not in the finding's evidence")
    known = set(f.threads)
    for s in _strings(f.metrics):
        known.add(s)
        known.update(_THREADISH.findall(s))
    for m in _THREADISH.finditer(text):
        tok = m.group(1)
        if tok.lower() in _ALLOWED_SLASH:
            continue
        if tok not in known:
            problems.append(f"mentions thread '{tok}' which is not part of the finding")
    return problems
