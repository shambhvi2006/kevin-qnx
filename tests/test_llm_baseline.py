"""eval/llm_baseline.py scoring and caching, with canned LLM answers (no network)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from kevin.analysis import analyze
from kevin.config import load_config
from kevin.synth.scenarios import SCENARIOS

_spec = importlib.util.spec_from_file_location(
    "llm_baseline", Path(__file__).parents[1] / "eval" / "llm_baseline.py")
lb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lb)

LABELS = SCENARIOS["zoo-inversion"][1]


@pytest.fixture(scope="module")
def inv():
    return analyze(SCENARIOS["zoo-inversion"][0](), load_config())


def test_excerpt_is_bounded_and_contains_the_evidence(inv):
    lines, shown = lb.excerpt(inv, LABELS, 200)
    assert len(lines) <= 200 and len(shown) == len(lines)
    f = next(f for f in inv.findings if f.kind == "priority_inversion")
    assert f.evidence[0] in shown
    assert lines[0].startswith("#")


def test_kevin_scores_perfectly_without_hallucinations(inv):
    assert lb.kevin_score(inv, LABELS) == {"tp": 1, "fp": 0, "fn": 0, "hallucinated": 0}


def test_llm_scoring_counts_hallucinations(inv):
    known = {inv.trace.thread_label(th) for th in inv.model.timeline.threads()}
    _, shown = lb.excerpt(inv, LABELS, 200)
    good = {"kind": "priority_inversion", "threads": ["zoo_inv/high", "zoo_inv/low", "zoo_inv/mid"],
            "evidence": [min(shown)], "explanation": f"see #{min(shown)}"}
    wrong = {"kind": "deadlock", "threads": ["zoo_inv/ghost"], "evidence": [10**9],
             "explanation": "cycle at #999999999"}
    s = lb.score([good, wrong], LABELS, known, shown)
    assert s == {"tp": 1, "fp": 1, "fn": 0, "hallucinated": 3}


def test_cached_answer_is_reused_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "CACHE", tmp_path)
    prompt = "events..."
    assert lb.get_answer("s", prompt, refresh=False, online=False) is None
    (tmp_path / "s.json").write_text(json.dumps(
        {"key": lb.cache_key(prompt), "answer": {"bugs": [], "usage": {"input_tokens": 1000}}}))
    assert lb.get_answer("s", prompt, refresh=False, online=False) == {
        "bugs": [], "usage": {"input_tokens": 1000}}
    assert lb.get_answer("s", "other prompt", refresh=False, online=False) is None
    assert lb.cost_usd({"input_tokens": 1_000_000, "output_tokens": 0}) == lb.PRICE_IN


def test_gemini_answers_are_parsed_and_cached_separately(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "CACHE", tmp_path)
    monkeypatch.setattr(lb, "GEMINI_PACE_S", 0.0)
    lb.use_provider("gemini")
    try:
        import kevin.explain.llm as llm_mod
        reply = {"text": '{"bugs": [{"kind": "deadlock", "threads": ["a/x"], "evidence": [3], '
                         '"explanation": "cycle"}]}',
                 "finish": "STOP", "usage": {"input_tokens": 5, "output_tokens": 7}, "model": "g"}
        monkeypatch.setattr(llm_mod, "gemini_generate", lambda *a, **k: reply)
        ans = lb.get_answer("scn", "prompt", refresh=False, online=True)
        assert ans["bugs"][0]["kind"] == "deadlock" and lb.cost_usd(ans["usage"]) == 0.0
        assert (tmp_path / "gemini" / "scn.json").exists()
        monkeypatch.setattr(llm_mod, "gemini_generate", lambda *a, **k: {**reply, "finish": "MAX_TOKENS"})
        assert lb.get_answer("scn2", "prompt", refresh=False, online=True)["bugs"] == []
    finally:
        lb.use_provider("anthropic")
