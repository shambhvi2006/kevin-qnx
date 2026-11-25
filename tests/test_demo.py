"""`kevin demo` writes every report and an index that links them."""

from __future__ import annotations

import re

from kevin.cli import main


def test_demo_writes_linked_reports(tmp_path, capsys):
    out = tmp_path / "demo"
    assert main(["demo", "--out", str(out)]) == 0
    index = (out / "index.html").read_text()
    links = set(re.findall(r"href='([^']+)'", index))
    assert {"armctl-inversion.html", "diff.html", "whatif.html", "zoo-irq.html"} <= links
    for href in links:
        assert (out / href).exists(), href
    assert "Fix verified" in index and "Predicted to fix" in index and "PASS" in index
    assert (out / "traces" / "armctl-inversion" / "trace.jsonl").exists()
    assert "synthetic" in index
