"""Progress output of `elves run`: phase headers, heartbeat, wave lines, quiet library logs, wave data for watch."""

from __future__ import annotations

import io
import json
import logging
import re
import time

import pytest
from rich.console import Console

from elves import orchestrator, run_progress
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.models import TaskSpec, WorkshopPlan
from elves.orchestrator import run_job
from elves.run_progress import (
    heartbeat,
    print_phase,
    route_library_logs,
    wave_finished_text,
    wave_started_text,
)

from fakes import MemDisk, ScriptedClient

TASK = "Build a tiny multi-wave app"


def capture(width: int = 100, **kwargs) -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=width, color_system=None, **kwargs)


def dag_plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="API first, then the UI that calls it",
        contract="# Contract",
        tasks=[
            TaskSpec(id="api", agent="elf-1", title="API", instructions="x", owns=["server.js"]),
            TaskSpec(id="ui", agent="elf-2", title="UI", instructions="x", owns=["public/app.js"], depends_on=["api"]),
        ],
    )


@pytest.fixture
def wired(monkeypatch):
    state: dict = {"batches": [], "metas": []}

    def fake_brains(specs, disk, job_id, cancel=None, **kwargs):
        state["batches"].append([spec.agent for spec in specs])
        state["metas"].append(json.loads(disk.get_object(f"jobs/{job_id}/meta.json")))  # what `elves watch` sees
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2, duration_seconds=0.1) for s in specs}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: dag_plan())
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", lambda **kw: BrainRunResult(agent="santa", exit_code=0))
    return state


def run(console: Console, **kwargs):
    disk = MemDisk()
    options = dict(elves=2, mock=False, client=ScriptedClient({}), disk=disk, console=console, verify_url=False,
                   keep_alive_minutes=0)
    options.update(kwargs)
    return run_job(Settings(), TASK, **options), disk


# ----------------------------------------------------------------------------- the whole run


def test_a_run_prints_six_numbered_phases_in_order_with_the_key_details(wired):
    console = capture()
    result, _ = run(console, soft_cross_elf=False)
    out = console.file.getvalue()
    assert result.status == "done", result.error
    headers = re.findall(r"^(\d)/6 ([A-Z &]+?) · ", out, flags=re.M)
    assert headers == [("1", "INIT"), ("2", "PLAN"), ("3", "SPAWN"), ("4", "WORK"), ("5", "INTEGRATE"), ("6", "SHOWTIME & QA")]
    for expected in (
        f"   follow along in another terminal: uv run elves watch {result.job_id}",
        "   plan: 2 tasks for 2 elves, 2 dependency levels: API first, then the UI that calls it",
        "   wave 1: 1 task started (elf-1); 1 waiting",
        "   wave 1 finished in 0s: 1 pushed (1/2 tasks done)",
        "   wave 2: 1 task started (elf-2)",
        "   wave 2 finished in 0s: 1 pushed (2/2 tasks done)",
        "   merged 2 branches; tests passed",
        "   app is live: https://",
    ):
        assert expected in out, expected
    assert out.index("1/6 INIT") < out.index(">> Job ") < out.index("2/6 PLAN") < out.index("wave 1:")


def test_each_wave_publishes_its_number_and_task_states_for_watch(wired):
    result, disk = run(capture(), soft_cross_elf=False)
    assert result.status == "done", result.error
    assert wired["batches"] == [["elf-1"], ["elf-2"]]
    first, second = wired["metas"]
    assert (first["wave"], first["task_states"]) == (1, {"api": "running", "ui": "pending"})
    assert (second["wave"], second["task_states"]) == (2, {"api": "completed", "ui": "running"})
    final = json.loads(disk.get_object(f"jobs/{result.job_id}/meta.json"))
    assert final["wave"] == 2 and final["task_states"] == {"api": "completed", "ui": "completed"}


def test_a_failed_wave_says_so_before_the_job_fails(wired, monkeypatch):
    def failing(specs, disk, job_id, cancel=None, **kwargs):
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=1, error="boom") for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", failing)
    console = capture()
    result, _ = run(console, soft_cross_elf=False)
    out = console.file.getvalue()
    assert result.status == "failed"
    assert "wave 1 finished in 0s: 0 pushed, 1 retrying on another brain (0/2 tasks done)" in out
    assert "wave 2 finished in 0s: 0 pushed, 1 failed (0/2 tasks done)" in out


def test_planning_shows_a_heartbeat_in_logs_and_pipes(wired, monkeypatch):
    monkeypatch.setattr(run_progress, "HEARTBEAT_SECONDS", 0.05)

    def slow_plan(task, tree, n, model, **kw):
        time.sleep(0.3)
        return dag_plan()

    monkeypatch.setattr(orchestrator, "plan_with_santa", slow_plan)
    console = capture()
    result, _ = run(console)
    assert result.status == "done", result.error
    assert "   Santa is planning (0s so far)" in console.file.getvalue()


def test_library_warnings_become_one_dim_note_instead_of_raw_stderr_lines(wired, monkeypatch, capsys):
    def noisy(specs, disk, job_id, cancel=None, **kwargs):
        for _ in range(3):
            logging.getLogger("archil").warning("POST /sandboxes: throttled (HTTP 429); retrying (key sk-ant-api03-abcdef)")
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0) for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", noisy)
    console = capture(width=200)
    run(console)
    out = console.file.getvalue()
    assert out.count("note (archil): POST /sandboxes: throttled (HTTP 429)") == 1  # deduplicated across waves
    assert "sk-ant-api03-abcdef" not in out
    assert "throttled" not in capsys.readouterr().err
    assert not logging.getLogger("archil").handlers and logging.getLogger("archil").propagate  # restored


def test_warnings_use_a_colour_that_reads_on_light_backgrounds(wired, monkeypatch):
    monkeypatch.setattr(orchestrator, "check_brain_concurrency", lambda *a, **kw: ["Low available RAM: 1.0 GB"])
    console = Console(file=io.StringIO(), force_terminal=True, color_system="256", width=120)
    run(console)
    ansi = console.file.getvalue()
    assert "Low available RAM" in ansi
    assert "\x1b[33m" not in ansi and "\x1b[36m" not in ansi and "\x1b[1;36m" not in ansi  # no yellow, no cyan


# ----------------------------------------------------------------------------- helpers


def test_phase_header_has_a_number_name_and_elapsed_time_and_an_ascii_fallback():
    console = capture(width=60)
    print_phase(console, "PLAN", 75)
    lines = console.file.getvalue().splitlines()
    assert lines[0] == "" and lines[1].startswith("2/6 PLAN · 1m 15s ─")
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    print_phase(Console(file=stream, width=40, force_terminal=False), "SHOWTIME & QA", 3)
    stream.flush()
    assert raw.getvalue().decode("cp1252").splitlines()[1].startswith("6/6 SHOWTIME & QA · 3s -")


def test_heartbeat_prints_while_waiting_and_stops_afterwards():
    console = capture()
    with heartbeat(console, "Santa is planning", interval=0.05):
        time.sleep(0.25)
    printed = console.file.getvalue()
    assert printed.count("Santa is planning (") >= 2
    time.sleep(0.15)
    assert console.file.getvalue() == printed


def test_heartbeat_uses_a_spinner_on_terminals_and_exits_cleanly_on_errors():
    console = Console(file=io.StringIO(), force_terminal=True, width=80)
    with pytest.raises(KeyboardInterrupt):
        with heartbeat(console, "Santa is planning", interval=0.05):
            time.sleep(0.1)
            raise KeyboardInterrupt
    assert "Santa is planning" in console.file.getvalue()


def test_route_library_logs_leaves_configured_loggers_alone():
    logger = logging.getLogger("elves")
    own = logging.NullHandler()
    logger.addHandler(own)
    try:
        restore = route_library_logs(capture())
        assert logger.handlers == [own]
        restore()
    finally:
        logger.removeHandler(own)


def test_wave_texts_stay_short_with_19_elves():
    started = [{"slot": f"elf-{i}"} for i in range(1, 20)]
    assert wave_started_text(1, started, 5) == "wave 1: 19 tasks started (elf-1, elf-2, elf-3, elf-4, elf-5, elf-6 +13 more); 5 waiting"
    assert wave_finished_text(3, 125, pushed=17, retrying=1, failed=1, done=20, total=24) == (
        "wave 3 finished in 2m 05s: 17 pushed, 1 retrying on another brain, 1 failed (20/24 tasks done)"
    )
