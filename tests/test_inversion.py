from fixtures import builder, findings_of, inversion_trace


def test_semaphore_inversion_detected():
    fs = findings_of(inversion_trace("SEM"), {"priority_inversion"})
    assert len(fs) == 1
    f = fs[0]
    assert f.threads == ["app/H", "app/L", "app/M"]
    assert f.severity == "high"
    assert f.metrics["blocked_on"] == "SEM"
    assert f.metrics["inverting_thread"] == "app/M"
    assert f.metrics["preempted_us"] >= 2900
    assert f.confidence == "inferred"  # semaphore holder = next poster
    assert f.evidence, "findings must cite events"


def test_signalling_semaphore_is_not_a_lock():
    """H waits on a semaphore L only ever posts (a 'go' signal, as on the real QNX capture): H is
    waiting for work, not for a resource L holds, so M running meanwhile is not an inversion."""
    b = builder()
    b.thread("H", 40)
    b.thread("L", 10)
    b.thread("M", 20)
    b.block("M", "NANOSLEEP", 0)
    b.run("L", 0)
    b.run("H", 10)
    b.kcall("H", 20, "SyncSemWait", sync="go")
    b.block("H", "SEM", 20, sync="go")
    b.run("L", 20)
    b.ready("L", 100)
    b.run("M", 100)
    b.block("M", "NANOSLEEP", 5100)
    b.run("L", 5100)
    b.kcall("L", 5200, "SyncSemPost", sync="go")
    b.ready("L", 5200)
    b.run("H", 5200)
    b.block("H", "NANOSLEEP", 5300)
    b.run("L", 5300)
    assert findings_of(b.build(end_us=6000), {"priority_inversion"}) == []


def test_mutex_without_inheritance_is_inversion():
    fs = findings_of(inversion_trace("MUTEX"), {"priority_inversion"})
    assert len(fs) == 1 and fs[0].metrics["blocked_on"] == "MUTEX"


def test_healthy_inheritance_is_info_not_bug():
    fs = findings_of(inversion_trace("MUTEX", boost=True, hold_us=1500))
    kinds = {f.kind: f for f in fs}
    assert "priority_inversion" not in kinds
    assert kinds["priority_inheritance"].severity == "info"


def test_short_block_ignored():
    fs = findings_of(inversion_trace("SEM", hold_us=150), {"priority_inversion"})
    assert fs == []


def test_preemptor_above_victim_is_not_inversion():
    # "M" at prio 50 outranks H(40): that's legitimate preemption, not inversion
    fs = findings_of(inversion_trace("SEM", mid_prio=50), {"priority_inversion"})
    assert fs == []


def test_evidence_ids_exist_in_trace():
    tr = inversion_trace("SEM")
    f = findings_of(tr, {"priority_inversion"})[0]
    assert all(tr.event(i) is not None for i in f.evidence)
