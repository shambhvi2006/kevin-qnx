"""Lost events (tracelogger buffer overruns) become UNKNOWN gaps, never invented timing."""

from __future__ import annotations

from fixtures import builder, findings_of
from kevin.model import build_model


def _states(trace, name):
    m = build_model(trace)
    th = m.find_thread(name)[0]
    return [(iv.state, iv.t0 // 1000, iv.t1 // 1000) for iv in m.timeline.intervals[th]]


def test_another_thread_running_on_the_same_cpu_ends_the_first_run():
    b = builder()
    b.thread("A", 10)
    b.thread("B", 20)
    b.run("A", 0)             # A's THNANOSLEEP at 100 is lost
    b.run("B", 300)
    b.block("B", "NANOSLEEP", 400)
    b.block("A", "NANOSLEEP", 900)
    st = _states(b.build(end_us=1000), "A")
    assert st[0] == ("RUNNING", 0, 300) and st[1] == ("UNKNOWN", 300, 900)


def test_ready_thread_that_blocks_without_running_lost_its_run_event():
    b = builder()
    b.thread("A", 10)
    b.block("A", "NANOSLEEP", 0)
    b.ready("A", 100)          # THRUNNING at 100 lost
    b.block("A", "NANOSLEEP", 150)
    assert ("UNKNOWN", 100, 150) in _states(b.build(end_us=200), "A")


def test_preempted_but_cpu_idle_means_it_really_blocked():
    b = builder()
    b.thread("A", 10)
    b.run("A", 0)              # sleeps at 50 (lost), wakes at 1000
    b.ready("A", 1000)
    b.run("A", 1000)
    b.block("A", "NANOSLEEP", 1050)
    assert _states(b.build(end_us=1100), "A")[0] == ("UNKNOWN", 0, 1000)


def test_real_preemption_and_priority_relog_stay_as_recorded():
    b = builder()
    b.thread("L", 10)
    b.thread("H", 30)
    b.run("L", 0)
    b.ready("L", 100)          # H preempts L: legal
    b.run("H", 100)
    b.block("H", "NANOSLEEP", 300)
    b.run("L", 300)
    b.run("L", 350, prio=25)   # same state re-logged with a boosted priority: legal
    b.block("L", "NANOSLEEP", 400)
    st = _states(b.build(end_us=500), "L")
    assert "UNKNOWN" not in [s for s, _, _ in st]


def test_lost_sleep_does_not_become_a_missed_deadline():
    b = builder()
    b.thread("T", 30)
    b.block("T", "NANOSLEEP", 0)
    for i in range(1, 41):
        t = i * 1000
        b.ready("T", t)
        b.run("T", t)
        if i != 17:            # the THNANOSLEEP of activation 17 was lost
            b.block("T", "NANOSLEEP", t + 100)
    tr = b.build(end_us=41_000)
    assert findings_of(tr, {"missed_deadline", "jitter"}) == []


def test_clean_simulated_traces_have_no_lost_event_gaps():
    from kevin.synth.scenarios import SCENARIOS

    for name, (build, _) in SCENARIOS.items():
        gaps = [iv for iv in build_model(build()).timeline.all_intervals() if iv.state == "UNKNOWN"]
        assert gaps == [], name


def test_instant_preemption_by_a_zero_length_run_is_legal():
    b = builder()
    b.thread("L", 10)
    b.thread("H", 30)
    b.run("L", 0)
    b.ready("L", 100)
    b.run("H", 100)            # H runs for 0 us and blocks again at once
    b.block("H", "NANOSLEEP", 100)
    b.run("L", 100)
    b.block("L", "NANOSLEEP", 200)
    assert "UNKNOWN" not in [s for s, _, _ in _states(b.build(end_us=300), "L")]
