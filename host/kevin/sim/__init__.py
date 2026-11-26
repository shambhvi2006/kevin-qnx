"""What-if simulator (CLAUDE.md §7 Tier 3): replay recorded CPU demand under new priorities.

SIMULATION, APPROXIMATE. Each thread's recorded behaviour becomes a program for the synthetic
strict-priority scheduler (``kevin.synth.sim``): CPU bursts are the recorded RUNNING time between kernel
calls, sleeps wake at their recorded absolute times, semaphores / message passing / pulses / interrupt
waits are replayed as the same operations, and external events (timer pulses, interrupts) are injected
at their recorded times. Then the scheduler runs again with the requested priority changes and KEVIN's
detectors are run on the result.

What it cannot know (and so approximates):
* global strict-priority scheduling on the trace's CPU count (no affinity / partitions); recorded
  CPU demand is assumed not to depend on scheduling;
* uncontended mutex locks are invisible in a trace, so a mutex is held from the start of the CPU burst
  before a recorded unlock until that unlock, and a waiter releases after its next burst;
* branches on message content are not replayed: a server replies to whatever it received last.

Pure: no I/O.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any

from ..analysis import Analysis, analyze
from ..diff import DiffResult, diff
from ..findings import ROOT_CAUSE_KINDS
from ..ingest.events import (
    KC_CONNECT,
    KC_MUTEX_LOCK,
    KC_MUTEX_UNLOCK,
    KC_PULSE,
    KC_RECEIVE,
    KC_REPLY,
    KC_SEM_POST,
    KC_SEM_WAIT,
    KC_SEND,
    Trace,
)
from ..synth.sim import Kernel, Op, Recv, Sim

Spec = tuple[Any, ...]  # replay op spec: ("compute", us) | ("sleep_until", us) | ("sem_wait", name) ...


@dataclass
class Plan:
    """Everything needed to re-run a trace in the simulator."""

    threads: dict[str, dict[str, Any]] = field(default_factory=dict)  # key -> {label, proc, prio, ops}
    procs: dict[int, str] = field(default_factory=dict)
    sems: dict[str, int] = field(default_factory=dict)                # name -> initial count
    mutexes: dict[str, bool] = field(default_factory=dict)            # name -> inherit
    channels: dict[str, int] = field(default_factory=dict)            # name -> server pid
    pulses: list[tuple[float, str, int]] = field(default_factory=list)  # (t_us, chan, code)
    irqs: list[tuple[float, int, float]] = field(default_factory=list)  # (t_us, irq, isr_us)
    end_us: float = 0.0
    ncpu: int = 1
    notes: list[str] = field(default_factory=list)


def _us(ns: int) -> float:
    return ns / 1000.0


def build_plan(a: Analysis) -> Plan:  # noqa: C901 - one pass over a thread's events
    tr: Trace = a.trace
    plan = Plan(end_us=_us(tr.t_end))
    plan.ncpu = max(1, tr.ncpu)
    for k, v in tr.names.items():
        if "/" not in k:
            plan.procs[int(k)] = v

    # Connections: (client pid, coid) -> channel name; MsgReceive chid -> channel name.
    # Connections: (client pid, coid) -> channel, over time: real processes detach and reattach, so
    # one coid names different servers at different times (armctl_main on the real target).
    conn: dict[tuple[int, int], list[tuple[int, str]]] = defaultdict(list)
    pending: dict[str, tuple[int, int]] = {}  # thread -> (server pid, chid) awaiting its exit
    for e in tr.events:
        if e.cls == "KER_CALL" and e.ev in KC_CONNECT and "server_pid" in e.args:
            spid = int(e.args["server_pid"]) or e.pid  # pid 0 = this process (a self-connection)
            chid = int(e.args.get("chid", 1))
            if "coid" in e.args:  # synthetic traces carry the coid on the call
                conn[(e.pid, int(e.args["coid"]))].append((e.t_ns, f"{spid}:{chid}"))
                plan.channels[f"{spid}:{chid}"] = spid
            else:
                pending[e.thread] = (spid, chid)
        elif e.cls == "KER_EXIT" and e.ev in KC_CONNECT and e.thread in pending and "coid" in e.args:
            # real QNX 8.0: the server is on the call, the coid on its exit
            spid, chid = pending.pop(e.thread)
            conn[(e.pid, int(e.args["coid"]))].append((e.t_ns, f"{spid}:{chid}"))
            plan.channels[f"{spid}:{chid}"] = spid
    by_idx_txn = {t.idx_send: t for t in a.model.ipc.txns}

    def chan_for_send(e: Any) -> str | None:
        hist = conn.get((e.pid, int(e.args.get("coid", -1))), [])
        k = bisect_right([t for t, _ in hist], e.t_ns) - 1
        ch = hist[k][1] if k >= 0 else None
        txn = by_idx_txn.get(e.idx)
        spid = txn.server_pid if txn is not None else None
        if spid is not None and (ch is None or plan.channels.get(ch) != spid):
            # the COMM events name the server that really got it: trust them over the coid table
            ch = next((c for c, p in plan.channels.items() if p == spid), f"{spid}:1")
            plan.channels.setdefault(ch, spid)
        return ch

    # Which IRQ each IST thread services (inferred by model/irq.py).
    ist_irq: dict[str, int] = {}
    for (ist, irq), _n in Counter((s.ist, s.irq) for s in a.model.irq if s.ist).most_common():
        ist_irq.setdefault(ist, irq)
    for s in a.model.irq:
        if s.t_exit is not None:
            plan.irqs.append((_us(s.t_enter), s.irq, _us(s.t_exit - s.t_enter)))

    no_inherit = {f.metrics.get("sync") for f in a.findings
                  if f.kind == "priority_inversion" and f.metrics.get("blocked_on") == "MUTEX"}

    events_by_th: dict[str, list[Any]] = defaultdict(list)
    for e in tr.events:
        if e.cls in ("THREAD", "KER_CALL", "KER_EXIT") or (e.cls == "COMM" and e.ev == "REC_PULSE"):
            events_by_th[e.thread].append(e)

    owner_locks: dict[str, list[tuple[int, str]]] = defaultdict(list)
    sem_seq: list[tuple[int, str, str, bool]] = []  # (t, sync, "wait"/"post", blocked)
    internal_pulses: dict[str, list[int]] = defaultdict(list)
    pulse_rx: dict[str, list[int]] = defaultdict(list)

    for th in a.model.timeline.threads():
        evs = events_by_th.get(th, [])
        if not evs:
            continue
        ops: list[Spec] = []
        op_t: list[int] = []

        def add(t: int, spec: Spec, _ops: list[Spec] = ops, _ts: list[int] = op_t) -> None:
            _ops.append(spec)
            _ts.append(t)

        acc = 0
        running_since: int | None = None
        first_ready: int | None = None
        sleeping = False
        pid = int(th.split("/")[0])

        def flush(t: int) -> None:
            nonlocal acc, running_since
            if running_since is not None:
                acc += t - running_since
                running_since = t
            if acc > 0:
                add(t, ("compute", _us(acc)))
                acc = 0

        for i, e in enumerate(evs):
            if e.cls == "THREAD":
                st = e.ev[2:]
                if first_ready is None:
                    first_ready = e.t_ns
                if st == "RUNNING":
                    if sleeping:
                        add(e.t_ns, ("sleep_until", _us(e.t_ns)))
                        sleeping = False
                    running_since = e.t_ns
                    continue
                if running_since is not None:
                    acc += e.t_ns - running_since
                    running_since = None
                if st == "READY":
                    if sleeping:
                        add(e.t_ns, ("sleep_until", _us(e.t_ns)))
                        sleeping = False
                    continue
                if st in ("NANOSLEEP", "JOIN", "WAITPAGE", "STOPPED", "CONDVAR", "WAITTHREAD",
                          "SIGSUSPEND", "SIGWAITINFO"):
                    flush(e.t_ns)
                    sleeping = True  # replayed as "blocked until its recorded wake time"
                continue
            if e.cls == "COMM":  # REC_PULSE (real QNX 8.0): a pulse reached this thread
                ch = _last_rx_chan(ops)
                if ch:
                    pulse_rx[ch].append(e.t_ns)
                continue
            if e.cls == "KER_EXIT":
                if e.ev in KC_RECEIVE and e.args.get("pulse") is not None:
                    ch = next((c for c in plan.channels if c == f"{pid}:{e.args.get('chid', '')}"), None)
                    ch = ch or _last_rx_chan(ops)
                    if ch:
                        pulse_rx[ch].append(e.t_ns)
                continue
            # KER_CALL by this thread: close the CPU burst, then the operation.
            flush(e.t_ns)
            nxt = next((x for x in evs[i + 1:] if x.cls == "THREAD"), None)
            blocked_next = nxt.ev[2:] if nxt is not None else None
            sync = str(e.args.get("sync", ""))
            if e.ev in KC_SEM_WAIT:
                add(e.t_ns, ("sem_wait", sync))
                plan.sems.setdefault(sync, 0)
                sem_seq.append((e.t_ns, sync, "wait", blocked_next == "SEM"))
            elif e.ev in KC_SEM_POST:
                add(e.t_ns, ("sem_post", sync))
                plan.sems.setdefault(sync, 0)
                sem_seq.append((e.t_ns, sync, "post", False))
            elif e.ev in KC_MUTEX_LOCK:
                add(e.t_ns, ("lock", sync))
                plan.mutexes.setdefault(sync, sync not in no_inherit)
            elif e.ev in KC_MUTEX_UNLOCK:
                add(e.t_ns, ("unlock", sync))
                plan.mutexes.setdefault(sync, sync not in no_inherit)
            elif e.ev in KC_SEND:
                ch = chan_for_send(e)
                if ch:
                    add(e.t_ns, ("send", ch))
            elif e.ev in KC_RECEIVE:
                ch = f"{pid}:{int(e.args.get('chid', 1))}"
                plan.channels.setdefault(ch, pid)
                add(e.t_ns, ("receive", ch))
            elif e.ev in KC_REPLY:
                add(e.t_ns, ("reply",))
            elif e.ev in KC_PULSE:
                ch = chan_for_send(e)
                if ch:
                    add(e.t_ns, ("pulse", ch, int(e.args.get("code", 1))))
                    internal_pulses[ch].append(e.t_ns)
            elif e.ev == "INTERRUPTWAIT" and th in ist_irq:
                add(e.t_ns, ("intr_wait", ist_irq[th]))
        if running_since is not None:
            acc += tr.t_end - running_since
        if acc > 0:
            add(tr.t_end, ("compute", _us(acc)))
        start = [("sleep_until", _us(first_ready))] if first_ready else []
        label = a.model.label(th)
        prio = next((iv.prio for iv in a.model.timeline.intervals[th] if iv.prio is not None), 10)
        base = min((iv.prio for iv in a.model.timeline.intervals[th] if iv.prio is not None), default=prio)
        cpus = {iv.cpu for iv in a.model.timeline.intervals[th] if iv.state == "RUNNING"}
        mask = sum(1 << c for c in cpus) if 0 < len(cpus) < plan.ncpu else 0
        plan.threads[th] = {"label": label, "proc": label.split("/")[0], "prio": base,
                            "ops": start + ops, "op_t": [0] * len(start) + op_t, "runmask": mask}
        for e in evs:  # a contended lock names its owner: the owner held that mutex by then
            if e.cls == "KER_CALL" and e.ev in KC_MUTEX_LOCK and e.args.get("owner"):
                owner_locks[str(e.args["owner"])].append((e.t_ns, str(e.args.get("sync", ""))))

    for key, t in plan.threads.items():
        ops, op_t = t.pop("ops"), t.pop("op_t")
        for when, sync in sorted(owner_locks.get(key, [])):
            k = max((i + 1 for i, (o, ot) in enumerate(zip(ops, op_t, strict=True))
                     if ot <= when and o[0] != "compute"), default=0)
            iv = a.model.timeline.at(key, when)
            if k > 0 and iv is not None and iv.state not in ("RUNNING", "READY"):
                # The owner was already blocked by its op k-1: it took the lock before that burst.
                k -= 1
                if k > 0 and ops[k - 1][0] == "compute":
                    k -= 1
            if not _holds(ops[:k], sync):
                ops.insert(k, ("lock", sync, "held"))
                op_t.insert(k, when)
        t["ops"] = _pair_mutex_ops(ops)

    # Semaphore initial counts: enough that every recorded non-blocking wait succeeds.
    for name in plan.sems:
        count = init = waiting = 0
        for _, _sync, kind, blocked in sorted(x for x in sem_seq if x[1] == name):
            if kind == "post":
                if waiting:
                    waiting -= 1
                else:
                    count += 1
            elif blocked:
                waiting += 1
            elif count > 0:
                count -= 1
            else:
                init += 1
        plan.sems[name] = init

    # External pulses: pulse receives not explained by a recorded MsgSendPulse.
    for ch, rx in pulse_rx.items():
        sends = sorted(internal_pulses.get(ch, []))
        j = 0
        for t in sorted(rx):
            if j < len(sends) and sends[j] <= t:
                j += 1
                continue
            plan.pulses.append((_us(t), ch, 2))
    plan.pulses.sort()
    return plan


def _last_rx_chan(ops: list[Spec]) -> str | None:
    return next((op[1] for op in reversed(ops) if op[0] == "receive"), None)


def _holds(ops: list[Spec], sync: str) -> bool:
    held = False
    for o in ops:
        if o[0] == "lock" and o[1] == sync:
            held = True
        elif o[0] == "unlock" and o[1] == sync:
            held = False
    return held


def _pair_mutex_ops(ops: list[Spec]) -> list[Spec]:
    """Make every lock/unlock balanced (uncontended locks and unlocks are not in a trace)."""
    out: list[Spec] = []
    held: set[str] = set()
    release_soon: set[str] = set()
    for i, op in enumerate(ops):
        if op[0] == "unlock" and op[1] not in held:
            k = len(out) - 1 if out and out[-1][0] == "compute" else len(out)
            out.insert(k, ("lock", op[1]))
            held.add(op[1])
        out.append(op[:2] if op[0] == "lock" else op)
        if op[0] == "lock":
            held.add(op[1])
            if len(op) > 2:  # owner inferred from a waiter's lock call: held until a recorded unlock
                continue
            nxt = next((o for o in ops[i + 1:] if o[0] != "compute"), None)
            if nxt != ("unlock", op[1]):
                release_soon.add(op[1])  # waiter got it; its own unlock was uncontended (invisible)
        elif op[0] == "unlock":
            held.discard(op[1])
            release_soon.discard(op[1])
        elif op[0] == "compute" and release_soon:
            for m in sorted(release_soon):
                out.append(("unlock", m))
                held.discard(m)
            release_soon.clear()
    return out


def _program(ops: list[Spec]) -> Any:
    def prog(k: Kernel) -> Generator[Op, Any, None]:
        unreplied: deque[int] = deque()
        for op in ops:
            kind = op[0]
            if kind == "compute":
                yield k.compute(op[1])
            elif kind == "sleep_until":
                yield k.sleep_until(op[1])
            elif kind == "reply":
                if unreplied:
                    yield k.reply(unreplied.popleft())
            elif kind == "receive":
                r = yield k.receive(op[1])
                if isinstance(r, Recv) and r.pulse is None and r.rcvid:
                    unreplied.append(r.rcvid)
            elif kind == "send":
                yield k.send(op[1])
            elif kind == "pulse":
                yield k.pulse(op[1], op[2])
            else:  # sem_wait, sem_post, lock, unlock, intr_wait
                yield (kind, op[1])
    return prog


@dataclass
class WhatIf:
    changes: dict[str, int]
    baseline: Analysis            # replay with no changes (fidelity check)
    after: Analysis               # replay with the changes
    result: DiffResult            # baseline -> after
    fidelity: DiffResult          # recorded -> baseline replay
    notes: list[str]


def replay(a: Analysis, plan: Plan, prios: dict[str, int] | None = None) -> Trace:
    sim = Sim(seed=0, ncpu=plan.ncpu)
    for pid, name in sorted(plan.procs.items()):
        sim.b.process(name, pid)
    for name, init in plan.sems.items():
        sim.semaphore(name, init)
        sim.sems[name].addr = name or sim.sems[name].addr
    for name, inherit in plan.mutexes.items():
        sim.mutex(name, inherit)
        sim.mutexes[name].addr = name or sim.mutexes[name].addr
    for ch, spid in plan.channels.items():
        sim.channel(ch, plan.procs.get(spid, f"pid{spid}"))
    for key, t in sorted(plan.threads.items()):
        prio = (prios or {}).get(key, t["prio"])
        sim.thread(key, t["proc"], prio, _program(t["ops"]), tid=int(key.split("/")[1]),
                   runmask=t.get("runmask", 0))
    for t_us, ch, code in plan.pulses:
        if ch in sim.chans:
            sim.pulse_at(ch, t_us, code)
    for t_us, irq, isr in plan.irqs:
        sim.irq_at(irq, t_us, isr)
    out = sim.run(plan.end_us, meta={**a.trace.meta, "synthetic": True, "whatif": True})
    out.source = f"{a.trace.source} (replay{', with changes' if prios else ''})"
    # Thread keys were used as simulator names; restore the recorded thread names.
    for key, name in a.trace.names.items():
        if "/" in key:
            out.names[key] = name
    return out


def parse_set(model_find: Any, sets: list[str]) -> dict[str, int]:
    """'telemetry.prio=12' -> {thread key: 12}."""
    out: dict[str, int] = {}
    for s in sets:
        lhs, sep, val = s.partition("=")
        name, dot, attr = lhs.rpartition(".")
        if not sep or not dot or attr != "prio":
            raise ValueError(f"--set {s!r}: expected <thread>.prio=<0..255>")
        p = int(val)
        if not 0 <= p <= 255:
            raise ValueError(f"--set {s!r}: priority must be 0..255")
        keys = model_find(name)
        if not keys:
            raise ValueError(f"--set {s!r}: no thread named {name!r}")
        for k in keys:
            out[k] = p
    return out


def key_kinds(an: Analysis) -> list[str]:
    """What an unchanged replay must reproduce to be trusted: root causes and findings on threads
    with a configured budget (confidence observed). Inferred symptoms on unconfigured threads
    (a stray jitter on a thread nobody gave a period) are guesses, not part of the check."""
    return sorted({f.kind for f in an.findings if f.severity != "info"
                   and (f.kind in ROOT_CAUSE_KINDS or f.confidence == "observed")})


def faithful(recorded: Analysis, baseline: Analysis) -> bool:
    return key_kinds(recorded) == key_kinds(baseline)


def whatif(a: Analysis, sets: list[str]) -> WhatIf:
    changes = parse_set(a.model.find_thread, sets)
    plan = build_plan(a)
    baseline = analyze(replay(a, plan), a.config)
    after = analyze(replay(a, plan, changes), a.config)
    return WhatIf({a.model.label(k): v for k, v in changes.items()}, baseline, after,
                  diff(baseline, after), diff(a, baseline), plan.notes)
