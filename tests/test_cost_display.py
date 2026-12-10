"""The cost estimate appears in the HTML report, the Markdown report and `elves watch`."""

import io

from rich.console import Console

from elves.models import JobMetadata, SandboxUsage
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.watch import render_watch_view

SIX_MINUTES_MS = 6 * 60 * 1000


def meta_with(sandboxes, **kw):
    return JobMetadata(job_id="job-1", task="Build it", created_at="2026-12-10T09:00:00+00:00", status="done",
                       sandboxes=sandboxes, **kw)


def four_finished():
    names = ["santa", "elf-1", "elf-2", "elf-3"]
    return [SandboxUsage(agent=a, sandbox_id=f"sbx-{a}", started_ms=0, ended_ms=SIX_MINUTES_MS) for a in names]


def test_html_report_has_a_labelled_cost_card_and_the_rates():
    html = render_report_html(ReportData(job_id="job-1", meta=meta_with(four_finished())), now_ms=10**12)
    assert "Archil cost (est.)" in html and "~$0.076" in html
    assert "4 sandboxes · 24.0 sandbox-min" in html
    assert "$0.055/vCPU-hour" in html and "$0.020/GiB-hour" in html and "not a bill" in html


def test_html_report_without_usage_shows_a_dash_and_no_note():
    html = render_report_html(ReportData(job_id="job-1", meta=meta_with([])))
    assert "Archil cost (est.)" in html and "not a bill" not in html
    html = render_report_html(ReportData(job_id="job-1"))
    assert "Archil cost (est.)" in html


def test_markdown_report_has_the_estimate_row_without_accidental_strikethrough():
    md = render_report_markdown(ReportData(job_id="job-1", meta=meta_with(four_finished())), now_ms=10**12)
    assert "| Archil cost (estimate) | \\~$0.076 estimate · 4 sandboxes · 24.0 sandbox-min |" in md
    assert "$0.055/vCPU-hour" in md and "not a bill" in md
    assert "| Archil cost (estimate) | - |" in render_report_markdown(ReportData(job_id="job-1"))


def test_keep_alive_estimate_is_shown_in_the_report():
    usage = four_finished()
    usage[0] = usage[0].model_copy(update={"keep_alive_seconds": 600})
    html = render_report_html(ReportData(job_id="job-1", meta=meta_with(usage)), now_ms=10**12)
    assert "keep-alive adds up to ~$0.032" in html


def render_text(snapshot):
    console = Console(file=io.StringIO(), width=200, force_terminal=False, color_system=None)
    console.print(render_watch_view(snapshot))
    return console.file.getvalue()


def test_watch_shows_a_live_cost_that_counts_running_sandboxes():
    running = [SandboxUsage(agent="santa", started_ms=0), SandboxUsage(agent="elf-1", started_ms=0)]
    snapshot = {"job_id": "job-1", "task": "Build it", "meta": meta_with(running), "board": [], "chat": [],
                "logs": {}, "now_ms": 3 * 60 * 1000}
    out = render_text(snapshot)
    assert "Cost:" in out and "estimate · 2 sandboxes · 6.0 sandbox-min (2 still running)" in out


def test_watch_hides_the_cost_line_for_jobs_without_usage():
    out = render_text({"job_id": "j", "task": "t", "meta": meta_with([]), "board": [], "chat": [], "logs": {}})
    assert "Cost:" not in out
