"""A small single-CPU, strict-priority QNX-like scheduler that emits KEVIN JSONL events.

Purpose: realistic *synthetic* traces for tests, the eval and the demo before real captures
from a QNX 8.0 target exist (and, later, the base for the what-if simulator). It models:
FIFO priority scheduling with preemption, semaphores (no inheritance), mutexes with optional
PTHREAD_PRIO_INHERIT, synchronous MsgSend/MsgReceive/MsgReply with server priority
inheritance, pulses, nanosleep and periodic timer pulses.

Every trace produced here is labelled ``"synthetic": true`` in its header.

Thread programs are generators that yield ops built by ``Kernel`` and receive results:

    def control_loop(k):
        while True:
            msg = yield k.receive("ctl")
            yield k.compute(120)
            yield k.send("motor")
"""

from __future__ import annotations

import heapq
import random
from collections import deque
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any

from ..ingest.events import Trace
from .builder import TraceBuilder

Op = tuple[Any, ...]
Program = Callable[["Kernel"], Generator[Op, Any, None]]


@dataclass
class Recv:
    rcvid: int
    client: str | None
    pulse: int | None
    payload: Any = None


@dataclass
class _Thread:
    name: str
    proc: str
    pid: int
    tid: int
    base: int
    gen: Generator[Op, Any, None]
    state: str = "READY"
    remaining: int = 0
    result: Any = None
    ready_seq: int = 0
    serving: _Thread | None = None
    blocked_on: Any = None
    prio_emitted: int = -1
    cpu: int = 0
    runmask: int = 0  # allowed CPUs as a bitmask (QNX runmask); 0 = any


@dataclass
class _Sem:
    name: str
    addr: str
    count: int
    waiters: list[_Thread] = field(default_factory=list)


@dataclass
class _Mutex:
    name: str
    addr: str
    inherit: bool
    owner: _Thread | None = None
    waiters: list[_Thread] = field(default_factory=list)


@dataclass
class _Chan:
    name: str
    proc: str
    pid: int
    chid: int
    queue: deque[Any] = field(default_factory=deque)
    receivers: deque[_Thread] = field(default_factory=deque)


@dataclass
class _Msg:
    client: _Thread
    payload: Any


class Kernel:
    """Op constructors handed to thread programs."""

    def __init__(self, sim: Sim):
        self._sim = sim

    def now(self) -> float:
        return self._sim.t / 1000.0

    @staticmethod
    def compute(us: float, jitter: float = 0.0) -> Op:
        return ("compute", us, jitter)

    @staticmethod
    def sleep_until(t_us: float) -> Op:
        return ("sleep_until", t_us)

    def sleep(self, us: float) -> Op:
        return ("sleep_until", self.now() + us)

    @staticmethod
    def sem_wait(name: str) -> Op:
        return ("sem_wait", name)

    @staticmethod
    def sem_post(name: str) -> Op:
        return ("sem_post", name)

    @staticmethod
    def lock(name: str) -> Op:
        return ("lock", name)

    @staticmethod
    def unlock(name: str) -> Op:
        return ("unlock", name)

    @staticmethod
    def send(chan: str, payload: Any = None) -> Op:
        return ("send", chan, payload)

    @staticmethod
    def receive(chan: str) -> Op:
        return ("receive", chan)

    @staticmethod
    def reply(rcvid: int) -> Op:
        return ("reply", rcvid)

    @staticmethod
    def interrupt_wait(irq: int) -> Op:
        """Block in INTR until ``irq`` fires (an IST thread: InterruptAttachEvent + InterruptWait)."""
        return ("intr_wait", irq)

    @staticmethod
    def pulse(chan: str, code: int = 1) -> Op:
        return ("pulse", chan, code)


class Sim:
    def __init__(self, seed: int = 0, ncpu: int = 1):
        self.rng = random.Random(seed)
        self.t = 0
        self.ncpu = ncpu
        self.b = TraceBuilder(ncpu=ncpu)
        self.k = Kernel(self)
        self.threads: list[_Thread] = []
        self.sems: dict[str, _Sem] = {}
        self.mutexes: dict[str, _Mutex] = {}
        self.chans: dict[str, _Chan] = {}
        self.rcvids: dict[int, tuple[_Thread, _Thread]] = {}
        self._timers: list[tuple[int, int, str, Any, int, int]] = []
        self._seq = 0
        self._ready_seq = 0
        self._next_rcvid = 1
        self._connected: set[tuple[int, int]] = set()
        self.on_cpu: list[_Thread | None] = [None] * ncpu
        self._irq_pending: dict[int, int] = {}
        self._assign: dict[int, int] = {}

    # -- setup -------------------------------------------------------------
    def thread(self, name: str, proc: str, prio: int, prog: Program, tid: int | None = None,
               runmask: int = 0) -> None:
        key = self.b.thread(name, prio, proc=proc, tid=tid)
        pid, tid = (int(x) for x in key.split("/"))
        th = _Thread(name, proc, pid, tid, prio, prog(self.k))
        th.runmask = runmask
        self.threads.append(th)
        self._make_ready(th)

    def semaphore(self, name: str, count: int = 0) -> None:
        self.sems[name] = _Sem(name, f"0x{0x8000 + len(self.sems) * 0x40:x}", count)

    def mutex(self, name: str, inherit: bool = True) -> None:
        self.mutexes[name] = _Mutex(name, f"0x{0x9000 + len(self.mutexes) * 0x40:x}", inherit)

    def channel(self, name: str, proc: str) -> None:
        pid = self.b.process(proc)
        self.chans[name] = _Chan(name, proc, pid, chid=len(self.chans) + 1)

    def timer_pulse(self, chan: str, period_us: float, offset_us: float, code: int = 2) -> None:
        self._push(int(offset_us * 1000), "pulse", chan, code, int(period_us * 1000))

    def irq_source(self, irq: int, period_us: float, offset_us: float, isr_us: float = 4.0) -> None:
        """A periodic hardware interrupt: INT_ENTR/INT_EXIT around a short ISR that steals ``isr_us``
        from whatever is running, then wakes the IST thread waiting in InterruptWait."""
        self._push(int(offset_us * 1000), "irq", irq, int(isr_us * 1000), int(period_us * 1000))

    def pulse_at(self, chan: str, t_us: float, code: int = 2) -> None:
        """One external (kernel/timer) pulse at an absolute time: used by the what-if replay."""
        self._push(int(t_us * 1000), "pulse", chan, code, 0)

    def irq_at(self, irq: int, t_us: float, isr_us: float) -> None:
        """One hardware interrupt at an absolute time: used by the what-if replay."""
        self._push(int(t_us * 1000), "irq", irq, int(isr_us * 1000), 0)

    # -- helpers -----------------------------------------------------------
    def _push(self, t: int, kind: str, obj: Any, code: int = 0, period: int = 0) -> None:
        heapq.heappush(self._timers, (t, self._seq, kind, obj, code, period))
        self._seq += 1

    def _eff(self, th: _Thread, depth: int = 0) -> int:
        p = th.base
        if depth > 8:
            return p
        if th.serving is not None:
            p = max(p, self._eff(th.serving, depth + 1))
        for m in self.mutexes.values():
            if m.owner is th and m.inherit:
                for w in m.waiters:
                    p = max(p, self._eff(w, depth + 1))
        return p

    def _emit(self, th: _Thread, cls: str, ev: str, **args: Any) -> None:
        self.b.emit(self.t / 1000.0, th.name, cls, ev, prio=self._eff(th), cpu=th.cpu, **args)

    def _set_state(self, th: _Thread, state: str, **args: Any) -> None:
        th.state = state
        th.prio_emitted = self._eff(th)
        self.b.emit(self.t / 1000.0, th.name, "THREAD", "TH" + state, prio=th.prio_emitted, cpu=th.cpu,
                    **args)

    def _reprio(self, th: _Thread | None, depth: int = 0) -> None:
        if th is None or depth > 8:
            return
        p = self._eff(th)
        if p != th.prio_emitted:
            if th.state in ("READY", "RUNNING"):
                self._set_state(th, th.state)
            else:
                th.prio_emitted = p
            if isinstance(th.blocked_on, _Mutex):
                self._reprio(th.blocked_on.owner, depth + 1)

    def _make_ready(self, th: _Thread) -> None:
        th.blocked_on = None
        th.ready_seq = self._ready_seq
        self._ready_seq += 1
        self._set_state(th, "READY")

    def _connect(self, th: _Thread, ch: _Chan) -> None:
        if (th.pid, ch.chid) not in self._connected:
            self._connected.add((th.pid, ch.chid))
            self._emit(th, "KER_CALL", "ConnectAttach", coid=ch.chid, server_pid=ch.pid, chid=ch.chid)

    def _deliver_pulse(self, ch: _Chan, code: int) -> _Thread | None:
        if ch.receivers:
            r = ch.receivers.popleft()
            self._emit(r, "KER_EXIT", "MsgReceivev", rcvid=0, pulse=code)
            r.result = Recv(0, None, code)
            self._make_ready(r)
            return r
        ch.queue.append(("pulse", code))
        return None

    def _accept(self, server: _Thread, msg: _Msg) -> None:
        rcvid = self._next_rcvid
        self._next_rcvid += 1
        self.rcvids[rcvid] = (msg.client, server)
        server.serving = msg.client
        self._emit(server, "KER_EXIT", "MsgReceivev", rcvid=rcvid,
                   client_pid=msg.client.pid, client_tid=msg.client.tid)
        server.result = Recv(rcvid, msg.client.name, None, msg.payload)

    def _pick_waiter(self, waiters: list[_Thread]) -> _Thread:
        w = max(waiters, key=lambda x: (self._eff(x), -x.ready_seq))
        waiters.remove(w)
        return w

    # -- op execution --------------------------------------------------------
    def _advance(self, th: _Thread) -> None:
        while True:
            try:
                op = th.gen.send(th.result)
            except StopIteration:
                self._set_state(th, "DEAD")
                return
            th.result = None
            if not self._do(th, op):
                return

    def _do(self, th: _Thread, op: Op) -> bool:  # noqa: C901 - one switch over op kinds
        kind = op[0]
        if kind == "compute":
            us, jit = op[1], op[2]
            ns = us * 1000 * (1 + (self.rng.uniform(-jit, jit) if jit else 0))
            th.remaining = max(1, int(ns))
            return False
        if kind == "sleep_until":
            target = int(op[1] * 1000)
            if target <= self.t:
                return True
            self._set_state(th, "NANOSLEEP")
            self._push(target, "wake", th)
            return False
        if kind == "sem_wait":
            s = self.sems[op[1]]
            self._emit(th, "KER_CALL", "SyncSemWait", sync=s.addr)
            if s.count > 0:
                s.count -= 1
                return True
            s.waiters.append(th)
            th.blocked_on = s
            self._set_state(th, "SEM")
            return False
        if kind == "sem_post":
            s = self.sems[op[1]]
            self._emit(th, "KER_CALL", "SyncSemPost", sync=s.addr)
            if s.waiters:
                w = self._pick_waiter(s.waiters)
                self._make_ready(w)
                return self._eff(w) <= self._eff(th)
            s.count += 1
            return True
        if kind == "lock":
            m = self.mutexes[op[1]]
            if m.owner is None:
                m.owner = th  # uncontended: userland fast path, no kernel event (like QNX)
                return True
            self._emit(th, "KER_CALL", "SyncMutexLock", sync=m.addr,
                       owner=f"{m.owner.pid}/{m.owner.tid}")
            m.waiters.append(th)
            th.blocked_on = m
            self._set_state(th, "MUTEX")
            self._reprio(m.owner)
            return False
        if kind == "unlock":
            m = self.mutexes[op[1]]
            if m.waiters:
                self._emit(th, "KER_CALL", "SyncMutexUnlock", sync=m.addr)
                w = self._pick_waiter(m.waiters)
                m.owner = w
                self._make_ready(w)
                self._reprio(th)
                self._reprio(w)
                return self._eff(w) <= self._eff(th)
            m.owner = None
            return True
        if kind == "send":
            ch = self.chans[op[1]]
            self._connect(th, ch)
            self._emit(th, "KER_CALL", "MsgSendv", coid=ch.chid)
            msg = _Msg(th, op[2])
            if ch.receivers:
                r = ch.receivers.popleft()
                self._accept(r, msg)
                self._make_ready(r)
                self._set_state(th, "REPLY")
            else:
                ch.queue.append(msg)
                th.blocked_on = ch
                self._set_state(th, "SEND")
                for r in self.threads:
                    if r.proc == ch.proc:
                        self._reprio(r)
            return False
        if kind == "receive":
            ch = self.chans[op[1]]
            th.serving = None
            self._emit(th, "KER_CALL", "MsgReceivev", chid=ch.chid)
            self._reprio(th)
            if ch.queue:
                item = ch.queue.popleft()
                if isinstance(item, tuple):
                    self._emit(th, "KER_EXIT", "MsgReceivev", rcvid=0, pulse=item[1])
                    th.result = Recv(0, None, item[1])
                else:
                    self._accept(th, item)
                    self._set_state(item.client, "REPLY")
                    self._reprio(th)
                return True
            ch.receivers.append(th)
            self._set_state(th, "RECEIVE")
            return False
        if kind == "reply":
            client, _server = self.rcvids.pop(op[1])
            self._emit(th, "KER_CALL", "MsgReplyv", rcvid=op[1])
            self._emit(client, "KER_EXIT", "MsgSendv", status=0)
            th.serving = None
            self._make_ready(client)
            self._reprio(th)
            return self._eff(client) <= self._eff(th)
        if kind == "intr_wait":
            irq = op[1]
            self._emit(th, "KER_CALL", "InterruptWait")
            if self._irq_pending.get(irq):
                self._irq_pending[irq] -= 1
                return True
            th.blocked_on = ("irq", irq)
            self._set_state(th, "INTR")
            return False
        if kind == "pulse":
            ch = self.chans[op[1]]
            self._connect(th, ch)
            self._emit(th, "KER_CALL", "MsgSendPulse", coid=ch.chid, code=op[2])
            r = self._deliver_pulse(ch, op[2])
            return r is None or self._eff(r) <= self._eff(th)
        raise ValueError(f"unknown op {op!r}")

    # -- main loop -----------------------------------------------------------
    def _fire_timers(self) -> None:
        while self._timers and self._timers[0][0] <= self.t:
            t, _, kind, obj, code, period = heapq.heappop(self._timers)
            if kind == "wake":
                if obj.state == "NANOSLEEP":
                    self._make_ready(obj)
            elif kind == "irq":
                cur = self.on_cpu[0]  # interrupts are delivered to CPU 0
                on = cur.name if cur is not None and cur.state == "RUNNING" else ""
                self.b.irq(t / 1000.0, obj, "INT_ENTR", on)
                if cur is not None and cur.state == "RUNNING":
                    cur.remaining += code  # the ISR steals CPU time from the running thread
                self._push(t + code, "irq_done", obj, 0, 0)
                if period:
                    self._push(t + period, kind, obj, code, period)
            elif kind == "irq_done":
                cur = self.on_cpu[0]
                on = cur.name if cur is not None and cur.state == "RUNNING" else ""
                self.b.irq(t / 1000.0, obj, "INT_EXIT", on)
                ist = next((x for x in self.threads if x.state == "INTR" and x.blocked_on == ("irq", obj)), None)
                if ist is None:
                    self._irq_pending[obj] = self._irq_pending.get(obj, 0) + 1
                else:
                    self._emit(ist, "KER_EXIT", "InterruptWait", irq=obj)
                    self._make_ready(ist)
            else:
                self._deliver_pulse(self.chans[obj], code)
                if period:
                    self._push(t + period, kind, obj, code, period)

    def _select(self) -> list[_Thread]:
        """The highest-priority runnable threads that fit on the CPUs (FIFO within a priority),
        honouring each thread's runmask. Without runmasks: simply the top ncpu threads."""
        ready = [th for th in self.threads if th.state in ("READY", "RUNNING")]
        ready.sort(key=lambda th: (self._eff(th), -th.ready_seq), reverse=True)
        if not any(th.runmask for th in ready):
            return ready[: self.ncpu]
        free = (1 << self.ncpu) - 1
        chosen = []
        self._assign: dict[int, int] = {}
        for th in ready:
            ok = free & (th.runmask or free)
            if ok:
                c = th.cpu if ok >> th.cpu & 1 else (ok & -ok).bit_length() - 1
                free &= ~(1 << c)
                self._assign[id(th)] = c
                chosen.append(th)
            if not free:
                break
        return chosen

    def _dispatch(self) -> None:
        self._assign = {}
        chosen = self._select()
        keep = set(map(id, chosen))
        # Preempt running threads that lost their CPU.
        for c, th in enumerate(self.on_cpu):
            if th is not None and (id(th) not in keep or th.state != "RUNNING"):
                if th.state == "RUNNING":
                    self._set_state(th, "READY")
                self.on_cpu[c] = None
            elif th is not None and self._assign.get(id(th), c) != c:
                self.on_cpu[c] = None  # runmask placement moves it to another CPU (re-placed below)
        # Place newly chosen threads: their last CPU if free, else the lowest free CPU.
        running = {id(th) for th in self.on_cpu if th is not None}
        for th in chosen:
            if id(th) in running:
                continue
            free = [c for c, x in enumerate(self.on_cpu) if x is None]
            c = self._assign.get(id(th), th.cpu if th.cpu in free else free[0])
            self.on_cpu[c] = th
            th.cpu = c
            self._set_state(th, "RUNNING")

    def run(self, until_us: float, meta: dict[str, Any] | None = None) -> Trace:
        until = int(until_us * 1000)
        guard = 0
        while True:
            guard += 1
            if guard > 50_000_000:
                raise RuntimeError("simulation did not converge")
            self._fire_timers()
            self._dispatch()
            if self.t >= until:
                break
            nt = self._timers[0][0] if self._timers else until
            busy = [th for th in self.on_cpu if th is not None]
            if not busy:
                self.t = min(nt, until)
                continue
            done = next((th for th in busy if th.remaining == 0), None)
            if done is not None:
                self._advance(done)
                continue
            t_next = min(self.t + min(th.remaining for th in busy), nt, until)
            for th in busy:
                th.remaining -= t_next - self.t
            self.t = t_next
        return self.b.build(end_us=until_us, meta={"synthetic": True, **(meta or {})})
