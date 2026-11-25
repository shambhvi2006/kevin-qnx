"""LLM explanation path with a fake provider: no network, no API key, no anthropic package needed."""

from __future__ import annotations

import copy

import pytest

from kevin.analysis import analyze
from kevin.cli import main
from kevin.config import load_config
from kevin.explain import explain_findings, template_explanation
from kevin.explain import llm as llm_mod
from kevin.explain.llm import Cache, LLMError
from kevin.findings import Finding
from kevin.synth.scenarios import armctl

CFG = load_config(overrides={"threads": {"control_loop": {"period_ms": 1.0}}})


class FakeProvider:
    model = "fake-model"

    def __init__(self, reply=None, error: Exception | None = None):
        self.reply = reply or (lambda f: f"{f.threads[0]} was stalled. Evidence: [#{f.evidence[0]}].")
        self.error = error
        self.calls: list[str] = []
        self.findings: dict[str, Finding] = {}

    def complete(self, system: str, user: str) -> str:
        self.calls.append(user)
        if self.error is not None:
            raise self.error
        f = next(f for f in self.findings.values() if f'"evidence_idx": {f.evidence}' in user)
        return self.reply(f)


@pytest.fixture(scope="module")
def inv():
    return analyze(armctl("inversion"), CFG)  # offline by default


def _fresh(inv) -> list[Finding]:
    fs = copy.deepcopy(inv.findings)
    for f in fs:
        f.explanation, f.explanation_source = "", ""
    return fs


def _lookup(inv):
    return lambda i: (e.to_dict() if (e := inv.trace.event(i)) else None)


def _fake(fs, **kw) -> FakeProvider:
    p = FakeProvider(**kw)
    p.findings = {f.digest(): f for f in fs}
    return p


def test_cache_miss_then_hit(inv, tmp_path):
    fs = _fresh(inv)
    p = _fake(fs)
    cache = Cache(tmp_path)
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=p, cache=cache)
    assert {f.explanation_source for f in fs} == {"llm"}
    assert len(p.calls) == len(fs)
    assert len(list(tmp_path.glob("*.json"))) == len(fs)

    again = _fresh(inv)
    explain_findings(again, offline=False, lookup=_lookup(inv), provider=p, cache=cache)
    assert {f.explanation_source for f in again} == {"llm-cached"}
    assert len(p.calls) == len(fs)  # no new provider calls
    assert [f.explanation for f in again] == [f.explanation for f in fs]


def test_prompt_contains_only_evidence_events(inv, tmp_path):
    fs = _fresh(inv)[:1]
    p = _fake(fs)
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=p, cache=Cache(tmp_path))
    prompt = p.calls[0]
    ev_lines = [ln for ln in prompt.splitlines() if ln.startswith('{"args"') or ln.startswith('{"cls"')]
    assert len(ev_lines) == len(fs[0].evidence)
    assert len(ev_lines) < len(inv.trace.events)


def test_validator_rejection_falls_back_to_template(inv, tmp_path):
    fs = _fresh(inv)
    p = _fake(fs, reply=lambda f: f"{f.threads[0]} was blocked by armctl/ghost_thread [#999999].")
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=p, cache=Cache(tmp_path))
    for f in fs:
        assert f.explanation_source == "template"
        assert f.explanation == template_explanation(f)
    assert list(tmp_path.glob("*.json")) == []  # rejected text is never cached


@pytest.mark.parametrize("reply", [
    lambda f: "It was slow.",                                         # no citation
    lambda f: f"Fix it [#{f.evidence[0]}]:\n```c\nfoo();\n```",       # writes its own fix
    lambda f: f"[#{f.evidence[0]}] " + "x" * 5000,                     # too long
])
def test_shape_rejections_fall_back(inv, tmp_path, reply):
    fs = _fresh(inv)[:1]
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=_fake(fs, reply=reply),
                     cache=Cache(tmp_path))
    assert fs[0].explanation_source == "template"


@pytest.mark.parametrize("err", [LLMError("API error 529"), RuntimeError("boom")])
def test_provider_errors_fall_back(inv, tmp_path, err):
    fs = _fresh(inv)
    explain_findings(fs, offline=False, provider=_fake(fs, error=err), cache=Cache(tmp_path))
    assert {f.explanation_source for f in fs} == {"template"}


def test_bad_cache_entry_is_ignored(inv, tmp_path):
    fs = _fresh(inv)[:1]
    cache = Cache(tmp_path)
    cache.put(fs[0], "fake-model", "armctl/ghost_thread did it [#999999].")
    p = _fake(fs)
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=p, cache=cache)
    assert fs[0].explanation_source == "llm" and len(p.calls) == 1


def test_llm_never_changes_findings(inv, tmp_path):
    fs = _fresh(inv)
    before = [(f.kind, f.severity, f.threads, f.evidence, f.metrics) for f in fs]
    explain_findings(fs, offline=False, lookup=_lookup(inv), provider=_fake(fs), cache=Cache(tmp_path))
    assert [(f.kind, f.severity, f.threads, f.evidence, f.metrics) for f in fs] == before


def test_offline_never_calls_provider(inv, tmp_path):
    fs = _fresh(inv)
    p = _fake(fs)
    explain_findings(fs, offline=True, provider=p, cache=Cache(tmp_path))
    assert p.calls == [] and {f.explanation_source for f in fs} == {"template"}


def test_no_api_key_means_templates(inv, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fs = _fresh(inv)
    explain_findings(fs, offline=False)
    assert {f.explanation_source for f in fs} == {"template"}


def test_cli_offline_flag_controls_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv(llm_mod.CACHE_DIR_ENV, str(tmp_path / "cache"))
    created: list[int] = []

    def fake_default():
        created.append(1)
        raise LLMError("fake: no network in tests")

    monkeypatch.setattr("kevin.explain.default_provider", fake_default)
    assert main(["synth", "armctl-inversion", "--out", str(tmp_path)]) == 0
    trace = str(tmp_path / "armctl-inversion" / "trace.jsonl")
    assert main(["analyze", trace, "--offline", "-q"]) == 0
    assert created == []
    assert main(["analyze", trace, "-q"]) == 0  # online path tried, fell back to templates
    assert created == [1]


def test_create_message_works_on_old_and_new_sdks():
    from types import SimpleNamespace as NS

    from kevin.explain.llm import FALLBACK_BETA, create_message

    calls = []

    class NewSDK:
        beta = NS(messages=NS(create=lambda **kw: calls.append(("beta", kw)) or "ok"))

    assert create_message(NewSDK(), model="m", output_config={"effort": "low"}) == "ok"
    assert calls[-1][1]["betas"] == [FALLBACK_BETA] and calls[-1][1]["fallbacks"] == "default"

    def too_old(**kw):
        raise TypeError("create() got an unexpected keyword argument 'fallbacks'")

    class OldSDK:
        beta = NS(messages=NS(create=too_old))
        messages = NS(create=lambda **kw: calls.append(("plain", kw)) or "ok-old")

    assert create_message(OldSDK(), model="m", output_config={"effort": "low"}) == "ok-old"
    kind, kw = calls[-1]
    assert kind == "plain" and kw["extra_body"] == {"output_config": {"effort": "low"}}
    assert "fallbacks" not in kw and "output_config" not in kw
