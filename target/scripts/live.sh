#!/bin/sh
# Tier 2 (not wired up yet): stream kernel events to stdout as KEVIN JSONL for `kevin live`.
#   ssh root@target /tmp/kevin/live.sh | kevin analyze -
# TODO(verify): does `tracelogger -f -` stream to stdout in QNX 8.0, and can libtraceparser
# read an unbounded stream from /dev/stdin?
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
tracelogger -w -f - | "$HERE/kevin-export" -
