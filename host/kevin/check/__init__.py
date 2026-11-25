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


_KINDS = ("priority_inversion", "deadlock", "msg_deadlock", "missed_deadline", "jitter",
          "starvation", "slow_ipc", "irq_latency")


def junit_xml(r: CheckResult, a: Analysis) -> str:
    """JUnit XML for CI test dashboards: one test case per detector, failures carry the findings."""
    from xml.sax.saxutils import escape, quoteattr

    cases = []
    for kind in _KINDS:
        fs = [f for f in r.failing if f.kind == kind]
        name = quoteattr(f"no {kind} at or above {r.threshold}")
        if not fs:
            cases.append(f'  <testcase classname="kevin.{kind}" name={name}/>')
            continue
        body = "\n\n".join(
            f"{f.title}\nthreads: {', '.join(f.threads)}\nevidence: "
            f"{' '.join('#' + str(i) for i in f.evidence)}\n{f.explanation}" for f in fs)
        cases.append(f'  <testcase classname="kevin.{kind}" name={name}>\n'
                     f'    <failure message={quoteattr(fs[0].title)} type="{fs[0].severity}">'
                     f"{escape(body)}</failure>\n  </testcase>")
    src = quoteattr(a.trace.source or "trace")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="kevin-check" tests="{len(cases)}" failures="{len({f.kind for f in r.failing})}" '
            f"file={src}>\n" + "\n".join(cases) + "\n</testsuite>\n")


def markdown_summary(r: CheckResult, a: Analysis) -> str:
    """A short Markdown report for CI job summaries (e.g. $GITHUB_STEP_SUMMARY)."""
    sm = a.summary()
    out = [f"### KEVIN real-time check: {'✅ PASS' if r.passed else '❌ FAIL'} (fail-on `{r.threshold}`)", "",
           f"`{sm['source']}`: {sm['events']:,} events, {sm['threads']} threads, {sm['duration_ms']} ms"
           + (" (synthetic trace)" if sm["synthetic"] else ""), ""]
    bugs = [f for f in a.findings if f.severity != "info"]
    if bugs:
        out += ["| severity | finding | evidence |", "|---|---|---|"]
        for f in bugs:
            mark = "❌ " if f in r.failing else ""
            out.append(f"| {mark}{f.severity} | {f.title.replace('|', '/')} | "
                       f"{' '.join('#' + str(i) for i in f.evidence[:6])} |")
    else:
        out.append("No real-time bugs found.")
    budgets = a.config.get("threads") or {}
    rows = []
    for name in budgets:
        st = next((s for lbl, s in a.stats.items() if lbl == name or lbl.split("/", 1)[-1] == name), None)
        if st:
            rows.append(f"| {name} | {st.get('worst_response_us')} | {st.get('p99_response_us')} | "
                        f"{st.get('deadline_misses')} |")
    if rows:
        out += ["", "| thread | worst response us | p99 response us | deadline misses |", "|---|---:|---:|---:|", *rows]
    return "\n".join(out) + "\n"
