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
    assert got["Time"] == "6m 09s (369.4s)"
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


# ----------------------------------------------------------------------------- QA, phase times, styling, QR


def test_qa_rounds_and_phase_times_get_their_own_rows():
    got = rows(
        tests_passed=True,
        qa_rounds=[
            {"round": 1, "passed": False, "checks_run": 6, "findings": [
                {"owner": "elf-2", "severity": "major", "summary": "500", "repaired": True},
                {"owner": "elf-2", "severity": "minor", "summary": "typo", "repaired": True},
            ]},
            {"round": 2, "passed": True, "checks_run": 6, "findings": []},
        ],
        step_timings={"init_s": 8.2, "plan_s": 65.0, "spawn_s": 14.0, "work_s": 250.0, "integrate_s": 55.0,
                      "showtime_s": 40.0, "report_s": 3.0, "total_s": 435.0},
    )
    assert list(got)[:3] == ["Status", "QA", "App"]
    assert got["QA"] == "round 1: 2 findings (@elf-2), repaired by Santa; round 2: passed (6 checks)"
    assert got["Phases"] == "init 8s, plan 1m 05s, spawn 14s, work 4m 10s, integrate 55s, showtime 40s, report 3s"
    assert all(value.isascii() for value in got.values())  # the box stays ASCII inside, as on cp1252 pipes
    assert list(got).index("Phases") == list(got).index("Time") + 1


def test_unrepaired_qa_findings_and_runs_without_qa_or_timings():
    got = rows(qa_rounds=[{"round": 1, "passed": False, "checks_run": 4, "findings": [{"owner": None, "repaired": False}]}])
    assert got["QA"] == "round 1: 1 finding in 4 checks"
    plain = rows()
    assert "QA" not in plain and "Phases" not in plain


def _ansi_console(width=100):
    return Console(
        file=io.StringIO(), width=width, force_terminal=True, color_system="256", legacy_windows=False, no_color=False
    )


def test_only_the_labels_are_bold_and_the_frame_avoids_16_colour_green():
    console = _ansi_console()
    print_run_summary(console, RunResult(job_id="job-1", status="done", app_url="https://3000-x.app", keep_alive_minutes=5))
    out = console.file.getvalue()
    assert "\x1b[1m App        \x1b[0m" in out and "\x1b[1mhttps://" not in out
    assert "38;5;28m" in out and "\x1b[32m" not in out  # 256-cube green, readable on white


def _decode_half_blocks(lines):
    rows_ = []
    for line in lines:
        rows_.append([ch in "█▀" for ch in line])
        rows_.append([ch in "█▄" for ch in line])
    return rows_


def test_the_qr_is_black_on_white_with_a_quiet_zone_and_decodes_to_the_qr_matrix():
    import re

    import segno

    url = "https://3000-demo.archil.app"
    console = _ansi_console()
    print_run_summary(console, RunResult(job_id="job-qr", status="done", app_url=url, keep_alive_minutes=10),
                      show_qr=True)
    out = console.file.getvalue()
    qr_lines = [re.sub(r"\x1b\[[0-9;]*m", "", line)[12:] for line in out.splitlines() if "38;5;16;48;5;231m" in line]
    assert qr_lines and len({len(line) for line in qr_lines}) == 1  # no trimmed right-hand quiet zone
    assert set(qr_lines[0]) == {" "} and set(qr_lines[-1]) <= {" ", "▀"}
    expected = [list(row) for row in segno.make(url, error="l", boost_error=False).matrix_iter(border=2)]
    decoded = _decode_half_blocks(qr_lines)[: len(expected)]
    assert decoded == [[bool(cell) for cell in row] for row in expected]


def test_the_qr_is_skipped_on_terminals_too_narrow_to_show_it():
    console = Console(file=io.StringIO(), width=20, force_terminal=False)
    print_run_summary(console, RunResult(job_id="j", status="done", app_url="https://3000-demo.archil.app",
                                         keep_alive_minutes=10), show_qr=True)
    out = console.file.getvalue()
    assert "widen the terminal to show the QR code" in out and "█" not in out
