"""IPC map: processes as nodes, message/pulse traffic as edges, deadlock cycles in red (inline SVG)."""

from __future__ import annotations

import math
from html import escape

from ..findings import Finding
from ..model import Model


def _proc_of(label: str) -> str:
    return label.split("/", 1)[0]


def cycle_proc_pairs(findings: list[Finding]) -> set[tuple[str, str]]:
    pairs = set()
    for f in findings:
        if f.kind != "msg_deadlock":
            continue
        for h in f.metrics.get("cycle", []):
            a, b = _proc_of(h["from"]), _proc_of(h["to"])
            if a != b:
                pairs.add((a, b))
    return pairs


MAX_NODES = 10


def ipc_svg(model: Model, findings: list[Finding], width: int = 820, height: int = 500) -> str:
    edges = model.ipc.proc_edges()
    pids = sorted({p for e in edges for p in e} | {int(t.split("/")[0]) for t in model.timeline.threads()})
    if not pids:
        return "<p>No processes.</p>"
    names = {p: model.trace.proc_name(p) for p in pids}
    note = ""
    # A real system has dozens of processes: show the ones findings name plus their busiest message
    # partners (up to MAX_NODES). Small traces show everything.
    in_findings = {_proc_of(t) for f in findings if f.severity != "info" for t in f.threads}
    if len(pids) > MAX_NODES and in_findings:
        keep = {p for p in pids if names[p] in in_findings}
        partners: dict[int, int] = {}
        for (s, d), e in edges.items():
            for a, b in ((s, d), (d, s)):
                if a in keep and b not in keep:
                    partners[b] = partners.get(b, 0) + e.msgs + e.pulses
        for p, _ in sorted(partners.items(), key=lambda kv: -kv[1])[: max(0, MAX_NODES - len(keep))]:
            keep.add(p)
        note = (f'<p class="muted">Showing {len(keep)} of {len(pids)} processes: those in the findings and '
                f'their busiest message partners.</p>')
        pids = [p for p in pids if p in keep]
    red = cycle_proc_pairs(findings)
    cx, cy = width / 2, height / 2
    r = min(width, height) / 2 - 80
    pos = {}
    for i, p in enumerate(pids):
        a = -math.pi / 2 + 2 * math.pi * i / len(pids)
        pos[p] = (cx + r * math.cos(a), cy + r * math.sin(a)) if len(pids) > 1 else (cx, cy)
    out = [
        note,
        f'<svg class="ipcmap" viewBox="0 0 {width} {height}" role="img" '
        'aria-label="Process communication graph">',
        '<defs>'
        '<marker id="arr" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" '
        'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="arrow"/></marker>'
        '<marker id="arr-red" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
        'class="arrow-red"/></marker></defs>',
    ]
    max_n = max((e.msgs + e.pulses for e in edges.values()), default=1) or 1
    node_r = 46
    for (s, d), e in sorted(edges.items()):
        if s == d or s not in pos or d not in pos:
            continue
        (x1, y1), (x2, y2) = pos[s], pos[d]
        dx, dy = x2 - x1, y2 - y1
        ln = math.hypot(dx, dy) or 1
        ux, uy = dx / ln, dy / ln
        nx, ny = -uy * 9, ux * 9  # offset so A->B and B->A don't overlap
        sx, sy = x1 + ux * node_r + nx, y1 + uy * node_r + ny
        ex, ey = x2 - ux * (node_r + 2) + nx, y2 - uy * (node_r + 2) + ny
        n = e.msgs + e.pulses
        w = 1.2 + 4 * math.log1p(n) / math.log1p(max_n)
        is_red = (names[s], names[d]) in red
        cls = "edge red" if is_red else ("edge pulse" if e.msgs == 0 else "edge")
        label = []
        if e.msgs:
            label.append(f"{e.msgs} msg, rtt max {e.rtt_max / 1000:.0f} us")
        if e.pulses:
            label.append(f"{e.pulses} pulse")
        tip = escape(f"{names[s]} -> {names[d]}: " + ", ".join(label))
        out.append(
            f'<g class="{cls}"><title>{tip}</title><line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" '
            f'y2="{ey:.1f}" stroke-width="{w:.1f}" marker-end="url(#{"arr-red" if is_red else "arr"})"/>'
            f'<text x="{(sx + ex) / 2 + nx * 1.8:.1f}" y="{(sy + ey) / 2 + ny * 1.8 + 3:.1f}" class="elabel">'
            f'{escape(", ".join(label))}</text></g>'
        )
    for p in pids:
        x, y = pos[p]
        in_cycle = any(names[p] in pair for pair in red)
        nthreads = len(model.threads_of_pid(p))
        out.append(
            f'<g class="node{" red" if in_cycle else ""}"><circle cx="{x:.1f}" cy="{y:.1f}" '
            f'r="{node_r}"/><text x="{x:.1f}" y="{y - 2:.1f}" class="nname">{escape(names[p][:16])}</text>'
            f'<text x="{x:.1f}" y="{y + 13:.1f}" class="nsub">pid {p} · {nthreads} thr</text></g>'
        )
    out.append("</svg>")
    return "".join(out)
