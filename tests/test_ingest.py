import io
import json

import pytest

from kevin.ingest import load_trace, parse_lines, write_jsonl
from kevin.ingest.events import canon_ev, canon_kcall
from kevin.ingest.traceprinter_text import parse_text
from kevin.model.timeline import build_timeline


def test_canonical_names():
    assert canon_kcall("MsgSendv") == "MSGSENDV"
    assert canon_kcall("MSG_SENDV/11") == "MSGSENDV"
    assert canon_kcall("__KER_SYNC_MUTEX_LOCK") == "SYNCMUTEXLOCK"
    assert canon_ev("THREAD", "RUNNING") == "THRUNNING"
    assert canon_ev("THREAD", "_NTO_TRACE_THMUTEX") == "THMUTEX"


def test_jsonl_roundtrip_keeps_idx_and_unknown_events():
    lines = [
        json.dumps({"header": True, "ncpu": 2, "names": {"7": "app", "7/1": "main"}}),
        json.dumps({"idx": 5, "t_ns": 200, "cpu": 0, "cls": "THREAD", "ev": "THREADY", "pid": 7, "tid": 1}),
        json.dumps({"idx": 4, "t_ns": 100, "cpu": 1, "cls": "THREAD", "ev": "THRUNNING", "pid": 7, "tid": 1, "prio": 12}),
        json.dumps({"idx": 6, "t_ns": 300, "cpu": 0, "cls": "WEIRD", "ev": "UNKNOWN_77", "pid": 7, "tid": 1}),
    ]
    tr = parse_lines(lines)
    assert [e.idx for e in tr.events] == [4, 5, 6]  # sorted by time, idx preserved
    assert tr.ncpu == 2
    assert tr.thread_label("7/1") == "app/main"
    assert tr.events[-1].ev == "UNKNOWN_77"  # never dropped
    buf = io.StringIO()
    write_jsonl(tr, buf)
    tr2 = parse_lines(buf.getvalue().splitlines())
    assert [e.to_dict() for e in tr2.events] == [e.to_dict() for e in tr.events]


def test_duplicate_idx_rejected():
    lines = [json.dumps({"idx": 1, "t_ns": 1, "cls": "THREAD", "ev": "THREADY"})] * 2
    with pytest.raises(ValueError):
        parse_lines(lines)


def test_kev_file_gives_clear_error(tmp_path):
    p = tmp_path / "x.kev"
    p.write_bytes(b"\0")
    with pytest.raises(ValueError, match="kevin-export"):
        load_trace(p)


def test_traceprinter_text_fallback():
    text = """TRACEPRINTER version 1.02
        CYCLES_PER_SEC:: 1000000000
              NUM_CPUS:: 1
t:0x00000010 CPU:00 PROCESS :PROCCREATE_NAME
                      ppid:1
                       pid:42
                      name:/tmp/armctl
t:0x00000020 CPU:00 THREAD  :THRUNNING     pid:42 tid:1
t:0x00000030 CPU:00 KER_CALL:SYNC_SEM_WAIT/91 sync:0x8000
t:0x00000040 CPU:00 THREAD  :THSEM         pid:42 tid:1
"""
    tr = parse_text(text.splitlines())
    assert tr.names["42"] == "armctl"
    kc = [e for e in tr.events if e.cls == "KER_CALL"][0]
    assert kc.ev == "SYNCSEMWAIT" and (kc.pid, kc.tid) == (42, 1)  # attributed to running thread
    tl = build_timeline(tr)
    sem = [iv for iv in tl.intervals["42/1"] if iv.state == "SEM"][0]
    assert sem.args["sync"] == 0x8000 and sem.cause_idx == kc.idx
