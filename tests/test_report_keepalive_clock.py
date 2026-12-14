"""Regression tests for keep-alive countdowns in generated reports."""

from __future__ import annotations

from elves.models import JobMetadata, SandboxUsage
from elves.report import ReportData, app_availability, render_report_html

T0 = 1_765_357_200_000  # 2025-12-10T09:00:00Z


def _report(usage: SandboxUsage) -> ReportData:
    meta = JobMetadata(
        job_id="keepalive",
        task="t",
        created_at="2025-12-10T09:00:00Z",
        app_url="https://3000-x.example.com",
        sandboxes=[usage],
    )
    return ReportData(job_id="keepalive", meta=meta, summary={"status": "done"})


def _sandboxes_table(page: str) -> str:
    return page.split("<h2>Archil sandboxes</h2>", 1)[1].split("</table>", 1)[0]


def test_app_card_drops_the_dead_link_once_keep_alive_expires():
    # The brain stopped at 09:05 and Santa paid for ten more minutes, so the app dies at 09:15.
    data = _report(SandboxUsage(agent="santa", started_ms=T0, ended_ms=T0 + 300_000, keep_alive_seconds=600))
    expiry_ms = T0 + 900_000

    live, live_note = app_availability(data, now_ms=expiry_ms - 1)
    assert live and "until about 09:15 UTC" in live_note

    live, offline_note = app_availability(data, now_ms=expiry_ms)
    assert not live
    assert offline_note == "Offline now: Santa's sandbox was due to be deleted about 09:15 UTC, 10 min after the run."

    page = render_report_html(data, now_ms=expiry_ms)
    assert "Open live app" not in page and 'class="app-qr"' not in page
    assert "Santa&#x27;s sandbox was due to be deleted about 09:15 UTC, 10 min after the run." in page


def test_sandbox_rows_count_down_remaining_keep_alive_and_then_show_deleted():
    data = _report(SandboxUsage(agent="santa", started_ms=T0, ended_ms=T0 + 60_000, keep_alive_seconds=600))
    expiry_ms = T0 + 660_000  # 09:11, ten minutes after the 09:01 brain stop

    serving = _sandboxes_table(render_report_html(data, now_ms=T0 + 180_000))
    assert "serving the demo" in serving and "up to 8 more min" in serving
    assert "up to 10 more min" not in serving

    expired = _sandboxes_table(render_report_html(data, now_ms=expiry_ms))
    assert "serving the demo" not in expired and "more min" not in expired
    assert '<span class="pill done">deleted</span>' in expired
