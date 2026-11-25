"""Every `kevin ...` command in the README quickstart and the codelab still runs (offline)."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from kevin.cli import main

ROOT = Path(__file__).parents[1]
OUT_FLAGS = {"--html", "--json", "--junit", "--summary", "--out"}


def _commands() -> list[tuple[str, str]]:
    out = []
    for doc in ("README.md", "docs/codelab.md", "docs/demo-script.md"):
        text = (ROOT / doc).read_text()
        for block in re.findall(r"```bash\n(.*?)```", text, re.S):
            for line in block.splitlines():
                line = line.split(" #", 1)[0].split(";", 1)[0].strip()
                if line.startswith("kevin ") and "<" not in line:
                    out.append((doc, line))
    return out


@pytest.mark.parametrize(("doc", "cmd"), _commands())
def test_documented_command_runs(doc, cmd, tmp_path, monkeypatch, capsys):
    args = shlex.split(cmd)[1:]
    if args[0] == "live":
        pytest.skip("streams in real time; covered by test_live.py")
    if args[0] == "synth":
        args = [a if a != "traces" else str(tmp_path / "traces") for a in args]
    for i, a in enumerate(args[:-1]):
        if a in OUT_FLAGS:
            args[i + 1] = str(tmp_path / Path(args[i + 1]).name)
    args = [a for a in args if a != "--open"]
    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    code = main(args)
    assert code in ((0, 1) if args[0] == "check" else (0,)), f"{doc}: {cmd}"
