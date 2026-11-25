"""End to end on synthetic armctl traces: analyze, explain/validate, diff, check, reports, CLI."""

import json

import pytest

from kevin.analysis import analyze
from kevin.check import check
from kevin.cli import main
from kevin.config import load_config
from kevin.diff import diff
from kevin.explain import validate
from kevin.findings import Finding
from kevin.report.html import render_html
from kevin.synth.scenarios import SCENARIOS, armctl

CFG = load_config(overrides={"threads": {"control_loop": {"period_ms": 1.0}}})


@pytest.fixture(scope="module")
def inv():
    return analyze(armctl("inversion"), CFG)


@pytest.fixture(scope="module")
def fixed():
    return analyze(armctl(None), CFG)


def test_inversion_story(inv):
    top = inv.findings[0]
    assert top.kind == "priority_inversion"  # root cause ranks above its symptom
    assert top.threads == ["armctl/control_loop", "armctl/logger", "armctl/telemetry"]
    miss = next(f for f in inv.findings if f.kind == "missed_deadline" and f.threads[0] == "armctl/control_loop")
    assert "likely_cause" in miss.metrics


def test_every_explanation_validates_and_cites_evidence(inv):
    for f in inv.findings:
        assert f.explanation and f.explanation_source == "template"
        assert validate(f, f.explanation) == []
        assert all(inv.trace.event(i) is not None for i in f.evidence)


def test_validator_rejects_hallucinated_claims(inv):
    f: Finding = inv.findings[0]
    bad = f"{f.threads[0]} was blocked by armctl/ghost_thread [#999999]."
    problems = validate(f, bad)
    assert any("999999" in p for p in problems)
    assert any("ghost_thread" in p for p in problems)


def test_fixed_build_is_clean(fixed):
    assert [f for f in fixed.findings if f.severity != "info"] == []


def test_diff_proves_fix(inv, fixed):
    d = diff(inv, fixed)
    assert d.improved
    assert {f.kind for f in d.resolved} >= {"priority_inversion", "missed_deadline"}
    row = next(r for r in d.threads if r["thread"] == "armctl/control_loop")
    assert row["worst_response_us"]["after"] < row["worst_response_us"]["before"]


def test_check_gate(inv, fixed):
    assert check(inv, "high").exit_code == 1
    assert check(fixed, "high").exit_code == 0
    with pytest.raises(ValueError):
        check(fixed, "critical")


def test_html_is_self_contained(inv):
    page = render_html(inv)
    assert "<script" in page and "kevin-data" in page
    for bad in ("src=\"http", "href=\"http", "cdn."):
        assert bad not in page


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_every_scenario_meets_its_labels(name):
    build, labels = SCENARIOS[name]
    a = analyze(build(), CFG)
    bugs = [f for f in a.findings if f.severity != "info"]
    for exp in labels["expected"]:
        assert any(f.kind == exp["kind"] and set(exp["threads"]) <= set(f.threads) for f in bugs), exp
    allowed = {e["kind"] for e in labels["expected"]} | set(labels.get("also_ok", []))
    assert [f.title for f in bugs if f.kind not in allowed] == []


def test_cli_analyze_diff_check(tmp_path, capsys):
    assert main(["synth", "armctl-inversion", "armctl-fixed", "--out", str(tmp_path)]) == 0
    before, after = tmp_path / "armctl-inversion", tmp_path / "armctl-fixed"
    j = tmp_path / "r.json"
    assert main(["analyze", str(before), "--json", str(j), "--html", str(tmp_path / "r.html"),
                 "--no-color"]) == 0
    data = json.loads(j.read_text())
    assert data["findings"] and data["trace"]["synthetic"] is True
    assert main(["diff", str(before), str(after), "--no-color"]) == 0
    assert "FIX VERIFIED" in capsys.readouterr().out
    assert main(["check", str(before), "--fail-on", "high"]) == 1
    assert main(["check", str(after), "--fail-on", "high"]) == 0
    assert main(["analyze", str(tmp_path / "nope.jsonl")]) == 2


def test_symptom_links_to_root_cause_through_any_occurrence():
    from kevin.findings import correlate

    root = Finding("priority_inversion", "high", (100, 200), ["a/h", "a/l", "a/m"], [1],
                   title="inv", occurrence_windows=[(100, 200), (5000, 5100)])
    sym = Finding("missed_deadline", "high", (9000, 9900), ["a/h"], [2],
                  occurrence_windows=[(5050, 5300), (9000, 9900)])  # worst window overlaps nothing
    far = Finding("jitter", "medium", (20000, 20100), ["a/h"], [3])
    correlate([root, sym, far])
    assert sym.metrics["likely_cause"] == "inv"
    assert "likely_cause" not in far.metrics
    assert "occurrence_windows" not in sym.to_dict()


def test_check_junit_and_markdown_summary(tmp_path, inv):
    import xml.etree.ElementTree as ET

    from kevin.check import junit_xml, markdown_summary

    r = check(inv, "high")
    root = ET.fromstring(junit_xml(r, inv))
    failed = {tc.get("classname") for tc in root if tc.find("failure") is not None}
    assert "kevin.priority_inversion" in failed and root.get("failures") == str(len(failed))
    assert "#" in root.find("testcase/failure").text  # evidence travels with the failure
    md = markdown_summary(r, inv)
    assert md.startswith("### KEVIN real-time check: ❌ FAIL") and "Priority inversion" in md
    ok = check(analyze(armctl(None), CFG), "high")
    assert ET.fromstring(junit_xml(ok, inv)).get("failures") == "0"
