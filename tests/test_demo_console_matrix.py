"""Offline ``elves demo`` runs on restricted consoles (cp1252, ASCII and narrow pipes)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

import pytest

from elves.cost import approx_usd
from elves.report import collect_report_data
from elves.snapshot import bundled_snapshots, load_snapshot

CONSOLE_CASES = [
    ("cp1252", 100),
    ("cp1252", 60),
    ("ascii", 100),
    ("ascii", 60),
]


@cache
def _facts(snapshot_path: Path) -> tuple[dict, str]:
    """The recording's published summary and the receipts line recomputed from the same objects."""
    recorded = load_snapshot(snapshot_path)
    raw = recorded.disk().get_object(f"jobs/{recorded.job_id}/result/summary.json")
    summary = json.loads(raw.decode("utf-8"))
    receipts = collect_report_data(recorded.disk(), recorded.job_id).receipts
    return summary, (receipts.summary_line() if receipts is not None else "")


def _run_demo(snapshot_path: Path, encoding: str, columns: int, tmp_path: Path) -> str:
    """Run the real CLI in a subprocess: ``PYTHONIOENCODING`` is fixed when Python starts."""
    env = os.environ.copy()
    env.update(
        {
            "PYTHONIOENCODING": encoding,
            "COLUMNS": str(columns),
            "NO_COLOR": "1",
            "TERM": "dumb",
        }
    )
    for name in tuple(env):
        if name.startswith(("ELVES_", "ARCHIL_")) or name in {
            "ANTHROPIC_API_KEY",
            "FORCE_COLOR",
            "CLICOLOR_FORCE",
            "COLORTERM",
        }:
            env.pop(name, None)
    report = tmp_path / f"report-{encoding}-{columns}.html"
    command = [
        sys.executable,
        "-c",
        "from elves.cli import app; app()",
        "demo",
        str(snapshot_path),
        "--no-replay",
        "--no-open",
        "--report",
        str(report),
    ]
    completed = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    assert b"Traceback" not in completed.stdout + completed.stderr
    for stream_name, data in (("stdout", completed.stdout), ("stderr", completed.stderr)):
        try:
            data.decode("ascii")
        except UnicodeDecodeError as exc:
            pytest.fail(
                f"demo {stream_name} is not ASCII on a {encoding}/{columns}-column console: "
                f"byte {exc.object[exc.start]!r} at offset {exc.start}"
            )
    output = completed.stdout.decode("ascii")
    assert completed.returncode == 0, (
        f"demo exited {completed.returncode} on a {encoding}/{columns}-column console\n"
        f"stderr:\n{completed.stderr.decode(encoding, errors='replace')}\n"
        f"stdout tail:\n{output[-2000:]}"
    )
    assert report.is_file(), "the demo must still write its offline HTML report"
    return re.sub(r"\s+", " ", output)


@pytest.mark.parametrize("snapshot_path", bundled_snapshots(), ids=lambda path: path.name)
@pytest.mark.parametrize(("encoding", "columns"), CONSOLE_CASES, ids=[f"{enc}-{cols}col" for enc, cols in CONSOLE_CASES])
def test_bundled_demo_prints_ascii_and_summary_numbers(snapshot_path, encoding, columns, tmp_path):
    """A Windows-style pipe must not need Unicode, crash, or invent run statistics."""
    printed = _run_demo(snapshot_path, encoding, columns, tmp_path)
    summary, receipts_line = _facts(snapshot_path)

    assert "Offline replay of a recorded run" in printed
    assert receipts_line in printed
    assert re.search(rf"\belves={len(summary['team'])}\b", printed)
    assert re.search(rf"\b{summary['sandboxes_used']} sandboxes?\b", printed)
    cost = summary["cost_estimate"]
    assert approx_usd(cost["usd"]) in printed
    assert f"{cost['sandbox_minutes']:.1f} sandbox-min" in printed
    for round_ in summary.get("qa_rounds") or []:
        assert f"{round_.get('checks_run') or 0} checks" in printed
