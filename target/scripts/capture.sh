#!/bin/sh
# Capture a KEVIN scenario on the QNX target (run as root).
#   ./capture.sh <scenario> [seconds]
# Scenarios: armctl-inversion armctl-msg-deadlock armctl-jitter armctl-slow-ipc armctl-fixed
#            zoo-inversion zoo-inherit-ok zoo-abba zoo-msg-deadlock zoo-jitter zoo-starve
#            zoo-slow-ipc zoo-clean
# Writes <scenario>.kev and <scenario>.jsonl (via kevin-export) in the current directory.
#
# TODO(verify) against the QNX 8.0 Utilities Reference for tracelogger:
#   -n 0 (no buffer limit?), -s <seconds> (duration), -w (wide mode: args + priorities),
#   -f <file>, and whether the default kernel is instrumented in 8.0.
set -eu

SCEN=${1:?usage: capture.sh <scenario> [seconds]}
SECS=${2:-3}
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$SCEN.kev"
PIDS=""

start() { "$@" & PIDS="$PIDS $!"; }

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
tracelogger -w -s "$SECS" -f "$OUT" &
TL=$!
sleep 1

case "$SCEN" in
    armctl-*)         "$HERE/armctl" $ARGS --seconds "$SECS" ;;
    zoo-inversion)    "$HERE/zoo_inversion" ;;
    zoo-inherit-ok)   "$HERE/zoo_inherit_ok" ;;
    zoo-abba)         "$HERE/zoo_abba" ;;
    zoo-msg-deadlock) "$HERE/zoo_msg_deadlock" ;;
    zoo-jitter)       "$HERE/zoo_timing" jitter ;;
    zoo-starve)       "$HERE/zoo_timing" starve ;;
    zoo-slow-ipc)     "$HERE/zoo_timing" slow_ipc ;;
    zoo-clean)        "$HERE/zoo_timing" clean ;;
    *) echo "unknown scenario $SCEN" >&2; exit 2 ;;
esac

wait "$TL" || true
"$HERE/kevin-export" "$OUT" > "$SCEN.jsonl"
# Fallback text dump (insurance if the exporter misbehaves)
traceprinter -f "$OUT" -o "$SCEN.txt" 2>/dev/null || true
ls -l "$SCEN".*
