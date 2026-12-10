"""Offline tests for terminal and report QR codes (#12)."""

from __future__ import annotations

import io

from rich.console import Console

from elves.models import JobMetadata, RunResult
from elves.qr import render_svg_qr, render_terminal_qr
from elves.report import ReportData, render_report_html
from elves.run_summary import print_run_summary


def test_render_terminal_qr_and_svg_qr():
    uni = render_terminal_qr("https://3000-demo.archil.app", unicode=True)
    asc = render_terminal_qr("https://3000-demo.archil.app", unicode=False)
    assert "\n" in uni and any(ch in uni for ch in ("█", "▀", "▄"))
    assert "##" in asc

    svg = render_svg_qr("https://3000-demo.archil.app")
    assert svg.startswith("<svg ") and "</svg>" in svg and 'role="img"' in svg
    assert render_svg_qr("javascript:alert(1)") == ""


def test_print_run_summary_includes_qr_only_when_requested_and_live():
    result = RunResult(
        job_id="job-qr",
        status="done",
        tests_passed=True,
        app_url="https://3000-demo.archil.app",
        keep_alive_minutes=10,
        duration_seconds=90.0,
    )
    console_plain = Console(file=io.StringIO(), force_terminal=False, width=120)
    print_run_summary(console_plain, result)
    assert "Scan to open temporary demo app" not in console_plain.file.getvalue()

    console_qr = Console(file=io.StringIO(), force_terminal=False, width=120)
    print_run_summary(console_qr, result, show_qr=True)
    out = console_qr.file.getvalue()
    assert "Scan to open temporary demo app" in out
    assert set(out.splitlines()[-1]) == {"─"}

    # Deleted Santa (keep_alive=0) never shows a dead QR
    offline = result.model_copy(update={"keep_alive_minutes": 0})
    console_off = Console(file=io.StringIO(), force_terminal=False, width=120)
    print_run_summary(console_off, offline, show_qr=True)
    assert "Scan to open temporary demo app" not in console_off.file.getvalue()


def test_report_html_embeds_qr_only_for_http_app_url():
    html_ok = render_report_html(
        ReportData(
            job_id="j-qr",
            task="t",
            meta=JobMetadata(job_id="j-qr", task="t", created_at="now", app_url="https://3000-demo.archil.app"),
        )
    )
    assert 'class="app-qr"' in html_ok and "QR code for live app URL" in html_ok

    html_bad = render_report_html(
        ReportData(
            job_id="j-bad",
            task="t",
            meta=JobMetadata(job_id="j-bad", task="t", created_at="now", app_url="javascript:alert(1)"),
        )
    )
    assert 'class="app-qr"' not in html_bad
