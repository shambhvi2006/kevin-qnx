#!/bin/sh
# Tier 2: stream kernel events to stdout as KEVIN JSONL for `kevin live`.
#   kevin live --target root@target          (runs this script over ssh)
#   ssh root@target /tmp/kevin/live.sh | kevin live
# TODO(verify): does `tracelogger -f -` stream to stdout in QNX 8.0, and can libtraceparser
# read an unbounded stream from /dev/stdin?
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
tracelogger -w -f - | "$HERE/kevin-export" -
