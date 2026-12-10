"""Offline tests for report visuals (#6): SVG timeline swimlane, merge graph, and parsed test counts."""

from __future__ import annotations

import io
import json

from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.models import BoardEntry, JobMetadata, LogEvent, RunResult
from elves.orchestrator import run_job
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.report_visuals import format_test_counts, parse_test_counts, render_timeline_svg
from elves.run_summary import summary_rows
from fakes import FakeResult, MemDisk, ScriptedClient


def test_parse_test_counts_supports_node_test_pytest_and_tap():
    node_out = """
    ok 1 - draws unique pairs
    # tests 23
    # suites 4
    # pass 21
    # fail 1
    # cancelled 0
    # skipped 1
    # todo 0
    """
    assert parse_test_counts(node_out) == {"passed": 21, "failed": 1, "skipped": 1, "total": 23}
    assert format_test_counts(parse_test_counts(node_out)) == "21 passed · 1 failed · 1 skipped"
    assert parse_test_counts("===== 12 passed, 2 skipped in 0.41s =====") == {
        "passed": 12,
        "failed": 0,
        "skipped": 2,
        "total": 14,
    }
    assert parse_test_counts("ok 1 - first\nok 2 - skipped # SKIP missing file\nnot ok 3 - boom\n") == {
        "passed": 1,
        "failed": 1,
        "skipped": 1,
        "total": 3,
    }
    node24_spec = "\x1b[34mℹ tests 34\x1b[39m\n\x1b[32mℹ pass 32\x1b[39m\n\x1b[31mℹ fail 1\x1b[39m\n\x1b[33mℹ skipped 1\x1b[39m\n"
    assert parse_test_counts(node24_spec) == {"passed": 32, "failed": 1, "skipped": 1, "total": 34}
    assert parse_test_counts("all good") is None


def test_render_timeline_svg_orders_agents_escapes_markup_and_skips_empty():
    empty_data = ReportData(job_id="j0")
    assert render_timeline_svg(empty_data, ["santa"]) == ""

    data = ReportData(
        job_id="j1",
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1_000_000, agent="elf-1", tool="write_file", duration_ms=420, ok=True),
                LogEvent(ts_ms=1_001_200, agent="elf-1", tool="bash", duration_ms=900, ok=False),
            ],
            "santa": [
                LogEvent(ts_ms=1_003_000, agent="santa", tool="<script>alert(1)</script>", duration_ms=300, ok=True),
            ],
        },
    )
    svg = render_timeline_svg(data, ["elf-1", "santa"])
    assert "<svg " in svg and 'class="swimlane-svg"' in svg
    assert svg.index(">santa<") < svg.index(">elf-1<")
    assert "<script>alert(1)</script>" not in svg
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in svg


def test_reports_and_summary_display_test_counts_swimlane_and_merge_graph(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    node_summary = "# tests 14\n# pass 14\n# fail 0\n# skipped 0\n"
    graph = "*   9f2c111 (HEAD -> main) Merge elf-2\n|\\  \n| * a1b2c3d ui\n|/"

    class VisualClient(ScriptedClient):
        pass

    orig_exec = orchestrator.exec_with_retry

    def fake_exec(box, command, **kwargs):
        if command.startswith("npm test"):
            return FakeResult(stdout=node_summary)
        return orig_exec(box, command, **kwargs)

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )
    client = VisualClient({"merge_graph": graph})
    disk = MemDisk()
    disk.put_object(
        "jobs/unused/noop.txt", b""
    )  # dummy unrelated key

    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False,
        keep_alive_minutes=0,
        mock=True,
    )
    assert result.status == "done", result.error
    assert result.test_counts == {"passed": 14, "failed": 0, "skipped": 0, "total": 14}
    assert result.merge_graph == graph

    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["test_counts"] == {"passed": 14, "failed": 0, "skipped": 0, "total": 14}
    assert summary["merge_graph"] == graph

    data = ReportData(
        job_id=result.job_id,
        meta=JobMetadata(job_id=result.job_id, task="t", created_at="now", status="done", tests_passed=True),
        board=[BoardEntry(agent="santa", status="done", summary="ok")],
        tool_logs={"elf-1": [LogEvent(ts_ms=5_000, agent="elf-1", tool="bash", duration_ms=500, ok=True)]},
        summary=summary,
    )
    html = render_report_html(data)
    md = render_report_markdown(data)
    assert 'class="swimlane-svg"' in html
    assert "Git merge graph" in html and '<span class="gh">9f2c111</span>' in html
    assert '<span class="gref head">HEAD -&gt; main</span>' in html
    assert "14 passed · 0 failed · 0 skipped" in html
    assert "PASS (14 passed · 0 failed · 0 skipped)" in md
    assert "## Git merge graph" in md and "Merge elf-2" in md

    rows = dict(summary_rows(RunResult(job_id="job-1", status="done", tests_passed=True, test_counts=result.test_counts)))
    assert "14 passed, 0 failed, 0 skipped" in rows["Status"]
