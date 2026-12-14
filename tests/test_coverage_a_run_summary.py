"""Regression tests for rare run-summary fallback paths."""

import io

from rich.console import Console

from elves.models import RunResult
from elves.run_summary import _print_qr, summary_rows


def test_passed_qa_rounds_report_non_blocking_findings():
    rows = dict(
        summary_rows(
            RunResult(
                job_id="job-qa",
                status="done",
                qa_rounds=[
                    {"round": 1, "passed": True, "checks_run": 5, "findings": [{"severity": "minor"}]},
                    {"round": 2, "passed": True, "checks_run": 3, "findings": [{"severity": "minor"}, {"severity": "minor"}]},
                ],
            )
        )
    )
    assert rows["QA"] == (
        "round 1: passed (5 checks), 1 non-blocking finding noted; "
        "round 2: passed (3 checks), 2 non-blocking findings noted"
    )


def test_empty_qr_render_prints_no_misleading_scan_instructions():
    console = Console(file=io.StringIO(), width=100, force_terminal=False)
    _print_qr(console, "  ", unicode=True)
    assert console.file.getvalue() == ""
