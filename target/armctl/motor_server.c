/*
 * motor_server: resource-manager-style server that applies motor commands.
 *
 *   motor_server [--bug msg-deadlock|slow-ipc]
 *
 * --bug slow-ipc     : every 25th request does a 2.5 ms "flash write" before replying.
 * --bug msg-deadlock : MsgSend()s every command to safety_monitor before replying, while
 *                      safety_monitor periodically MsgSend()s status queries back here.
 *                      Two single-threaded servers sending to each other = deadlock.
 * Fixed: notify safety_monitor with a pulse instead (never send-to-send).
 */
#include <sys/dispatch.h>

#include "../common/kevin_rt.h"

#define PULSE_CHECK (_PULSE_CODE_MINAVAIL + 2)

struct motor_msg {
    uint16_t type;
    int32_t command;
};

int main(int argc, char **argv)
{
    int slow = 0, cycle = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--bug") == 0 && i + 1 < argc) {
            const char *b = argv[++i];
            slow = strcmp(b, "slow-ipc") == 0;
            cycle = strcmp(b, "msg-deadlock") == 0;
        }
    }
    name_self("motor_server", 35);
    name_attach_t *att = name_attach(NULL, "motor_server", 0);
    if (att == NULL) {
        perror("name_attach");
        return 1;
    }
    int safety = -1;
    for (int tries = 0; safety == -1 && tries < 50; tries++) {
        safety = name_open("safety_monitor", 0);
        if (safety == -1) {
            usleep(100000);
        }
    }
    union {
        struct _pulse pulse;
        struct motor_msg m;
    } msg;
    int ok = 0;
    for (unsigned n = 0;;) {
        int rcvid = MsgReceive(att->chid, &msg, sizeof msg, NULL);
        if (rcvid == -1) {
            perror("MsgReceive");
            return 1;
        }
        if (rcvid == 0) {
            continue; /* pulse (e.g. disconnect) */
        }
        if (msg.m.type == 1) { /* command from control_loop */
            n++;
            burn_us(slow && n % 25 == 0 ? 2500 : 40);
            if (safety != -1) {
                if (cycle) {
                    int verdict = 0;
                    CHECK_NEG(MsgSend(safety, &msg.m, sizeof msg.m, &verdict, sizeof verdict)); /* BUG */
                } else {
                    CHECK_NEG(MsgSendPulse(safety, 35, PULSE_CHECK, msg.m.command));
                }
            }
        } else {
            burn_us(20); /* status query from safety_monitor */
        }
        CHECK_NEG(MsgReply(rcvid, EOK, &ok, sizeof ok));
    }
}
