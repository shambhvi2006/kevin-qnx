/*
 * zoo/inversion: unbounded priority inversion (ground truth: priority_inversion high/low/mid).
 * Built twice by the Makefile:
 *   inversion     -> resource is a semaphore (no inheritance)            => BUG
 *   inherit_ok    -> -DINHERIT: resource is a PTHREAD_PRIO_INHERIT mutex => healthy (info only)
 */
#include <semaphore.h>

#include "../common/kevin_rt.h"

#ifdef INHERIT
static pthread_mutex_t res;
#define ACQ() CHECK(pthread_mutex_lock(&res))
#define REL() CHECK(pthread_mutex_unlock(&res))
#else
static sem_t res;
#define ACQ() CHECK_NEG(sem_wait(&res))
#define REL() CHECK_NEG(sem_post(&res))
#endif

static uint64_t t0;
/* low releases high and mid right after it takes the resource. Timer offsets alone are not enough:
 * on the QEMU target the clock tick wakes all three at the same instant (seen on the first real
 * capture), so high would always win the race and the inversion would never happen. */
static sem_t go_high, go_mid;

static void *low(void *a)
{
    (void)a;
    for (uint64_t t = t0; ; t += 20000000) {
        sleep_until_ns(t);
        ACQ();
        CHECK_NEG(sem_post(&go_high)); /* high preempts us and blocks on the resource */
        CHECK_NEG(sem_post(&go_mid));  /* mid preempts us and hogs the CPU */
        burn_us(3000);
        REL();
    }
    return NULL;
}

static void *high(void *a)
{
    (void)a;
    for (;;) {
        CHECK_NEG(sem_wait(&go_high));
        ACQ();
        burn_us(100);
        REL();
    }
    return NULL;
}

static void *mid(void *a)
{
    (void)a;
    for (;;) {
        CHECK_NEG(sem_wait(&go_mid));
        burn_us(8000);
    }
    return NULL;
}

int main(void)
{
    name_self("zoo_main", 60);
#ifdef INHERIT
    mutex_init_proto(&res, PTHREAD_PRIO_INHERIT);
#else
    CHECK_NEG(sem_init(&res, 0, 1));
#endif
    CHECK_NEG(sem_init(&go_high, 0, 0));
    CHECK_NEG(sem_init(&go_mid, 0, 0));
    t0 = now_ns() + 10000000;
    start_rt("low", 10, low, NULL);
    start_rt("high", 40, high, NULL);
    start_rt("mid", 20, mid, NULL);
    sleep(3);
    return 0;
}
