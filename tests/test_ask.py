"""`kevin ask`: tool loop with a scripted fake client, validator gate, offline answers. No network."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from kevin.agent import Toolbox, ask, offline_answer
from kevin.analysis import analyze
from kevin.cli import main
from kevin.config import load_config
from kevin.synth.scenarios import armctl

CFG = load_config(overrides={"threads": {"control_loop": {"period_ms": 1.0}}})


@pytest.fixture(scope="module")
def inv():
    return analyze(armctl("inversion"), CFG)


def _tool(name, **inp):
    return NS(type="tool_use", id=f"tu_{name}", name=name, input=inp)


def _text(t):
    return NS(type="text", text=t)


class Scripted:
    """Plays back responses; a callable step receives the messages so far."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []

    def create(self, **kw):
        self.requests.append(kw)
        step = self.steps.pop(0)
        content = step(kw["messages"]) if callable(step) else step
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        return NS(content=content, stop_reason=stop)


def _cite_first_finding(messages):
    import json
    res = json.loads(messages[-1]["content"][0]["content"])
    f = res[0]
    return [_text(f"{f['threads'][0]} was blocked; see [#{f['evidence'][0]}].")]


def test_tool_loop_answer_cites_only_returned_events(inv):
    c = Scripted([[_tool("findings")], _cite_first_finding])
    ans = ask(inv, "why was control_loop late?", client=c)
    assert ans.source == "llm" and ans.tool_calls == ["findings({})"]
    assert ans.cited == [inv.findings[0].evidence[0]]
    assert c.requests[0]["tools"] and "tool_choice" not in c.requests[0]  # forced tool use is a 400


def test_uncited_or_hallucinated_answer_is_corrected_or_falls_back(inv):
    bad = [_text("armctl/ghost was slow [#999999999].")]
    c = Scripted([[_tool("threads")], bad, bad])
    ans = ask(inv, "why?", client=c)
    assert ans.source == "offline-fallback"
    assert any("999999999" in p for p in ans.problems)
    assert "rejected by KEVIN's validator" in c.requests[2]["messages"][-2]["content"]  # list is shared; the reply came after


def test_retry_after_rejection_can_succeed(inv):
    c = Scripted([[_tool("findings")], [_text("No citations here.")], _fix_after_rejection])
    ans = ask(inv, "why?", client=c)
    assert ans.source == "llm"


def _fix_after_rejection(messages):
    import json
    res = json.loads(messages[2]["content"][0]["content"])
    return [_text(f"See [#{res[0]['evidence'][0]}].")]


def test_tool_errors_are_returned_to_the_model(inv):
    c = Scripted([[_tool("states", thread="nope", t0_ms=0, t1_ms=1)], _echo_error])
    ans = ask(inv, "q", client=c)
    assert ans.source == "offline-fallback"  # its final text cites nothing


def _echo_error(messages):
    r = messages[-1]["content"][0]
    assert r["is_error"] and "no thread named" in r["content"]
    return [_text("I could not find that thread.")]


def test_toolbox_tools_are_bounded_and_track_evidence(inv):
    box = Toolbox(inv)
    rows = box.t_states("control_loop", 0, 500)
    assert 0 < len(rows) <= 200 and all(r["idx"] in box.seen for r in rows)
    ev = box.t_events(0, 10_000)
    assert len(ev) == 200
    ipc = box.t_ipc("armctl", "motor_server")
    assert ipc and ipc[0]["rtt_us"] >= ipc[-1]["rtt_us"]
    assert {t["thread"] for t in box.t_threads()} >= {"armctl/control_loop", "armctl/logger"}


def test_offline_answer_and_api_failure(inv, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ans = ask(inv, "why was control_loop late at 350 ms?")
    assert ans.source == "offline" and "Priority inversion" in ans.text
    assert "Priority inversion" in offline_answer(inv, "what happened?")

    class Boom:
        def create(self, **kw):
            raise RuntimeError("529 overloaded")

    ans = ask(inv, "why?", client=Boom())
    assert ans.source == "offline-fallback" and "529" in ans.problems[0]


def test_cli_ask_offline(tmp_path, capsys):
    assert main(["synth", "armctl-inversion", "--out", str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(["ask", str(tmp_path / "armctl-inversion"), "why is control_loop late?", "--offline"]) == 0
    assert "Priority inversion" in capsys.readouterr().out
