/*
 * safety_monitor: checks motor limits. Every 50 ms a timer pulse makes it query motor_server's
 * status with MsgSend(); it also answers "are these limits ok?" requests from motor_server.
 * Single-threaded on purpose. With --bug msg-deadlock it also double-checks the motor state
 * (MsgSend to motor_server) while handling motor_server's limits request: motor_server is
 * REPLY-blocked on us at that moment, so both servers wait on each other forever.
 *   safety_monitor [--bug <any>]   (only msg-deadlock changes anything)
 */
#include <sys/dispatch.h>
#include <sys/siginfo.h>

#include "../common/kevin_rt.h"

#define PULSE_TIMER (_PULSE_CODE_MINAVAIL + 3)

struct motor_msg {
    uint16_t type;
    int32_t command;
};

int main(int argc, char **argv)
{
    int cycle = argc > 2 && strcmp(argv[1], "--bug") == 0 && strcmp(argv[2], "msg-deadlock") == 0;
    name_self("safety_monitor", 45);
    name_attach_t *att = name_attach(NULL, "safety_monitor", 0);
    if (att == NULL) {
        perror("name_attach");
        return 1;
    }
    int self = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    CHECK_NEG(self);
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, self, 45, PULSE_TIMER, 0);
    timer_t tid;
    CHECK_NEG(timer_create(CLOCK_MONOTONIC, &ev, &tid));
    struct itimerspec its = {.it_value = {0, 50000000}, .it_interval = {0, 50000000}};
    CHECK_NEG(timer_settime(tid, 0, &its, NULL));

    int motor = -1;
    union {
        struct _pulse pulse;
        struct motor_msg m;
    } msg;
    int verdict = 1;
    for (;;) {
        int rcvid = MsgReceive(att->chid, &msg, sizeof msg, NULL);
        if (rcvid == -1) {
            perror("MsgReceive");
            return 1;
        }
        if (rcvid == 0) {
            if (msg.pulse.code == PULSE_TIMER) {
                if (motor == -1) {
                    motor = name_open("motor_server", 0);
                }
                if (motor != -1) {
                    struct motor_msg q = {.type = 2};
                    int status = 0;
                    CHECK_NEG(MsgSend(motor, &q, sizeof q, &status, sizeof status));
                }
                burn_us(20);
            }
            continue;
        }
        burn_us(20);
        if (cycle) {
            if (motor == -1) {
                motor = name_open("motor_server", 0);
            }
            if (motor != -1) {
                struct motor_msg q = {.type = 2};
                int status = 0;
                CHECK_NEG(MsgSend(motor, &q, sizeof q, &status, sizeof status)); /* BUG: send-to-send */
            }
        }
        CHECK_NEG(MsgReply(rcvid, EOK, &verdict, sizeof verdict));
    }
}
