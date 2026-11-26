/* zoo/abba: classic lock-order deadlock (ground truth: deadlock worker_a <-> worker_b). */
#include "../common/kevin_rt.h"

#include <semaphore.h>

static pthread_mutex_t A, B;
/* A handshake makes each worker hold its first lock before the other asks for it. Sleep offsets
 * alone don't: on the QEMU target both usleep()s end in the same tick and worker_b takes both
 * locks before worker_a runs (seen on the first real capture: no SyncMutexLock at all). */
static sem_t a_has_A, b_has_B;

static void *worker_a(void *x)
{
    (void)x;
    usleep(1000);
    CHECK(pthread_mutex_lock(&A));
    CHECK_NEG(sem_post(&a_has_A));
    CHECK_NEG(sem_wait(&b_has_B));
    burn_us(200);
    CHECK(pthread_mutex_lock(&B)); /* blocks forever */
    CHECK(pthread_mutex_unlock(&B));
    CHECK(pthread_mutex_unlock(&A));
    return NULL;
}

static void *worker_b(void *x)
{
    (void)x;
    CHECK_NEG(sem_wait(&a_has_A));
    CHECK(pthread_mutex_lock(&B));
    CHECK_NEG(sem_post(&b_has_B));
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
    CHECK_NEG(sem_init(&a_has_A, 0, 0));
    CHECK_NEG(sem_init(&b_has_B, 0, 0));
    mutex_init_proto(&A, PTHREAD_PRIO_INHERIT);
    mutex_init_proto(&B, PTHREAD_PRIO_INHERIT);
    start_rt("worker_a", 20, worker_a, NULL);
    start_rt("worker_b", 21, worker_b, NULL);
    start_rt("heartbeat", 30, heartbeat, NULL);
    sleep(3);
    return 0; /* exits with the two workers still deadlocked */
}
