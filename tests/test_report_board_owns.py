"""The report Board shows every file ownership planned for an agent, even across several tasks."""

from __future__ import annotations

import elves.snapshot as snapshot_mod
from elves.models import BoardEntry, TaskSpec, WorkshopPlan
from elves.report import ReportData, collect_report_data, render_report_html
from elves.report_md import render_report_markdown


def _report() -> ReportData:
    plan = WorkshopPlan(
        summary="two elves with two tasks each",
        contract="# Contract",
        tasks=[
            TaskSpec(id="sleigh", agent="elf-4", title="Sleigh", instructions="", owns=["src/sleigh.js", "src/routes/sleigh.js"]),
            TaskSpec(id="stats", agent="elf-4", title="Stats", instructions="", owns=["src/stats.js", "src/routes/stats.js"]),
            TaskSpec(id="server", agent="elf-5", title="Server", instructions="", owns=["server.js", "src/app.js"]),
            TaskSpec(id="qa", agent="elf-5", title="QA", instructions="", owns=["tests/e2e.test.js", "docs/API.md"]),
        ],
    )
    return ReportData(
        job_id="board-owns",
        task="Build the app",
        plan=plan,
        board=[
            BoardEntry(agent="elf-4", status="done", summary="sleigh and stats done"),
            BoardEntry(agent="elf-5", status="done", summary="server and qa done"),
        ],
    )


def _html_board(html: str) -> str:
    return html.split("<h2>Board</h2>", 1)[1].split("</table>", 1)[0]


def _md_board(md: str) -> str:
    return md.split("\n## Board\n", 1)[1].split("\n## ", 1)[0]


def test_report_html_board_unions_every_task_ownership_for_the_same_agent():
    board = _html_board(render_report_html(_report()))

    for needle in ("src/sleigh.js", "src/routes/sleigh.js", "src/stats.js", "src/routes/stats.js"):
        assert needle in board
    for needle in ("server.js", "src/app.js", "tests/e2e.test.js", "docs/API.md"):
        assert needle in board


def test_report_markdown_board_unions_every_task_ownership_for_the_same_agent():
    board = _md_board(render_report_markdown(_report()))

    for needle in ("src/sleigh.js", "src/routes/sleigh.js", "src/stats.js", "src/routes/stats.js"):
        assert needle in board
    for needle in ("server.js", "src/app.js", "tests/e2e.test.js", "docs/API.md"):
        assert needle in board


def test_recorded_run10_board_keeps_elf4_and_elf5_primary_ownerships():
    """The bundled Run #10 plan gives elf-4 and elf-5 a second task; neither primary ownership may disappear."""
    snap = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    page = render_report_html(collect_report_data(snap.disk(), snap.job_id), now_ms=1_796_920_652_978)
    board = _html_board(page)

    assert "src/sleigh.js" in board and "src/stats.js" in board
    assert "server.js" in board and "tests/e2e.test.js" in board
