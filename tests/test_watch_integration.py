import io

from rich.console import Console

from elves.models import BoardEntry, JobMetadata, LogEvent
from elves.watch import render_watch_view


def render_text(snapshot, width=160):  # wide layout: latest tool call with its duration
    console = Console(file=io.StringIO(), width=width, force_terminal=False, color_system=None)
    console.print(render_watch_view(snapshot))
    return console.file.getvalue()


def snapshot(board, logs, duration_seconds=135):
    return {
        "job_id": "20261210-1000Z-watch",
        "task": "Build a tiny Node app",
        "meta": JobMetadata(
            job_id="20261210-1000Z-watch",
            task="Build a tiny Node app",
            created_at="2026-12-10T10:00:00+00:00",
            mode="claude",
            elves_count=3,
            status="working",
            duration_seconds=duration_seconds,
        ),
        "board": board,
        "chat": [],
        "logs": logs,
    }


def test_watch_header_shows_human_elapsed_status_counts_and_progress():
    board = [
        BoardEntry(agent="santa", status="working", summary="waiting for the elves"),
        BoardEntry(agent="elf-1", status="done", summary="api"),
        BoardEntry(agent="elf-2", status="working", summary="ui"),
        BoardEntry(agent="elf-3", status="queued", summary="extras"),
    ]
    out = render_text(snapshot(board, {}), width=130)
    assert "elapsed=2m 15s" in out
    assert "Board:  1 done · 2 working · 1 queued   progress 1/4 done (25%)" in out


def test_watch_header_formats_hours_with_the_shared_helper():
    board = [BoardEntry(agent="elf-1", status="done", summary="api")]
    out = render_text(snapshot(board, {}, duration_seconds=3780))
    assert "elapsed=1h 03m" in out
    assert "progress 1/1 done (100%)" in out


def test_latest_activity_uses_human_descriptions_where_they_read_better():
    board = [
        BoardEntry(agent="elf-1", status="working", summary="api"),
        BoardEntry(agent="elf-2", status="working", summary="ui"),
    ]
    logs = {
        "elf-1": [LogEvent(ts_ms=1, agent="elf-1", tool="write_file", args={"path": "server.js"}, duration_ms=300)],
        "elf-2": [LogEvent(ts_ms=2, agent="elf-2", tool="chat_say", args={"message": "hello"}, duration_ms=40)],
    }
    out = render_text(snapshot(board, logs))
    assert "writing server.js · 300ms" in out
    assert "chatting · 40ms" in out
    assert "write_file(server.js)" not in out


def test_latest_activity_marks_failures_and_keeps_compact_bash_details():
    board = [
        BoardEntry(agent="elf-1", status="working", summary="api"),
        BoardEntry(agent="elf-2", status="working", summary="ui"),
    ]
    logs = {
        "elf-1": [LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "node --test"}, duration_ms=812)],
        "elf-2": [
            LogEvent(
                ts_ms=2, agent="elf-2", tool="edit_file", args={"path": "public/app.js"}, duration_ms=250, ok=False
            )
        ],
    }
    out = render_text(snapshot(board, logs))
    assert "$ node --test · 812ms" in out
    assert "editing public/app.js · 250ms ✗ failed" in out


def test_watch_shows_brain_tags_from_board_or_team_and_contained_mode_notice():
    board = [
        BoardEntry(agent="elf-1", status="done", summary="api", brain="claude"),
        BoardEntry(agent="elf-2", status="working", summary="ui"),
    ]
    snap = snapshot(board, {})
    snap["meta"] = snap["meta"].model_copy(
        update={"team": {"elf-2": "codex"}, "contained_brains": ["codex"]}
    )

    out = render_text(snap, width=130)

    assert "elf-1 [claude]" in out
    assert "elf-2 [codex]" in out
    assert "Contained mode: codex" in out
