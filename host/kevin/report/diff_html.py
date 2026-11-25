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


def render_diff_html(before: Analysis, after: Analysis, d: DiffResult) -> str:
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
    verdict = ("Fix verified: findings resolved, nothing new" if d.improved
               else "No improvement proven" if not d.resolved else "Resolved some, but new findings appeared")
    synth = before.summary()["synthetic"] or after.summary()["synthetic"]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>KEVIN diff</title>
<style>{_asset("report.css")}
.wrap{{max-width:1000px;margin:0 auto;padding:20px}} ul.changes{{list-style:none;padding:0}}
ul.changes li{{padding:6px 0;border-bottom:1px solid var(--line)}} li.ok{{color:var(--info)}} li.bad{{color:var(--high)}}
.verdict{{font-size:20px;font-weight:700;margin:10px 0 18px}} .verdict.good{{color:var(--info)}} .verdict.meh{{color:var(--medium)}}
.bars{{width:220px}} .b{{height:7px;border-radius:3px;margin:2px 0;background:var(--s-other)}}
.b.after.good{{background:var(--s-running)}} .b.after.bad{{background:var(--high)}}</style></head>
<body><header><div class="brand"><span class="logo">KEVIN</span><span class="tag">before / after</span></div>
<div class="summary"><span>before: <b>{escape(before.trace.source)}</b></span><span>after: <b>{escape(after.trace.source)}</b></span>
{"<span class='badge synth'>synthetic traces</span>" if synth else ""}</div></header>
<div class="wrap"><div class="verdict {"good" if d.improved else "meh"}">{verdict}</div>
<h2>Findings</h2><ul class="changes">{"".join(rows) or "<li>No findings in either trace.</li>"}</ul>
<h2>Per-thread timing</h2><table><tr><th>thread</th><th>metric</th><th>before</th><th>after</th><th></th></tr>{"".join(trs)}</table>
</div></body></html>"""
