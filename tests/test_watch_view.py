"""Snapshot-style tests for `elves watch`: layout at 80 and 160 columns, 19 elves, light/dark colours, ASCII.

Golden frames live in tests/snapshots/. After an intentional layout change, regenerate them with
ELVES_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_watch_view.py and review the diff like any other code change.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from rich.color import Color
from rich.console import Console

from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, TaskSpec
from elves.qa import QAFinding, QAReport, format_qa_chat_message
from elves.watch import WatchReader, _contained_line, render_watch_view
from elves.watch_format import (
    ACTIVE_STYLE,
    AGENT_COLORS,
    BAD_STYLE,
    LINK_STYLE,
    OK_STYLE,
    SANTA_STYLE,
    WARN_STYLE,
    agent_sort_key,
    dag_levels,
    format_age,
    parse_qa_message,
    qa_status,
    short_sandbox_id,
    tool_call_text,
)
from elves.workshop import post_chat, update_board, write_job_meta, write_task

from fakes import MemDisk
from watch_fixtures import JOB, NOW_MS, UTC, busy_snapshot, qa_snapshot

SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("ELVES_UPDATE_SNAPSHOTS") == "1"


class _Encoded(io.StringIO):
    def __init__(self, encoding: str) -> None:
        super().__init__()
        self._encoding = encoding

    @property
    def encoding(self) -> str:  # what Rich reads to decide between Unicode and ASCII drawing
        return self._encoding


def frame(snapshot: dict, width: int, *, height: int | None = None, encoding: str = "utf-8") -> str:
    out = _Encoded(encoding)
    console = Console(file=out, width=width, force_terminal=False, color_system=None, legacy_windows=False)
    console.print(render_watch_view(snapshot, height=height, live=height is not None, tz=UTC))
    return "\n".join(line.rstrip() for line in out.getvalue().splitlines()) + "\n"


def assert_snapshot(name: str, text: str) -> None:
    path = SNAPSHOTS / f"{name}.txt"
    if UPDATE or not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        if not UPDATE:
            pytest.fail(f"snapshot {path.name} was missing and has been written; review it and run the tests again")
    expected = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text == expected, f"{path.name} changed; set ELVES_UPDATE_SNAPSHOTS=1 to accept an intentional change"


# ----------------------------------------------------------------------------- golden frames


@pytest.mark.parametrize("width", [80, 160])
def test_busy_19_elf_job_matches_its_snapshot(width):
    assert_snapshot(f"watch_busy_19_elves_{width}", frame(busy_snapshot(), width))


def test_live_frame_folds_idle_rows_to_fit_an_80x30_terminal():
    assert_snapshot("watch_busy_19_elves_80x30_live", frame(busy_snapshot(), 80, height=30))


def test_cp1252_terminal_gets_an_ascii_frame():
    text = frame(busy_snapshot(), 80, encoding="cp1252")
    text.encode("cp1252")  # a Windows pipe would raise UnicodeEncodeError on box drawing or status glyphs
    assert_snapshot("watch_busy_19_elves_80_cp1252", text)


@pytest.mark.parametrize("state", ["running", "failed", "passed"])
def test_qa_phase_matches_its_snapshot(state):
    assert_snapshot(f"watch_qa_{state}_80", frame(qa_snapshot(state=state), 80))


# ----------------------------------------------------------------------------- layout properties


@pytest.mark.parametrize("width", [80, 100, 120, 160, 200])
def test_no_line_is_wider_than_the_terminal_and_every_elf_has_one_row_in_order(width):
    text = frame(busy_snapshot(), width)
    lines = text.splitlines()
    assert max(len(line) for line in lines) <= width
    rows = [line for line in lines if line.startswith(("santa ", "elf-"))]
    assert [row.split()[0] for row in rows] == ["santa"] + [f"elf-{i}" for i in range(1, 20)]  # not elf-1, elf-10


@pytest.mark.parametrize(("width", "height"), [(80, 24), (80, 30), (80, 40), (160, 30), (160, 50)])
def test_live_frames_fit_the_terminal_height_with_a_spare_line(width, height):
    text = frame(busy_snapshot(), width, height=height)
    assert len(text.splitlines()) <= height - 1
    assert "santa" in text and "elf-19" in text  # Santa and the failed elf are never folded away
    assert "Ctrl+C stops watching" in text


def test_narrow_layout_shows_the_running_call_and_ages_and_wide_layout_adds_detail():
    narrow, wide = frame(busy_snapshot(), 80), frame(busy_snapshot(), 160)
    assert "$ npm install (running)        12s" in narrow
    assert "editing public/app.js ✗ fai" in narrow
    for header in ("Task", "Summary", "Latest tool call", "Ago", "Calls"):
        assert header in wide
    assert "$ npm test · 812ms" in wide and "01a2600f…0011 (live)" in wide
    assert "01a2600f…0019 (done)" in wide  # the failed elf's sandbox has been deleted


def test_header_shows_phase_wave_and_dag_progress():
    text = frame(busy_snapshot(), 80)
    assert "Phase:  ✓ init › ✓ plan › ✓ spawn › ● work › integrate › showtime" in text
    assert "Tasks:  wave 2 · 10/24 done · 7 running · 5 waiting · 1 failed · 1 blocked" in text
    assert "DAG:    ✓✓✓✓✓✓✓✓✓✓ › ●●●●●●●○✗○ › ○○■○   3 levels" in text
    assert "Contained mode: codex" in text and "elf-3 [codex]" in text


def test_a_long_task_file_shows_only_its_first_line():
    snap = busy_snapshot()
    snap["task"] = "## Build the North Pole app\n\n" + "\n".join(f"- requirement {i}" for i in range(200))
    text = frame(snap, 80)
    assert "Task:   Build the North Pole app" in text and "requirement" not in text


def test_long_share_urls_are_shown_whole_and_never_cut_with_an_ellipsis():
    snap = busy_snapshot(elves=3)
    url = "https://share.archil.example/r/" + "x" * 120 + "?sig=abc"
    snap["meta"] = snap["meta"].model_copy(update={"report_url": url, "status": "done"})
    text = frame(snap, 80)
    assert "".join(line[8:] for line in text.splitlines() if line.startswith(("Report: ", "        "))).find(url) >= 0


def test_failed_jobs_hide_the_phase_line_and_jobs_without_a_plan_fall_back_to_board_counts():
    snap = busy_snapshot(elves=3)
    snap["meta"] = snap["meta"].model_copy(update={"status": "failed"})
    snap["plan"] = None
    text = frame(snap, 120)
    assert "Phase:" not in text and "Tasks:" not in text
    assert "Board:  " in text and "progress" in text


def test_agent_text_is_never_parsed_as_markup_in_any_layout():
    snap = busy_snapshot(elves=3)
    snap["board"][1] = snap["board"][1].model_copy(update={"summary": "fixed [/bold] the [red] parser [/]"})
    snap["chat"].append(ChatMessage(ts_ms=NOW_MS, agent="elf-2", message="[bold]not bold[/bold] @elf-1"))
    for width in (100, 160):
        text = frame(snap, width)
        assert "fixed [/bold] the [red] parser [/]" in text
        assert "[bold]not bold[/bold] @elf-1" in text


# ----------------------------------------------------------------------------- colours for light and dark terminals


def _luminance(style: str) -> float:
    color = next(part for part in style.split() if part.startswith("color("))
    triplet = Color.parse(color).get_truecolor()

    def channel(value: int) -> float:
        value = value / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(triplet.red) + 0.7152 * channel(triplet.green) + 0.0722 * channel(triplet.blue)


@pytest.mark.parametrize("style", [*AGENT_COLORS, SANTA_STYLE, OK_STYLE, ACTIVE_STYLE, BAD_STYLE, WARN_STYLE, LINK_STYLE])
def test_every_colour_keeps_3_to_1_contrast_on_black_and_on_white(style):
    lum = _luminance(style)
    on_white = 1.05 / (lum + 0.05)
    on_black = (lum + 0.05) / 0.05
    assert min(on_white, on_black) >= 3.0, (style, round(on_white, 2), round(on_black, 2))


def test_the_view_never_uses_colours_that_vanish_on_one_background():
    console = Console(file=io.StringIO(), width=160, force_terminal=True, color_system="256", legacy_windows=False)
    console.print(render_watch_view(busy_snapshot(), tz=UTC))
    ansi = console.file.getvalue()
    # 16-colour yellow/white/bright foregrounds (33, 37, 93, 97, 96) are unreadable on a white or a black theme
    for code in ("[33m", "[37m", "[93m", "[97m", "[96m", ";33m", ";37m", ";93m", ";97m", ";96m"):
        assert code not in ansi, code


# ----------------------------------------------------------------------------- helpers


def test_agent_sort_key_orders_santa_elves_numerically_then_others():
    agents = ["qa-elf", "elf-10", "elf-2", "santa", "elf-1", "helper"]
    assert sorted(agents, key=agent_sort_key) == ["santa", "elf-1", "elf-2", "elf-10", "helper", "qa-elf"]


@pytest.mark.parametrize(
    ("sandbox_id", "expected"),
    [("", ""), ("sbx-12", "sbx-12"), ("0123456789abc", "0123456789abc"), ("01a2600f-aaaa-7bbb-8ccc-00000000ab12", "01a2600f…ab12")],
)
def test_short_sandbox_ids_keep_the_prefix_and_the_unique_tail(sandbox_id, expected):
    assert short_sandbox_id(sandbox_id) == expected


@pytest.mark.parametrize(("ms", "expected"), [(-5, "now"), (1500, "now"), (42_000, "42s"), (185_000, "3m"), (7_300_000, "2h"), (3 * 86_400_000, "3d")])
def test_format_age(ms, expected):
    assert format_age(ms) == expected


def test_tool_call_text_uses_a_shell_prompt_for_bash_and_activities_otherwise():
    assert tool_call_text(LogEvent(ts_ms=1, agent="e", tool="bash", args={"command": "npm  test\n--silent"})) == "$ npm test --silent"
    assert tool_call_text(LogEvent(ts_ms=1, agent="e", tool="bash")) == "$ (bash)"
    assert tool_call_text(LogEvent(ts_ms=1, agent="e", tool="write_file", args={"path": "a.js"})) == "writing a.js"


def test_dag_levels_use_the_longest_dependency_path_and_tolerate_bad_graphs():
    tasks = [
        TaskSpec(id="a", agent="elf-1", title="a", instructions=""),
        TaskSpec(id="b", agent="elf-2", title="b", instructions="", depends_on=["a"]),
        TaskSpec(id="c", agent="elf-3", title="c", instructions="", depends_on=["a", "b"]),
        TaskSpec(id="d", agent="elf-4", title="d", instructions=""),
    ]
    assert dag_levels(tasks) == [["a", "d"], ["b"], ["c"]]
    cyclic = [
        TaskSpec(id="x", agent="elf-1", title="x", instructions="", depends_on=["y", "missing"]),
        TaskSpec(id="y", agent="elf-2", title="y", instructions="", depends_on=["x"]),
    ]
    assert sorted(task for level in dag_levels(cyclic) for task in level) == ["x", "y"]
    assert dag_levels([]) == []


def _qa_report(passed: bool) -> QAReport:
    findings = [] if passed else [
        QAFinding(severity="major", endpoint_or_area="POST /api", summary="500", expected="201", actual="500", owner_agent="elf-2"),
        QAFinding(severity="minor", endpoint_or_area="UI", summary="typo", expected="x", actual="y", owner_agent="elf-3"),
    ]
    return QAReport(passed=passed, checks_run=7, summary="checked", findings=findings)


def test_qa_chat_messages_parse_back_into_a_status():
    failed = parse_qa_message(format_qa_chat_message(_qa_report(False), 2))
    assert failed is not None and (failed.round, failed.state, failed.checks, failed.findings) == (2, "failed", 7, 2)
    assert failed.owners == ("elf-2", "elf-3")
    passed = parse_qa_message(format_qa_chat_message(_qa_report(True), 1))
    assert passed is not None and (passed.state, passed.checks, passed.findings) == ("passed", 7, 0)
    assert parse_qa_message("Plan ready: @elf-1 takes 'api'") is None


def test_qa_status_running_repairing_and_final_states():
    def log(agent: str, ts: int) -> LogEvent:
        return LogEvent(ts_ms=ts, agent=agent, tool="bash", args={"command": "curl"})

    report = ChatMessage(ts_ms=100, agent="qa-elf", message=format_qa_chat_message(_qa_report(False), 1))
    assert qa_status([], {}, job_status="working") is None
    assert qa_status([], {"qa-elf": [log("qa-elf", 50)]}, job_status="showtime").state == "running"
    repairing = qa_status([report], {"qa-elf": [log("qa-elf", 50)], "santa": [log("santa", 150)]}, job_status="showtime")
    assert repairing.state == "repairing" and repairing.owners == ("elf-2", "elf-3")
    round_two = qa_status([report], {"qa-elf": [log("qa-elf", 200)]}, job_status="showtime")
    assert (round_two.state, round_two.round) == ("running", 2)
    assert qa_status([report], {}, job_status="done").state == "failed"
    assert qa_status([], {}, job_status="done", qa_rounds=[]).state == "not run"
    from_summary = qa_status([], {}, job_status="done", qa_rounds=[{"round": 1, "passed": True, "checks_run": 5, "findings": []}])
    assert (from_summary.state, from_summary.checks) == ("passed", 5)


# ----------------------------------------------------------------------------- reading the disk


class CountingDisk(MemDisk):
    def __init__(self) -> None:
        super().__init__()
        self.gets: list[str] = []

    def get_object(self, key):
        self.gets.append(key)
        return super().get_object(key)


def _seed(disk: MemDisk) -> None:
    write_task(disk, JOB, "Build it")
    write_job_meta(disk, JobMetadata(job_id=JOB, task="Build it", created_at="2026-12-10T10:00:00+00:00", status="working"))
    update_board(disk, JOB, "elf-1", "working", "api")
    for index in range(5):
        post_chat(disk, JOB, "elf-1", f"message {index}")
    line = LogEvent(ts_ms=10, agent="elf-1", tool="write_file", args={"path": "a.js"}).model_dump_json() + "\n"
    disk.append_object(f"jobs/{JOB}/logs/elf-1.jsonl", line.encode())


def test_reader_downloads_chat_messages_once_and_logs_only_when_they_grow():
    disk = CountingDisk()
    _seed(disk)
    reader = WatchReader(disk, JOB)
    first = reader.fetch()
    assert [msg.message for msg in first["chat"]] == [f"message {i}" for i in range(5)]
    disk.gets.clear()
    second = reader.fetch()
    assert not any("/chat/" in key or "/logs/" in key for key in disk.gets)  # nothing new: nothing re-downloaded
    assert second["tool_counts"] == {"elf-1": 1}
    post_chat(disk, JOB, "santa", "@elf-1 hurry")
    stream = LogEvent(ts_ms=20, agent="elf-1", tool="bash", args={"command": "npm test"}, kind="stream")
    disk.append_object(f"jobs/{JOB}/logs/elf-1.jsonl", (stream.model_dump_json() + "\n").encode())
    disk.gets.clear()
    third = reader.fetch()
    assert sum("/chat/" in key for key in disk.gets) == 1 and sum("/logs/" in key for key in disk.gets) == 1
    assert third["chat"][-1].message == "@elf-1 hurry"
    assert third["in_flight"]["elf-1"].args["command"] == "npm test"  # started by the brain, not finished yet
    assert third["tool_counts"] == {"elf-1": 1}  # stream lines are not finished tool calls


def test_reader_skips_broken_objects_and_reads_the_result_only_when_the_job_is_over():
    disk = CountingDisk()
    _seed(disk)
    disk.put_object(f"jobs/{JOB}/chat/99-elf-2.json", "{not json")
    disk.put_object(f"jobs/{JOB}/result/summary.json", json.dumps({"qa_rounds": []}))
    reader = WatchReader(disk, JOB)
    snap = reader.fetch()
    assert len(snap["chat"]) == 5 and snap["result"] is None
    write_job_meta(disk, JobMetadata(job_id=JOB, task="Build it", created_at="2026-12-10T10:00:00+00:00", status="done"))
    assert reader.fetch()["result"] == {"qa_rounds": []}


def test_elapsed_is_live_while_the_job_runs():
    snap = busy_snapshot(elves=3)
    snap["meta"] = snap["meta"].model_copy(update={"duration_seconds": 10})  # meta.json written long ago
    assert "elapsed=12m 34s" in frame(snap, 80)
    snap["meta"] = snap["meta"].model_copy(update={"status": "done"})
    assert "elapsed=10s" in frame(snap, 80)  # finished jobs show the recorded run time


def test_board_entries_without_logs_and_log_only_agents_both_get_rows():
    snap = {
        "job_id": "j",
        "task": "t",
        "meta": None,
        "board": [BoardEntry(agent="elf-1", status="queued", summary="api")],
        "chat": [],
        "logs": {"qa-elf": [LogEvent(ts_ms=1, agent="qa-elf", tool="bash", args={"command": "curl -s /"})]},
    }
    text = frame(snap, 80)
    assert "elf-1" in text and "qa-elf" in text and "$ curl -s /" in text


def test_a_run_recorded_before_codex_isolation_explains_contained_mode_instead_of_warning():
    """Runs #8 and #10 ran codex contained (before 558ff5c). This version isolates codex, so their replay says what
    contained meant, muted; a brain that is still contained today (devin) keeps the orange warning."""
    old = _contained_line(["codex"])
    assert old.plain == (
        "Contained mode: codex (before codex isolation: no shell, read-only sandbox, empty folder checked after each run)"
    )
    assert str(old.style) == "dim" and len(old.plain) <= 120
    current = _contained_line(["devin"])
    assert current.plain == "Contained mode: devin (host files checked after each run)"
    assert str(current.style) == "color(166)"
    assert "isolation" not in _contained_line(["codex", "devin"]).plain  # one brain still contained: the warning
