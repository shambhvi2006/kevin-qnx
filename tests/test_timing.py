"""Missed deadline, jitter, starvation and slow IPC."""

from fixtures import builder, findings_of


def periodic(n: int = 40, late_every: int = 0, late_ready_us: int = 0, late_run_us: int = 0):
    """T wakes every 1000 us; some cycles wait READY or run long (an overrun swallows the next tick)."""
    b = builder()
    b.thread("T", 30)
    b.thread("hog", 50)
    b.block("hog", "NANOSLEEP", 0)
    b.block("T", "NANOSLEEP", 0)
    busy_until = 0
    for i in range(1, n + 1):
        t = i * 1000
        if t < busy_until:
            continue
        late = late_every and i % late_every == 0
        b.ready("T", t)
        start = t
        if late and late_ready_us:
            b.ready("hog", t)
            b.run("hog", t)
            b.block("hog", "NANOSLEEP", t + late_ready_us)
            start = t + late_ready_us
        b.run("T", start)
        work = 100 + (late_run_us if late else 0)
        b.block("T", "NANOSLEEP", start + work)
        busy_until = start + work
    return b.build(end_us=(n + 1) * 1000)


def test_clean_periodic_thread_has_no_findings():
    assert findings_of(periodic()) == []


def test_missed_deadline_inferred_period():
    fs = findings_of(periodic(late_every=10, late_run_us=1500), {"missed_deadline"})
    assert len(fs) == 1
    f = fs[0]
    assert f.metrics["misses"] == 4 and f.metrics["period_source"] == "inferred"
    assert f.confidence == "inferred" and f.severity == "medium"


def test_configured_budget_makes_it_high_and_observed():
    fs = findings_of(periodic(late_every=10, late_run_us=1500), {"missed_deadline"},
                     threads={"T": {"period_ms": 1.0}})
    assert fs[0].severity == "high" and fs[0].confidence == "observed"


def test_jitter_blames_preempting_thread():
    fs = findings_of(periodic(late_every=8, late_ready_us=700), {"jitter"})
    assert len(fs) == 1
    assert fs[0].threads == ["app/T", "app/hog"]
    assert fs[0].metrics["late_wakeups"] == 5


def test_too_few_activations_not_treated_as_periodic():
    assert findings_of(periodic(n=5, late_every=2, late_run_us=1500)) == []


def test_starvation():
    b = builder()
    b.thread("low", 10)
    b.thread("busy", 20)
    b.run("busy", 0)
    b.ready("low", 0)
    b.block("busy", "NANOSLEEP", 80_000)
    b.run("low", 80_000)
    fs = findings_of(b.build(end_us=90_000), {"starvation"})
    assert len(fs) == 1 and fs[0].threads == ["app/low", "app/busy"]
    assert fs[0].metrics["ready_ms"] == 80.0


def test_no_starvation_below_limit():
    b = builder()
    b.thread("low", 10)
    b.thread("busy", 20)
    b.run("busy", 0)
    b.ready("low", 0)
    b.block("busy", "NANOSLEEP", 10_000)
    b.run("low", 10_000)
    assert findings_of(b.build(end_us=20_000), {"starvation"}) == []


def ipc(server_work_us: int):
    b = builder()
    b.thread("srv", 25, proc="server")
    b.thread("cli", 30, proc="client")
    b.block("srv", "RECEIVE", 0)
    b.run("cli", 0)
    b.kcall("cli", 10, "ConnectAttach", coid=3, server_pid=b.pid("server"))
    b.kcall("cli", 20, "MsgSendv", coid=3)
    b.kexit("srv", 20, "MsgReceivev", rcvid=7, client_pid=b.pid("client"), client_tid=1)
    b.ready("srv", 20, prio=30)
    b.block("cli", "REPLY", 20)
    b.run("srv", 20, prio=30)
    b.kcall("srv", 20 + server_work_us, "MsgReplyv", rcvid=7)
    b.ready("cli", 20 + server_work_us)
    b.block("srv", "RECEIVE", 20 + server_work_us)
    b.run("cli", 20 + server_work_us)
    return b.build(end_us=server_work_us + 1000)


def test_slow_ipc_detected():
    fs = findings_of(ipc(5000), {"slow_ipc"})
    assert len(fs) == 1
    f = fs[0]
    assert f.threads == ["server/srv", "client/cli"]
    assert f.metrics["reply_latency_us"] == 5000
    assert f.confidence == "observed"


def test_fast_ipc_ok_and_per_server_budget():
    assert findings_of(ipc(300), {"slow_ipc"}) == []
    fs = findings_of(ipc(300), {"slow_ipc"}, servers={"server": {"max_reply_ms": 0.1}})
    assert len(fs) == 1
