/*
 * zoo/timing: one binary, several single-bug scenarios (ground truth in brackets):
 *   timing jitter    [jitter rt_task]          a prio-50 hog bursts 2.5 ms every 20 ms
 *   timing starve    [starvation bg_worker]    a prio-20 busy loop runs 150 ms
 *   timing slow_ipc  [slow_ipc server]         every 10th request takes 5 ms to reply
 *   timing clean     [nothing]                 periodic threads + fast server + PI mutex
 */
#include "../common/kevin_rt.h"

static uint64_t t0;
static int chid = -1, coid = -1;
static pthread_mutex_t shared;

struct periodic { unsigned period_us, work_us; int use_lock; };

static void *periodic_fn(void *a)
{
    const struct periodic *p = a;
    int r = 0;
    for (uint64_t t = t0;; ) {
        t += (uint64_t)p->period_us * 1000ull;
        sleep_until_ns(t);
        burn_us(p->work_us);
        if (p->use_lock) {
            CHECK(pthread_mutex_lock(&shared));
            burn_us(20);
            CHECK(pthread_mutex_unlock(&shared));
            CHECK_NEG(MsgSend(coid, &r, sizeof r, &r, sizeof r));
        }
    }
    return NULL;
}

static void *hog(void *a)
{
    (void)a;
    for (uint64_t t = t0 + 5300000;; t += 20000000) {
        sleep_until_ns(t);
        burn_us(2500);
    }
    return NULL;
}

static void *busy(void *a)
{
    (void)a;
    sleep_until_ns(t0 + 10000000);
    burn_us(150000);
    for (;;) {
        usleep(10000);
    }
    return NULL;
}

static void *server(void *a)
{
    unsigned slow_every = *(unsigned *)a;
    int msg = 0;
    for (unsigned n = 1;; n++) {
        int rcvid = MsgReceive(chid, &msg, sizeof msg, NULL);
        CHECK_NEG(rcvid);
        if (rcvid == 0) {
            continue;
        }
        burn_us(slow_every && n % slow_every == 0 ? 5000 : 40);
        CHECK_NEG(MsgReply(rcvid, EOK, &msg, sizeof msg));
    }
    return NULL;
}

int main(int argc, char **argv)
{
    const char *mode = argc > 1 ? argv[1] : "clean";
    name_self("zoo_main", 60);
    t0 = now_ns() + 10000000;
    mutex_init_proto(&shared, PTHREAD_PRIO_INHERIT);
    CHECK_NEG(chid = ChannelCreate(0));
    CHECK_NEG(coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0));
    static struct periodic rt = {1000, 100, 0}, worker = {5000, 200, 0}, client = {10000, 20, 1};
    static struct periodic fast = {1000, 100, 1}, medium = {5000, 400, 1}, slow = {20000, 2000, 1};
    static unsigned every10 = 10, never = 0;

    if (strcmp(mode, "jitter") == 0) {
        start_rt("rt_task", 30, periodic_fn, &rt);
        start_rt("hog", 50, hog, NULL);
    } else if (strcmp(mode, "starve") == 0) {
        start_rt("bg_worker", 10, periodic_fn, &worker);
        start_rt("busy_loop", 20, busy, NULL);
    } else if (strcmp(mode, "slow_ipc") == 0) {
        start_rt("server", 25, server, &every10);
        start_rt("client", 30, periodic_fn, &client);
    } else if (strcmp(mode, "clean") == 0) {
        start_rt("server", 35, server, &never);
        start_rt("fast", 40, periodic_fn, &fast);
        start_rt("medium", 30, periodic_fn, &medium);
        start_rt("slow", 10, periodic_fn, &slow);
    } else {
        fprintf(stderr, "usage: %s jitter|starve|slow_ipc|clean\n", argv[0]);
        return 2;
    }
    sleep(3);
    return 0;
}
