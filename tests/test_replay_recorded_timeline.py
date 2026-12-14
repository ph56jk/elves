"""The replay of the bundled real runs tells the run's story in order (first-ten-minutes judge, cycle 5).

Santa's row read "writing CONTRACT.md" for 12 replayed minutes while the elves worked, the Tasks line showed the
final "wave 3" before any task had started, and a finished task fell back to "waiting" once its elf took its next
task, so Run #10 sat at "6/8 done" from +556 s to the end.
"""

from __future__ import annotations

import io
from datetime import timezone

from rich.console import Console

import elves.snapshot as snapshot_mod
from elves import watch
from elves.models import BoardEntry, LogEvent, TaskSpec, WorkshopPlan
from elves.watch import load_replay_data, render_watch_view, replay_time_bounds, snapshot_at
from elves.watch_format import format_age
from watch_fixtures import NOW_MS, SEC, busy_snapshot

RUN_10 = "20261210-1622Z-north-pole-workshop-dashboard"
RUN_8 = "20261210-1611Z-secret-santa-web-app-build-a-s"


def _recorded(job_id: str) -> dict:
    for path in snapshot_mod.bundled_snapshots():
        snap = snapshot_mod.load_snapshot(path)
        if snap.job_id == job_id:
            return load_replay_data(snap.disk(), snap.job_id)
    raise AssertionError(f"{job_id} is not bundled")


def _narrow(snapshot: dict) -> list[str]:
    buf = io.StringIO()
    Console(file=buf, width=120, color_system=None, force_terminal=False).print(
        render_watch_view(snapshot, live=True, tz=timezone.utc)
    )
    return buf.getvalue().splitlines()


def _row(lines: list[str], agent: str) -> str:
    return next(line for line in lines if line.split()[:1] == [agent])


def test_run_10_replay_shows_santa_waiting_for_the_elves_and_the_wave_only_at_the_end() -> None:
    data = _recorded(RUN_10)
    start, end = replay_time_bounds(data)
    work = _narrow(snapshot_at(data, start + 300 * SEC, speed=30.0))
    santa = _row(work, "santa")
    assert "waiting for the elves" in santa and "CONTRACT.md" not in santa
    plan_ready = watch._replay_index(data).milestones["plan_ready"]
    assert santa.rstrip().endswith(" " + format_age(start + 300 * SEC - plan_ready))  # waiting since the plan, like live
    tasks = next(line for line in work if line.startswith("Tasks:"))
    assert "wave" not in tasks and "4/8 done" in tasks

    final = _narrow(snapshot_at(data, end, speed=30.0))
    assert "Tasks:  wave 3 · 8/8 done" in [line.rstrip() for line in final]


def test_recorded_task_states_only_move_forward_and_every_task_is_done_before_the_end() -> None:
    for job_id, tasks, multi_task in ((RUN_10, 8, ("stats", "qa")), (RUN_8, 3, ())):
        data = _recorded(job_id)
        start, end = replay_time_bounds(data)
        order = {"pending": 0, "running": 1, "completed": 2}
        best: dict[str, int] = {}
        ran: set[str] = set()
        for at in range(start, end, 2 * SEC):
            states = snapshot_at(data, at)["meta"].task_states
            for task_id, state in states.items():
                assert order[state] >= best.get(task_id, 0), (job_id, at - start, task_id, state)
                best[task_id] = order[state]
                if state == "running":
                    ran.add(task_id)
        assert len(best) == tasks and set(best.values()) == {2}, (job_id, best)
        # An elf's second task runs too (the board kept only its first task's id before).
        assert set(multi_task) <= ran, (job_id, ran)

    data = _recorded(RUN_10)
    start, _ = replay_time_bounds(data)
    board = {entry.agent: entry for entry in snapshot_at(data, start + 300 * SEC)["board"]}
    assert board["elf-4"].task_id == "stats" and board["elf-4"].status == "working"


def test_live_now_cell_shows_a_summary_written_after_the_latest_call_unless_a_call_is_running() -> None:
    def santa_row(snapshot: dict) -> str:
        return _row(_narrow(snapshot), "santa")

    snapshot = busy_snapshot()  # Santa's "waiting for the elves" (60 s ago) is newer than his CONTRACT.md read (61 s)
    assert "waiting for the elves" in santa_row(snapshot)

    later_call = LogEvent(ts_ms=NOW_MS - 30 * SEC, agent="santa", tool="read_file", args={"path": "PLAN.md"})
    snapshot["logs"]["santa"] = [*snapshot["logs"]["santa"], later_call]
    assert "PLAN.md" in santa_row(snapshot)

    snapshot = busy_snapshot()
    snapshot["in_flight"]["santa"] = LogEvent(
        ts_ms=NOW_MS - 10 * SEC, agent="santa", tool="bash", args={"command": "git merge elf-1"}, kind="stream"
    )
    assert "git merge elf-1" in santa_row(snapshot) and "(running)" in santa_row(snapshot)

    snapshot = busy_snapshot()
    snapshot["board"][0] = BoardEntry(
        agent="santa", status="working", summary="waiting for the elves", updated_ms=NOW_MS - 90 * SEC
    )
    assert "CONTRACT.md" in santa_row(snapshot)  # an older summary loses to the newer call


def test_an_elf_that_runs_its_tasks_out_of_plan_order_is_followed_by_the_titles_it_posts() -> None:
    """elf_work.md tells an elf to post board_update ``working`` with its task title; that names the task."""
    plan = WorkshopPlan(
        summary="two tasks for one elf",
        contract="# Contract\n" + "Each task owns its own files and exports, and both share the data shapes. " * 3,
        tasks=[
            TaskSpec(id="alpha", agent="elf-1", title="Alpha", instructions="build alpha", owns=["a.js"]),
            TaskSpec(id="beta", agent="elf-1", title="Beta", instructions="build beta", owns=["b.js"]),
        ],
    )

    class Index:
        board_updates = {"elf-1": [(10, "working", "Beta"), (20, "done", "beta pushed"), (30, "working", "Alpha")]}
        board_update_ts = {"elf-1": [10, 20, 30]}

    walk = watch._walk_elf_tasks
    assert walk(plan, Index, 15) == ({"beta": "running"}, {"elf-1": plan.tasks[1]})
    assert walk(plan, Index, 25) == ({"beta": "completed"}, {"elf-1": plan.tasks[1]})
    assert walk(plan, Index, 35) == ({"beta": "completed", "alpha": "running"}, {"elf-1": plan.tasks[0]})
    assert walk(plan, Index, 5) == ({}, {})


def test_the_demo_gives_one_duration_for_each_recorded_run() -> None:
    """Replay and numbers judges, cycle 6: one replay of Run #10 showed 907s, 15m 06s, 15m 07s and 15m 21s.

    The replay stopped at the last recorded event; the run's cleanup and summary write leave none, so it now ends at
    the recorded total (summary.json step_timings.total_s, the number the docs give)."""
    from elves.demo import replay_title

    notes = {snapshot_mod.load_snapshot(p).job_id: snapshot_mod.load_snapshot(p).note for p in snapshot_mod.bundled_snapshots()}
    for job_id, shown in ((RUN_10, "15m 21s"), (RUN_8, "5m 00s")):
        data = _recorded(job_id)
        start, end = replay_time_bounds(data)
        total_s = data["result"]["step_timings"]["total_s"]
        assert end - start == round(total_s * 1000), job_id
        assert watch.format_elapsed(total_s) == shown and notes[job_id].endswith(f", {shown}")
        final = "\n".join(_narrow(snapshot_at(data, end, speed=30.0)))
        assert f"+{shown} / {shown}" in final and f"elapsed={shown}" in final, job_id
        assert f" {shown} at 30x" in replay_title((end - start) / 1000, 30.0)


def _capped_frame(data: dict, at_ms: int, height: int, speed: float = 30.0) -> list[str]:
    buf = io.StringIO()
    Console(file=buf, width=80, height=height, color_system=None, force_terminal=False).print(
        render_watch_view(snapshot_at(data, at_ms, speed=speed), height=height, live=True, tz=timezone.utc)
    )
    return buf.getvalue().splitlines()


def test_a_short_frame_keeps_the_working_qa_elf_and_folds_the_done_santa() -> None:
    """Replay judge, cycle 6: during Run #10's QA phase an 80x24 terminal kept Santa's done "app live" row and folded
    qa-elf, the one agent still working, into '6 done · 1 working: elf-1, elf-2, elf-…'. 80x24 now has room for both
    (see below), so this checks the same priority two rows shorter, where one agent row fits."""
    data = _recorded(RUN_10)
    start, _ = replay_time_bounds(data)
    lines = _capped_frame(data, start + 840_000, 22)
    assert len(lines) <= 21 and "● working" in _row(lines, "qa-elf")
    assert not any(line.split()[:1] == ["santa"] for line in lines)
    assert "7 done: santa, elf-1, elf-2" in _row(lines, "+7")


def test_an_80x24_replay_frame_folds_no_working_elf_and_leaves_out_the_dead_dashboard_link() -> None:
    """CLI judge, cycle 8: an 80x24 replay of Run #10 showed one of its six elves in 85 of 122 frames and folded
    working elves behind '+N more' in 33. The recorded Live: URL (its sandbox is gone) took two folded lines and the
    contained caption two. Capped replay frames leave the link out and fit the caption on one line; the final frame,
    drawn without a height, keeps both."""
    for job, speed in ((RUN_10, 30.7), (RUN_8, 10.0)):
        data = _recorded(job)
        start, end = replay_time_bounds(data)
        for at in range(start, end, 15_000):
            lines = _capped_frame(data, at, 24, speed)
            folded = next((line for line in lines if line.startswith("+")), "")
            assert len(lines) <= 23 and "working" not in folded, (job, (at - start) // 1000, folded)
            assert not any(line.startswith("Live:") for line in lines)
            assert "Contained mode: codex (before codex isolation: no shell, read-only sandbox)" in lines
    data = _recorded(RUN_10)
    start, end = replay_time_bounds(data)
    lines = _capped_frame(data, start + 300_000, 24)
    assert len([line for line in lines if line.startswith("elf-")]) >= 4
    buf = io.StringIO()
    Console(file=buf, width=80, color_system=None, force_terminal=False).print(
        render_watch_view(snapshot_at(data, end, speed=30.7), tz=timezone.utc)
    )
    final = buf.getvalue()
    assert "Live:   https://8080-" in final and "empty folder checked after each run" in " ".join(final.split())


def test_the_fold_summary_names_the_statuses_that_need_eyes_first() -> None:
    def row(agent: str, status: str) -> watch._Row:
        return watch._Row(agent, BoardEntry(agent=agent, status=status))

    rows = [row(f"elf-{i}", "done") for i in range(1, 7)]
    rows[3:3] = [row("qa-elf", "working"), row("elf-9", "failed")]
    glyphs = watch.UNICODE_GLYPHS
    assert watch._fold_summary(rows, glyphs) == (
        "1 failed: elf-9 · 1 working: qa-elf · 6 done: elf-1, elf-2, elf-3, elf-4, …"
    )
    assert watch._fold_summary(rows, glyphs, max_names=1) == "1 failed: elf-9 · 1 working · 6 done"


def test_an_elf_blocked_in_chat_read_shows_as_waiting_for_its_teammate() -> None:
    """Replay judge, cycle 6: Run #10's soft handoff (elf-2 and elf-3 wait in chat_read for elf-1's READY store)
    showed as 'chatting (running)', the word the dashboard also uses for posting a message."""
    data = _recorded(RUN_10)
    start, _ = replay_time_bounds(data)
    lines = _narrow(snapshot_at(data, start + 135_000, speed=30.0))
    for agent in ("elf-2", "elf-3"):
        assert "waiting for an @mention (up to 60s)" in _row(lines, agent)
    assert "(running)" in _row(lines, "elf-1") and "chatting" not in "\n".join(lines)


def test_running_call_text_names_the_wait_and_keeps_other_calls_running() -> None:
    from elves.watch_format import running_call_text

    def call(tool: str, **args: object) -> LogEvent:
        return LogEvent(ts_ms=NOW_MS, agent="elf-2", tool=tool, args=args)

    assert running_call_text(call("chat_read", wait_seconds=60, mentions_only=True)) == "waiting for an @mention (up to 60s)"
    assert running_call_text(call("chat_read", wait_seconds=2.5)) == "waiting for a chat message (up to 2.5s)"
    for no_wait in (0, None, True, "60", float("nan")):
        assert running_call_text(call("chat_read", wait_seconds=no_wait)) == "chatting (running)"
    assert running_call_text(call("chat_say", message="hi")) == "chatting (running)"
    assert running_call_text(call("bash", command="npm test")) == "$ npm test (running)"
