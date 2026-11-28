"""Gemini provider: request shape, response parsing, retries, and provider selection (no network)."""

import io
import json
import urllib.error

import pytest

from kevin.explain import llm as llm_mod
from kevin.explain.llm import (
    GeminiProvider,
    LLMError,
    default_provider,
    gemini_generate,
    provider_name,
)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _ok(text="Hello [#1].", finish="STOP", thought=True):
    parts = ([{"text": "secret reasoning", "thought": True}] if thought else []) + [{"text": text}]
    return {"candidates": [{"content": {"parts": parts}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4, "thoughtsTokenCount": 6},
            "modelVersion": "gemini-test"}


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    seen, replies = [], []

    def fake_urlopen(req, timeout):
        seen.append(req)
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return _Resp(json.dumps(r).encode())

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", fake_urlopen)
    return seen, replies


def test_request_puts_key_in_header_and_parses_answer(calls):
    seen, replies = calls
    replies.append(_ok())
    r = gemini_generate("sys", "user", model="m1", json_schema={"type": "object"})
    req = seen[0]
    assert "test-key-not-real" not in req.full_url and req.get_header("X-goog-api-key") == "test-key-not-real"
    body = json.loads(req.data)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert body["generationConfig"]["responseJsonSchema"] == {"type": "object"}
    assert r["text"] == "Hello [#1]."          # thought parts are dropped
    assert r["usage"] == {"input_tokens": 10, "output_tokens": 10} and r["model"] == "gemini-test"


def test_rate_limit_is_retried(calls):
    seen, replies = calls
    replies += [urllib.error.HTTPError("u", 429, "rate", {}, io.BytesIO(b"slow down")), _ok()]
    assert gemini_generate("s", "u")["text"] == "Hello [#1]." and len(seen) == 2


def test_hard_error_and_truncation_raise(calls):
    _, replies = calls
    replies.append(urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"bad request")))
    with pytest.raises(LLMError, match="400"):
        gemini_generate("s", "u")
    replies.append(_ok(finish="MAX_TOKENS"))
    with pytest.raises(LLMError, match="token cap"):
        GeminiProvider().complete("s", "u")


def test_provider_selection(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert provider_name() is None and default_provider() is None
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert provider_name() == "gemini" and isinstance(default_provider(), GeminiProvider)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    assert provider_name() == "anthropic"           # Anthropic first when both are set
    monkeypatch.setenv("KEVIN_LLM", "gemini")
    assert provider_name() == "gemini"
    monkeypatch.delenv("GEMINI_API_KEY")
    assert provider_name() is None                  # forced provider without its key -> offline
