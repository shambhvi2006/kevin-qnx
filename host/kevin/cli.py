"""`kevin` command line: analyze, diff, check, synth."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

from . import __version__
from .analysis import Analysis, analyze
from .check import check, render_check
from .config import load_config
from .diff import diff, render_diff
from .ingest import load_trace, write_jsonl
from .report.html import render_html
from .report.json_report import analysis_dict, dumps
from .report.terminal import Style, render_analysis


def _cfg(args: argparse.Namespace) -> dict[str, Any]:
    path = args.config
    if path is None and Path("kevin.yaml").exists():
        path = "kevin.yaml"
    return load_config(path)


def _run(path: str, args: argparse.Namespace, cfg: dict[str, Any]) -> Analysis:
    return analyze(load_trace(path), cfg, offline=args.offline)


def _write(path: str, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)


def cmd_analyze(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    a = _run(args.trace, args, cfg)
    if not args.quiet:
        sys.stdout.write(render_analysis(a, Style(None if not args.no_color else False),
                                         show_info=not args.hide_info))
    if args.json:
        _write(args.json, dumps(analysis_dict(a)))
    if args.html:
        _write(args.html, render_html(a))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    before, after = _run(args.before, args, cfg), _run(args.after, args, cfg)
    d = diff(before, after)
    sys.stdout.write(render_diff(d, color=sys.stdout.isatty() and not args.no_color))
    if args.json:
        _write(args.json, dumps(d.to_dict()))
    if args.html:
        from .report.diff_html import render_diff_html
        _write(args.html, render_diff_html(before, after, d))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    a = _run(args.trace, args, cfg)
    r = check(a, args.fail_on)
    sys.stdout.write(render_check(r, a))
    if args.json:
        _write(args.json, dumps({"passed": r.passed, **analysis_dict(a)}))
    if args.junit:
        from .check import junit_xml
        _write(args.junit, junit_xml(r, a))
    if args.summary:
        from .check import markdown_summary
        with open(args.summary, "a", encoding="utf-8") as fh:  # append: $GITHUB_STEP_SUMMARY is shared
            fh.write(markdown_summary(r, a))
    return r.exit_code


def cmd_synth(args: argparse.Namespace) -> int:
    from .synth.scenarios import SCENARIOS

    names = list(SCENARIOS) if args.all or not args.scenario else args.scenario
    for name in names:
        if name not in SCENARIOS:
            print(f"unknown scenario {name!r}; known: {', '.join(SCENARIOS)}", file=sys.stderr)
            return 2
        build, labels = SCENARIOS[name]
        trace = build()
        out = Path(args.out) / name
        out.mkdir(parents=True, exist_ok=True)
        with (out / "trace.jsonl").open("w", encoding="utf-8") as f:
            write_jsonl(trace, f)
        meta = {"scenario": name, "synthetic": True,
                "source": "kevin synth (scheduler simulator), not a QNX capture", **labels}
        (out / "labels.yaml").write_text(yaml.safe_dump(meta, sort_keys=False), encoding="utf-8")
        print(f"{out}/trace.jsonl  ({len(trace.events)} events)")
    return 0


def cmd_live(args: argparse.Namespace) -> int:
    import contextlib
    import subprocess

    from .live import LiveSession, replay_lines, run
    from .report.terminal import render_finding

    cfg = _cfg(args)
    session = LiveSession(cfg, window_ms=args.window_ms)
    style = Style(None if not args.no_color else False)
    box = None
    if args.web:
        from .live.server import StateBox, serve
        box = StateBox()
        serve(box, args.port)
        print(f"kevin live: open http://127.0.0.1:{args.port}/", file=sys.stderr)
    count = [0]

    def on_new(lf: Any) -> None:
        if lf.finding.severity == "info" and args.hide_info:
            return
        count[0] += 1
        print(f"\n+{(lf.first_seen_ns - (session.start_ns or 0)) / 1e6:.1f} ms after the stream started")
        print(render_finding(count[0], lf.finding, style, show_fix=False), flush=True)

    def on_tick(s: LiveSession) -> None:
        if box is not None:
            box.set(s.snapshot())

    with contextlib.ExitStack() as stack:
        if args.target:
            cmd = ["ssh", args.target, args.remote_cmd]
            print(f"kevin live: streaming from {' '.join(cmd)}", file=sys.stderr)
            proc = stack.enter_context(subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True))
            assert proc.stdout is not None
            lines: Any = proc.stdout
        elif args.replay:
            f = stack.enter_context(open(args.replay, encoding="utf-8"))
            lines = replay_lines(f, args.speed)
        else:
            lines = sys.stdin
        try:
            run(session, lines, every_s=args.every_ms / 1000.0, on_new=on_new, on_tick=on_tick)
        except KeyboardInterrupt:
            pass
    bugs = [lf for lf in session.findings.values() if lf.finding.severity != "info"]
    cov = f", {session.coverage:.0%} of the time recorded (slices)" if session.gaps else ""
    print(f"\nkevin live: {session.received} events, {len(bugs)} finding(s){cov}", file=sys.stderr)
    if args.json:
        _write(args.json, dumps({"received": session.received,
                                 "findings": [lf.to_dict() for lf in session.findings.values()]}))
    if args.web and args.linger:
        print("kevin live: stream ended; page stays up (Ctrl-C to quit)", file=sys.stderr)
        with contextlib.suppress(KeyboardInterrupt):
            import time
            while True:
                time.sleep(1)
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from .agent import MODEL, ask

    cfg = _cfg(args)
    a = _run(args.trace, argparse.Namespace(offline=True), cfg)
    ans = ask(a, args.question, offline=args.offline)
    print(ans.text)
    note = {"llm": f"answered by {MODEL}; "
                   f"every cited event was returned by a tool and checked by the validator",
            "offline": "offline answer: templates only (no ANTHROPIC_API_KEY or --offline)",
            "offline-fallback": "the LLM answer was rejected or failed; showing the offline answer"}
    print(f"\n[{note[ans.source]}]", file=sys.stderr)
    for p in ans.problems:
        print(f"  rejected: {p}", file=sys.stderr)
    if args.verbose:
        for c in ans.tool_calls:
            print(f"  tool: {c}", file=sys.stderr)
    if args.json:
        _write(args.json, dumps({"question": args.question, "answer": ans.text, "source": ans.source,
                                 "cited": ans.cited, "tool_calls": ans.tool_calls,
                                 "problems": ans.problems}))
    return 0


def cmd_whatif(args: argparse.Namespace) -> int:
    from .sim import faithful as is_faithful
    from .sim import key_kinds, whatif

    cfg = _cfg(args)
    a = _run(args.trace, argparse.Namespace(offline=True), cfg)
    w = whatif(a, args.set)
    bugs = key_kinds
    faithful = is_faithful(a, w.baseline)
    print(f"KEVIN what-if: SIMULATION, APPROXIMATE (replays recorded CPU demand on a {a.trace.ncpu}-CPU "
          "strict-priority model)")
    print("changes: " + ", ".join(f"{k}.prio={v}" for k, v in w.changes.items()))
    print(f"replay fidelity: unchanged replay {'reproduces' if faithful else 'does NOT reproduce'} the "
          f"recorded root causes / configured findings (recorded: {', '.join(bugs(a)) or 'none'}; replay: "
          f"{', '.join(bugs(w.baseline)) or 'none'})")
    for n in w.notes:
        print(f"note: {n}")
    print()
    text = render_diff(w.result, color=sys.stdout.isatty() and not args.no_color, simulated=True)
    sys.stdout.write(text)
    if args.json:
        _write(args.json, dumps({"simulation": True, "approximate": True, "changes": w.changes,
                                 "faithful_replay": faithful, "notes": w.notes, **w.result.to_dict()}))
    if args.html:
        from .report.diff_html import render_diff_html
        _write(args.html, render_diff_html(w.baseline, w.after, w.result, simulation={
            "changes": w.changes, "faithful": faithful, "notes": w.notes}))
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo

    index = run_demo(Path(args.out), args.config)
    print(f"KEVIN demo written to {index.parent}/ -- open {index}")
    if args.open:
        import webbrowser
        webbrowser.open(index.resolve().as_uri())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kevin", description="KEVIN: finds real-time bugs in QNX kernel traces.")
    p.add_argument("--version", action="version", version=f"kevin {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--config", "-c", help="kevin.yaml with thresholds and budgets")
        sp.add_argument("--json", help="also write a JSON report here")
        sp.add_argument("--offline", action="store_true",
                        help="template explanations only; without it, Claude or Gemini explains findings "
                             "when ANTHROPIC_API_KEY or GEMINI_API_KEY is set (cached in .kevin-cache/)")
        sp.add_argument("--no-color", action="store_true")

    a = sub.add_parser("analyze", help="find bugs in one trace")
    a.add_argument("trace", help=".jsonl (kevin-export), .txt (traceprinter) or a scenario directory")
    a.add_argument("--html", help="write the self-contained HTML timeline report here")
    a.add_argument("--quiet", "-q", action="store_true", help="no terminal report")
    a.add_argument("--hide-info", action="store_true", help="hide info findings (healthy inheritance)")
    common(a)
    a.set_defaults(func=cmd_analyze)

    d = sub.add_parser("diff", help="compare a before and an after trace")
    d.add_argument("before")
    d.add_argument("after")
    d.add_argument("--html", help="write an HTML before/after report here")
    common(d)
    d.set_defaults(func=cmd_diff)

    c = sub.add_parser("check", help="CI gate: non-zero exit if findings reach --fail-on")
    c.add_argument("trace")
    c.add_argument("--fail-on", default="high", choices=["info", "low", "medium", "high"])
    c.add_argument("--junit", help="also write JUnit XML here (CI test dashboards)")
    c.add_argument("--summary", help="append a Markdown summary here (e.g. $GITHUB_STEP_SUMMARY)")
    common(c)
    c.set_defaults(func=cmd_check)

    lv = sub.add_parser("live", help="stream events and raise findings within ~1 s")
    src = lv.add_mutually_exclusive_group()
    src.add_argument("--target", help="user@host: run --remote-cmd there over ssh and read its stdout")
    src.add_argument("--replay", help="replay a recorded .jsonl at its original pace (demo without a target)")
    lv.add_argument("--remote-cmd", default="/data/kevin/live.sh")
    lv.add_argument("--speed", type=float, default=1.0, help="replay speed factor (0 = as fast as possible)")
    lv.add_argument("--window-ms", type=float, default=2000.0, help="rolling analysis window (trace time)")
    lv.add_argument("--every-ms", type=float, default=500.0, help="re-run detectors this often (wall time)")
    lv.add_argument("--web", action="store_true", help="serve the live page on 127.0.0.1")
    lv.add_argument("--port", type=int, default=8765)
    lv.add_argument("--linger", action="store_true", help="keep the page up after the stream ends")
    lv.add_argument("--hide-info", action="store_true")
    common(lv)
    lv.set_defaults(func=cmd_live)

    q = sub.add_parser("ask", help="ask a question about a trace (answers cite event idx)")
    q.add_argument("trace")
    q.add_argument("question")
    q.add_argument("--verbose", "-v", action="store_true", help="print the tool calls made")
    common(q)
    q.set_defaults(func=cmd_ask)

    w = sub.add_parser("whatif", help="simulate priority changes (approximate) and predict findings")
    w.add_argument("trace")
    w.add_argument("--set", action="append", required=True, metavar="THREAD.prio=N",
                   help="e.g. --set telemetry.prio=12 (repeatable)")
    w.add_argument("--html", help="write an HTML what-if report here")
    common(w)
    w.set_defaults(func=cmd_whatif)

    dm = sub.add_parser("demo", help="generate the demo traces and every report, with an index page")
    dm.add_argument("--out", default="out/demo")
    dm.add_argument("--config", "-c", help="kevin.yaml (default: built-in demo budgets)")
    dm.add_argument("--open", action="store_true", help="open the index page in a browser")
    dm.set_defaults(func=cmd_demo)

    s = sub.add_parser("synth", help="generate synthetic demo/eval traces (no QNX needed)")
    s.add_argument("scenario", nargs="*", help="scenario names (default: all)")
    s.add_argument("--all", action="store_true")
    s.add_argument("--out", default="traces")
    s.set_defaults(func=cmd_synth)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, ValueError) as exc:
        print(f"kevin: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
