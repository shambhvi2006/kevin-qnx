"""Synthetic scenarios: the armctl story system (§8.1) and the bug zoo (§8.2).

These mirror target/armctl/armctl.c and target/zoo/*.c so the host pipeline, eval and demo can be
built before real QNX captures exist. Real captures replace them in traces/ once the target runs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..ingest.events import Trace
from .sim import Kernel, Sim

ARMCTL_BUGS = ("inversion", "msg-deadlock", "jitter", "slow-ipc")


def armctl(bug: str | None = None, seed: int = 1, dur_ms: float = 500) -> Trace:
    """bug=None is the `--fixed` build."""
    if bug is not None and bug not in ARMCTL_BUGS:
        raise ValueError(f"unknown armctl bug {bug!r}")
    s = Sim(seed)
    s.channel("ctl", "armctl")
    s.channel("motor", "motor_server")
    s.channel("safety", "safety_monitor")
    s.semaphore("log_sem", 1)
    s.mutex("log_lock", inherit=True)

    def sensor_reader(k: Kernel):
        t, n = 0.0, 0
        while True:
            t += 500  # 2 kHz encoder
            yield k.sleep_until(t)
            yield k.compute(15, 0.2)
            n += 1
            if n % 2 == 0:  # 1 kHz control tick
                yield k.pulse("ctl", 1)

    def control_loop(k: Kernel):
        while True:
            yield k.receive("ctl")
            yield k.compute(120, 0.15)
            if bug == "inversion":
                yield k.sem_wait("log_sem")
                yield k.compute(10)
                yield k.sem_post("log_sem")
            else:
                yield k.lock("log_lock")
                yield k.compute(10)
                yield k.unlock("log_lock")
            yield k.send("motor")
            yield k.compute(20, 0.2)

    def motor_server(k: Kernel):
        n = 0
        while True:
            m = yield k.receive("motor")
            if m.pulse is not None:
                continue
            n += 1
            if bug == "slow-ipc" and n % 25 == 0:
                yield k.compute(2500)  # flash write inside the reply path
            else:
                yield k.compute(40, 0.2)
            if bug == "msg-deadlock" and m.client == "control_loop":
                yield k.send("safety")  # "are these limits ok?" -> send cycle
            yield k.reply(m.rcvid)

    def safety_monitor(k: Kernel):
        while True:
            m = yield k.receive("safety")
            if m.pulse is not None:
                yield k.send("motor")  # periodic status query
                yield k.compute(20)
            else:
                yield k.compute(20)
                yield k.reply(m.rcvid)

    def telemetry(k: Kernel):
        t, n = 0.0, 0
        while True:
            t += 10_000
            yield k.sleep_until(t)
            n += 1
            yield k.compute(6000 if n % 5 == 0 else 200, 0.05)  # packs stats; heavy every 50 ms

    def logger(k: Kernel):
        t = 9_850.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            if bug == "inversion":
                yield k.sem_wait("log_sem")
                yield k.compute(300)  # writes the log while holding the semaphore
                yield k.sem_post("log_sem")
            else:
                yield k.lock("log_lock")
                yield k.compute(60)  # swap buffers under the lock
                yield k.unlock("log_lock")
                yield k.compute(240)  # write outside the lock

    def diag_burst(k: Kernel):
        t = 33_100.0
        while True:
            yield k.sleep_until(t)
            t += 100_000
            yield k.compute(3000)

    s.thread("sensor_reader", "armctl", 30, sensor_reader)
    s.thread("control_loop", "armctl", 40, control_loop)
    s.thread("telemetry", "armctl", 20, telemetry)
    s.thread("logger", "armctl", 10, logger)
    s.thread("diag_burst", "armctl", 50 if bug == "jitter" else 15, diag_burst)
    s.thread("motor_server", "motor_server", 35, motor_server)
    s.thread("safety_monitor", "safety_monitor", 45, safety_monitor)
    s.timer_pulse("safety", 50_000, 100_170)
    return s.run(dur_ms * 1000, meta={"scenario": f"armctl-{bug or 'fixed'}", "seed": seed})


# --------------------------------------------------------------------------- zoo


def zoo_inversion(inherit: bool = False, seed: int = 2) -> Trace:
    s = Sim(seed)
    if inherit:
        s.mutex("res", inherit=True)
    else:
        s.semaphore("res", 1)
    acq, rel = ("lock", "unlock") if inherit else ("sem_wait", "sem_post")

    def low(k: Kernel):
        t = 0.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield getattr(k, acq)("res")
            yield k.compute(3000)
            yield getattr(k, rel)("res")

    def high(k: Kernel):
        t = 500.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield getattr(k, acq)("res")
            yield k.compute(100)
            yield getattr(k, rel)("res")

    def mid(k: Kernel):
        t = 1_000.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield k.compute(8000)

    proc = "zoo_inherit" if inherit else "zoo_inv"
    s.thread("low", proc, 10, low)
    s.thread("high", proc, 40, high)
    s.thread("mid", proc, 20, mid)
    return s.run(200_000, meta={"scenario": proc})


def zoo_abba(seed: int = 3) -> Trace:
    s = Sim(seed)
    s.mutex("A")
    s.mutex("B")

    def t1(k: Kernel):
        yield k.sleep_until(1000)
        yield k.lock("A")
        yield k.compute(200)
        yield k.lock("B")
        yield k.unlock("B")
        yield k.unlock("A")

    def t2(k: Kernel):
        yield k.sleep_until(1100)
        yield k.lock("B")
        yield k.compute(50)
        yield k.lock("A")
        yield k.unlock("A")
        yield k.unlock("B")

    def bystander(k: Kernel):
        t = 0.0
        while True:
            t += 1000
            yield k.sleep_until(t)
            yield k.compute(50)

    s.thread("worker_a", "zoo_abba", 20, t1)
    s.thread("worker_b", "zoo_abba", 21, t2)
    s.thread("heartbeat", "zoo_abba", 30, bystander)
    return s.run(200_000, meta={"scenario": "zoo_abba"})


def zoo_msg_deadlock(seed: int = 4) -> Trace:
    s = Sim(seed)
    s.channel("a", "srv_a")
    s.channel("b", "srv_b")

    def srv(me: str, other: str, delay: float):
        def prog(k: Kernel):
            while True:
                m = yield k.receive(me)
                if m.pulse is not None:
                    yield k.compute(delay)
                    yield k.send(other)
                else:
                    yield k.compute(30)
                    yield k.reply(m.rcvid)
        return prog

    def client(k: Kernel):
        t = 0.0
        while True:
            t += 2000
            yield k.sleep_until(t)
            yield k.send("a")

    s.thread("srv_a_main", "srv_a", 20, srv("a", "b", 100))
    s.thread("srv_b_main", "srv_b", 21, srv("b", "a", 10))
    s.thread("client", "zoo_client", 15, client)
    s.timer_pulse("a", 1_000_000, 10_000)
    s.timer_pulse("b", 1_000_000, 10_050)
    return s.run(200_000, meta={"scenario": "zoo_msg_deadlock"})


def zoo_jitter(seed: int = 5) -> Trace:
    s = Sim(seed)

    def periodic(k: Kernel):
        t = 0.0
        while True:
            t += 1000
            yield k.sleep_until(t)
            yield k.compute(100, 0.1)

    def hog(k: Kernel):
        t = 5_300.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield k.compute(2500)

    s.thread("rt_task", "zoo_jitter", 30, periodic)
    s.thread("hog", "zoo_jitter", 50, hog)
    return s.run(200_000, meta={"scenario": "zoo_jitter"})


def zoo_starve(seed: int = 6) -> Trace:
    s = Sim(seed)

    def worker(k: Kernel):
        t = 0.0
        while True:
            t += 5000
            yield k.sleep_until(t)
            yield k.compute(200)

    def busy(k: Kernel):
        yield k.sleep_until(10_000)
        yield k.compute(150_000)
        while True:
            yield k.sleep(10_000)

    s.thread("bg_worker", "zoo_starve", 10, worker)
    s.thread("busy_loop", "zoo_starve", 20, busy)
    return s.run(200_000, meta={"scenario": "zoo_starve"})


def zoo_slow_ipc(seed: int = 7) -> Trace:
    s = Sim(seed)
    s.channel("srv", "slow_server")

    def server(k: Kernel):
        n = 0
        while True:
            m = yield k.receive("srv")
            n += 1
            yield k.compute(5000 if n % 10 == 0 else 50)
            yield k.reply(m.rcvid)

    def client(k: Kernel):
        t = 0.0
        while True:
            t += 10_000
            yield k.sleep_until(t)
            yield k.compute(20)
            yield k.send("srv")

    s.thread("server", "slow_server", 25, server)
    s.thread("client", "zoo_client", 30, client)
    return s.run(200_000, meta={"scenario": "zoo_slow_ipc"})


def zoo_clean(seed: int = 8) -> Trace:
    s = Sim(seed)
    s.channel("srv", "clean_server")
    s.mutex("shared", inherit=True)

    def periodic(name_period: float, work: float, lock: bool):
        def prog(k: Kernel):
            t = 0.0
            while True:
                t += name_period
                yield k.sleep_until(t)
                yield k.compute(work, 0.1)
                if lock:
                    yield k.lock("shared")
                    yield k.compute(20)
                    yield k.unlock("shared")
                    yield k.send("srv")
        return prog

    def server(k: Kernel):
        while True:
            m = yield k.receive("srv")
            yield k.compute(30, 0.2)
            yield k.reply(m.rcvid)

    s.thread("fast", "zoo_clean", 40, periodic(1000, 100, True))
    s.thread("medium", "zoo_clean", 30, periodic(5000, 400, True))
    s.thread("slow", "zoo_clean", 10, periodic(20_000, 2000, True))
    s.thread("server", "clean_server", 35, server)
    return s.run(200_000, meta={"scenario": "zoo_clean"})


def zoo_irq(ist_prio: int = 40, seed: int = 9) -> Trace:
    """A 1 kHz device interrupt whose IST thread sits below a CPU-heavy worker (ist_prio=60: fixed)."""
    s = Sim(seed)

    def ist(k: Kernel):
        while True:
            yield k.interrupt_wait(9)
            yield k.compute(40, 0.1)

    def dsp(k: Kernel):
        t = 7_300.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield k.compute(2200)

    s.thread("irq_handler", "zoo_irq", ist_prio, ist)
    s.thread("dsp_worker", "zoo_irq", 50, dsp)
    s.irq_source(9, period_us=1000, offset_us=250, isr_us=3)
    return s.run(200_000, meta={"scenario": "zoo_irq" if ist_prio < 50 else "zoo_irq_ok"})


def zoo_smp_inversion(mids: int = 2, ncpu: int = 2, seed: int = 10) -> Trace:
    """Priority inversion on a multicore: it needs as many medium-priority hogs as there are CPUs.

    mids=2 on 2 CPUs: both cores are busy with medium threads, the semaphore holder cannot run.
    mids=1 on 2 CPUs: the holder runs on the free core, so there is no inversion (negative case).
    """
    s = Sim(seed, ncpu=ncpu)
    s.semaphore("res", 1)

    def low(k: Kernel):
        t = 0.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield k.sem_wait("res")
            yield k.compute(3000)
            yield k.sem_post("res")

    def high(k: Kernel):
        t = 500.0
        while True:
            yield k.sleep_until(t)
            t += 20_000
            yield k.sem_wait("res")
            yield k.compute(100)
            yield k.sem_post("res")

    def mid(start: float):
        def prog(k: Kernel):
            t = start
            while True:
                yield k.sleep_until(t)
                t += 20_000
                yield k.compute(8000)
        return prog

    proc = "zoo_smp"
    s.thread("low", proc, 10, low)
    s.thread("high", proc, 40, high)
    for i in range(mids):
        s.thread(f"mid{i}", proc, 20 + i, mid(1_000.0 + 50 * i))
    return s.run(200_000, meta={"scenario": f"zoo_smp_{mids}mid_{ncpu}cpu"})


# name -> (builder, labels)
SCENARIOS: dict[str, tuple[Callable[[], Trace], dict[str, Any]]] = {
    "armctl-inversion": (lambda: armctl("inversion"), {
        "expected": [{"kind": "priority_inversion",
                      "threads": ["armctl/control_loop", "armctl/logger", "armctl/telemetry"]},
                     {"kind": "missed_deadline", "threads": ["armctl/control_loop"]}],
        "also_ok": ["missed_deadline", "jitter"],
    }),
    "armctl-msg-deadlock": (lambda: armctl("msg-deadlock"), {
        "expected": [{"kind": "msg_deadlock",
                      "threads": ["motor_server/motor_server", "safety_monitor/safety_monitor"]},
                     {"kind": "missed_deadline", "threads": ["armctl/control_loop"]}],
        "also_ok": ["missed_deadline", "starvation"],
    }),
    "armctl-jitter": (lambda: armctl("jitter"), {
        "expected": [{"kind": "missed_deadline",
                      "threads": ["armctl/control_loop", "armctl/diag_burst"]}],
        "also_ok": ["jitter", "missed_deadline"],
    }),
    "armctl-slow-ipc": (lambda: armctl("slow-ipc"), {
        "expected": [{"kind": "slow_ipc", "threads": ["motor_server/motor_server"]},
                     {"kind": "missed_deadline", "threads": ["armctl/control_loop"]}],
        "also_ok": ["missed_deadline", "jitter"],
    }),
    "armctl-fixed": (lambda: armctl(None), {"expected": []}),
    "zoo-inversion": (lambda: zoo_inversion(False), {
        "expected": [{"kind": "priority_inversion",
                      "threads": ["zoo_inv/high", "zoo_inv/low", "zoo_inv/mid"]}],
        "also_ok": ["missed_deadline"],
    }),
    "zoo-inherit-ok": (lambda: zoo_inversion(True), {"expected": [], "also_ok": ["missed_deadline"]}),
    "zoo-abba": (zoo_abba, {
        "expected": [{"kind": "deadlock", "threads": ["zoo_abba/worker_a", "zoo_abba/worker_b"]}],
    }),
    "zoo-msg-deadlock": (zoo_msg_deadlock, {
        "expected": [{"kind": "msg_deadlock", "threads": ["srv_a/srv_a_main", "srv_b/srv_b_main"]}],
    }),
    "zoo-jitter": (zoo_jitter, {
        "expected": [{"kind": "jitter", "threads": ["zoo_jitter/rt_task"]}],
        "also_ok": ["missed_deadline"],
    }),
    "zoo-starve": (zoo_starve, {
        "expected": [{"kind": "starvation", "threads": ["zoo_starve/bg_worker"]}],
        "also_ok": ["missed_deadline", "jitter"],
    }),
    "zoo-slow-ipc": (zoo_slow_ipc, {
        "expected": [{"kind": "slow_ipc", "threads": ["slow_server/server"]}],
        "also_ok": ["missed_deadline"],
    }),
    "zoo-clean": (zoo_clean, {"expected": []}),
    "zoo-irq": (zoo_irq, {
        "expected": [{"kind": "irq_latency", "threads": ["zoo_irq/irq_handler", "zoo_irq/dsp_worker"]}],
        "also_ok": ["jitter", "missed_deadline"],
    }),
    "zoo-irq-ok": (lambda: zoo_irq(60), {"expected": []}),
    "zoo-smp-inversion": (zoo_smp_inversion, {
        "expected": [{"kind": "priority_inversion", "threads": ["zoo_smp/high", "zoo_smp/low"]}],
        "also_ok": ["missed_deadline", "jitter"],
    }),
    "zoo-smp-ok": (lambda: zoo_smp_inversion(mids=1), {"expected": [], "also_ok": ["missed_deadline"]}),
}
