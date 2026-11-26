#!/bin/sh
# Capture a KEVIN scenario on the QNX target (run as root).
#   ./capture.sh <scenario> [seconds]
# Scenarios: armctl-inversion armctl-msg-deadlock armctl-jitter armctl-slow-ipc armctl-fixed
#            zoo-inversion zoo-inherit-ok zoo-abba zoo-msg-deadlock zoo-jitter zoo-starve
#            zoo-slow-ipc zoo-clean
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
        start "$HERE/safety_monitor"
        start "$HERE/motor_server" $SRV
        sleep 1
        ;;
esac

# Start tracing, then the workload, so the capture covers the whole run.
tracelogger -w -n 0 -k 32 -s "$SECS" -f "$OUT" &
TL=$!
sleep 1

case "$SCEN" in
    armctl-*)         $PIN "$HERE/armctl" $ARGS --seconds "$SECS" ;;
    zoo-inversion)    $PIN "$HERE/zoo_inversion" ;;
    zoo-inherit-ok)   $PIN "$HERE/zoo_inherit_ok" ;;
    zoo-abba)         $PIN "$HERE/zoo_abba" ;;
    zoo-msg-deadlock) $PIN "$HERE/zoo_msg_deadlock" ;;
    zoo-jitter)       $PIN "$HERE/zoo_timing" jitter ;;
    zoo-starve)       $PIN "$HERE/zoo_timing" starve ;;
    zoo-slow-ipc)     $PIN "$HERE/zoo_timing" slow_ipc ;;
    zoo-clean)        $PIN "$HERE/zoo_timing" clean ;;
    *) echo "unknown scenario $SCEN" >&2; exit 2 ;;
esac

wait "$TL" || true
"$HERE/kevin-export" "$OUT" > "$SCEN.jsonl"
# Fallback text dump (insurance if the exporter misbehaves)
traceprinter -f "$OUT" -o "$SCEN.txt" 2>/dev/null || true
ls -l "$SCEN".*
