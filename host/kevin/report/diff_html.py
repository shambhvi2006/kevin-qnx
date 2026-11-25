"""Before/after HTML report: verdict, finding changes, per-thread metrics as bars."""

from __future__ import annotations

from html import escape

from ..analysis import Analysis
from ..diff import STAT_KEYS, DiffResult
from .html import _asset


def _bar(vb: float | None, va: float | None) -> str:
    if not isinstance(vb, int | float) or not isinstance(va, int | float):
        return f"<td class='num'>{vb}</td><td class='num'>{va}</td><td></td>"
    m = max(vb, va, 1)
    better = va < vb
    return (
        f"<td class='num'>{vb:,}</td><td class='num'>{va:,}</td><td><div class='bars'>"
        f"<div class='b before' style='width:{100 * vb / m:.1f}%'></div>"
        f"<div class='b after {'good' if better else 'bad' if va > vb else ''}' "
        f"style='width:{100 * va / m:.1f}%'></div></div></td>"
    )


def render_diff_html(before: Analysis, after: Analysis, d: DiffResult,
                     simulation: dict | None = None) -> str:
    """``simulation`` (from `kevin whatif`): {"changes": {...}, "faithful": bool, "notes": [...]}."""
    rows = []
    for f in d.resolved:
        rows.append(f"<li class='ok'>✓ <span class='sev {f.severity}'>{f.severity}</span> {escape(f.title)}</li>")
    for f in d.new:
        rows.append(f"<li class='bad'>✗ <span class='sev {f.severity}'>{f.severity}</span> {escape(f.title)}</li>")
    for _, f in d.unchanged:
        rows.append(f"<li>= <span class='sev {f.severity}'>{f.severity}</span> {escape(f.title)}</li>")
    trs = []
    for r in d.threads:
        for key, name in STAT_KEYS:
            vb, va = r[key]["before"], r[key]["after"]
            if vb is None and va is None or vb == va:
                continue
            trs.append(f"<tr><td>{escape(r['thread'])}</td><td>{name}</td>{_bar(vb, va)}</tr>")
    if simulation is not None:
        verdict = ("Predicted to fix (simulation; re-capture on the target to verify)" if d.improved
                   else "No improvement predicted" if not d.resolved
                   else "Predicted: resolves some, but new findings appear")
    else:
        verdict = ("Fix verified: findings resolved, nothing new" if d.improved
                   else "No improvement proven" if not d.resolved else "Resolved some, but new findings appeared")
    synth = before.summary()["synthetic"] or after.summary()["synthetic"]
    sim_html = ""
    if simulation is not None:
        ch = ", ".join(f"<b>{escape(k)}</b> prio &rarr; {v}" for k, v in simulation["changes"].items())
        fid = ("the unchanged replay reproduces the recorded findings" if simulation["faithful"]
               else "<b>warning:</b> the unchanged replay does NOT reproduce the recorded findings; "
                    "treat this prediction with extra care")
        notes = "".join(f"<li>{escape(n)}</li>" for n in simulation.get("notes", []))
        sim_html = (f"<div class='simbanner'><b>Simulation, approximate.</b> KEVIN replayed the recorded CPU "
                    f"demand on a {after.trace.ncpu}-CPU strict-priority model with: {ch}. Replay fidelity: {fid}."
                    f"{'<ul>' + notes + '</ul>' if notes else ''}</div>")
    tag = "what-if (simulation)" if simulation is not None else "before / after"
    left, right = ("replay as recorded", "replay with changes") if simulation is not None else ("before", "after")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>KEVIN {'what-if' if simulation is not None else 'diff'}</title>
<style>{_asset("report.css")}
.wrap{{max-width:1000px;margin:0 auto;padding:20px}} ul.changes{{list-style:none;padding:0}}
ul.changes li{{padding:6px 0;border-bottom:1px solid var(--line)}} li.ok{{color:var(--info)}} li.bad{{color:var(--high)}}
.verdict{{font-size:20px;font-weight:700;margin:10px 0 18px}} .verdict.good{{color:var(--info)}} .verdict.meh{{color:var(--medium)}}
.bars{{width:220px}} .b{{height:7px;border-radius:3px;margin:2px 0;background:var(--s-other)}}
.b.after.good{{background:var(--s-running)}} .b.after.bad{{background:var(--high)}}
.simbanner{{background:#fff1d6;color:#5c3d00;border:1px solid #e9c46a;border-radius:8px;padding:10px 14px;margin:8px 0 4px}}
@media (prefers-color-scheme: dark){{.simbanner{{background:#3a2e12;color:#f3dca6;border-color:#7a5d1e}}}}</style></head>
<body><header><div class="brand"><span class="logo">KEVIN</span><span class="tag">{tag}</span></div>
<div class="summary"><span>{left}: <b>{escape(before.trace.source)}</b></span><span>{right}: <b>{escape(after.trace.source)}</b></span>
{"<span class='badge synth'>synthetic traces</span>" if synth else ""}</div></header>
<div class="wrap">{sim_html}<div class="verdict {"good" if d.improved else "meh"}">{verdict}</div>
<h2>Findings</h2><ul class="changes">{"".join(rows) or "<li>No findings in either trace.</li>"}</ul>
<h2>Per-thread timing</h2><table><tr><th>thread</th><th>metric</th><th>{left}</th><th>{right}</th><th></th></tr>{"".join(trs)}</table>
</div></body></html>"""
