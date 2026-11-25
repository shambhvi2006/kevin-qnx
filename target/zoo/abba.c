/* zoo/abba: classic lock-order deadlock (ground truth: deadlock worker_a <-> worker_b). */
#include "../common/kevin_rt.h"

static pthread_mutex_t A, B;

static void *worker_a(void *x)
{
    (void)x;
    usleep(1000);
    CHECK(pthread_mutex_lock(&A));
    burn_us(200);
    CHECK(pthread_mutex_lock(&B)); /* blocks forever */
    CHECK(pthread_mutex_unlock(&B));
    CHECK(pthread_mutex_unlock(&A));
    return NULL;
}

static void *worker_b(void *x)
{
    (void)x;
    usleep(1100);
    CHECK(pthread_mutex_lock(&B));
    burn_us(50);
    CHECK(pthread_mutex_lock(&A)); /* blocks forever */
    CHECK(pthread_mutex_unlock(&A));
    CHECK(pthread_mutex_unlock(&B));
    return NULL;
}

static void *heartbeat(void *x)
{
    (void)x;
    for (uint64_t t = now_ns();; ) {
        t += 1000000;
        sleep_until_ns(t);
        burn_us(50);
    }
    return NULL;
}

int main(void)
{
    name_self("zoo_main", 60);
    mutex_init_proto(&A, PTHREAD_PRIO_INHERIT);
    mutex_init_proto(&B, PTHREAD_PRIO_INHERIT);
    start_rt("worker_a", 20, worker_a, NULL);
    start_rt("worker_b", 21, worker_b, NULL);
    start_rt("heartbeat", 30, heartbeat, NULL);
    sleep(3);
    return 0; /* exits with the two workers still deadlocked */
}
