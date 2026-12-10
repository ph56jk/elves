"""The summary box printed at the end of `elves run`."""

import io

from rich.console import Console

from elves.models import RunResult
from elves.run_summary import print_run_summary, summary_rows


def rows(**kw):
    return dict(summary_rows(RunResult(job_id="job-1", status=kw.pop("status", "done"), **kw)))


def test_successful_kept_run_lists_every_link_time_and_cost():
    got = rows(
        tests_passed=True,
        app_url="https://3000-x.archil.app",
        dashboard_url="https://8080-x.archil.app/live.html",
        report_url="https://share.archil.example/r?sig=1",
        duration_seconds=369.4,
        keep_alive_minutes=10,
        cost_usd=0.0723,
        sandbox_minutes=22.8,
        keep_alive_cost_usd=0.0317,
    )
    assert list(got) == ["Status", "App", "Dashboard", "Report", "Time", "Cost", "Stays up"]
    assert got["Status"] == "done, tests passed"
    assert got["App"] == "https://3000-x.archil.app"
    assert got["Dashboard"] == "https://8080-x.archil.app/live.html"
    assert got["Time"] == "6m 09s (369s)"
    assert got["Cost"] == "~$0.072 Archil compute estimate (22.8 sandbox-min; keep-alive adds up to ~$0.032)"
    assert got["Stays up"].startswith("about 10 min")


def test_links_to_a_deleted_santa_are_marked_offline():
    got = rows(app_url="https://3000-x.app", dashboard_url="https://8080-x.app/live.html", keep_alive_minutes=0)
    assert got["App"].endswith("(offline now: Santa's sandbox was deleted)")
    assert got["Dashboard"].endswith("(offline now: Santa's sandbox was deleted)")
    assert "Stays up" not in got


def test_failed_run_without_links_or_cost():
    got = rows(status="failed", tests_passed=False, duration_seconds=4, error="elves failed: elf-1: boom")
    assert got["Status"] == "failed, tests FAILED"
    assert got["App"] == got["Dashboard"] == got["Report"] == got["Cost"] == "-"
    assert got["Error"] == "elves failed: elf-1: boom"


def test_long_urls_are_printed_whole_on_one_line():
    url = "https://share.invalid/" + "x" * 150
    console = Console(file=io.StringIO(), width=60, force_terminal=False)
    print_run_summary(console, RunResult(job_id="job-1", status="done", report_url=url, cost_usd=0.01))
    out = console.file.getvalue()
    assert f" Report     {url}\n" in out  # not hard-wrapped, no box border characters inside
    assert "│" not in out
    lines = out.splitlines()
    assert lines[0] == "" and "Elves run summary: job-1" in lines[1] and set(lines[-1]) == {"─"}


def test_tiny_costs_are_not_shown_as_approximately_less_than():
    got = rows(cost_usd=0.0002, sandbox_minutes=0.1)
    assert got["Cost"] == "<$0.001 Archil compute estimate (0.1 sandbox-min)"


def test_box_falls_back_to_ascii_when_the_terminal_cannot_draw_lines():
    # Regression: on a cp1252 stream (Windows pipes) the closing rule used to raise UnicodeEncodeError.
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    console = Console(file=stream, width=70, force_terminal=False)
    print_run_summary(
        console,
        RunResult(job_id="job-1", status="done", tests_passed=True, app_url="https://3000-x.app", keep_alive_minutes=5,
                  cost_usd=0.07, sandbox_minutes=22.0, keep_alive_cost_usd=0.016, duration_seconds=300),
    )
    stream.flush()
    out = raw.getvalue().decode("cp1252")
    lines = out.splitlines()
    assert "Elves run summary: job-1" in lines[1] and lines[1].startswith("-")
    assert set(lines[-1]) == {"-"}
    assert " Cost       ~$0.070 Archil compute estimate (22.0 sandbox-min; keep-alive adds up to ~$0.016)" in lines
