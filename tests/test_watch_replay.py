"""Offline tests for ``elves watch --replay [--speed N]`` chronological disk playback."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.cli import app
from elves.config import Settings
from elves.models import (
    BoardEntry,
    ChatMessage,
    JobMetadata,
    LogEvent,
    SandboxUsage,
    TaskSpec,
    WorkshopPlan,
)
from elves.watch import load_replay_data, render_watch_view, replay_job, replay_time_bounds, snapshot_at
from elves.workshop import append_log_event, job_prefix, write_job_meta, write_plan, write_result, write_task
from fakes import MemDisk

runner = CliRunner()


def _seed_finished_job(disk: MemDisk, job_id: str = "20261210-1611Z-demo") -> int:
    t0 = int(datetime(2026, 12, 10, 16, 11, 0, tzinfo=timezone.utc).timestamp() * 1000)
    plan = WorkshopPlan(
        summary="Build API and UI",
        contract="GET /api/health -> 200",
        tasks=[
            TaskSpec(id="api", agent="elf-1", title="API server", instructions="Build server.js", owns=["server.js"]),
            TaskSpec(id="ui", agent="elf-2", title="Web UI", instructions="Build public/", owns=["public/"], depends_on=["api"]),
        ],
    )
    meta = JobMetadata(
        job_id=job_id,
        task="Build Secret Santa app",
        created_at="2026-12-10T16:11:00+00:00",
        mode="claude",
        elves_count=2,
        status="done",
        tests_passed=True,
        app_url="https://3000-demo.archil.app",
        report_url="https://share.archil.app/report.html",
        team={"elf-1": "claude", "elf-2": "codex"},
        sandboxes=[
            SandboxUsage(agent="santa", sandbox_id="sb-santa", started_ms=t0 + 1_000, ended_ms=t0 + 60_000),
            SandboxUsage(agent="elf-1", sandbox_id="sb-elf1", started_ms=t0 + 10_000, ended_ms=t0 + 55_000),
            SandboxUsage(agent="elf-2", sandbox_id="sb-elf2", started_ms=t0 + 10_000, ended_ms=t0 + 55_000),
        ],
    )
    write_task(disk, job_id, "Build Secret Santa app")
    write_plan(disk, job_id, plan)
    write_job_meta(disk, meta)
    write_result(
        disk,
        job_id,
        {"status": "done", "step_timings": {"init_s": 2.0, "plan_s": 8.0, "work_s": 40.0, "total_s": 60.0}},
    )

    chat_rows = [
        ChatMessage(ts_ms=t0 + 9_000, agent="santa", message="Plan ready: @elf-1 takes 'API'; @elf-2 takes 'UI'."),
        ChatMessage(ts_ms=t0 + 12_000, agent="santa", message="Forked myself into @elf-1 @elf-2 in 1.5s"),
        ChatMessage(ts_ms=t0 + 30_000, agent="elf-1", message="@elf-2 server.js pushed", mentions=["elf-2"]),
        ChatMessage(ts_ms=t0 + 50_000, agent="santa", message="Merged @elf-1, @elf-2. Tests PASSED."),
        ChatMessage(ts_ms=t0 + 52_000, agent="santa", message="The app is live at https://3000-demo.archil.app"),
    ]
    for msg in chat_rows:
        disk.put_object(
            f"{job_prefix(job_id)}/chat/{msg.ts_ms}-{msg.agent}.json",
            json.dumps(msg.model_dump()),
            "application/json",
        )

    events = [
        LogEvent(
            ts_ms=t0 + 15_000,
            agent="elf-1",
            tool="board_update",
            duration_ms=200,
            ok=True,
            args={"status": "working", "summary": "writing server.js"},
        ),
        LogEvent(
            ts_ms=t0 + 28_000,
            agent="elf-1",
            tool="bash",
            duration_ms=8_000,
            ok=True,
            args={"command": "node --test"},
        ),
        LogEvent(
            ts_ms=t0 + 40_000,
            agent="elf-2",
            tool="write_file",
            duration_ms=3_000,
            ok=True,
            args={"path": "public/app.js"},
        ),
    ]
    for ev in events:
        append_log_event(disk, job_id, ev)

    disk.put_object(
        f"{job_prefix(job_id)}/board/elf-1.json",
        json.dumps(BoardEntry(agent="elf-1", status="done", summary="pushed server.js", updated_ms=t0 + 32_000).model_dump()),
        "application/json",
    )
    disk.put_object(
        f"{job_prefix(job_id)}/board/elf-2.json",
        json.dumps(BoardEntry(agent="elf-2", status="done", summary="pushed ui", updated_ms=t0 + 45_000).model_dump()),
        "application/json",
    )
    return t0


def test_load_replay_data_raises_for_missing_job() -> None:
    with pytest.raises(FileNotFoundError, match="not found on the workshop disk"):
        load_replay_data(MemDisk(), "does-not-exist")


def test_snapshot_at_reconstructs_phases_in_flight_calls_and_replay_banner() -> None:
    disk = MemDisk()
    t0 = _seed_finished_job(disk)
    data = load_replay_data(disk, "20261210-1611Z-demo")
    start_ms, end_ms = replay_time_bounds(data)
    assert start_ms == t0 and end_ms == t0 + 60_000

    # At +4s: planning, no plan/elves visible yet
    s_plan = snapshot_at(data, t0 + 4_000, speed=20.0)
    assert s_plan["meta"].status == "planning"
    assert s_plan["plan"] is None
    assert s_plan["chat"] == []
    assert "Replay (20x speed" in s_plan["replay_banner"]

    # At +25s: elf-1 bash call (duration 8000 ending at +28s) is in flight!
    s_mid = snapshot_at(data, t0 + 25_000, speed=20.0)
    assert s_mid["meta"].status == "working"
    assert s_mid["plan"] is not None
    assert len(s_mid["chat"]) == 2
    assert s_mid["in_flight"]["elf-1"].tool == "bash"
    assert s_mid["meta"].app_url is None
    board_by_agent = {b.agent: b for b in s_mid["board"]}
    assert board_by_agent["elf-1"].status == "working"
    assert board_by_agent["elf-1"].summary == "writing server.js"
    assert board_by_agent["elf-2"].status == "queued"

    # At +56s (before job end at +60s): finished elf sandboxes report ended_ms accurately while santa is still active
    s_late = snapshot_at(data, t0 + 56_000, speed=20.0)
    ended_by_agent = {u.agent: u.ended_ms for u in s_late["meta"].sandboxes}
    assert ended_by_agent["elf-1"] == t0 + 55_000
    assert ended_by_agent["elf-2"] == t0 + 55_000
    assert ended_by_agent["santa"] is None

    # At end: done, app/report/result visible, 3 tool calls total
    s_end = snapshot_at(data, end_ms, speed=20.0)
    assert s_end["meta"].status == "done"
    assert s_end["meta"].app_url == "https://3000-demo.archil.app"
    assert s_end["result"] is not None
    assert s_end["tool_counts"]["elf-1"] == 2 and s_end["tool_counts"]["elf-2"] == 1

    buf = io.StringIO()
    console = Console(file=buf, width=160, color_system=None, force_terminal=False)
    console.print(render_watch_view(s_mid, live=True))
    rendered = buf.getvalue()
    assert "Replay: 20x speed" in rendered and "Replay: Replay" not in rendered
    assert "\x1b[" not in rendered


def test_replay_job_steps_to_end_without_real_sleep() -> None:
    disk = MemDisk()
    _seed_finished_job(disk)
    sleeps: list[float] = []
    buf = io.StringIO()
    console = Console(file=buf, width=140, color_system=None, force_terminal=False)
    final = replay_job(
        disk,
        "20261210-1611Z-demo",
        speed=100.0,
        interval=0.05,
        console=console,
        max_frames=5,
        sleep_fn=sleeps.append,
    )
    assert len(sleeps) == 4
    assert final["meta"].status == "done"
    assert final["replay_banner"].startswith("Replay (100x speed")

    single = replay_job(disk, "20261210-1611Z-demo", speed=20.0, interval=0.05, console=console, max_frames=1, sleep_fn=sleeps.append)
    assert single["meta"].status == "done"

    with pytest.raises(ValueError, match="speed"):
        replay_job(disk, "20261210-1611Z-demo", speed=0, interval=0.1, sleep_fn=sleeps.append)
    with pytest.raises(ValueError, match="interval"):
        replay_job(disk, "20261210-1611Z-demo", speed=20.0, interval=-1, sleep_fn=sleeps.append)


def test_cli_watch_replay_and_validation_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    disk = MemDisk()
    _seed_finished_job(disk)
    monkeypatch.setattr(cli, "_checked_settings", lambda *a: Settings(archil_api_key="key-test", elves_disk_id="d"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda *a: disk)

    bad_speed = runner.invoke(app, ["watch", "20261210-1611Z-demo", "--replay", "--speed", "0"])
    assert bad_speed.exit_code == 1 and "--speed must be a positive number" in bad_speed.output

    bad_combo = runner.invoke(app, ["watch", "20261210-1611Z-demo", "--replay", "--once"])
    assert bad_combo.exit_code == 1 and "--replay cannot be combined with --once" in bad_combo.output

    res = runner.invoke(app, ["watch", "20261210-1611Z-demo", "--replay", "--speed", "60000", "--interval", "0.001"])
    assert res.exit_code == 0, res.output
    assert "Replay: 60000x speed" in res.output and "Replay: Replay" not in res.output


def test_snapshot_at_preserves_custom_santa_brain_and_o1_max_frames_on_huge_span() -> None:
    disk = MemDisk()
    t0 = _seed_finished_job(disk, "20261210-custom-santa")
    data = load_replay_data(disk, "20261210-custom-santa")
    assert data["meta"] is not None
    data["meta"] = data["meta"].model_copy(
        update={
            "team": {"santa": "codex", "elf-1": "claude", "elf-2": "codex"},
            "sandboxes": [
                u.model_copy(update={"ended_ms": t0 + 86_400_000}) if u.agent == "santa" else u
                for u in data["meta"].sandboxes
            ],
        }
    )

    s_plan = snapshot_at(data, t0 + 4_000, speed=20.0)
    santa_board = next(b for b in s_plan["board"] if b.agent == "santa")
    assert santa_board.brain == "codex"

    # Write updated huge-span metadata back to disk and verify O(1) max_frames stepping finishes cleanly
    write_job_meta(disk, data["meta"])
    sleeps: list[float] = []
    console = Console(file=io.StringIO(), width=140, color_system=None, force_terminal=False)
    final = replay_job(
        disk,
        "20261210-custom-santa",
        speed=1.0,
        interval=0.001,
        console=console,
        max_frames=3,
        sleep_fn=sleeps.append,
    )
    assert len(sleeps) == 2
    assert final["now_ms"] == t0 + 86_400_000
