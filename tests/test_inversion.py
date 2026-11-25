from fixtures import findings_of, inversion_trace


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
