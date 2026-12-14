"""Duration precision in bench results and the run summary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from elves.bench import fmt_seconds
from elves.models import RunResult
from elves.run_summary import summary_rows

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (3.2, "3.2s"),
        (10.0, "10.0s"),
        (10.6, "10.6s"),
        (32.5, "32.5s"),
        (59.9, "59.9s"),
        (60.0, "1m 00s"),
        (63.0, "1m 03s"),
    ],
)
def test_bench_durations_below_a_minute_keep_one_decimal(seconds, expected):
    assert fmt_seconds(seconds) == expected


def test_run_summary_total_seconds_keep_one_decimal() -> None:
    rows = dict(summary_rows(RunResult(job_id="job-1", status="done", duration_seconds=369.4)))

    assert rows["Time"] == "6m 09s (369.4s)"


def test_results_note_documents_the_recorded_two_minute_keep_alive() -> None:
    doc = json.loads((ROOT / "docs" / "RESULTS.json").read_text(encoding="utf-8"))
    note = doc.get("note", "")

    assert "2 minutes" in note
    assert "keep_alive_minutes" in note
