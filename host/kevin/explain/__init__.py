"""Explanations: the LLM may only explain; templates are the always-valid fallback (CLAUDE.md §4)."""

from __future__ import annotations

import logging
import sys

from ..findings import Finding
from .fixes import fix_snippet
from .llm import SYSTEM as LLM_SYSTEM
from .llm import (
    Cache,
    EventLookup,
    LLMError,
    Provider,
    build_prompt,
    check_shape,
    default_provider,
    evidence_excerpt,
)
from .templates import template_explanation
from .validate import validate

__all__ = ["explain_findings", "fix_snippet", "template_explanation", "validate"]

log = logging.getLogger("kevin.explain")


def _template(f: Finding) -> None:
    text = template_explanation(f)
    problems = validate(f, text)
    if problems:  # should never happen for templates; keep the guard honest
        text = f"{f.title}. (explanation suppressed: {problems[0]})"
    f.explanation = text
    f.explanation_source = "template"


def _llm_text(f: Finding, provider: Provider, cache: Cache,
              lookup: EventLookup | None) -> tuple[str, str]:
    """Return (text, source) from the cache or the provider, or raise LLMError."""
    cached = cache.get(f, provider.model)
    if cached is not None:
        problems = validate(f, cached) + check_shape(f, cached)
        if not problems:
            return cached, "llm-cached"
        log.info("cached explanation for %s rejected: %s", f.digest(), problems[0])
    text = provider.complete(LLM_SYSTEM, build_prompt(f, evidence_excerpt(f, lookup)))
    problems = validate(f, text) + check_shape(f, text)
    if problems:
        raise LLMError(f"explanation rejected by validator: {problems[0]}")
    cache.put(f, provider.model, text)  # only validated text is ever cached
    return text, "llm"


def explain_findings(findings: list[Finding], offline: bool = True,
                     lookup: EventLookup | None = None,
                     provider: Provider | None = None,
                     cache: Cache | None = None) -> list[Finding]:
    """Attach an explanation to every finding, in place, without changing the list.

    Offline (or no ANTHROPIC_API_KEY) -> templates. Online -> the LLM explains each finding from
    its evidence excerpt (``lookup(idx)`` -> event dict); any rejection or API error for a finding
    falls back to its template. The LLM never adds, removes, reorders or re-fixes findings: it only
    writes ``explanation``/``explanation_source``.
    """
    if not offline and provider is None:
        try:
            provider = default_provider()
        except LLMError as exc:
            print(f"kevin: LLM explanations off ({exc}); using templates", file=sys.stderr)
            provider = None
    if offline or provider is None:
        for f in findings:
            _template(f)
        return findings

    cache = cache if cache is not None else Cache()
    for f in findings:
        try:
            f.explanation, f.explanation_source = _llm_text(f, provider, cache, lookup)
        except LLMError as exc:
            log.info("LLM explanation for %s fell back to template: %s", f.digest(), exc)
            _template(f)
        except Exception as exc:  # noqa: BLE001 - never let an explanation break analysis
            log.warning("unexpected LLM failure for %s: %r", f.digest(), exc)
            _template(f)
    return findings
