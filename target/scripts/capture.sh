#!/bin/sh
# Capture a KEVIN scenario on the QNX target (run as root).
#   ./capture.sh <scenario> [seconds]
# Scenarios: armctl-inversion armctl-msg-deadlock armctl-jitter armctl-slow-ipc armctl-fixed
#            zoo-inversion zoo-inherit-ok zoo-abba zoo-msg-deadlock zoo-jitter zoo-starve
#            zoo-slow-ipc zoo-clean zoo-irq zoo-irq-ok
# Writes <scenario>.kev and <scenario>.jsonl (via kevin-export) in the current directory.
#
# tracelogger flags checked with `use tracelogger` on QNX 8.0: -w wide events, -n 0 unlimited
# iterations (default 32 buffers would cut the capture short), -k 32 kernel buffers per CPU (fewer
# dropped events), -s seconds, -f file. mkqnximage images boot procnto-smp-instr (instrumented).
set -eu

SCEN=${1:?usage: capture.sh <scenario> [seconds]}
SECS=${2:-3}
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$SCEN.kev"
PIDS=""

# Pin the scenario to one CPU (default 0) so it behaves like the single-core controller it models;
# KEVIN_CPU=all lets it spread over every CPU (the SMP case).
CPU=${KEVIN_CPU:-0}
if [ "$CPU" = all ]; then PIN=""; else PIN="on -C $CPU"; fi

start() { $PIN "$@" & PIDS="$PIDS $!"; }

cleanup() {
    for p in $PIDS; do kill "$p" 2>/dev/null || true; done
}
trap cleanup EXIT

case "$SCEN" in
    armctl-*)
        BUG=${SCEN#armctl-}
        if [ "$BUG" = "fixed" ]; then ARGS="--fixed"; SRV=""; else ARGS="--bug $BUG"; SRV="--bug $BUG"; fi
        start "$HERE/safety_monitor" $SRV
        start "$HERE/motor_server" $SRV
        sleep 1
        ;;
esac

# Start tracing, then the workload, so the capture covers the whole run.
tracelogger -w -n 0 -k 32 -s "$SECS" -f "$OUT" &
TL=$!
sleep 1

# The workload runs in the background and is stopped when tracing ends: a deadlock scenario never
# exits on its own (the first real msg-deadlock capture hung here).
case "$SCEN" in
    armctl-*)         set -- "$HERE/armctl" $ARGS --seconds "$SECS" ;;
    zoo-inversion)    set -- "$HERE/zoo_inversion" ;;
    zoo-inherit-ok)   set -- "$HERE/zoo_inherit_ok" ;;
    zoo-abba)         set -- "$HERE/zoo_abba" ;;
    zoo-msg-deadlock) set -- "$HERE/zoo_msg_deadlock" ;;
    zoo-jitter)       set -- "$HERE/zoo_timing" jitter ;;
    zoo-starve)       set -- "$HERE/zoo_timing" starve ;;
    zoo-slow-ipc)     set -- "$HERE/zoo_timing" slow_ipc ;;
    zoo-clean)        set -- "$HERE/zoo_timing" clean ;;
    zoo-irq)          set -- "$HERE/zoo_irq" ;;
    zoo-irq-ok)       set -- "$HERE/zoo_irq_ok" ;;
    *) echo "unknown scenario $SCEN" >&2; exit 2 ;;
esac
start "$@"

wait "$TL" || true
cleanup
# children a workload forked (msg_deadlock forks srv_b) are not in $PIDS
for n in zoo_msg_deadlock motor_server safety_monitor armctl; do slay -f "$n" >/dev/null 2>&1 || true; done
"$HERE/kevin-export" "$OUT" > "$SCEN.jsonl"
# Fallback text dump (insurance if the exporter misbehaves)
traceprinter -f "$OUT" -o "$SCEN.txt" 2>/dev/null || true
ls -l "$SCEN".*
