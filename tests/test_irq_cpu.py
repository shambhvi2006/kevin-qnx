"""Interrupt latency detector and the per-CPU view."""

from __future__ import annotations

from fixtures import cfg, findings_of
from kevin.analysis import analyze
from kevin.ingest import Event
from kevin.ingest.jsonl import make_trace
from kevin.model import build_model
from kevin.model.cpu import cpu_stats
from kevin.synth.builder import TraceBuilder
from kevin.synth.scenarios import zoo_irq


def test_irq_latency_found_with_preemptor_and_inferred():
    fs = findings_of(zoo_irq(), {"irq_latency"})
    assert len(fs) == 1
    f = fs[0]
    assert f.threads[:2] == ["zoo_irq/irq_handler", "zoo_irq/dsp_worker"]
    assert f.severity == "high" and f.confidence == "inferred"
    assert f.metrics["latency_us"] > 1000 and f.occurrences > 1


def test_irq_ok_when_ist_has_top_priority():
    assert findings_of(zoo_irq(60), {"irq_latency"}) == []


def test_irq_budget_from_config_and_symptoms_link_to_root_cause():
    assert findings_of(zoo_irq(), {"irq_latency"}, irqs={9: {"max_latency_us": 5000}}) == []
    # An IST's timing is irq_latency's job: with no budget of its own it gets no deadline findings
    plain = analyze(zoo_irq(), cfg())
    assert plain.findings[0].kind == "irq_latency"
    assert not [f for f in plain.findings if f.kind in ("jitter", "missed_deadline")
                and f.threads[0] == "zoo_irq/irq_handler"]
    # ...with a configured period it does, and they link to the interrupt latency as their cause
    a = analyze(zoo_irq(), cfg(threads={"irq_handler": {"period_ms": 1.0, "max_latency_ms": 0.5}}))
    assert a.findings[0].kind == "irq_latency"  # root cause ranks above its jitter/deadline symptoms
    sym = [f for f in a.findings if f.kind in ("jitter", "missed_deadline")]
    assert sym and all("likely_cause" in f.metrics for f in sym)
    q = a.irqs[0]
    assert q["irq"] == 9 and q["ist"] == "zoo_irq/irq_handler" and sum(q["hist"]) > 0


def test_interrupt_without_handler_thread_is_not_a_finding():
    b = TraceBuilder()
    b.thread("w", 10)
    b.run("w", 0)
    for t in range(100, 5000, 1000):
        b.irq(t, 3, "INT_ENTR", on="w")
        b.irq(t + 2, 3, "INT_EXIT", on="w")
    tr = b.build(end_us=6000)
    assert findings_of(tr, {"irq_latency"}) == []
    a = analyze(tr, cfg())
    assert a.irqs[0]["count"] == 5 and a.irqs[0]["ist"] is None


def _ev(i, t_us, cpu, tid, state):
    return Event(i, int(t_us * 1000), cpu, "THREAD", "TH" + state, 1, tid, 10)


def test_per_cpu_utilisation_idle_and_migrations():
    evs = [
        _ev(0, 0, 0, 1, "RUNNING"), _ev(1, 0, 1, 2, "RUNNING"),
        _ev(2, 500, 0, 1, "READY"), _ev(3, 500, 0, 3, "RUNNING"),   # c preempts a on cpu0
        _ev(4, 800, 1, 2, "NANOSLEEP"), _ev(5, 800, 1, 1, "RUNNING"),  # a migrates to cpu1
        _ev(6, 900, 0, 3, "NANOSLEEP"),                               # cpu0 idle 900..1000
        _ev(7, 1000, 1, 1, "NANOSLEEP"),
    ]
    tr = make_trace(evs, {"ncpu": 2, "names": {"1": "app", "1/1": "a", "1/2": "b", "1/3": "c"}})
    st = cpu_stats(build_model(tr))
    c0, c1 = st["cpus"]
    assert c0["util_pct"] == 90.0 and c1["util_pct"] == 100.0
    assert c0["longest_idle_ms"] == 0.1
    assert st["migrations_total"] == 1 and st["migrations"][0]["thread"] == "app/a"


def test_html_report_has_cpu_and_interrupt_sections():
    import json
    import re

    from kevin.report.html import render_html

    page = render_html(analyze(zoo_irq(), cfg()))
    data = json.loads(re.search(r'id="kevin-data" type="application/json">(.*?)</script>', page, re.S)
                      .group(1).replace("<\\/", "</"))
    assert data["cpus"]["cpus"][0]["util_pct"] > 0
    assert data["irqs"][0]["irq"] == 9 and data["irqs"][0]["worst_us"] is not None
    assert 'id="irqsec"' in page and 'id="cpus"' in page
    assert "http://" not in page and "https://" not in page  # still self-contained
