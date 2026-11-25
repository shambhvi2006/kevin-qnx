"""What-if simulator: faithful replay, predicted fixes, regressions, bad input."""

from __future__ import annotations

import pytest

from kevin.analysis import analyze
from kevin.cli import main
from kevin.config import load_config
from kevin.sim import build_plan, whatif
from kevin.synth.scenarios import SCENARIOS, armctl, zoo_abba

CFG = load_config(overrides={"threads": {"control_loop": {"period_ms": 1.0}}})


def _bugs(a):
    return sorted({f.kind for f in a.findings if f.severity != "info"})


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_unchanged_replay_reproduces_recorded_findings(name):
    a = analyze(SCENARIOS[name][0](), CFG)
    w = whatif(a, [])
    assert _bugs(w.baseline) == _bugs(a)


def test_lowering_telemetry_is_predicted_to_fix_the_inversion():
    w = whatif(analyze(armctl("inversion"), CFG), ["telemetry.prio=8"])
    assert w.changes == {"armctl/telemetry": 8}
    assert "priority_inversion" in {f.kind for f in w.result.resolved}
    assert w.result.improved and _bugs(w.after) == []


def test_raising_a_hog_above_control_loop_is_predicted_to_break_it():
    w = whatif(analyze(armctl(None), CFG), ["telemetry.prio=45"])
    assert not w.result.improved
    assert any(f.kind in ("missed_deadline", "jitter") for f in w.result.new)


def test_mutex_owner_reconstructed_from_waiters_lock_call():
    plan = build_plan(analyze(zoo_abba(), CFG))
    ops_b = next(t["ops"] for t in plan.threads.values() if t["label"] == "zoo_abba/worker_b")
    assert ops_b[1][0] == "lock"  # B was held before worker_b's CPU burst, not after it


def test_bad_set_arguments():
    a = analyze(armctl(None), CFG)
    for bad in ("telemetry=5", "telemetry.nice=5", "telemetry.prio=300", "ghost.prio=5"):
        with pytest.raises(ValueError):
            whatif(a, [bad])


def test_cli_whatif_is_labelled_a_simulation(tmp_path, capsys):
    assert main(["synth", "armctl-inversion", "--out", str(tmp_path)]) == 0
    capsys.readouterr()
    tr = str(tmp_path / "armctl-inversion")
    assert main(["whatif", tr, "--set", "telemetry.prio=8", "--json", str(tmp_path / "w.json"),
                 "--html", str(tmp_path / "w.html")]) == 0
    page = (tmp_path / "w.html").read_text()
    assert "Simulation, approximate." in page and "Fix verified" not in page
    out = capsys.readouterr().out
    assert "SIMULATION, APPROXIMATE" in out and "PREDICTED TO FIX" in out and "FIX VERIFIED" not in out
    assert main(["whatif", tr, "--set", "nobody.prio=3"]) == 2
