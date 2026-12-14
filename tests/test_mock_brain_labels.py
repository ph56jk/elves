"""A mock run never starts a real brain: every agent is the local ``elves.mock_elf`` script.

Labeling those agents ``[claude]`` in `elves watch` and in the report makes a zero-key demo look like a
paid multi-model run, so the display (and only the display) says ``[mock]`` whenever the job's mode is mock.
"""

from __future__ import annotations

import io

from rich.console import Console

from elves.models import BoardEntry, JobMetadata
from elves.report import ReportData, brain_assignments, brain_summary_rows, render_report_html
from elves.report_md import render_report_markdown
from elves.watch import render_watch_view
from watch_fixtures import UTC, busy_snapshot


def _frame(snapshot: dict, width: int = 160) -> str:
    out = io.StringIO()
    console = Console(file=out, width=width, force_terminal=False, color_system=None, legacy_windows=False)
    console.print(render_watch_view(snapshot, tz=UTC))
    return out.getvalue()


def _mock_watch_snapshot() -> dict:
    snap = busy_snapshot(elves=3)
    snap["meta"] = snap["meta"].model_copy(update={"mode": "mock", "contained_brains": []})
    return snap


def test_watch_labels_every_mock_run_agent_as_mock():
    out = _frame(_mock_watch_snapshot())
    assert "[mock]" in out
    assert "[claude]" not in out and "[codex]" not in out


def test_watch_keeps_real_brain_labels_when_the_run_is_not_mock():
    snap = busy_snapshot(elves=3)  # mode="claude", elf-3 on codex
    out = _frame(snap)
    assert "[claude]" in out and "[codex]" in out
    assert "[mock]" not in out


def _report_data(mode: str) -> ReportData:
    return ReportData(
        job_id="job-mock-labels",
        task="Build a demo",
        meta=JobMetadata(
            job_id="job-mock-labels",
            task="Build a demo",
            created_at="2026-12-10T09:00:00+00:00",
            status="done",
            mode=mode,
            team={"elf-1": "claude", "elf-2": "claude"},
        ),
        board=[BoardEntry(agent="elf-1", status="done", summary="t1 committed", brain="claude")],
        summary={"status": "done", "elf_results": {"elf-1": {"brain": "claude", "tool_calls": 3, "seconds": 12.0}}},
    )


def test_report_brain_assignments_are_mock_for_a_mock_run():
    brains = brain_assignments(_report_data("mock"))
    assert brains["elf-1"] == "mock" and brains["elf-2"] == "mock"
    assert "claude" not in brains.values()


def test_report_brain_assignments_unchanged_for_a_real_run():
    brains = brain_assignments(_report_data("claude"))
    assert brains["elf-1"] == "claude" and brains["elf-2"] == "claude"


def test_report_brain_summary_rows_group_mock_elves_under_mock():
    rows = brain_summary_rows(_report_data("mock"))
    assert rows and {row["brain"] for row in rows} == {"mock"}


def test_report_brain_summary_does_not_claim_the_local_mock_is_isolated():
    rows = brain_summary_rows(_report_data("mock"))
    assert rows[0]["isolation"] == "-"

    real_rows = brain_summary_rows(_report_data("claude"))
    assert real_rows[0]["isolation"] == "isolated"


def test_report_markdown_labels_agents_with_mock_not_claude():
    md = render_report_markdown(_report_data("mock"))
    assert "| mock |" in md  # the Multi-model team table groups the elves under mock
    assert "elf-1 \\[mock\\]" in md  # board rows label the agent too (brackets are markdown-escaped)
    assert "[claude]" not in md and "\\[claude\\]" not in md


def test_report_markdown_keeps_claude_labels_for_a_real_run():
    md = render_report_markdown(_report_data("claude"))
    assert "| claude |" in md and "elf-1 \\[claude\\]" in md
    assert "[mock]" not in md and "\\[mock\\]" not in md


def test_report_html_never_labels_any_agent_claude_for_a_mock_run():
    html = render_report_html(_report_data("mock"))
    assert "(claude)" not in html and "[claude]" not in html  # no label may imply a paid brain
    assert "elf-1 (mock)" in html and "### elf-1 [mock]" in html


def test_report_html_keeps_claude_labels_for_a_real_run():
    html = render_report_html(_report_data("claude"))
    assert "elf-1 (claude)" in html and "(mock)" not in html
