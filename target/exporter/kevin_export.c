/*
 * kevin-export: convert a QNX tracelogger .kev file into KEVIN JSONL (CLAUDE.md §6).
 *
 *   kevin-export trace.kev > trace.jsonl
 *   kevin-export -           (read the .kev stream from stdin, for `tracelogger -f -`)
 *
 * Uses libtraceparser (-l traceparser). Emits one JSON object per event:
 *   {"idx":N,"t_ns":T,"cpu":C,"cls":"THREAD","ev":"THRUNNING","pid":P,"tid":T,"prio":X,"args":{...}}
 * plus header records {"header":true,...} (names arrive as the trace mentions them; the host
 * loader merges every header record).
 *
 * Everything marked TODO(verify) must be checked against the QNX 8.0 docs:
 *   C Library Reference -> traceparser*(), System Analysis Toolkit guide -> event layouts.
 * Unknown events are written as "ev":"UNKNOWN_<n>" with their raw words; never dropped.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/kercalls.h>
#include <sys/neutrino.h>
#include <sys/trace.h>
#include <sys/traceparser.h>

#define MAX_CPUS 64
#define MAX_RAW 16

typedef struct {
    uint64_t idx;
    uint64_t cycles_per_sec;
    uint32_t time_msb[MAX_CPUS]; /* TODO(verify): per-trace or per-cpu high word from CONTROL TIME events */
    uint32_t last_lsb[MAX_CPUS];
    int32_t run_pid[MAX_CPUS];
    int32_t run_tid[MAX_CPUS];
    FILE *out;
} exp_state_t;

/* ---------------------------------------------------------------- JSON helpers */

static void json_str(FILE *o, const char *s)
{
    fputc('"', o);
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') {
            fputc('\\', o);
            fputc(c, o);
        } else if (c < 0x20) {
            fprintf(o, "\\u%04x", c);
        } else {
            fputc(c, o);
        }
    }
    fputc('"', o);
}

static uint64_t to_ns(exp_state_t *st, unsigned cpu, unsigned lsb)
{
    if (cpu >= MAX_CPUS) {
        cpu = 0;
    }
    if (lsb < st->last_lsb[cpu] && (st->last_lsb[cpu] - lsb) > 0x80000000u) {
        st->time_msb[cpu]++; /* 32-bit wrap without an explicit CONTROL TIME event */
    }
    st->last_lsb[cpu] = lsb;
    uint64_t cycles = ((uint64_t)st->time_msb[cpu] << 32) | lsb;
    if (st->cycles_per_sec == 0) {
        return cycles;
    }
    /* split to avoid 64-bit overflow on long traces */
    uint64_t sec = cycles / st->cycles_per_sec;
    uint64_t rem = cycles % st->cycles_per_sec;
    return sec * 1000000000ull + (rem * 1000000000ull) / st->cycles_per_sec;
}

static void begin(exp_state_t *st, uint64_t t_ns, unsigned cpu, const char *cls, const char *ev,
                  int pid, int tid, int prio)
{
    fprintf(st->out, "{\"idx\":%" PRIu64 ",\"t_ns\":%" PRIu64 ",\"cpu\":%u,\"cls\":\"%s\",\"ev\":", st->idx++,
            t_ns, cpu, cls);
    json_str(st->out, ev);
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

/* ---------------------------------------------------------------- THREAD class */

static const char *thread_ev_name(unsigned ev)
{
    /* TODO(verify): in QNX 8.0 _NTO_TRACE_GETEVENT() returns these _NTO_TRACE_TH* numbers */
    switch (ev) {
    case _NTO_TRACE_THDEAD: return "THDEAD";
    case _NTO_TRACE_THRUNNING: return "THRUNNING";
    case _NTO_TRACE_THREADY: return "THREADY";
    case _NTO_TRACE_THSTOPPED: return "THSTOPPED";
    case _NTO_TRACE_THSEND: return "THSEND";
    case _NTO_TRACE_THRECEIVE: return "THRECEIVE";
    case _NTO_TRACE_THREPLY: return "THREPLY";
    case _NTO_TRACE_THSTACK: return "THSTACK";
    case _NTO_TRACE_THWAITTHREAD: return "THWAITTHREAD";
    case _NTO_TRACE_THWAITPAGE: return "THWAITPAGE";
    case _NTO_TRACE_THSIGSUSPEND: return "THSIGSUSPEND";
    case _NTO_TRACE_THSIGWAITINFO: return "THSIGWAITINFO";
    case _NTO_TRACE_THNANOSLEEP: return "THNANOSLEEP";
    case _NTO_TRACE_THMUTEX: return "THMUTEX";
    case _NTO_TRACE_THCONDVAR: return "THCONDVAR";
    case _NTO_TRACE_THJOIN: return "THJOIN";
    case _NTO_TRACE_THINTR: return "THINTR";
    case _NTO_TRACE_THSEM: return "THSEM";
    case _NTO_TRACE_THCREATE: return "THCREATE";
    case _NTO_TRACE_THDESTROY: return "THDESTROY";
    default: return NULL;
    }
}

static int on_thread(tp_state_t tps, void *ud, unsigned header, unsigned time, unsigned *buf, unsigned len)
{
    (void)tps;
    exp_state_t *st = ud;
    unsigned cpu = _NTO_TRACE_GETCPU(header);
    unsigned ev = _NTO_TRACE_GETEVENT(header);
    uint64_t t = to_ns(st, cpu, time);
    int pid = len > 0 ? (int)buf[0] : 0;
    int tid = len > 1 ? (int)buf[1] : 0;
    /* TODO(verify): wide-mode thread state events carry priority (and policy) after pid/tid */
    int prio = len > 2 ? (int)(buf[2] & 0xff) : -1;
    const char *name = thread_ev_name(ev);
    char unk[32];
    if (name == NULL) {
        snprintf(unk, sizeof unk, "UNKNOWN_%u", ev);
        name = unk;
    }
    if (ev == _NTO_TRACE_THRUNNING && cpu < MAX_CPUS) {
        st->run_pid[cpu] = pid;
        st->run_tid[cpu] = tid;
    }
    begin(st, t, cpu, "THREAD", name, pid, tid, prio);
    fputs(",\"args\":{", st->out);
    raw_args(st, buf, len, 1);
    fputs("}}\n", st->out);
    return EOK;
}

/* ---------------------------------------------------------------- kernel calls */

static const char *kcall_name(unsigned k)
{
    switch (k) {
#ifdef __KER_MSG_SENDV
    case __KER_MSG_SENDV: return "MsgSendv";
#endif
#ifdef __KER_MSG_SENDVNC
    case __KER_MSG_SENDVNC: return "MsgSendvnc";
#endif
#ifdef __KER_MSG_RECEIVEV
    case __KER_MSG_RECEIVEV: return "MsgReceivev";
#endif
#ifdef __KER_MSG_REPLYV
    case __KER_MSG_REPLYV: return "MsgReplyv";
#endif
#ifdef __KER_MSG_ERROR
    case __KER_MSG_ERROR: return "MsgError";
#endif
#ifdef __KER_MSG_SEND_PULSE
    case __KER_MSG_SEND_PULSE: return "MsgSendPulse";
#endif
#ifdef __KER_CONNECT_ATTACH
    case __KER_CONNECT_ATTACH: return "ConnectAttach";
#endif
#ifdef __KER_SYNC_MUTEX_LOCK
    case __KER_SYNC_MUTEX_LOCK: return "SyncMutexLock";
#endif
#ifdef __KER_SYNC_MUTEX_UNLOCK
    case __KER_SYNC_MUTEX_UNLOCK: return "SyncMutexUnlock";
#endif
#ifdef __KER_SYNC_SEM_WAIT
    case __KER_SYNC_SEM_WAIT: return "SyncSemWait";
#endif
#ifdef __KER_SYNC_SEM_POST
    case __KER_SYNC_SEM_POST: return "SyncSemPost";
#endif
#ifdef __KER_SYNC_CONDVAR_WAIT
    case __KER_SYNC_CONDVAR_WAIT: return "SyncCondvarWait";
#endif
#ifdef __KER_SYNC_CONDVAR_SIGNAL
    case __KER_SYNC_CONDVAR_SIGNAL: return "SyncCondvarSignal";
#endif
    default: return NULL;
    }
}

/*
 * Decode the kernel-call arguments KEVIN needs. TODO(verify) every word offset below against
 * the System Analysis Toolkit "Kernel call arguments and return values" table for QNX 8.0.
 */
static void kcall_args(exp_state_t *st, int enter, unsigned k, const unsigned *b, unsigned n, int pid)
{
    int first = 1;
#define SEP() do { if (!first) fputc(',', st->out); first = 0; } while (0)
    (void)pid;
#ifdef __KER_MSG_SENDV
    if (enter && k == __KER_MSG_SENDV && n > 0) { SEP(); fprintf(st->out, "\"coid\":%d", (int)b[0]); }
#endif
#ifdef __KER_MSG_SEND_PULSE
    if (enter && k == __KER_MSG_SEND_PULSE && n > 2) {
        SEP(); fprintf(st->out, "\"coid\":%d,\"code\":%d", (int)b[0], (int)b[2]);
    }
#endif
#ifdef __KER_MSG_RECEIVEV
    if (!enter && k == __KER_MSG_RECEIVEV && n > 0) {
        /* TODO(verify): exit args = rcvid, then _msg_info (pid, tid, ...) in wide mode */
        SEP(); fprintf(st->out, "\"rcvid\":%d", (int)b[0]);
        if (n > 3) fprintf(st->out, ",\"client_pid\":%d,\"client_tid\":%d", (int)b[2], (int)b[3]);
        if ((int)b[0] == 0) fputs(",\"pulse\":1", st->out);
    }
    if (enter && k == __KER_MSG_RECEIVEV && n > 0) { SEP(); fprintf(st->out, "\"chid\":%d", (int)b[0]); }
#endif
#ifdef __KER_MSG_REPLYV
    if (enter && k == __KER_MSG_REPLYV && n > 0) { SEP(); fprintf(st->out, "\"rcvid\":%d", (int)b[0]); }
#endif
#ifdef __KER_CONNECT_ATTACH
    if (enter && k == __KER_CONNECT_ATTACH && n > 2) {
        /* ConnectAttach(nd, pid, chid, index, flags): coid comes back on exit */
        SEP(); fprintf(st->out, "\"server_pid\":%d,\"chid\":%d", (int)b[1], (int)b[2]);
    }
    if (!enter && k == __KER_CONNECT_ATTACH && n > 0) { SEP(); fprintf(st->out, "\"coid\":%d", (int)b[0]); }
#endif
#if defined(__KER_SYNC_MUTEX_LOCK) && defined(__KER_SYNC_SEM_WAIT)
    if (enter && (k == __KER_SYNC_MUTEX_LOCK || k == __KER_SYNC_MUTEX_UNLOCK || k == __KER_SYNC_SEM_WAIT
                  || k == __KER_SYNC_SEM_POST
#ifdef __KER_SYNC_CONDVAR_WAIT
                  || k == __KER_SYNC_CONDVAR_WAIT || k == __KER_SYNC_CONDVAR_SIGNAL
#endif
                  ) && n > 0) {
        SEP(); fprintf(st->out, "\"sync\":\"0x%x\"", b[0]);
        /* TODO(verify): sync->__owner encodes the owning thread; decode to "pid/tid" if possible */
        if (k == __KER_SYNC_MUTEX_LOCK && n > 2) fprintf(st->out, ",\"owner_raw\":\"0x%x\"", b[2]);
    }
#endif
    raw_args(st, b, n, first);
#undef SEP
}

static int on_kcall(tp_state_t tps, void *ud, unsigned header, unsigned time, unsigned *buf, unsigned len, int enter)
{
    (void)tps;
    exp_state_t *st = ud;
    unsigned cpu = _NTO_TRACE_GETCPU(header);
    unsigned k = _NTO_TRACE_GETEVENT(header);
    uint64_t t = to_ns(st, cpu, time);
    int pid = cpu < MAX_CPUS ? st->run_pid[cpu] : 0;
    int tid = cpu < MAX_CPUS ? st->run_tid[cpu] : 0;
    const char *name = kcall_name(k);
    char unk[32];
    if (name == NULL) {
        snprintf(unk, sizeof unk, "UNKNOWN_KER_%u", k);
        name = unk;
    }
    begin(st, t, cpu, enter ? "KER_CALL" : "KER_EXIT", name, pid, tid, -1);
    fputs(",\"args\":{", st->out);
    kcall_args(st, enter, k, buf, len, pid);
    fputs("}}\n", st->out);
    return EOK;
}

static int on_kenter(tp_state_t s, void *u, unsigned h, unsigned t, unsigned *b, unsigned l)
{
    return on_kcall(s, u, h, t, b, l, 1);
}

static int on_kexit(tp_state_t s, void *u, unsigned h, unsigned t, unsigned *b, unsigned l)
{
    return on_kcall(s, u, h, t, b, l, 0);
}

/* ---------------------------------------------------------------- names, interrupts, control */

static int on_process(tp_state_t tps, void *ud, unsigned header, unsigned time, unsigned *buf, unsigned len)
{
    (void)tps;
    (void)time;
    exp_state_t *st = ud;
    unsigned ev = _NTO_TRACE_GETEVENT(header);
    /* TODO(verify): PROCCREATE_NAME = ppid, pid, name...; THNAME = pid, tid, name... */
    if (ev == _NTO_TRACE_PROCCREATE_NAME && len > 2) {
        const char *nm = (const char *)&buf[2];
        const char *base = strrchr(nm, '/');
        fprintf(st->out, "{\"header\":true,\"names\":{\"%u\":", buf[1]);
        json_str(st->out, base ? base + 1 : nm);
        fputs("}}\n", st->out);
    }
#ifdef _NTO_TRACE_PROCTHREAD_NAME
    else if (ev == _NTO_TRACE_PROCTHREAD_NAME && len > 2) {
        fprintf(st->out, "{\"header\":true,\"names\":{\"%u/%u\":", buf[0], buf[1]);
        json_str(st->out, (const char *)&buf[2]);
        fputs("}}\n", st->out);
    }
#endif
    return EOK;
}

static int on_int(tp_state_t tps, void *ud, unsigned header, unsigned time, unsigned *buf, unsigned len)
{
    (void)tps;
    exp_state_t *st = ud;
    unsigned cpu = _NTO_TRACE_GETCPU(header);
    unsigned ev = _NTO_TRACE_GETEVENT(header);
    begin(st, to_ns(st, cpu, time), cpu, "INT",
          ev == _NTO_TRACE_INTENTER ? "INT_ENTR" : ev == _NTO_TRACE_INTEXIT ? "INT_EXIT" : "INT_OTHER",
          cpu < MAX_CPUS ? st->run_pid[cpu] : 0, cpu < MAX_CPUS ? st->run_tid[cpu] : 0, -1);
    fputs(",\"args\":{", st->out);
    if (len > 0) {
        fprintf(st->out, "\"irq\":%u,", buf[0]);
    }
    raw_args(st, buf, len, 1);
    fputs("}}\n", st->out);
    return EOK;
}

static int on_control(tp_state_t tps, void *ud, unsigned header, unsigned time, unsigned *buf, unsigned len)
{
    (void)tps;
    (void)time;
    exp_state_t *st = ud;
    unsigned cpu = _NTO_TRACE_GETCPU(header);
    /* TODO(verify): CONTROLTIME carries (msb, lsb) of the free-running cycle counter */
    if (_NTO_TRACE_GETEVENT(header) == _NTO_TRACE_CONTROLTIME && len > 0 && cpu < MAX_CPUS) {
        for (unsigned c = 0; c < MAX_CPUS; c++) {
            st->time_msb[c] = buf[0];
        }
    }
    return EOK;
}

/* ---------------------------------------------------------------- main */

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "usage: %s <trace.kev | ->  > trace.jsonl\n", argv[0]);
        return 2;
    }
    const char *path = strcmp(argv[1], "-") == 0 ? "/dev/stdin" : argv[1]; /* TODO(verify) */
    static exp_state_t st;
    memset(&st, 0, sizeof st);
    st.out = stdout;

    struct traceparser_state *tp = traceparser_init(NULL);
    if (tp == NULL) {
        perror("traceparser_init");
        return 1;
    }
    unsigned ncpu = 1;
    /* TODO(verify): traceparser_cs_range() signature and the _TRACE_MAX_*_NUM bounds */
    if (traceparser_cs_range(tp, &st, on_thread, _NTO_TRACE_THREAD, 0, _TRACE_MAX_TH_STATE_NUM) == -1
        || traceparser_cs_range(tp, &st, on_kenter, _NTO_TRACE_KERCALLENTER, 0, _TRACE_MAX_KER_CALL_NUM) == -1
        || traceparser_cs_range(tp, &st, on_kexit, _NTO_TRACE_KERCALLEXIT, 0, _TRACE_MAX_KER_CALL_NUM) == -1
        || traceparser_cs_range(tp, &st, on_process, _NTO_TRACE_PROCESS, 0, _TRACE_MAX_PR_STATE_NUM) == -1
        || traceparser_cs_range(tp, &st, on_int, _NTO_TRACE_INT, 0, _TRACE_MAX_INT_STATE_NUM) == -1
        || traceparser_cs_range(tp, &st, on_control, _NTO_TRACE_CONTROL, 0, _TRACE_MAX_CONTROL_STATE_NUM) == -1) {
        perror("traceparser_cs");
        traceparser_destroy(&tp);
        return 1;
    }

    /* header first: cycles per second and cpu count come from the trace file header */
    /* TODO(verify): traceparser_get_info() keys and when they become valid (before/after parse) */
    uint64_t cps = 0;
    unsigned cps_len = sizeof cps;
    if (traceparser_get_info(tp, _TRACE_GET_CYCLESPERSEC, &cps, &cps_len) == -1) {
        cps = 0;
    }
    unsigned ncpu_len = sizeof ncpu;
    if (traceparser_get_info(tp, _TRACE_GET_NUM_CPUS, &ncpu, &ncpu_len) == -1) {
        ncpu = 1;
    }
    st.cycles_per_sec = cps;
    printf("{\"header\":true,\"ncpu\":%u,\"cycles_per_sec\":%" PRIu64 ",\"exporter\":\"kevin-export 0.1\"}\n",
           ncpu, cps);

    if (traceparser(tp, NULL, path) == -1) {
        perror("traceparser");
        traceparser_destroy(&tp);
        return 1;
    }
    traceparser_destroy(&tp);
    if (fflush(stdout) != 0) {
        perror("fflush");
        return 1;
    }
    fprintf(stderr, "kevin-export: %" PRIu64 " events\n", st.idx);
    return 0;
}
