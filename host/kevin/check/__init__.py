"""CI gate: `kevin check trace --config kevin.yaml --fail-on high` -> exit 1 on failure."""

from __future__ import annotations

from dataclasses import dataclass

from ..analysis import Analysis
from ..findings import SEVERITY_ORDER, Finding


@dataclass
class CheckResult:
    passed: bool
    failing: list[Finding]
    threshold: str

    @property
    def exit_code(self) -> int:
        return 0 if self.passed else 1


def check(a: Analysis, fail_on: str = "high") -> CheckResult:
    if fail_on not in SEVERITY_ORDER:
        raise ValueError(f"--fail-on must be one of {', '.join(SEVERITY_ORDER)}")
    limit = SEVERITY_ORDER[fail_on]
    failing = [f for f in a.findings if f.sev_rank >= limit and f.severity != "info"]
    return CheckResult(not failing, failing, fail_on)


def render_check(r: CheckResult, a: Analysis) -> str:
    lines = []
    budgets = a.config.get("threads") or {}
    for name, b in budgets.items():
        st = next((s for lbl, s in a.stats.items() if lbl == name or lbl.split("/", 1)[-1] == name), None)
        if st is None:
            lines.append(f"  ? {name}: not found in trace")
            continue
        extra = ", ".join(f"{k}={v}" for k, v in b.items())
        lines.append(f"  {name} ({extra}): worst response {st.get('worst_response_us')} us, "
                     f"worst wake latency {st.get('worst_latency_us')} us, "
                     f"misses {st.get('deadline_misses')}")
    head = "PASS" if r.passed else "FAIL"
    out = [f"kevin check: {head} (fail-on {r.threshold})"]
    if lines:
        out.append("budgets:")
        out.extend(lines)
    for f in r.failing:
        out.append(f"  ✗ [{f.severity}] {f.title}")
    return "\n".join(out) + "\n"
