/*
 * kevin-export: convert a QNX tracelogger .kev file into KEVIN JSONL (CLAUDE.md §6).
 *
 *   kevin-export trace.kev > trace.jsonl
 *   kevin-export -           (read the .kev stream from stdin, for `tracelogger -f -`)
 *
 * Uses libtraceparser (-l traceparser), checked against the QNX SDP 8.0 headers
 * <sys/traceparser.h>, <sys/trace.h>, <sys/kercalls.h>, <sys/states.h>. Emits one JSON object per
 * event:
 *   {"idx":N,"t_ns":T,"cpu":C,"cls":"THREAD","ev":"THRUNNING","pid":P,"tid":T,"prio":X,"args":{...}}
 * plus header records {"header":true,...} (names arrive as the trace mentions them; the host
 * loader merges every header record).
 *
 * The event payload layouts (which word holds what) are still TODO(verify) against real traces:
 * every event also carries its raw words in "args.raw" so the host can be corrected without
 * re-capturing. Unknown events are written as "ev":"UNKNOWN_<n>"; never dropped.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/kercalls.h>
#include <sys/neutrino.h>
#include <sys/states.h>
#include <sys/trace.h>
#include <sys/traceparser.h>

#define MAX_CPUS 64
#define MAX_RAW 16

typedef struct traceparser_state tp_t;

typedef struct {
    uint64_t idx;
    uint64_t cycles_per_sec;
    int have_header;
    uint32_t time_msb[MAX_CPUS];
    uint32_t last_lsb[MAX_CPUS];
    int32_t run_pid[MAX_CPUS];
    int32_t run_tid[MAX_CPUS];
    unsigned last_header, last_time, last_w0; /* drop the same event delivered twice */
    FILE *out;
} exp_state_t;

/* ---------------------------------------------------------------- JSON helpers */

static void json_str(FILE *o, const char *s, size_t max)
{
    fputc('"', o);
    for (size_t i = 0; i < max && s[i]; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"' || c == '\\') {
            fputc('\\', o);
            fputc(c, o);
        } else if (c < 0x20 || c > 0x7e) {
            fprintf(o, "\\u%04x", c);
        } else {
            fputc(c, o);
        }
    }
    fputc('"', o);
}

/* Header values become valid once traceparser() has read the file header, i.e. by the first
 * callback. Their encoding is not documented in the header file: accept 4- or 8-byte integers or
 * a decimal string. TODO(verify) on a real trace. */
static uint64_t info_u64(tp_t *tp, info_modes_t key, uint64_t dflt)
{
    unsigned len = 0;
    const void *p = traceparser_get_info(tp, key, &len);
    if (p == NULL) {
        return dflt;
    }
    /* On QNX 8.0 the header values are decimal strings (cycles/sec came back as ASCII digits). */
    const char *cs = p;
    if (cs[0] >= '0' && cs[0] <= '9') {
        char buf[32];
        size_t n = strnlen(cs, sizeof buf - 1);
        memcpy(buf, cs, n);
        buf[n] = '\0';
        return (uint64_t)strtoull(buf, NULL, 10);
    }
    if (len == sizeof(uint64_t)) {
        uint64_t v;
        memcpy(&v, p, sizeof v);
        return v;
    }
    if (len == sizeof(uint32_t)) {
        uint32_t v;
        memcpy(&v, p, sizeof v);
        return v;
    }
    char buf[32];
    size_t n = len < sizeof buf - 1 ? len : sizeof buf - 1;
    memcpy(buf, p, n);
    buf[n] = '\0';
    char *end = NULL;
    unsigned long long v = strtoull(buf, &end, 0);
    return end != buf ? (uint64_t)v : dflt;
}

static void header(exp_state_t *st, tp_t *tp)
{
    if (st->have_header) {
        return;
    }
    st->have_header = 1;
    st->cycles_per_sec = info_u64(tp, _TRACEPARSER_INFO_CYCLES_PER_SEC, 0);
    uint64_t ncpu = info_u64(tp, _TRACEPARSER_INFO_CPU_NUM, 1);
    fprintf(st->out,
            "{\"header\":true,\"ncpu\":%" PRIu64 ",\"cycles_per_sec\":%" PRIu64
            ",\"exporter\":\"kevin-export 0.2\"}\n",
            ncpu, st->cycles_per_sec);
}

/* 64-bit cycle count for this event: the library's own clock if it agrees with the 32-bit
 * timestamp, else our per-CPU wrap tracking. */
static uint64_t to_ns(exp_state_t *st, tp_t *tp, unsigned cpu, unsigned lsb)
{
    if (cpu >= MAX_CPUS) {
        cpu = 0;
    }
    uint64_t cycles;
    unsigned len = 0;
    const void *clk = traceparser_get_info(tp, _TRACEPARSER_INFO_CLK, &len);
    uint64_t c64 = 0;
    if (clk != NULL && len >= sizeof c64) {
        memcpy(&c64, clk, sizeof c64);
    }
    if (clk != NULL && (uint32_t)c64 == lsb) {
        cycles = c64;
    } else {
        if (lsb < st->last_lsb[cpu] && (st->last_lsb[cpu] - lsb) > 0x80000000u) {
            st->time_msb[cpu]++;
        }
        cycles = ((uint64_t)st->time_msb[cpu] << 32) | lsb;
    }
    st->last_lsb[cpu] = lsb;
    if (st->cycles_per_sec == 0) {
        return cycles;
    }
    uint64_t sec = cycles / st->cycles_per_sec;
    uint64_t rem = cycles % st->cycles_per_sec;
    return sec * 1000000000ull + (rem * 1000000000ull) / st->cycles_per_sec;
}

static int duplicate(exp_state_t *st, unsigned header_w, unsigned time, const unsigned *buf, unsigned len)
{
    unsigned w0 = len > 0 ? buf[0] : 0;
    if (header_w == st->last_header && time == st->last_time && w0 == st->last_w0 && st->idx > 0) {
        return 1;
    }
    st->last_header = header_w;
    st->last_time = time;
    st->last_w0 = w0;
    return 0;
}

static void begin(exp_state_t *st, uint64_t t_ns, unsigned cpu, const char *cls, const char *ev,
                  int pid, int tid, int prio)
{
    fprintf(st->out, "{\"idx\":%" PRIu64 ",\"t_ns\":%" PRIu64 ",\"cpu\":%u,\"cls\":\"%s\",\"ev\":", st->idx++,
            t_ns, cpu, cls);
    json_str(st->out, ev, 64);
    fprintf(st->out, ",\"pid\":%d,\"tid\":%d", pid, tid);
    if (prio >= 0) {
        fprintf(st->out, ",\"prio\":%d", prio);
    }
}

static void raw_args(exp_state_t *st, const unsigned *buf, unsigned len, int first)
{
    fputs(first ? "" : ",", st->out);
    fputs("\"raw\":[", st->out);
    for (unsigned i = 0; i < len && i < MAX_RAW; i++) {
        fprintf(st->out, "%s\"0x%x\"", i ? "," : "", buf[i]);
    }
    fputc(']', st->out);
}

/* ---------------------------------------------------------------- PROCESS / THREAD class */

static const char *thread_state_name(unsigned s)
{
    switch (s) {
    case STATE_DEAD: return "THDEAD";
    case STATE_RUNNING: return "THRUNNING";
    case STATE_READY: return "THREADY";
    case STATE_STOPPED: return "THSTOPPED";
    case STATE_SEND: return "THSEND";
    case STATE_RECEIVE: return "THRECEIVE";
    case STATE_REPLY: return "THREPLY";
    case STATE_MQ_SEND: return "THMQ_SEND";
    case STATE_MQ_RECEIVE: return "THMQ_RECEIVE";
    case STATE_WAITPAGE: return "THWAITPAGE";
    case STATE_SIGSUSPEND: return "THSIGSUSPEND";
    case STATE_SIGWAITINFO: return "THSIGWAITINFO";
    case STATE_NANOSLEEP: return "THNANOSLEEP";
    case STATE_MUTEX: return "THMUTEX";
    case STATE_CONDVAR: return "THCONDVAR";
    case STATE_JOIN: return "THJOIN";
    case STATE_INTR: return "THINTR";
    case STATE_SEM: return "THSEM";
    case STATE_WAITCTX: return "THWAITCTX";
    case STATE_RWLOCK_READ: return "THRWLOCK_READ";
    case STATE_RWLOCK_WRITE: return "THRWLOCK_WRITE";
    case STATE_BARRIER: return "THBARRIER";
    case STATE_PIPE: return "THPIPE";
    case STATE_CREATE: return "THCREATE";
    case STATE_DESTROY: return "THDESTROY";
    case STATE_MUON_MUTEX: return "THMUON_MUTEX";
    case STATE_TRACEBUFFER: return "THTRACEBUFFER";
    case STATE_INTR_ATTACH_EV: return "THINTR_ATTACH_EV";
    case STATE_TIMER_DELEGATE: return "THTIMER_DELEGATE";
    case STATE_SEND_NOTIFY: return "THSEND_NOTIFY";
    default: return NULL;
    }
}

static void name_record(exp_state_t *st, const char *key, const unsigned *buf, unsigned len, unsigned first_word)
{
    if (len <= first_word) {
        return;
    }
    const char *nm = (const char *)&buf[first_word];
    size_t max = (size_t)(len - first_word) * sizeof(unsigned);
    size_t n = strnlen(nm, max);
    const char *base = nm;
    for (size_t i = 0; i < n; i++) {
        if (nm[i] == '/') {
            base = nm + i + 1;
        }
    }
    fprintf(st->out, "{\"header\":true,\"names\":{\"%s\":", key);
    json_str(st->out, base, n - (size_t)(base - nm));
    fputs("}}\n", st->out);
}

static int on_prth(tp_t *tp, void *ud, unsigned hdr, unsigned time, unsigned *buf, unsigned len)
{
    exp_state_t *st = ud;
    header(st, tp);
    if (duplicate(st, hdr, time, buf, len)) {
        return EOK;
    }
    unsigned cpu = _NTO_TRACE_GETCPU(hdr);
    unsigned ev = _NTO_TRACE_GETEVENT(hdr);
    uint64_t t = to_ns(st, tp, cpu, time);
    char key[32];

    /* Names. TODO(verify): CREATE_P_NAME = (ppid, pid, path...), NAME_T = (pid, tid, name...) */
    if (ev == _TRACE_PR_TH_CREATE_P_NAME && len > 2) {
        snprintf(key, sizeof key, "%u", buf[1]);
        name_record(st, key, buf, len, 2);
    } else if (ev == _TRACE_PR_TH_NAME_T && len > 2) {
        snprintf(key, sizeof key, "%u/%u", buf[0], buf[1]);
        name_record(st, key, buf, len, 2);
    }

    int pid = len > 0 ? (int)buf[0] : 0;
    int tid = len > 1 ? (int)buf[1] : 0;
    const char *name = ev < _TRACE_MAX_TH_STATE_NUM ? thread_state_name(ev) : NULL;
    char unk[32];
    if (name == NULL) {
        snprintf(unk, sizeof unk, "UNKNOWN_PRTH_%u", ev);
        name = unk;
    }
    /* TODO(verify): wide-mode thread state events carry the priority after pid/tid */
    int prio = (name != unk && len > 2) ? (int)(buf[2] & 0xff) : -1;
    if (ev == STATE_RUNNING && cpu < MAX_CPUS) {
        st->run_pid[cpu] = pid;
        st->run_tid[cpu] = tid;
    }
    begin(st, t, cpu, name == unk ? "PROCESS" : "THREAD", name, pid, tid, prio);
    fputs(",\"args\":{", st->out);
    raw_args(st, buf, len, 1);
    fputs("}}\n", st->out);
    return EOK;
}

/* ---------------------------------------------------------------- kernel calls */

static const char *kcall_name(unsigned k)
{
    switch (k) {
    case __KER_MSG_SENDV: return "MsgSendv";
    case __KER_MSG_SENDVNC: return "MsgSendvnc";
    case __KER_MSG_ERROR: return "MsgError";
    case __KER_MSG_RECEIVEV: return "MsgReceivev";
    case __KER_MSG_REPLYV: return "MsgReplyv";
    case __KER_MSG_SEND_PULSE: return "MsgSendPulse";
    case __KER_MSG_RECEIVEPULSEV: return "MsgReceivePulsev";
    case __KER_CONNECT_ATTACH: return "ConnectAttach";
    case __KER_THREAD_CREATE: return "ThreadCreate";
    case __KER_INTERRUPT_WAIT: return "InterruptWait";
    case __KER_TIMER_TIMEOUT: return "TimerTimeout";
    case __KER_SYNC_MUTEX_LOCK: return "SyncMutexLock";
    case __KER_SYNC_MUTEX_UNLOCK: return "SyncMutexUnlock";
    case __KER_SYNC_CONDVAR_WAIT: return "SyncCondvarWait";
    case __KER_SYNC_CONDVAR_SIGNAL: return "SyncCondvarSignal";
    case __KER_SYNC_SEM_POST: return "SyncSemPost";
    case __KER_SYNC_SEM_WAIT: return "SyncSemWait";
    case __KER_SCHED_SET: return "SchedSet";
    default: return NULL;
    }
}

/* Decode the arguments KEVIN needs. TODO(verify) every word offset against real traces: with
 * _NTO_TRACE_KERCALL64 set, pointer-sized arguments take two words. */
static void kcall_args(exp_state_t *st, int enter, int wide, unsigned k, const unsigned *b, unsigned n)
{
    int first = 1;
#define SEP() do { if (!first) fputc(',', st->out); first = 0; } while (0)
    if (enter && (k == __KER_MSG_SENDV || k == __KER_MSG_SENDVNC) && n > 0) {
        SEP(); fprintf(st->out, "\"coid\":%d", (int)b[0]);
    }
    if (enter && k == __KER_MSG_SEND_PULSE && n > 2) {
        SEP(); fprintf(st->out, "\"coid\":%d,\"code\":%d", (int)b[0], (int)b[2]);
    }
    if (!enter && k == __KER_MSG_RECEIVEV && n > 0) {
        SEP(); fprintf(st->out, "\"rcvid\":%d", (int)b[0]);
        if (n > 3) {
            fprintf(st->out, ",\"client_pid\":%d,\"client_tid\":%d", (int)b[2], (int)b[3]);
        }
        if ((int)b[0] == 0) {
            fputs(",\"pulse\":1", st->out);
        }
    }
    if (enter && k == __KER_MSG_RECEIVEV && n > 0) {
        SEP(); fprintf(st->out, "\"chid\":%d", (int)b[0]);
    }
    if (enter && (k == __KER_MSG_REPLYV || k == __KER_MSG_ERROR) && n > 0) {
        SEP(); fprintf(st->out, "\"rcvid\":%d", (int)b[0]);
    }
    if (enter && k == __KER_CONNECT_ATTACH && n > 2) {
        SEP(); fprintf(st->out, "\"server_pid\":%d,\"chid\":%d", (int)b[1], (int)b[2]);
    }
    if (!enter && k == __KER_CONNECT_ATTACH && n > 0) {
        SEP(); fprintf(st->out, "\"coid\":%d", (int)b[0]);
    }
    if (enter && (k == __KER_SYNC_MUTEX_LOCK || k == __KER_SYNC_MUTEX_UNLOCK || k == __KER_SYNC_SEM_WAIT
                  || k == __KER_SYNC_SEM_POST || k == __KER_SYNC_CONDVAR_WAIT || k == __KER_SYNC_CONDVAR_SIGNAL)
        && n > 0) {
        /* with _NTO_TRACE_KERCALL64 the sync pointer is two words (low, high) */
        uint64_t addr = (wide && n > 1) ? ((uint64_t)b[1] << 32) | b[0] : b[0];
        SEP(); fprintf(st->out, "\"sync\":\"0x%" PRIx64 "\"", addr);
        unsigned ow = wide ? 3 : 2;
        if (k == __KER_SYNC_MUTEX_LOCK && n > ow) {
            fprintf(st->out, ",\"owner_raw\":\"0x%x\"", b[ow]);
        }
    }
    raw_args(st, b, n, first);
#undef SEP
}

/* Kernel calls. libtraceparser delivers entries and exits to the same callback (both classes map
 * to one internal class; registering the second replaces the first), so the event code says which:
 * bit 0x80 = exit, bit 0x200 (_NTO_TRACE_KERCALL64) = 64-bit argument words, low 7 bits = the
 * __KER_* number. Seen on the first real QNX 8.0 capture: SyncSemWait enter 597 (0x255), exit 213 (0xd5). */
#define KEVIN_KCALL_EXIT 0x80u

static int on_kcall(tp_t *tp, void *ud, unsigned hdr, unsigned time, unsigned *buf, unsigned len)
{
    exp_state_t *st = ud;
    header(st, tp);
    if (duplicate(st, hdr, time, buf, len)) {
        return EOK;
    }
    unsigned cpu = _NTO_TRACE_GETCPU(hdr);
    unsigned code = _NTO_TRACE_GETEVENT(hdr);
    int enter = (code & KEVIN_KCALL_EXIT) == 0;
    int wide = (code & _NTO_TRACE_KERCALL64) != 0;
    unsigned k = code & (KEVIN_KCALL_EXIT - 1u);
    uint64_t t = to_ns(st, tp, cpu, time);
    int pid = cpu < MAX_CPUS ? st->run_pid[cpu] : 0;
    int tid = cpu < MAX_CPUS ? st->run_tid[cpu] : 0;
    const char *name = kcall_name(k);
    char unk[32];
    if (name == NULL) {
        snprintf(unk, sizeof unk, "UNKNOWN_KER_%u", k);
        name = unk;
    }
    begin(st, t, cpu, enter ? "KER_CALL" : "KER_EXIT", name, pid, tid, -1);
    fprintf(st->out, ",\"args\":{\"code\":%u,", code);
    kcall_args(st, enter, wide, k, buf, len);
    fputs("}}\n", st->out);
    return EOK;
}

/* ---------------------------------------------------------------- interrupts, comm, control */

/* QNX 8.0 has no ISR entry/exit events: the INT class carries _TRACE_INT_DELIVER (an interrupt
 * delivered to its IST); see <sys/trace.h>. TODO(verify): which word holds the interrupt number. */
static int on_int(tp_t *tp, void *ud, unsigned hdr, unsigned time, unsigned *buf, unsigned len)
{
    exp_state_t *st = ud;
    header(st, tp);
    if (duplicate(st, hdr, time, buf, len)) {
        return EOK;
    }
    unsigned cpu = _NTO_TRACE_GETCPU(hdr);
    unsigned ev = _NTO_TRACE_GETEVENT(hdr);
    char name[32];
    if (ev == _TRACE_INT_DELIVER) {
        snprintf(name, sizeof name, "INT_DELIVER");
    } else {
        snprintf(name, sizeof name, "UNKNOWN_INT_%u", ev);
    }
    begin(st, to_ns(st, tp, cpu, time), cpu, "INT", name, cpu < MAX_CPUS ? st->run_pid[cpu] : 0,
          cpu < MAX_CPUS ? st->run_tid[cpu] : 0, -1);
    fputs(",\"args\":{", st->out);
    if (len > 0) {
        fprintf(st->out, "\"irq\":%u,", buf[0]);
    }
    raw_args(st, buf, len, 1);
    fputs("}}\n", st->out);
    return EOK;
}

static int on_comm(tp_t *tp, void *ud, unsigned hdr, unsigned time, unsigned *buf, unsigned len)
{
    static const char *names[] = {"SND_MESSAGE", "SND_PULSE", "REC_MESSAGE", "REC_PULSE", "SND_PULSE_EXE",
                                  "SND_PULSE_DIS", "SND_PULSE_DEA", "SND_PULSE_UN", "SND_PULSE_QUN",
                                  "SIGNAL", "REPLY_MESSAGE", "ERROR_MESSAGE"};
    exp_state_t *st = ud;
    header(st, tp);
    if (duplicate(st, hdr, time, buf, len)) {
        return EOK;
    }
    unsigned cpu = _NTO_TRACE_GETCPU(hdr);
    unsigned ev = _NTO_TRACE_GETEVENT(hdr);
    char unk[32];
    const char *name = ev < sizeof names / sizeof names[0] ? names[ev] : NULL;
    if (name == NULL) {
        snprintf(unk, sizeof unk, "UNKNOWN_COMM_%u", ev);
        name = unk;
    }
    begin(st, to_ns(st, tp, cpu, time), cpu, "COMM", name, cpu < MAX_CPUS ? st->run_pid[cpu] : 0,
          cpu < MAX_CPUS ? st->run_tid[cpu] : 0, -1);
    fputs(",\"args\":{", st->out);
    raw_args(st, buf, len, 1);
    fputs("}}\n", st->out);
    return EOK;
}

static int on_control(tp_t *tp, void *ud, unsigned hdr, unsigned time, unsigned *buf, unsigned len)
{
    exp_state_t *st = ud;
    header(st, tp);
    (void)time;
    unsigned cpu = _NTO_TRACE_GETCPU(hdr);
    unsigned ev = _NTO_TRACE_GETEVENT(hdr);
    /* TODO(verify): CONTROL TIME carries the msb of the cycle counter in word 0 */
    if (ev == _TRACE_CONTROL_TIME && len > 0 && cpu < MAX_CPUS) {
        st->time_msb[cpu] = buf[0];
    } else if (ev == _TRACE_CONTROL_DROPPED) {
        /* the host turns impossible sequences after this into UNKNOWN gaps */
        begin(st, to_ns(st, tp, cpu, time), cpu, "CONTROL", "DROPPED", 0, 0, -1);
        fputs(",\"args\":{", st->out);
        raw_args(st, buf, len, 1);
        fputs("}}\n", st->out);
    }
    return EOK;
}

/* ---------------------------------------------------------------- main */

/* Event ranges libtraceparser (QNX 8.0) accepts per class, found by probing on the target:
 * kernel-call classes take 0..511 (1023 fails), the INT class only its full range
 * _NTO_TRACE_INTFIRST.._NTO_TRACE_INTLAST, the others 0.._NTO_TRACE_MAX_CODES. */
static int reg(tp_t *tp, exp_state_t *st, tracep_callb_func_t fn, unsigned cls, unsigned lo, unsigned hi, int required)
{
    if (traceparser_cs_range(tp, st, fn, cls, lo, hi) == -1) {
        unsigned len = 0;
        const unsigned *err = traceparser_get_info(tp, _TRACEPARSER_INFO_ERROR, &len);
        fprintf(stderr, "kevin-export: %s: traceparser_cs_range(class %u, %u..%u) failed (error %d)\n",
                required ? "error" : "warning", cls, lo, hi, err ? (int)*err : -1);
        return required ? -1 : 0;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "usage: %s <trace.kev | ->  > trace.jsonl\n", argv[0]);
        return 2;
    }
    /* TODO(verify): traceparser may need a seekable file (_TRACEPARSER_NOT_SEEKABLE) */
    const char *path = strcmp(argv[1], "-") == 0 ? "/dev/stdin" : argv[1];
    static exp_state_t st;
    memset(&st, 0, sizeof st);
    st.out = stdout;

    tp_t *tp = traceparser_init(NULL);
    if (tp == NULL) {
        perror("traceparser_init");
        return 1;
    }
    traceparser_sort(tp, _TRACEPARSER_SORT);
    const unsigned codes = _NTO_TRACE_MAX_CODES, kcodes = 511;
    if (reg(tp, &st, on_prth, _NTO_TRACE_THREAD, 0, codes, 1) == -1
        || reg(tp, &st, on_prth, _NTO_TRACE_PROCESS, 0, codes, 1) == -1
        || reg(tp, &st, on_kcall, _NTO_TRACE_KERCALLENTER, 0, kcodes, 1) == -1
        || reg(tp, &st, on_kcall, _NTO_TRACE_KERCALLEXIT, 0, kcodes, 1) == -1
        || reg(tp, &st, on_int, _NTO_TRACE_INT, _NTO_TRACE_INTFIRST, _NTO_TRACE_INTLAST, 0) == -1
        || reg(tp, &st, on_comm, _NTO_TRACE_COMM, 0, codes, 0) == -1
        || reg(tp, &st, on_control, _NTO_TRACE_CONTROL, 0, codes, 0) == -1) {
        traceparser_destroy(&tp);
        return 1;
    }
    if (traceparser(tp, NULL, path) == -1) {
        unsigned len = 0;
        const char *msg = traceparser_get_info(tp, _TRACEPARSER_INFO_ERROR_STR, &len);
        fprintf(stderr, "kevin-export: traceparser(%s): %s\n", path, msg ? msg : strerror(errno));
        traceparser_destroy(&tp);
        return 1;
    }
    header(&st, tp); /* empty trace: still write the header */
    traceparser_destroy(&tp);
    if (fflush(stdout) != 0) {
        perror("fflush");
        return 1;
    }
    fprintf(stderr, "kevin-export: %" PRIu64 " events\n", st.idx);
    return 0;
}
