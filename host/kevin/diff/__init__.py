"""Before/after comparison: prove a fix worked (CLAUDE.md §7 Tier 1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..analysis import Analysis
from ..findings import Finding

STAT_KEYS = [
    ("worst_response_us", "worst response (us)"),
    ("worst_latency_us", "worst wake latency (us)"),
    ("p99_latency_us", "p99 wake latency (us)"),
    ("blocked_us", "time blocked on others (us)"),
    ("deadline_misses", "deadline misses"),
]


@dataclass
class DiffResult:
    resolved: list[Finding] = field(default_factory=list)
    new: list[Finding] = field(default_factory=list)
    unchanged: list[tuple[Finding, Finding]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    other_threads: int = 0  # threads whose timing changed but that no finding names (not shown)

    @property
    def improved(self) -> bool:
        return bool(self.resolved) and not [f for f in self.new if f.severity != "info"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolved": [f.to_dict() for f in self.resolved],
            "new": [f.to_dict() for f in self.new],
            "unchanged": [{"before": b.to_dict(), "after": a.to_dict()} for b, a in self.unchanged],
            "threads": self.threads,
        }


def diff(before: Analysis, after: Analysis) -> DiffResult:
    def keyed(fs: list[Finding]) -> dict[tuple[str, str], Finding]:
        out: dict[tuple[str, str], Finding] = {}
        for f in fs:
            k = f.match_key()
            if k not in out or f.sev_rank > out[k].sev_rank:
                out[k] = f
        return out

    b, a = keyed(before.findings), keyed(after.findings)
    res = DiffResult()
    for k, f in b.items():
        if k in a:
            res.unchanged.append((f, a[k]))
        else:
            res.resolved.append(f)
    res.new = [f for k, f in a.items() if k not in b]

    for label in sorted(set(before.stats) | set(after.stats)):
        sb, sa = before.stats.get(label, {}), after.stats.get(label, {})
        row: dict[str, Any] = {"thread": label}
        interesting = False
        for key, _ in STAT_KEYS:
            vb, va = sb.get(key), sa.get(key)
            row[key] = {"before": vb, "after": va}
            if vb is not None or va is not None:
                interesting = interesting or (vb != va)
        if interesting:
            res.threads.append(row)
    # On a real system hundreds of OS threads change a little between two captures: show the
    # threads some finding (before or after) names; the rest are counted, and kept in --json.
    focus = {t for f in before.findings + after.findings for t in f.threads}
    if focus:
        keep = [r for r in res.threads if r["thread"] in focus]
        res.other_threads = len(res.threads) - len(keep)
        res.threads = keep
    return res


def render_diff(d: DiffResult, color: bool = False, simulated: bool = False) -> str:
    def c(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    out = [c("KEVIN what-if (predicted: baseline replay -> replay with changes)" if simulated
             else "KEVIN diff", "1;35"), ""]
    out.append(c(f"Resolved ({len(d.resolved)})", "32;1"))
    for f in d.resolved:
        out.append(f"  ✓ [{f.severity}] {f.title}")
    out.append(c(f"New ({len(d.new)})", "31;1" if d.new else "1"))
    for f in d.new:
        out.append(f"  ✗ [{f.severity}] {f.title}")
    out.append(c(f"Unchanged ({len(d.unchanged)})", "33;1" if d.unchanged else "1"))
    for fb, fa in d.unchanged:
        out.append(f"  = [{fa.severity}] {fa.title}  (occurrences {fb.occurrences} -> {fa.occurrences})")
    out.append("")
    out.append(c("Per-thread timing, before -> after", "1"))
    for row in d.threads:
        parts = []
        for key, name in STAT_KEYS:
            vb, va = row[key]["before"], row[key]["after"]
            if vb == va:
                continue
            arrow = ""
            if isinstance(vb, int | float) and isinstance(va, int | float) and vb != va:
                arrow = c(" ↓", "32") if va < vb else c(" ↑", "31")
            parts.append(f"{name}: {vb} -> {va}{arrow}")
        if parts:
            out.append(f"  {row['thread']}")
            for p in parts:
                out.append(f"      {p}")
    if d.other_threads:
        out.append(f"  ({d.other_threads} other threads changed a little; no finding names them)")
    out.append("")
    if simulated:
        verdict = ("PREDICTED TO FIX (simulation; re-capture on the target to verify)" if d.improved
                   else "No improvement predicted" if not d.resolved
                   else "Predicted: resolves some, but new findings appear")
    else:
        verdict = ("FIX VERIFIED: findings resolved, nothing new" if d.improved
                   else "No improvement proven" if not d.resolved else "Resolved some, but new findings appeared")
    out.append(c(verdict, "32;1" if d.improved else "33;1"))
    return "\n".join(out) + "\n"
