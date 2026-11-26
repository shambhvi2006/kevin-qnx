"""Rules learned from the first real QNX 8.0 captures (traces/real/), as small fixtures."""

from __future__ import annotations

from fixtures import builder, findings_of, model_of
from kevin.model.sync import decode_owner_raw
from kevin.synth.builder import TraceBuilder

# -- mutex owner word -------------------------------------------------------------------------

def test_owner_word_decodes_to_pid_and_tid():
    # values seen on real captures
    assert decode_owner_raw("0x50160002", 0xC5016, {0xC5016, 1}) == f"{0xC5016}/2"
    assert decode_owner_raw("0xf00c0013", 0x1F00C, set()) == f"{0x1F00C}/19"  # waiters bit set


def test_owner_word_from_another_process_needs_a_unique_pid():
    assert decode_owner_raw("0x00070003", 500, {0x10007}) == f"{0x10007}/3"
    assert decode_owner_raw("0x00070003", 500, {0x10007, 0x20007}) is None  # ambiguous: no guess
    assert decode_owner_raw("0x00070000", 500, {0x10007}) is None  # tid 0 is not a thread
    assert decode_owner_raw("garbage", 500, set()) is None


def test_lock_deadlock_found_from_owner_words_alone():
    """Uncontended QNX mutex locks never enter the kernel: the only owner information is the
    __owner word in the contending SyncMutexLock (zoo-abba on the real target)."""
    b = builder()
    a, c = b.thread("A", 20), b.thread("B", 21)
    pid = b.pid("A")
    b.run("A", 0)
    b.kcall("A", 10, "SyncMutexLock", sync="0x10", owner_raw=hex(((pid & 0x7FFF) << 16) | int(c.split("/")[1])))
    b.block("A", "MUTEX", 10)
    b.run("B", 10)
    b.kcall("B", 20, "SyncMutexLock", sync="0x28", owner_raw=hex(((pid & 0x7FFF) << 16) | int(a.split("/")[1])))
    b.block("B", "MUTEX", 20)
    fs = findings_of(b.build(end_us=200_000), {"deadlock"})
    assert len(fs) == 1 and fs[0].confidence == "observed"


# -- message passing from COMM events --------------------------------------------------------

def _comm_txn(b: TraceBuilder, client: str, server: str, t: float, reply_after: float, rcvid: int = 1) -> None:
    spid = b.pid(server)
    b.kcall(client, t, "MsgSendv", coid=0x40000001)
    b.emit(t, client, "COMM", "SND_MESSAGE", raw=[hex(rcvid), hex(spid)])
    b.block(client, "REPLY", t)
    b.run(server, t)
    b.emit(t, server, "COMM", "REC_MESSAGE", raw=[hex(rcvid), hex(spid)])  # server pid, not client
    ctid = int(b.key(client).split("/")[1])
    b.emit(t + reply_after, server, "COMM", "REPLY_MESSAGE", raw=[hex(ctid), hex(b.pid(client))])
    b.block(server, "RECEIVE", t + reply_after)
    b.run(client, t + reply_after)


def test_comm_events_give_server_latency_across_processes():
    b = builder()
    b.thread("client", 30, proc="app")
    b.thread("server", 25, proc="srv")
    b.block("server", "RECEIVE", 0)
    b.run("client", 0)
    _comm_txn(b, "client", "server", 100, 5000)
    m = model_of(b.build(end_us=20_000))
    (t,) = [t for t in m.ipc.txns if t.kind == "msg"]
    assert t.server == b.key("server") and t.server_latency == 5_000_000


def test_slow_reply_to_a_normal_priority_client_is_not_reported_by_default():
    b = builder()
    b.thread("shell", 10, proc="sh")
    b.thread("server", 25, proc="srv")
    b.block("server", "RECEIVE", 0)
    b.run("shell", 0)
    _comm_txn(b, "shell", "server", 100, 5000)
    tr = b.build(end_us=20_000)
    assert findings_of(tr, {"slow_ipc"}) == []
    # ...but it is when that server has its own budget
    assert len(findings_of(tr, {"slow_ipc"}, servers={"srv": {"max_reply_ms": 1}})) == 1


def test_slow_reply_to_a_real_time_client_is_reported():
    b = builder()
    b.thread("client", 30, proc="app")
    b.thread("server", 25, proc="srv")
    b.block("server", "RECEIVE", 0)
    b.run("client", 0)
    _comm_txn(b, "client", "server", 100, 5000)
    assert len(findings_of(b.build(end_us=20_000), {"slow_ipc"})) == 1


# -- periodic threads -------------------------------------------------------------------------

def _periodic(b: TraceBuilder, name: str, period_us: int, n: int, skip: set[int], hog: str | None = None) -> None:
    for k in range(n):
        t = k * period_us
        if k in skip:
            if hog:
                b.run(hog, t)
                b.block(hog, "NANOSLEEP", t + period_us - 10)
            continue
        b.run(name, t)
        b.block(name, "RECEIVE", t + 50)


def test_skipped_periods_with_a_higher_priority_hog_are_a_missed_deadline():
    b = builder()
    b.thread("ctl", 40)
    b.thread("burst", 50)
    b.block("burst", "NANOSLEEP", 0)
    _periodic(b, "ctl", 1000, 60, skip={20, 21, 22, 23}, hog="burst")
    fs = findings_of(b.build(end_us=61_000), {"missed_deadline"}, threads={"ctl": {"period_ms": 1.0}})
    assert len(fs) == 1 and fs[0].metrics["skipped_periods"] == 4
    assert fs[0].threads == ["app/ctl", "app/burst"]


def test_skipped_periods_on_an_idle_cpu_are_not_a_bug():
    """The wake source just didn't fire (coalesced timer ticks on QEMU): nothing took the CPU."""
    b = builder()
    b.thread("ctl", 40)
    _periodic(b, "ctl", 1000, 60, skip={20, 21, 22, 23})
    assert findings_of(b.build(end_us=61_000), {"missed_deadline"}, threads={"ctl": {"period_ms": 1.0}}) == []


def test_skipped_periods_while_a_lower_priority_thread_uses_the_idle_cpu_are_not_a_bug():
    b = builder()
    b.thread("ctl", 40)
    b.thread("bg", 20)
    b.block("bg", "NANOSLEEP", 0)
    _periodic(b, "ctl", 1000, 60, skip={20, 21, 22, 23}, hog="bg")
    assert findings_of(b.build(end_us=61_000), {"missed_deadline"}, threads={"ctl": {"period_ms": 1.0}}) == []


def test_one_stray_late_activation_with_an_inferred_period_is_noise():
    b = builder()
    b.thread("t", 30)
    for k in range(400):
        if k == 201:
            continue  # activation 200 ran 1.5 ms into this period's slot
        t = k * 1000
        b.run("t", t)
        b.block("t", "NANOSLEEP", t + (1500 if k == 200 else 100))
    assert findings_of(b.build(end_us=401_000), {"missed_deadline", "jitter"}) == []


def test_pulse_driven_thread_is_a_server_not_a_periodic_task():
    b = builder()
    b.thread("mon", 45)
    for k in range(100):
        if k % 10 == 1:
            continue  # the slow request before ran into this slot
        t = k * 1000
        b.run("mon", t)
        b.emit(t, "mon", "COMM", "REC_PULSE", raw=["0x0", "0x1"])
        b.block("mon", "RECEIVE", t + (1500 if k % 10 == 0 else 50))
    tr = b.build(end_us=101_000)
    assert findings_of(tr, {"missed_deadline", "jitter"}) == []


# -- timeline rules from real traces ----------------------------------------------------------

def test_relogged_running_and_idle_threads_are_not_lost_events():
    b = builder()
    b.thread("w", 10)
    b.process("procnto-smp-instr", pid=1)
    b.thread("idle", 0, proc="procnto-smp-instr", tid=1)
    b.run("idle", 0)
    b.run("w", 100)
    b.run("w", 150)  # QNX re-logs a re-dispatch
    b.block("w", "NANOSLEEP", 300)
    b.run("idle", 300)  # the idle thread never logs READY
    b.run("w", 1000)
    b.block("w", "NANOSLEEP", 1100)
    b.run("idle", 1100)
    m = model_of(b.build(end_us=2000))
    assert not any(iv.state == "UNKNOWN" for ivs in m.timeline.intervals.values() for iv in ivs)
    assert "1/1" not in m.timeline.intervals  # idle time is idle, not a thread's work
    assert [iv.state for iv in m.timeline.intervals[b.key("w")]][:2] == ["RUNNING", "NANOSLEEP"]


def test_real_captures_load_from_jsonl_gz(tmp_path):
    import gzip

    from kevin.ingest import load_trace, write_jsonl

    b = builder()
    b.thread("w", 10)
    b.run("w", 0)
    tr = b.build(end_us=100)
    with gzip.open(tmp_path / "trace.jsonl.gz", "wt", encoding="utf-8") as fh:
        write_jsonl(tr, fh)
    back = load_trace(tmp_path)  # a directory finds trace.jsonl.gz
    assert len(back.events) == len(tr.events) and back.names == tr.names


# -- interrupts (QNX 8.0: INT_DELIVER only, ISTs matched per IRQ) -----------------------------

def _ist_trace(dsp_prio: int) -> TraceBuilder:
    """IRQ 79 shared by a top-priority driver IST and our IST (prio 40); a timer IRQ 27 with its
    own IST lands in the same window, as on the real target."""
    b = builder()
    b.thread("drv_ist", 254, proc="devb")
    b.thread("clock", 254, proc="procnto")
    b.thread("irq_handler", 40)
    b.thread("dsp", dsp_prio)
    for th in ("drv_ist", "clock", "irq_handler"):
        b.block(th, "INTR", 0)
    b.block("dsp", "NANOSLEEP", 0)
    for k in range(10):
        t = 1000 + k * 1000
        b.emit(t, "clock", "INT", "INT_DELIVER", raw=["0x1b", "0x0"])
        b.ready("clock", t + 1)
        b.emit(t + 5, "drv_ist", "INT", "INT_DELIVER", raw=["0x4f", "0x0"])
        b.ready("drv_ist", t + 6)
        b.ready("irq_handler", t + 6)
        b.run("clock", t + 8)
        b.block("clock", "INTR", t + 10)
        b.run("drv_ist", t + 10)
        b.block("drv_ist", "INTR", t + 20)
        if k == 5:  # the dsp burst: our IST waits 700 us
            b.run("dsp", t + 20)
            b.block("dsp", "NANOSLEEP", t + 720)
            b.run("irq_handler", t + 720)
            b.block("irq_handler", "INTR", t + 730)
        else:
            b.run("irq_handler", t + 20)
            b.block("irq_handler", "INTR", t + 30)
    return b


def test_int_deliver_matches_each_shared_ist_to_its_own_irq():
    m = model_of(_ist_trace(50).build(end_us=12_000))
    by = {(s.irq, m.label(s.ist)) for s in m.irq if s.ist}
    assert by == {(27, "procnto/clock"), (79, "devb/drv_ist"), (79, "app/irq_handler")}


def test_late_ist_on_a_shared_irq_is_an_irq_latency_finding():
    fs = findings_of(_ist_trace(50).build(end_us=12_000), {"irq_latency"})
    assert len(fs) == 1 and fs[0].metrics["irq"] == 79
    assert fs[0].threads[:2] == ["app/irq_handler", "app/dsp"]


def test_requeue_right_after_a_kernel_call_is_not_lost_events():
    """Real QNX: RUNNING -> READY -> RUNNING on an otherwise idle CPU right after the thread's own
    kernel call (a requeue). Without that call, the same shape is a lost sleep (test_lost_events)."""
    b = builder()
    b.thread("t", 10)
    b.run("t", 0)
    b.kcall("t", 980, "MsgSendPulse")
    b.ready("t", 1000)
    b.run("t", 1006)
    b.block("t", "NANOSLEEP", 1050)
    m = model_of(b.build(end_us=1100))
    assert [iv.state for iv in m.timeline.intervals[b.key("t")]][:3] == ["RUNNING", "READY", "RUNNING"]


def test_late_logged_ready_after_a_preemption_is_not_lost_events():
    b = builder()
    b.thread("L", 10)
    b.thread("H", 30)
    b.block("H", "NANOSLEEP", 0)
    b.run("L", 0)
    b.run("H", 500)   # QNX logs the preemptor first...
    b.ready("L", 504)  # ...and L's READY 4 us later
    b.block("H", "NANOSLEEP", 600)
    b.run("L", 600)
    m = model_of(b.build(end_us=700))
    assert "UNKNOWN" not in [iv.state for iv in m.timeline.intervals[b.key("L")]]


def test_smp_ready_blip_while_a_cpu_is_idle_is_not_an_inversion():
    """2 CPUs: H blocks on L's semaphore, M runs on cpu1, L is READY for a moment while cpu0 is
    idle (QNX placing it), then runs. L could run, so this is lock contention, not an inversion."""
    b = TraceBuilder(ncpu=2)
    b.thread("H", 40)
    b.thread("L", 10)
    b.thread("M", 20)
    b.block("M", "NANOSLEEP", 0, cpu=1)
    b.run("L", 0)
    b.kcall("L", 10, "SyncSemWait", sync="s")
    b.state("H", "RUNNING", 100, cpu=1)
    b.kcall("H", 110, "SyncSemWait", sync="s")
    b.block("H", "SEM", 110, sync="s")
    b.emit(120, "L", "THREAD", "THREADY", cpu=0)
    b.state("M", "RUNNING", 120, cpu=1)
    b.state("L", "RUNNING", 1500, cpu=0)  # READY 1.4 ms on cpu0 while cpu0 ran nothing
    b.block("M", "NANOSLEEP", 5000, cpu=1)
    b.kcall("L", 3000, "SyncSemPost", sync="s")
    b.ready("H", 3000)
    b.block("L", "NANOSLEEP", 3000)
    b.state("H", "RUNNING", 3000, cpu=0)
    b.block("H", "NANOSLEEP", 3100)
    b.state("L", "RUNNING", 5500, cpu=1)  # L is not pinned: it runs on both CPUs
    b.block("L", "NANOSLEEP", 5600, cpu=1)
    tr = b.build(end_us=6000)
    assert findings_of(tr, {"priority_inversion"}) == []


def test_pinned_l_with_other_cpus_idle_is_still_an_inversion():
    """Same, but L only ever runs on cpu0 (pinned, like the real armctl capture): idle CPUs don't help."""
    b = TraceBuilder(ncpu=2)
    b.thread("H", 40)
    b.thread("L", 10)
    b.thread("M", 20)
    b.block("M", "NANOSLEEP", 0)
    b.run("L", 0)
    b.kcall("L", 10, "SyncSemWait", sync="s")
    b.run("H", 100)
    b.kcall("H", 110, "SyncSemWait", sync="s")
    b.block("H", "SEM", 110, sync="s")
    b.run("L", 110)
    b.ready("L", 120)
    b.run("M", 120)
    b.block("M", "NANOSLEEP", 3000)
    b.run("L", 3000)
    b.kcall("L", 3100, "SyncSemPost", sync="s")
    b.ready("L", 3100)
    b.run("H", 3100)
    b.block("H", "NANOSLEEP", 3200)
    b.run("L", 3200)
    b.block("L", "NANOSLEEP", 3300)
    assert len(findings_of(b.build(end_us=4000), {"priority_inversion"})) == 1
