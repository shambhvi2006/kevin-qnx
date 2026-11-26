# Build KEVIN's target-side programs with the QNX SDP 8.0 toolchain.
#   source ~/qnx800/qnxsdp-env.sh && make -C target            (aarch64le, default)
#   make -C target ARCH=x86_64                                    (x86_64 VM)
# qcc -V target names checked on SDP 8.0: gcc_ntoaarch64le, gcc_ntox86_64.

ARCH   ?= aarch64le
ifeq ($(ARCH),x86_64)
QCC_V  := gcc_ntox86_64
else
QCC_V  := gcc_ntoaarch64le
endif

CC      := qcc
CFLAGS  := -V$(QCC_V) -std=gnu11 -O2 -Wall -Wextra -Werror -D_QNX_SOURCE
OUT     := build/$(ARCH)

BINS := $(OUT)/kevin-export $(OUT)/armctl $(OUT)/motor_server $(OUT)/safety_monitor \
        $(OUT)/zoo_inversion $(OUT)/zoo_inherit_ok $(OUT)/zoo_abba $(OUT)/zoo_msg_deadlock \
        $(OUT)/zoo_timing $(OUT)/zoo_irq $(OUT)/zoo_irq_ok

all: $(BINS)
	cp scripts/capture.sh scripts/live.sh $(OUT)/

$(OUT):
	mkdir -p $@

$(OUT)/kevin-export: exporter/kevin_export.c | $(OUT)
	$(CC) $(CFLAGS) -o $@ $< -Wl,-Bstatic -ltraceparser -Wl,-Bdynamic   # static: the target image has no libtraceparser.so

$(OUT)/armctl: armctl/armctl.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/motor_server: armctl/motor_server.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/safety_monitor: armctl/safety_monitor.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_inversion: zoo/inversion.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_inherit_ok: zoo/inversion.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -DINHERIT -o $@ $<

$(OUT)/zoo_abba: zoo/abba.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_msg_deadlock: zoo/msg_deadlock.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_timing: zoo/timing.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_irq: zoo/irq.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -o $@ $<

$(OUT)/zoo_irq_ok: zoo/irq.c common/kevin_rt.h | $(OUT)
	$(CC) $(CFLAGS) -DIRQ_OK -o $@ $<

clean:
	rm -rf build

.PHONY: all clean
