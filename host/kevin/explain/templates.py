"""Offline plain-English explanations. Always available; every number comes from the finding.

Event citations use ``[#idx]`` and only ever reference ``finding.evidence``.
"""

from __future__ import annotations

from collections.abc import Callable

from ..findings import Finding


def _cite(f: Finding, n: int | None = None) -> str:
    ev = f.evidence if n is None else f.evidence[:n]
    return " ".join(f"[#{i}]" for i in ev)


def _inferred_note(f: Finding) -> str:
    if f.confidence != "inferred":
        return ""
    how = (f.metrics.get("holder_found_by") or f.metrics.get("ist_found_by")
           or "reconstructed from surrounding events")
    return f" Note: part of this chain is inferred, not observed directly ({how})."


def _occ(f: Finding) -> str:
    if f.occurrences <= 1:
        return ""
    return (f" This happened {f.occurrences} times in the trace (first at "
            f"{f.metrics.get('first_at_ms')} ms, last at {f.metrics.get('last_at_ms')} ms); "
            "the worst occurrence is described.")


def _inversion(f: Finding) -> str:
    m = f.metrics
    H, L, M = f.threads[0], f.threads[1], f.threads[2]
    kind = {"SEM": "semaphore", "MUTEX": "mutex", "CONDVAR": "condition variable"}[m["blocked_on"]]
    why = {
        "SEM": "Semaphores have no owner, so QNX cannot apply priority inheritance to the holder.",
        "MUTEX": "This mutex did not boost its holder, so it is probably set to PTHREAD_PRIO_NONE.",
        "CONDVAR": "Condition-variable waits never inherit priority in QNX.",
    }[m["blocked_on"]]
    return (
        f"{H} (priority {m['h_prio']}) was blocked for {m['blocked_ms']} ms on a {kind} "
        f"held by {L} (priority {m['l_prio']}). {L} was ready to run and release it, but {M} "
        f"(priority {m['m_prio']}), lower than {H} and higher than {L}, kept the CPU for "
        f"{m['preempted_us']} us. That is an unbounded priority inversion: a medium-priority "
        f"thread indirectly stalled a high-priority one. {why} Evidence: {_cite(f)}."
        + _occ(f) + _inferred_note(f)
    )


def _inheritance(f: Finding) -> str:
    m = f.metrics
    return (
        f"{f.threads[0]} waited {m['blocked_us']} us for {f.threads[1]}, but QNX priority "
        f"inheritance boosted {f.threads[1]} to priority {m['boosted_to']} so nothing in between "
        f"could preempt it. This is the system working as designed, not a bug. "
        f"Evidence: {_cite(f)}." + _occ(f)
    )


def _cycle(f: Finding) -> str:
    m = f.metrics
    hops = "; ".join(f"{h['from']} is {h['state']}-blocked on {h['to']}" for h in m["cycle"]
                     if h["state"] != "PROC")
    end = " and was still stuck when the trace ended" if m["persists_to_trace_end"] else ""
    dep = ""
    if m["blocked_dependents"]:
        dep = f" Also stalled behind the cycle: {', '.join(m['blocked_dependents'])}."
    if f.kind == "msg_deadlock":
        head = (
            "Message-passing deadlock. QNX MsgSend is synchronous: the sender stays SEND- or "
            "REPLY-blocked until the server receives and replies. Here the servers wait on each "
            "other, so neither can ever reply: "
        )
    else:
        head = "Deadlock: each thread holds a lock the next one needs: "
    return (
        f"{head}{hops}. The cycle lasted {m['stuck_ms']} ms{end}.{dep} Evidence: {_cite(f)}."
        + _inferred_note(f)
    )


def _skipped(f: Finding) -> str:
    m = f.metrics
    ran = ", ".join(f"{p['thread']} ({p['us']} us)" for p in m.get("ran_instead", [])[:2])
    who = f" Meanwhile the CPU ran {ran}." if ran else ""
    return (
        f"{f.threads[0]} must run every {m['period_us']} us (configured period), but it did not run "
        f"at all for {m['longest_gap_us']} us: {m['skipped_periods']} period(s) were skipped in "
        f"{m['gaps']} gap(s). Its activations weren't late, they never happened, e.g. because the "
        f"event that wakes it was itself delayed.{who} Evidence: {_cite(f)}." + _cause(f)
    )


def _missed(f: Finding) -> str:
    m = f.metrics
    if "skipped_periods" in m:
        return _skipped(f)
    parts = []
    for b in m.get("blocked_on", []):
        who = f" waiting for {b['waiting_for']}" if b.get("waiting_for") else ""
        parts.append(f"{b['us']} us in {b['state']}{who}")
    for p in m.get("preempted_by", [])[:2]:
        parts.append(f"{p['us']} us of CPU taken by {p['thread']}")
    detail = ("During the worst activation it spent " + ", ".join(parts) + ".") if parts else ""
    src = "configured" if m["period_source"] == "configured" else "inferred from its wake-ups"
    late = "" if m.get("completed", True) else " It never finished before the trace ended."
    return (
        f"{f.threads[0]} runs every {m['period_us']} us (period {src}) and must finish within "
        f"{m['deadline_us']} us. {m['misses']} of {m['activations']} activations "
        f"({m['miss_rate_pct']}%) were late; the worst took {m['worst_response_ms']} ms.{late} "
        f"{detail} Evidence: {_cite(f)}." + _lost(f) + _cause(f)
    )


def _lost(f: Finding) -> str:
    n = f.metrics.get("unverifiable_activations")
    return (f" {n} activations were left out because the trace lost events inside them." if n else "")


def _cause(f: Finding) -> str:
    c = f.metrics.get("likely_cause")
    return f" Likely root cause (separate finding): {c}." if c else ""


def _jitter(f: Finding) -> str:
    m = f.metrics
    who = ", ".join(f"{p['thread']} ({p['us']} us)" for p in m.get("preempted_by", [])[:2])
    return (
        f"{f.threads[0]} woke up on time but waited {m['worst_wake_latency_ms']} ms before it got "
        f"the CPU (budget {m['max_latency_us']} us; p99 {m['p99_latency_us']} us). "
        f"{m['late_wakeups']} wake-ups were late." + (f" It was kept off the CPU by {who}." if who else "")
        + f" Evidence: {_cite(f)}." + _lost(f) + _cause(f)
    )


def _starvation(f: Finding) -> str:
    m = f.metrics
    who = ", ".join(f"{r['thread']} ({r['ms']} ms)" for r in m["ran_instead"])
    return (
        f"{f.threads[0]} (priority {m['prio']}) was READY for {m['ready_ms']} ms without "
        f"running." + (f" The CPU went to {who}." if who else "") + f" Evidence: {_cite(f)}."
        + _occ(f)
    )


def _slow_ipc(f: Finding) -> str:
    m = f.metrics
    extra = ""
    if m["server_blocked"]:
        extra = " While handling it the server itself was blocked (" + ", ".join(
            f"{b['state']} {b['us']} us" for b in m["server_blocked"]) + ")."
    return (
        f"{m['client']} sent a message to {m['server']}, which took {m['reply_latency_ms']} ms "
        f"to reply (budget {m['budget_us']} us). {m['client']} was REPLY-blocked the whole time."
        f"{extra} Evidence: {_cite(f)}." + _occ(f) + _inferred_note(f)
    )


def _irq(f: Finding) -> str:
    m = f.metrics
    who = ", ".join(f"{p['thread']} ({p['us']} us)" for p in m.get("preempted_by", [])[:2])
    return (
        f"IRQ {m['irq']} fired and its ISR took {m['isr_us']} us, but its handler thread {f.threads[0]} "
        f"only started running {m['latency_us']} us after the interrupt (budget {m['budget_us']} us): it "
        f"was ready for {m['ready_to_run_us']} us without the CPU."
        + (f" The CPU went to {who}." if who else "")
        + f" Evidence: {_cite(f)}." + _occ(f) + _inferred_note(f)
    )


TEMPLATES: dict[str, Callable[[Finding], str]] = {
    "priority_inversion": _inversion,
    "priority_inheritance": _inheritance,
    "deadlock": _cycle,
    "msg_deadlock": _cycle,
    "missed_deadline": _missed,
    "jitter": _jitter,
    "starvation": _starvation,
    "slow_ipc": _slow_ipc,
    "irq_latency": _irq,
}


def template_explanation(f: Finding) -> str:
    fn = TEMPLATES.get(f.kind)
    if fn is None:
        return f"{f.title}. Evidence: {_cite(f)}."
    return fn(f)
