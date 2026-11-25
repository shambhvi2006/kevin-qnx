"""LLM explanations (CLAUDE.md §4, §7, §12): the LLM only *explains* a finding the detectors proved.

It gets the finding plus the event dicts for ``finding.evidence`` (never the whole trace), must cite
``[#idx]`` from that evidence, and its text is validated before use. Responses are cached on disk by
``Finding.digest()`` so demos repeat exactly. Any problem -> the caller falls back to the template.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..findings import Finding

MODEL = "claude-opus-5-5"
MAX_TOKENS = 2048          # hard cap per explanation (includes the model's own reasoning)
MAX_CHARS = 2500           # longer replies are rejected
PROMPT_VERSION = 1         # bump when the prompt changes: old cache entries become misses
CACHE_DIR_ENV = "KEVIN_CACHE_DIR"
DEFAULT_CACHE_DIR = ".kevin-cache"

SYSTEM = """\
You explain real-time bugs found in QNX 8.0 kernel traces to an embedded engineer.
A deterministic detector has already proved the finding you are given; you only explain it.

Rules:
- Explain what happened, in plain English, in at most 6 sentences. No headings, no lists, no code.
- Cite trace events as [#idx], using only idx values from the evidence you are given. \
Cite at least one.
- Mention only threads that appear in the finding. Use the exact thread names given \
(e.g. armctl/control_loop).
- Use only numbers that appear in the finding or the evidence. Do not invent timings.
- Do not say whether the finding is real, do not rank it, and do not suggest a fix: \
the tool shows its own fix separately.
- If the finding's confidence is "inferred", say that part of the chain is inferred.
"""


class LLMError(Exception):
    """Any reason the LLM text cannot be used. The caller falls back to the template."""


class Provider(Protocol):
    model: str

    def complete(self, system: str, user: str) -> str: ...


EventLookup = Callable[[int], dict[str, Any] | None]


def evidence_excerpt(f: Finding, lookup: EventLookup | None) -> list[dict[str, Any]]:
    """The event dicts for ``f.evidence`` only (already capped at MAX_EVIDENCE by Finding)."""
    if lookup is None:
        return []
    out = []
    for i in f.evidence:
        d = lookup(i)
        if d is not None:
            out.append(d)
    return out


def build_prompt(f: Finding, excerpt: list[dict[str, Any]]) -> str:
    finding = {
        "kind": f.kind,
        "title": f.title,
        "severity": f.severity,
        "confidence": f.confidence,
        "window_ns": list(f.window),
        "threads": f.threads,
        "occurrences": f.occurrences,
        "metrics": f.metrics,
        "evidence_idx": f.evidence,
    }
    return (
        "Finding (JSON):\n"
        + json.dumps(finding, sort_keys=True, default=str)
        + "\n\nEvidence events (JSON, one per line):\n"
        + "\n".join(json.dumps(e, sort_keys=True, default=str) for e in excerpt)
        + "\n\nExplain this finding."
    )


def check_shape(f: Finding, text: str) -> list[str]:
    """Extra checks on top of validate(): the LLM must cite, stay short, and not write fixes."""
    problems = []
    if not text.strip():
        problems.append("empty explanation")
    if len(text) > MAX_CHARS:
        problems.append(f"explanation longer than {MAX_CHARS} chars")
    if "```" in text:
        problems.append("explanation contains a code block (fix snippets come from templates)")
    if f.evidence and "[#" not in text:
        problems.append("explanation cites no evidence events")
    return problems


# ---- cache -------------------------------------------------------------------------------------

def cache_dir() -> Path:
    return Path(os.environ.get(CACHE_DIR_ENV) or DEFAULT_CACHE_DIR)


class Cache:
    """One JSON file per finding digest. Entries from another model or prompt version are misses."""

    def __init__(self, root: Path | None = None):
        self.root = root if root is not None else cache_dir()

    def _path(self, digest: str) -> Path:
        return self.root / f"{digest}.json"

    def get(self, f: Finding, model: str) -> str | None:
        p = self._path(f.digest())
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if d.get("model") != model or d.get("prompt_version") != PROMPT_VERSION:
            return None
        text = d.get("text")
        return text if isinstance(text, str) else None

    def put(self, f: Finding, model: str, text: str) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._path(f.digest()).write_text(json.dumps(
                {"digest": f.digest(), "kind": f.kind, "model": model,
                 "prompt_version": PROMPT_VERSION, "text": text}, indent=2), encoding="utf-8")
        except OSError:
            pass  # a read-only cache never breaks analysis


# ---- Anthropic provider ------------------------------------------------------------------------

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def create_message(client: Any, **kwargs: Any) -> Any:
    """messages.create with the server-side refusal fallback; works on older SDKs too.

    Newer SDKs take ``betas`` / ``fallbacks`` on ``client.beta.messages``. An SDK that predates them
    raises TypeError on the unknown keyword: retry on ``client.messages`` and pass parameters it may not
    know (``output_config``) through ``extra_body``, which every SDK version forwards as-is.
    """
    try:
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
    except TypeError:
        extra = {k: kwargs.pop(k) for k in ("output_config",) if k in kwargs}
        return client.messages.create(**kwargs, **({"extra_body": extra} if extra else {}))


class AnthropicProvider:
    """Claude via the official SDK. Needs ``pip install -e '.[llm]'`` and ANTHROPIC_API_KEY."""

    def __init__(self, model: str = MODEL, max_tokens: int = MAX_TOKENS, timeout_s: float = 30.0):
        try:
            import anthropic
        except ImportError as exc:  # optional dependency
            raise LLMError("the 'anthropic' package is not installed (pip install -e '.[llm]')") from exc
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(timeout=timeout_s, max_retries=1)
        self.model = model
        self.max_tokens = max_tokens

    def complete(self, system: str, user: str) -> str:
        a = self._anthropic
        try:
            resp = create_message(
                self.client,
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                # Explaining a proved finding is a short, well-specified task: keep reasoning cheap.
                output_config={"effort": "low"},
            )
        except a.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except a.APIConnectionError as exc:
            raise LLMError(f"cannot reach the Anthropic API: {exc}") from exc
        if resp.stop_reason == "refusal":
            raise LLMError("the model declined to explain this finding")
        if resp.stop_reason == "max_tokens":
            raise LLMError("explanation hit the token cap")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise LLMError("empty response")
        return text


def default_provider() -> Provider | None:
    """The real provider, or None when no key is configured (offline templates then)."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    return AnthropicProvider()
