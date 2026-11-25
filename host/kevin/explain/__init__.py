"""Explanations: the LLM (Tier 1, not wired yet) may only explain; templates are the fallback."""

from __future__ import annotations

from ..findings import Finding
from .fixes import fix_snippet
from .templates import template_explanation
from .validate import validate

__all__ = ["explain_findings", "fix_snippet", "template_explanation", "validate"]


def explain_findings(findings: list[Finding], offline: bool = True) -> list[Finding]:
    """Attach an explanation to every finding. Offline -> templates (always valid by construction).

    TODO(tier1): LLM provider (Anthropic via ANTHROPIC_API_KEY) + cache keyed by finding digest;
    run `validate()` on its text and fall back to the template on any problem.
    """
    for f in findings:
        text = template_explanation(f)
        problems = validate(f, text)
        if problems:  # should never happen for templates; keep the guard honest
            text = f"{f.title}. (explanation suppressed: {problems[0]})"
        f.explanation = text
        f.explanation_source = "template"
    return findings
