/* Small helpers shared by armctl and the bug zoo (QNX 8.0, C11). */
#ifndef KEVIN_RT_H
#define KEVIN_RT_H

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>

#define CHECK(expr)                                                                                \
    do {                                                                                           \
        int rc_ = (expr);                                                                          \
        if (rc_ != 0 && rc_ != EOK) {                                                              \
            fprintf(stderr, "%s:%d: %s failed: %s\n", __FILE__, __LINE__, #expr, strerror(rc_));   \
            exit(1);                                                                               \
        }                                                                                          \
    } while (0)

#define CHECK_NEG(expr)                                                                            \
    do {                                                                                           \
        if ((expr) == -1) {                                                                        \
            fprintf(stderr, "%s:%d: %s failed: %s\n", __FILE__, __LINE__, #expr, strerror(errno)); \
            exit(1);                                                                               \
        }                                                                                          \
    } while (0)

static inline uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* Burn CPU for roughly `us` microseconds (no syscalls, so it shows up as pure RUNNING). */
static inline void burn_us(unsigned us)
{
    uint64_t end = now_ns() + (uint64_t)us * 1000ull;
    volatile uint64_t x = 0;
    while (now_ns() < end) {
        x++;
    }
}

static inline void sleep_until_ns(uint64_t t)
{
    struct timespec ts = {.tv_sec = (time_t)(t / 1000000000ull), .tv_nsec = (long)(t % 1000000000ull)};
    int rc;
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
    } while (rc == EINTR);
}

/* Start a named SCHED_FIFO thread at a fixed priority. */
static inline pthread_t start_rt(const char *name, int prio, void *(*fn)(void *), void *arg)
{
    pthread_attr_t a;
    struct sched_param sp = {.sched_priority = prio};
    pthread_t t;
    CHECK(pthread_attr_init(&a));
    CHECK(pthread_attr_setinheritsched(&a, PTHREAD_EXPLICIT_SCHED));
    CHECK(pthread_attr_setschedpolicy(&a, SCHED_FIFO));
    CHECK(pthread_attr_setschedparam(&a, &sp));
    CHECK(pthread_create(&t, &a, fn, arg));
    CHECK(pthread_setname_np(t, name));
    CHECK(pthread_attr_destroy(&a));
    return t;
}

static inline void name_self(const char *name, int prio)
{
    struct sched_param sp = {.sched_priority = prio};
    CHECK(pthread_setname_np(pthread_self(), name));
    CHECK(pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp));
}

/* A mutex with an explicit protocol: PTHREAD_PRIO_INHERIT (QNX default) or PTHREAD_PRIO_NONE. */
static inline void mutex_init_proto(pthread_mutex_t *m, int protocol)
{
    pthread_mutexattr_t a;
    CHECK(pthread_mutexattr_init(&a));
    CHECK(pthread_mutexattr_setprotocol(&a, protocol));
    CHECK(pthread_mutex_init(m, &a));
    CHECK(pthread_mutexattr_destroy(&a));
}

#endif
