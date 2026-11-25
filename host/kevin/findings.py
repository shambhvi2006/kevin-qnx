"""The Finding type (CLAUDE.md §6). Only deterministic detectors create findings."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from typing import Any

SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3}

MAX_EVIDENCE = 16


@dataclass
class Finding:
    kind: str
    severity: str
    window: tuple[int, int]
    threads: list[str]
    evidence: list[int]
    metrics: dict[str, Any] = field(default_factory=dict)
    confidence: str = "observed"
    fix_hints: list[str] = field(default_factory=list)
    title: str = ""
    occurrences: int = 1
    score: float = 0.0  # detector-specific "how bad"; used to pick the worst occurrence
    explanation: str = ""
    explanation_source: str = ""
    occurrence_windows: list[tuple[int, int]] = field(default_factory=list)  # every merged occurrence

    def __post_init__(self) -> None:
        seen: list[int] = []
        for i in self.evidence:
            if i is not None and i not in seen:
                seen.append(i)
        self.evidence = seen[:MAX_EVIDENCE]

    @property
    def sev_rank(self) -> int:
        return SEVERITY_ORDER.get(self.severity, 0)

    def group_key(self) -> tuple[str, tuple[str, ...]]:
        return (self.kind, tuple(self.threads))

    def match_key(self) -> tuple[str, str]:
        """Stable across captures (thread labels, not pids): used by `kevin diff`."""
        return (self.kind, self.threads[0] if self.threads else "")

    def digest(self) -> str:
        payload = json.dumps(
            {"k": self.kind, "t": self.threads, "e": self.evidence, "m": self.metrics},
            sort_keys=True, default=str,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("score", None)
        d.pop("occurrence_windows", None)
        d["window"] = list(self.window)
        d["id"] = self.digest()
        return d


def merge_occurrences(findings: list[Finding]) -> list[Finding]:
    """Collapse repeated occurrences of the same bug into one finding (keeping the worst)."""
    groups: dict[tuple[str, tuple[str, ...]], list[Finding]] = {}
    for f in findings:
        groups.setdefault(f.group_key(), []).append(f)
    out = []
    for fs in groups.values():
        if len(fs) == 1:
            out.append(fs[0])
            continue
        worst = max(fs, key=lambda f: (f.sev_rank, f.score))
        n = sum(f.occurrences for f in fs)
        metrics = dict(worst.metrics)
        metrics["occurrences"] = n
        metrics["first_at_ms"] = round(min(f.window[0] for f in fs) / 1e6, 3)
        metrics["last_at_ms"] = round(max(f.window[0] for f in fs) / 1e6, 3)
        conf = "inferred" if any(f.confidence == "inferred" for f in fs) else "observed"
        wins = sorted(w for f in fs for w in (f.occurrence_windows or [f.window]))
        out.append(replace(worst, occurrences=n, metrics=metrics, confidence=conf, occurrence_windows=wins))
    return out


# Root causes are listed before the symptoms they produce (missed deadlines, jitter).
ROOT_CAUSE_KINDS = ("msg_deadlock", "deadlock", "priority_inversion", "slow_ipc", "starvation",
                    "irq_latency")


def sort_findings(findings: list[Finding]) -> list[Finding]:
    def key(f: Finding) -> tuple[int, int, float, int]:
        root = 0 if f.kind in ROOT_CAUSE_KINDS else 1
        return (-f.sev_rank, root, -f.score, f.window[0])

    return sorted(findings, key=key)


def correlate(findings: list[Finding]) -> None:
    """Link symptom findings to a root-cause finding on the same thread and overlapping window."""
    roots = [f for f in findings if f.kind in ROOT_CAUSE_KINDS]
    for s in findings:
        if s.kind not in ("missed_deadline", "jitter") or not s.threads:
            continue
        victim = s.threads[0]
        s_wins = s.occurrence_windows or [s.window]
        for r in roots:
            involved = set(r.threads) | set(r.metrics.get("blocked_dependents", []))
            if victim not in involved:
                continue
            r_wins = r.occurrence_windows or [r.window]
            # any occurrence of the symptom overlapping any occurrence of the root cause
            if any(a0 < b1 and b0 < a1 for a0, a1 in s_wins for b0, b1 in r_wins):
                s.metrics["likely_cause"] = r.title
                break
