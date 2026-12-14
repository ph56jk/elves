"""Regression tests for judge-facing report attribution, date, and task-title polish."""

from __future__ import annotations

import html as html_lib
import re

from elves.models import BoardEntry, JobMetadata, SandboxUsage
from elves.report import ReportData, collect_report_data, render_report_html
from elves.workshop import write_task
from fakes import MemDisk

T0 = 1_765_357_200_000  # 2025-12-10T09:00:00Z


def _board_row(page: str, agent: str) -> str:
    board = page.split("<h2>Board</h2>", 1)[1].split("</table>", 1)[0]
    row = next(row for row in re.findall(r"<tr>(.*?)</tr>", board, re.S) if f">{agent}<" in row)
    return html_lib.unescape(row)


def test_qa_elf_board_row_names_santas_sandbox_when_it_has_none_of_its_own():
    usage = [
        SandboxUsage(agent="santa", sandbox_id="sbx-santa-123456", started_ms=T0, ended_ms=T0 + 60_000),
    ]
    meta = JobMetadata(job_id="qa-attribution", task="t", created_at="2025-12-10T09:00:00Z", sandboxes=usage)
    data = ReportData(
        job_id="qa-attribution",
        meta=meta,
        board=[BoardEntry(agent="qa-elf", status="done", summary="QA round passed")],
    )

    row = _board_row(render_report_html(data), "qa-elf")

    assert "sbx-sant…3456" in row
    assert "(santa's)" in row


def test_header_date_is_compact_utc_and_cannot_wrap():
    meta = JobMetadata(job_id="date", task="t", created_at="2026-12-10T16:22:26+00:00")

    page = render_report_html(ReportData(job_id="date", meta=meta))

    assert '<span class="nowrap">2026-12-10 16:22 UTC</span>' in page
    assert "2026-12-10T16:22:26+00:00" not in page


def test_collect_report_data_strips_only_the_storage_header():
    disk = MemDisk()
    write_task(disk, "task-heading", "# Tasks app\n\nBuild the task manager.")

    data = collect_report_data(disk, "task-heading")

    assert data.task == "# Tasks app\n\nBuild the task manager."


def test_unconvertible_header_date_stays_verbatim_instead_of_aborting_the_report():
    created_at = "0001-01-01T00:00:00+14:00"  # valid ISO, but converting it to UTC underflows year 1
    meta = JobMetadata(job_id="date-edge", task="t", created_at=created_at)

    page = render_report_html(ReportData(job_id="date-edge", meta=meta))

    assert f'<span class="nowrap">{created_at}</span>' in page


def test_task_file_markdown_heading_does_not_leak_into_report_titles():
    task = "# North Pole workshop dashboard\n\nBuild the dashboard described below."

    page = render_report_html(ReportData(job_id="hash-title", task=task))

    assert "<h1>North Pole workshop dashboard</h1>" in page
    assert "<title>Elves report: North Pole workshop dashboard</title>" in page
    task_section = page.split("<h2>Task</h2>", 1)[1]
    assert "# North Pole workshop dashboard" in task_section  # the full task itself stays verbatim below
