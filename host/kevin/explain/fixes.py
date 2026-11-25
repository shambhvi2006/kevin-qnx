"""Fix snippets in C, per finding kind. The LLM may tailor wording later, never the fix kind."""

from __future__ import annotations

from ..findings import Finding

_INHERIT = """\
/* Replace the semaphore / PRIO_NONE mutex with a priority-inheritance mutex */
pthread_mutexattr_t a;
pthread_mutexattr_init(&a);
pthread_mutexattr_setprotocol(&a, PTHREAD_PRIO_INHERIT);
pthread_mutex_init(&log_lock, &a);

/* ...and keep the critical section short: copy under the lock, do I/O outside it */
pthread_mutex_lock(&log_lock);
memcpy(local, shared_buf, len);
pthread_mutex_unlock(&log_lock);
write(fd, local, len);
"""

_LOCK_ORDER = """\
/* Always take locks in the same global order (A before B) */
pthread_mutex_lock(&lock_a);
pthread_mutex_lock(&lock_b);
/* ... */
pthread_mutex_unlock(&lock_b);
pthread_mutex_unlock(&lock_a);

/* or back off instead of blocking forever */
struct timespec to; clock_gettime(CLOCK_MONOTONIC, &to); to.tv_nsec += 1000000;
if (pthread_mutex_timedlock_monotonic(&lock_b, &to) != EOK) { /* release lock_a, retry */ }
"""

_PULSE = """\
/* Break the send cycle: notify the other server asynchronously with a pulse */
MsgSendPulse(safety_coid, getprio(0), PULSE_CODE_CHECK_LIMITS, cmd_id);

/* and bound any remaining blocking send */
uint64_t timeout_ns = 2000000; /* 2 ms */
TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, NULL, &timeout_ns, NULL);
if (MsgSend(coid, &msg, sizeof msg, &reply, sizeof reply) == -1 && errno == ETIMEDOUT) {
    /* degrade safely */
}
"""

_PRIO = """\
/* Run non-critical work below the control loop */
struct sched_param sp = { .sched_priority = 15 };
pthread_setschedparam(pthread_self(), SCHED_RR, &sp);

/* or cap its CPU budget with the sporadic server policy */
sp.sched_ss_low_priority = 10;
sp.sched_ss_max_repl = 5;
sp.sched_ss_repl_period = (struct timespec){ .tv_nsec = 10000000 };  /* 10 ms */
sp.sched_ss_init_budget = (struct timespec){ .tv_nsec = 2000000 };   /* 2 ms */
pthread_setschedparam(pthread_self(), SCHED_SPORADIC, &sp);
"""

_REPLY_FIRST = """\
/* Reply first, then do the slow work outside the client's critical path */
rcvid = MsgReceive(chid, &msg, sizeof msg, NULL);
MsgReply(rcvid, EOK, &ack, sizeof ack);
enqueue_for_worker(&msg);   /* worker thread does the flash write */

/* client side: never wait forever on a server */
uint64_t timeout_ns = 500000;
TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_REPLY, NULL, &timeout_ns, NULL);
"""

_IST = """\
/* Give the interrupt's handler thread a priority above everything that may delay it */
struct sched_param sp = { .sched_priority = 60 };
pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);

/* Keep the ISR tiny: let the kernel wake the IST directly */
struct sigevent ev;
SIGEV_INTR_INIT(&ev);
int id = InterruptAttachEvent(irq, &ev, _NTO_INTR_FLAGS_TRK_MSK);
for (;;) {
    InterruptWait(0, NULL);
    handle_device();          /* short; defer heavy work to a lower-priority thread */
    InterruptUnmask(irq, id);
}
"""

SNIPPETS = {
    "priority_inversion": _INHERIT,
    "deadlock": _LOCK_ORDER,
    "msg_deadlock": _PULSE,
    "jitter": _PRIO,
    "starvation": _PRIO,
    "slow_ipc": _REPLY_FIRST,
    "irq_latency": _IST,
}


def fix_snippet(f: Finding) -> str | None:
    if f.kind == "missed_deadline":
        # The fix for a missed deadline depends on its cause: point at the cause's fix.
        m = f.metrics
        if any(b.get("state") in ("SEM", "MUTEX", "CONDVAR") for b in m.get("blocked_on", [])):
            return _INHERIT
        if any(b.get("state") in ("SEND", "REPLY") for b in m.get("blocked_on", [])):
            return _REPLY_FIRST
        if m.get("preempted_by"):
            return _PRIO
        return None
    return SNIPPETS.get(f.kind)
