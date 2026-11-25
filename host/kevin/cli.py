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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kevin", description="KEVIN: finds real-time bugs in QNX kernel traces.")
    p.add_argument("--version", action="version", version=f"kevin {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--config", "-c", help="kevin.yaml with thresholds and budgets")
        sp.add_argument("--json", help="also write a JSON report here")
        sp.add_argument("--offline", action="store_true",
                        help="template explanations only; without it, Claude explains findings "
                             "when ANTHROPIC_API_KEY is set (cached in .kevin-cache/)")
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
    common(c)
    c.set_defaults(func=cmd_check)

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
