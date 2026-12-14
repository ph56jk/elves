"""Claim receipts in the reports and the live dashboard: a receipts failure never takes them down."""

from __future__ import annotations

import json

from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
import elves.receipts as receipts
from elves.config import Settings
from elves.live import LiveDashboard, live_key
from elves.models import ChatMessage, JobMetadata
from elves.receipts import ReceiptsReport
from elves.report import ReportData, collect_report_data, publish_report, render_report_html
from elves.report_md import render_report_markdown
from elves.workshop import post_chat, write_job_meta, write_result, write_task

from fakes import MemDisk

JOB = "20261214-0900Z-live-receipts"


def _seeded_disk() -> MemDisk:
    disk = MemDisk()
    write_task(disk, JOB, "Build a tiny app")
    write_job_meta(disk, JobMetadata(job_id=JOB, task="Build a tiny app", created_at="2026-12-14T09:00:00+00:00"))
    write_result(disk, JOB, {"status": "done", "tests_passed": True})
    post_chat(disk, JOB, "elf-1", "pushed elf-1/api at abc1234; 5 pass, 0 fail")
    return disk


def test_a_receipts_failure_never_takes_the_reports_the_dashboard_or_the_cli_down(monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("Exceeds the limit (4300 digits) for integer string conversion")

    monkeypatch.setattr(receipts, "verify_job_receipts", broken)
    disk = _seeded_disk()

    data = collect_report_data(disk, JOB)
    assert data.receipts == ReceiptsReport(job_id=JOB, bundle_inspected=False)
    assert [m.message for m in data.chat] == ["pushed elf-1/api at abc1234; 5 pass, 0 fail"]

    assert publish_report(disk, JOB).startswith("https://share.invalid/")
    assert b"pushed elf-1/api at abc1234" in disk.store[f"jobs/{JOB}/result/report.html"]

    live = LiveDashboard(disk, JOB)
    assert live.write_now() is True, live.last_error
    assert live.write_now(final=True) is True, live.last_error
    assert b"Final report" in disk.store[live_key(JOB)]

    # Report data whose receipts were never computed goes through the same fallback when rendered.
    bare = ReportData(job_id=JOB, chat=[ChatMessage(ts_ms=1, agent="elf-1", message="pushed at abc1234")])
    page = render_report_html(bare)
    assert "pushed at abc1234" in page and "<h2>Receipts</h2>" not in page
    assert "## Receipts" not in render_report_markdown(bare)

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    res = CliRunner().invoke(cli.app, ["receipts", JOB, "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["counts"]["total"] == 0
