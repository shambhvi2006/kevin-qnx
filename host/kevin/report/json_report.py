from __future__ import annotations

import json
from typing import Any

from .. import __version__
from ..analysis import Analysis
from ..explain import fix_snippet


def analysis_dict(a: Analysis) -> dict[str, Any]:
    findings = []
    for f in a.findings:
        d = f.to_dict()
        d["fix_snippet"] = fix_snippet(f)
        findings.append(d)
    return {
        "kevin_version": __version__,
        "trace": a.summary(),
        "findings": findings,
        "thread_stats": a.stats,
        "cpus": a.cpus,
        "irqs": a.irqs,
    }


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)
