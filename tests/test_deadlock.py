from fixtures import builder, findings_of


def abba(release_at: float | None = None):
    b = builder()
    b.thread("A", 20)
    b.thread("B", 21)
    b.run("A", 0)
    b.ready("A", 50)
    b.run("B", 50)
    b.kcall("B", 60, "SyncMutexLock", sync="mA", owner=b.key("A"))
    b.block("B", "MUTEX", 60)
    b.run("A", 60)
    b.kcall("A", 70, "SyncMutexLock", sync="mB", owner=b.key("B"))
    b.block("A", "MUTEX", 70)
    if release_at is not None:  # e.g. a timed lock gives up: the cycle breaks
        b.ready("A", release_at)
        b.run("A", release_at)
    return b.build(end_us=200_000)


def test_abba_deadlock_detected():
    fs = findings_of(abba(), {"deadlock"})
    assert len(fs) == 1
    f = fs[0]
    assert set(f.threads) == {"app/A", "app/B"}
    assert f.confidence == "observed"
    assert f.metrics["persists_to_trace_end"] is True


def test_short_cycle_below_threshold_ignored():
    fs = findings_of(abba(release_at=1_000), {"deadlock"})  # cycle lasts < 1 ms
    assert fs == []


def test_sequential_locking_is_not_deadlock():
    b = builder()
    b.thread("A", 20)
    b.thread("B", 21)
    b.run("A", 0)
    b.kcall("B", 10, "SyncMutexLock", sync="m", owner=b.key("A"))
    b.block("B", "MUTEX", 10)
    b.kcall("A", 100_000, "SyncMutexUnlock", sync="m")
    b.ready("B", 100_000)
    b.run("B", 100_000)
    assert findings_of(b.build(end_us=200_000), {"deadlock", "msg_deadlock"}) == []


def msg_cycle(receiving_spare: bool = False):
    b = builder()
    b.thread("srv_a", 20, proc="a")
    b.thread("srv_b", 21, proc="b")
    b.thread("client", 15, proc="c")
    if receiving_spare:
        b.thread("srv_a2", 20, proc="a")
        b.block("srv_a2", "RECEIVE", 0)
    pa, pb = b.pid("a"), b.pid("b")
    b.run("srv_a", 0)
    b.block("srv_b", "RECEIVE", 0)
    b.kcall("client", 0, "MsgSendv", server_pid=pa)
    b.block("client", "SEND", 0)
    b.kcall("srv_b", 50, "MsgSendv", server_pid=pa)
    b.block("srv_b", "SEND", 50)
    b.kcall("srv_a", 60, "MsgSendv", server_pid=pb)
    b.block("srv_a", "SEND", 60)
    return b.build(end_us=300_000)


def test_message_passing_deadlock_detected():
    fs = findings_of(msg_cycle(), {"msg_deadlock"})
    assert len(fs) == 1
    f = fs[0]
    assert set(f.threads) == {"a/srv_a", "b/srv_b"}
    assert "c/client" in f.metrics["blocked_dependents"]
    assert f.severity == "high"


def test_no_msg_deadlock_when_server_has_receiving_thread():
    assert findings_of(msg_cycle(receiving_spare=True), {"msg_deadlock"}) == []
