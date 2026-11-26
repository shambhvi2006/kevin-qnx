/*
 * zoo/msg_deadlock: two single-threaded servers (separate processes) that MsgSend to each other.
 * Ground truth: msg_deadlock srv_a <-> srv_b.  Run: msg_deadlock  (forks srv_b itself)
 */
#include <signal.h>
#include <sys/dispatch.h>
#include <sys/wait.h>

#include "../common/kevin_rt.h"

#define PULSE_GO (_PULSE_CODE_MINAVAIL + 1)

static int serve(const char *me, const char *other, int prio, unsigned delay_us, unsigned go_ms, int callback)
{
    name_self(me, prio);
    name_attach_t *att = name_attach(NULL, me, 0);
    if (att == NULL) {
        perror("name_attach");
        return 1;
    }
    int peer = -1;
    while ((peer = name_open(other, 0)) == -1) {
        usleep(10000);
    }
    int self = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    CHECK_NEG(self);
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, self, prio, PULSE_GO, 0);
    timer_t tid;
    CHECK_NEG(timer_create(CLOCK_MONOTONIC, &ev, &tid));
    if (go_ms > 0) {
        struct itimerspec its = {.it_value = {(time_t)(go_ms / 1000), (long)(go_ms % 1000) * 1000000L}};
        CHECK_NEG(timer_settime(tid, 0, &its, NULL));
    }
    struct _pulse msg;
    int ok = 0;
    for (;;) {
        int rcvid = MsgReceive(att->chid, &msg, sizeof msg, NULL);
        CHECK_NEG(rcvid);
        if (rcvid == 0) {
            if (msg.code == PULSE_GO) {
                burn_us(delay_us);
                CHECK_NEG(MsgSend(peer, &ok, sizeof ok, &ok, sizeof ok)); /* the cycle */
            }
            continue;
        }
        burn_us(30);
        if (callback) {
            /* Ask the sender something before replying: it is REPLY-blocked on us, not receiving,
             * so this MsgSend never completes. The send-to-send deadlock, independent of timing
             * (two timer-driven sends never overlapped under QEMU's coarse tick). */
            CHECK_NEG(MsgSend(peer, &ok, sizeof ok, &ok, sizeof ok));
        }
        CHECK_NEG(MsgReply(rcvid, EOK, &ok, sizeof ok));
    }
}

int main(void)
{
    pid_t child = fork();
    CHECK_NEG(child);
    if (child == 0) {
        return serve("srv_b_main", "srv_a_main", 21, 10, 0, 1);
    }
    int rc = 0;
    pid_t killer = fork();
    CHECK_NEG(killer);
    if (killer == 0) {
        sleep(3);
        kill(child, SIGTERM);
        kill(getppid(), SIGTERM);
        return 0;
    }
    rc = serve("srv_a_main", "srv_b_main", 20, 100, 500, 0);
    (void)waitpid(child, NULL, 0);
    return rc;
}
