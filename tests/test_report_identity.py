"""Regression tests for distinct sandbox identifiers and concise report task headlines."""

from __future__ import annotations

import re

from elves.models import BoardEntry, JobMetadata, SandboxUsage
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown

TASK = "# North Pole workshop dashboard\n\nBuild a small dashboard for Santa's workshop.\n\n## Stack\n\nNode.js"
SANTA_BOX = "01a260c3-6441-aaaa-bbbb-0000000000aa"
ELF_ONE_BOX = "01a260c4-7c11-aaaa-bbbb-00000000aa01"
ELF_TWO_BOX = "01a260c4-7c11-aaaa-bbbb-00000000bb02"


def _identity_data() -> ReportData:
    job_id = "20261214-report-identity"
    sandboxes = [
        SandboxUsage(agent="santa", sandbox_id=SANTA_BOX, started_ms=0, ended_ms=60_000),
        SandboxUsage(agent="elf-1", sandbox_id=ELF_ONE_BOX, started_ms=1_000, ended_ms=59_000),
        SandboxUsage(agent="elf-2", sandbox_id=ELF_TWO_BOX, started_ms=1_000, ended_ms=59_000),
    ]
    return ReportData(
        job_id=job_id,
        task=TASK,
        meta=JobMetadata(
            job_id=job_id,
            task=TASK,
            created_at="2026-12-14T00:00:00Z",
            status="done",
            sandboxes=sandboxes,
        ),
        board=[
            BoardEntry(agent="elf-1", status="done", summary="api ready"),
            BoardEntry(agent="elf-2", status="done", summary="ui ready"),
        ],
    )


def test_html_report_distinguishes_sandboxes_whose_first_twelve_characters_match():
    html = render_report_html(_identity_data(), now_ms=60_000)

    # Both the Board column and the Archil sandboxes table must show the tail-bearing form.
    assert html.count("<code>01a260c3…00aa</code>") == 1
    assert html.count("<code>01a260c4…aa01</code>") == 2
    assert html.count("<code>01a260c4…bb02</code>") == 2
    assert "01a260c4-7c1</code>" not in html


def test_markdown_report_distinguishes_sandboxes_whose_first_twelve_characters_match():
    markdown = render_report_markdown(_identity_data(), now_ms=60_000)

    assert "01a260c3…00aa" in markdown
    assert "01a260c4…aa01" in markdown
    assert "01a260c4…bb02" in markdown
    assert "01a260c4-7c1" not in markdown


def test_html_h1_and_title_use_the_task_headline_without_markdown_heading_marker():
    html = render_report_html(_identity_data())

    heading = re.search(r"<h1>(.*?)</h1>", html).group(1)
    assert heading == "North Pole workshop dashboard"
    assert "<title>Elves report: North Pole workshop dashboard</title>" in html


def test_html_headline_skips_empty_markdown_headings_and_closing_hashes():
    data = _identity_data()
    data.task = "# #\n## Fallback headline ##\n\nBuild the app."
    data.meta = data.meta.model_copy(update={"task": data.task})

    heading = re.search(r"<h1>(.*?)</h1>", render_report_html(data)).group(1)
    assert heading == "Fallback headline"


def test_markdown_h1_is_only_the_task_headline_and_the_full_task_is_preserved():
    markdown = render_report_markdown(_identity_data())

    first_line = markdown.splitlines()[0]
    assert first_line == "# North Pole workshop dashboard"
    assert "Build a small dashboard" not in first_line
    task_section = markdown.split("## Task", 1)[1].split("## ", 1)[0]
    assert "Build a small dashboard for Santa's workshop." in task_section
    assert "\\#\\# Stack" in task_section  # escaped so the copied task text cannot alter report structure
