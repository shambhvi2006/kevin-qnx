"""Tests never reach a real LLM: keys from the developer's shell must not leak into them."""

import pytest


@pytest.fixture(autouse=True)
def _no_llm_keys(monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "KEVIN_LLM", "KEVIN_GEMINI_MODEL"):
        monkeypatch.delenv(var, raising=False)
