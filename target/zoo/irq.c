/*
 * zoo/irq: interrupt latency (ground truth: irq_latency irq_handler <- dsp_worker).
 * Built twice by the Makefile:
 *   irq      -> the IST (prio 40) sits below a CPU-heavy worker (prio 50)  => late IST
 *   irq_ok   -> -DIRQ_OK: the IST runs at prio 60, above the worker        => healthy
 *
 * The interrupt is the disk's: IRQ 79 (virtio-blk) on the QEMU virt target, shared with
 * devb-virtio's own IST (prio 254). An io_load thread keeps the disk busy (small O_SYNC writes to
 * /data) so it fires steadily. The system clock (SYSPAGE_ENTRY(qtime)->intr) can't be used: QNX 8.0
 * refuses a second attach to it (EBUSY, tried on the real target).
 * QNX 8.0 has no ISRs: InterruptAttachThread() makes this thread an interrupt service thread (IST)
 * and InterruptWait() blocks it (state INTR) until the next delivery. Needs root.
 *   zoo_irq [irq]   (default 79)
 */
#include <fcntl.h>

#include "../common/kevin_rt.h"

#ifdef IRQ_OK
#define IST_PRIO 60
#else
#define IST_PRIO 40
#endif

static volatile int g_running = 1;
static volatile unsigned g_count;
static int g_irq = 79;

static void *irq_handler(void *a)
{
    (void)a;
    int id = InterruptAttachThread(g_irq, 0);
    CHECK_NEG(id);
    while (g_running) {
        /* unmask, then wait: the source stays masked only while we are late */
        CHECK_NEG(InterruptWait(_NTO_INTR_WAIT_FLAGS_UNMASK, NULL));
        burn_us(5); /* "read the device" */
        g_count++;
    }
    CHECK_NEG(InterruptDetach(id));
    return NULL;
}

static void *dsp_worker(void *a)
{
    (void)a;
    for (uint64_t t = now_ns(); g_running;) {
        t += 10000000; /* every 10 ms ... */
        sleep_until_ns(t);
        burn_us(2000); /* ... 2 ms of signal processing at prio 50 */
    }
    return NULL;
}

static void *io_load(void *a)
{
    (void)a;
    static char block[4096];
    int fd = open("/data/kevin/zoo_irq.tmp", O_WRONLY | O_CREAT | O_TRUNC | O_SYNC, 0644);
    CHECK_NEG(fd);
    for (unsigned n = 0; g_running; n++) {
        CHECK_NEG(pwrite(fd, block, sizeof block, (off_t)(n % 64) * (off_t)sizeof block));
        usleep(2000);
    }
    close(fd);
    unlink("/data/kevin/zoo_irq.tmp");
    return NULL;
}

int main(int argc, char **argv)
{
    if (argc > 1) {
        g_irq = atoi(argv[1]);
    }
    name_self("zoo_main", 60);
    start_rt("irq_handler", IST_PRIO, irq_handler, NULL);
    start_rt("io_load", 20, io_load, NULL);
    start_rt("dsp_worker", 50, dsp_worker, NULL);
    sleep(3);
    g_running = 0;
    printf("zoo_irq: %u interrupts handled\n", g_count);
    return 0;
}
