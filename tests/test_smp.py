"""Multicore: the simulator schedules N CPUs correctly and the detectors stay right on SMP traces."""

from __future__ import annotations

from fixtures import findings_of
from kevin.analysis import analyze
from kevin.config import load_config
from kevin.model import build_model
from kevin.sim import whatif
from kevin.synth.scenarios import zoo_smp_inversion


def _running_sets(trace):
    """(t, {cpu: thread}) snapshots after every event time."""
    tl = build_model(trace).timeline
    times = sorted({iv.t0 for iv in tl.all_intervals()})
    for t in times:
        on = {}
        for th in tl.threads():
            iv = tl.at(th, t)
            if iv is not None and iv.state == "RUNNING" and iv.dur > 0:
                on.setdefault(iv.cpu, []).append(th)
        yield t, on, tl


def test_simulator_never_double_books_a_cpu_and_respects_priority():
    tr = zoo_smp_inversion(mids=2, ncpu=2)
    assert tr.ncpu == 2
    used = set()
    for t, on, tl in _running_sets(tr):
        assert all(len(v) == 1 for v in on.values()), (t, on)
        used |= set(on)
        running = [tl.at(v[0], t).prio for v in on.values()]
        for th in tl.threads():
            iv = tl.at(th, t)
            if iv is not None and iv.state == "READY" and iv.dur > 0 and len(on) == 2:
                assert iv.prio <= min(running), (t, th)  # nobody READY outranks a running thread
    assert used == {0, 1}


def test_smp_inversion_needs_every_core_busy():
    fs = findings_of(zoo_smp_inversion(mids=2), {"priority_inversion"})
    assert len(fs) == 1 and fs[0].threads[:2] == ["zoo_smp/high", "zoo_smp/low"]
    # One hog on two cores: the holder runs on the free core, so no inversion.
    assert findings_of(zoo_smp_inversion(mids=1), {"priority_inversion"}) == []


def test_per_cpu_view_and_whatif_on_two_cores():
    a = analyze(zoo_smp_inversion(mids=2), load_config())
    assert len(a.cpus["cpus"]) == 2 and a.cpus["migrations_total"] > 0
    w = whatif(a, ["mid1.prio=5"])
    assert w.after.trace.ncpu == 2
    assert "priority_inversion" in {f.kind for f in w.result.resolved}
