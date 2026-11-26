/*
 * armctl: a mini robot-arm controller, KEVIN's story system (CLAUDE.md §8.1).
 *
 *   armctl [--bug inversion|msg-deadlock|jitter|slow-ipc | --fixed] [--seconds N]
 *
 * Threads (all named, SCHED_FIFO):
 *   sensor_reader (30)  2 kHz encoder read; every 2nd sample pulses control_loop (1 kHz tick)
 *   control_loop  (40)  1 ms period: compute, append to the log buffer, MsgSend to motor_server
 *   telemetry     (20)  every 10 ms packs stats; every 5th time it is CPU-heavy (6 ms)
 *   logger        (10)  every 20 ms flushes the log buffer
 *   diag_burst    (15)  every 100 ms a 3 ms diagnostic burst (prio 50 with --bug jitter)
 * motor_server and safety_monitor are separate processes (motor_server.c, safety_monitor.c).
 *
 * --bug inversion : the log buffer is guarded by a *semaphore* and logger holds it during the
 *                   slow write, so telemetry (20) preempts logger (10) while control_loop (40) waits.
 * --fixed         : PTHREAD_PRIO_INHERIT mutex + short critical section (copy, then write).
 * The synthetic twin of this program is host/kevin/synth/scenarios.py:armctl().
 */
#include <semaphore.h>
#include <sys/dispatch.h>

#include "../common/kevin_rt.h"

#define PULSE_TICK (_PULSE_CODE_MINAVAIL + 1)

enum bug { BUG_NONE, BUG_INVERSION, BUG_MSG_DEADLOCK, BUG_JITTER, BUG_SLOW_IPC };

static enum bug g_bug = BUG_NONE;
/* One shared time base: each thread's phase is fixed relative to the others, whatever order they
 * start in (logger must wake one tick before telemetry's heavy burst). */
static uint64_t g_t0;
static int g_chid = -1;
static int g_self_coid = -1;
static int g_motor_coid = -1;
static sem_t g_log_sem;
static pthread_mutex_t g_log_lock;
static char g_log_buf[4096];
static size_t g_log_len;
static volatile int g_running = 1;

struct motor_msg {
    uint16_t type;
    int32_t command;
};

static void log_append(const char *s)
{
    if (g_bug == BUG_INVERSION) {
        CHECK_NEG(sem_wait(&g_log_sem));
    } else {
        CHECK(pthread_mutex_lock(&g_log_lock));
    }
    size_t n = strlen(s);
    if (g_log_len + n < sizeof g_log_buf) {
        memcpy(g_log_buf + g_log_len, s, n);
        g_log_len += n;
    }
    burn_us(10);
    if (g_bug == BUG_INVERSION) {
        CHECK_NEG(sem_post(&g_log_sem));
    } else {
        CHECK(pthread_mutex_unlock(&g_log_lock));
    }
}

static void *sensor_reader(void *arg)
{
    (void)arg;
    uint64_t t = g_t0;
    for (unsigned n = 1; g_running; n++) {
        t += 500000; /* 2 kHz */
        sleep_until_ns(t);
        burn_us(15); /* "read" the encoder */
        if (n % 2 == 0) {
            CHECK_NEG(MsgSendPulse(g_self_coid, 40, PULSE_TICK, (int)n));
        }
    }
    return NULL;
}

static void *control_loop(void *arg)
{
    (void)arg;
    struct _pulse p;
    struct motor_msg m = {.type = 1};
    int reply = 0;
    while (g_running) {
        int rcvid = MsgReceive(g_chid, &p, sizeof p, NULL);
        if (rcvid == -1) {
            perror("MsgReceive");
            exit(1);
        }
        if (rcvid != 0 || p.code != PULSE_TICK) {
            continue;
        }
        burn_us(120); /* control law */
        log_append("ctl ");
        m.command = p.value.sival_int;
        CHECK_NEG(MsgSend(g_motor_coid, &m, sizeof m, &reply, sizeof reply));
        burn_us(20);
    }
    return NULL;
}

static void *telemetry(void *arg)
{
    (void)arg;
    uint64_t t = g_t0;
    for (unsigned n = 1; g_running; n++) {
        t += 10000000;
        sleep_until_ns(t);
        burn_us(n % 5 == 0 ? 6000 : 200); /* heavy stats packing every 50 ms */
    }
    return NULL;
}

static void *logger(void *arg)
{
    (void)arg;
    char local[sizeof g_log_buf];
    /* Wake one 1 ms tick before telemetry's heavy burst (telemetry runs every 10 ms, heavy every
     * 5th), so with the bug the semaphore is held when telemetry preempts. A sub-ms offset is not
     * enough: on the QEMU target both would wake in the same tick and telemetry would win. */
    uint64_t t = g_t0 + 9000000;
    while (g_running) {
        sleep_until_ns(t);
        t += 20000000;
        if (g_bug == BUG_INVERSION) {
            CHECK_NEG(sem_wait(&g_log_sem));
            burn_us(1500); /* BUG: slow write while holding the semaphore */
            g_log_len = 0;
            CHECK_NEG(sem_post(&g_log_sem));
        } else {
            CHECK(pthread_mutex_lock(&g_log_lock));
            memcpy(local, g_log_buf, g_log_len);
            burn_us(60); /* swap buffers only */
            g_log_len = 0;
            CHECK(pthread_mutex_unlock(&g_log_lock));
            burn_us(240); /* write outside the lock */
        }
    }
    return NULL;
}

static void *diag_burst(void *arg)
{
    (void)arg;
    uint64_t t = g_t0 + 33100000;
    while (g_running) {
        sleep_until_ns(t);
        t += 100000000;
        burn_us(3000);
    }
    return NULL;
}

static enum bug parse_bug(const char *s)
{
    if (strcmp(s, "inversion") == 0) return BUG_INVERSION;
    if (strcmp(s, "msg-deadlock") == 0) return BUG_MSG_DEADLOCK;
    if (strcmp(s, "jitter") == 0) return BUG_JITTER;
    if (strcmp(s, "slow-ipc") == 0) return BUG_SLOW_IPC;
    fprintf(stderr, "unknown --bug %s\n", s);
    exit(2);
}

int main(int argc, char **argv)
{
    int seconds = 5;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--bug") == 0 && i + 1 < argc) {
            g_bug = parse_bug(argv[++i]);
        } else if (strcmp(argv[i], "--fixed") == 0) {
            g_bug = BUG_NONE;
        } else if (strcmp(argv[i], "--seconds") == 0 && i + 1 < argc) {
            seconds = atoi(argv[++i]);
        } else {
            fprintf(stderr, "usage: %s [--bug inversion|msg-deadlock|jitter|slow-ipc | --fixed] [--seconds N]\n",
                    argv[0]);
            return 2;
        }
    }
    name_self("armctl_main", 10); /* setup + sleep only: not a real-time thread */
    CHECK_NEG(sem_init(&g_log_sem, 0, 1));
    mutex_init_proto(&g_log_lock, PTHREAD_PRIO_INHERIT);

    CHECK_NEG(g_chid = ChannelCreate(0));
    CHECK_NEG(g_self_coid = ConnectAttach(0, 0, g_chid, _NTO_SIDE_CHANNEL, 0));
    /* motor_server must already be running (capture.sh starts it first) */
    CHECK_NEG(g_motor_coid = name_open("motor_server", 0));

    pthread_t th[5];
    g_t0 = now_ns() + 5000000;
    th[0] = start_rt("sensor_reader", 30, sensor_reader, NULL);
    th[1] = start_rt("control_loop", 40, control_loop, NULL);
    th[2] = start_rt("telemetry", 20, telemetry, NULL);
    th[3] = start_rt("logger", 10, logger, NULL);
    th[4] = start_rt("diag_burst", g_bug == BUG_JITTER ? 50 : 15, diag_burst, NULL);

    sleep((unsigned)seconds);
    /* Threads may be deadlocked (msg-deadlock): don't join, just exit so the capture finishes. */
    (void)th;
    g_running = 0;
    printf("armctl: done (%d s)\n", seconds);
    return 0;
}
