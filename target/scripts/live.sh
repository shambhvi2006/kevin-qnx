#!/bin/sh
# Tier 2: stream kernel events to stdout as KEVIN JSONL for `kevin live`.
#   kevin live --target root@target          (runs this script over ssh)
#   ssh root@target /data/kevin/live.sh | kevin live
# libtraceparser can't read a pipe on QNX 8.0 (`tracelogger -f - | kevin-export -` fails with
# "Invalid argument": it needs a seekable file), so tracelogger records back-to-back slices into RAM,
# alternating two files, and each finished slice is exported while the next one records. Each slice
# starts with a header and idx 0; `kevin live` renumbers. Slice length: KEVIN_LIVE_SLICE (seconds, 1).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SLICE=${KEVIN_LIVE_SLICE:-1}
A=/dev/shmem/kevin_live_a.kev
B=/dev/shmem/kevin_live_b.kev
trap 'kill $TL 2>/dev/null; rm -f $A $B; exit 0' INT TERM HUP PIPE
tracelogger -w -n 0 -k 32 -s "$SLICE" -f "$A" >/dev/null 2>&1
while :; do
    tracelogger -w -n 0 -k 32 -s "$SLICE" -f "$B" >/dev/null 2>&1 &
    TL=$!
    "$HERE/kevin-export" "$A" 2>/dev/null || exit 1
    wait "$TL"
    T=$A; A=$B; B=$T
done
