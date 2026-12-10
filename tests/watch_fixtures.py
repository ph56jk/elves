"""Deterministic watch snapshots for the snapshot tests: a busy 19-elf job and a job in its QA phase."""

from __future__ import annotations

from datetime import datetime, timezone

from elves.models import (
    BoardEntry,
    ChatMessage,
    IntegrationConfig,
    JobMetadata,
    LogEvent,
    SandboxUsage,
    TaskSpec,
    WorkshopPlan,
)

UTC = timezone.utc
NOW_MS = 1_796_900_000_000  # fixed "now" so ages and costs never change between runs
JOB = "20261210-0830Z-north-pole-logistics"
SEC = 1000


def _sandbox_id(index: int) -> str:
    return f"01a2600f-aaaa-7bbb-8ccc-0000000000{index:02d}"


def _plan(elves: int) -> WorkshopPlan:
    tasks = [TaskSpec(id=f"t{i:02d}", agent=f"elf-{i}", title=f"Module {i}", instructions="x") for i in range(1, 11)]
    for i in range(11, 21):
        agent = f"elf-{i}" if i <= elves else f"elf-{i - 10}"
        tasks.append(TaskSpec(id=f"t{i:02d}", agent=agent, title=f"Feature {i}", instructions="x", depends_on=[f"t{i - 10:02d}"]))
    for i in range(21, 25):
        tasks.append(
            TaskSpec(
                id=f"t{i}",
                agent=f"elf-{i - 20}",
                title=f"Integration {i}",
                instructions="x",
                depends_on=[f"t{i - 10:02d}", f"t{i - 9:02d}"],
            )
        )
    return WorkshopPlan(summary="North Pole logistics", contract="# Contract", tasks=tasks, integration=IntegrationConfig())


def busy_snapshot(elves: int = 19) -> dict:
    """A job in the middle of wave 2: done, working, quiet, failed and queued elves, plus a contained brain."""
    plan = _plan(elves)
    states = {f"t{i:02d}": "completed" for i in range(1, 11)}
    states.update({f"t{i:02d}": "running" for i in range(11, 18)})
    states.update({"t18": "pending", "t19": "failed", "t20": "pending"})
    states.update({"t21": "pending", "t22": "pending", "t23": "blocked", "t24": "pending"})
    team = {f"elf-{i}": "claude" for i in range(1, elves + 1)}
    team["elf-3"] = "codex"
    sandboxes = [SandboxUsage(agent="santa", sandbox_id=_sandbox_id(0), started_ms=NOW_MS - 754 * SEC)]
    for i in range(1, elves + 1):
        ended = NOW_MS - 30 * SEC if i == 19 else None
        sandboxes.append(
            SandboxUsage(agent=f"elf-{i}", sandbox_id=_sandbox_id(i), started_ms=NOW_MS - 690 * SEC, ended_ms=ended)
        )
    meta = JobMetadata(
        job_id=JOB,
        task="# Task\n\nNorth Pole logistics: a gift-routing dashboard with a sleigh planner.\n\nMore details...",
        created_at=datetime.fromtimestamp(NOW_MS / 1000 - 754, tz=UTC).isoformat(timespec="seconds"),
        mode="claude",
        elves_count=elves,
        status="working",
        duration_seconds=754,
        team=team,
        contained_brains=["codex"],
        dashboard_url="https://8080-01a2600f.archil.app/live.html",
        sandboxes=sandboxes,
        wave=2,
        task_states=states,
    )
    board = [BoardEntry(agent="santa", status="working", summary="waiting for the elves", updated_ms=NOW_MS - 60 * SEC)]
    for i in range(1, elves + 1):
        agent = f"elf-{i}"
        if i <= 10:
            entry = BoardEntry(agent=agent, status="done", summary=f"t{i:02d} committed and pushed", task_id=f"t{i:02d}")
        elif i <= 17:
            entry = BoardEntry(agent=agent, status="working", summary=f"building feature {i}", task_id=f"t{i:02d}")
        elif i == 18:
            entry = BoardEntry(agent=agent, status="queued", summary="Feature 18", task_id="t18")
        else:
            entry = BoardEntry(agent=agent, status="failed", summary="exit code 1: npm test failed twice", task_id="t19")
        entry.brain = team[agent]
        board.append(entry)

    def ev(agent: str, tool: str, ago_s: float, duration_ms: int = 120, ok: bool = True, **args) -> LogEvent:
        return LogEvent(ts_ms=NOW_MS - int(ago_s * SEC), agent=agent, tool=tool, duration_ms=duration_ms, ok=ok, args=args)

    logs = {f"elf-{i}": [ev(f"elf-{i}", "board_update", 200 + i, status="done")] for i in range(1, 11)}
    logs.update(
        {
            "santa": [ev("santa", "read_file", 61, path="CONTRACT.md")],
            "elf-11": [ev("elf-11", "bash", 5, 812, command="npm test")],
            "elf-12": [ev("elf-12", "write_file", 20, path="package.json")],
            "elf-13": [ev("elf-13", "edit_file", 30, 250, ok=False, path="public/app.js")],
            "elf-14": [ev("elf-14", "read_file", 250, path="CONTRACT.md")],
            "elf-15": [ev("elf-15", "write_file", 3, 95, path="public/components/sleigh/planner/RouteOptimizerPanel.jsx")],
            "elf-16": [ev("elf-16", "grep", 8, 40, pattern="giftId")],
            "elf-17": [ev("elf-17", "chat_say", 1, 30, message="@elf-7 is /api/routes stable?")],
        }
    )
    if elves >= 19:
        logs["elf-19"] = [ev("elf-19", "bash", 35, 61_000, ok=False, command="npm test -- --test-reporter=spec")]
    logs = {agent: events for agent, events in logs.items() if agent == "santa" or int(agent[4:]) <= elves}
    in_flight = {} if elves < 12 else {"elf-12": LogEvent(ts_ms=NOW_MS - 12 * SEC, agent="elf-12", tool="bash", args={"command": "npm install"}, kind="stream")}
    chat = [
        ChatMessage(ts_ms=NOW_MS - 700 * SEC, agent="santa", message="Plan ready: @elf-1 takes 'Module 1'; @elf-2 takes 'Module 2'; and 22 more. Read CONTRACT.md and own only your files."),
        ChatMessage(ts_ms=NOW_MS - 300 * SEC, agent="elf-7", message="@elf-17 /api/routes is stable: GET returns [{id, stops}]"),
        ChatMessage(ts_ms=NOW_MS - 90 * SEC, agent="santa", message="@elf-19 t19 failed twice (exit code 1); its dependants are blocked"),
        ChatMessage(ts_ms=NOW_MS - 40 * SEC, agent="elf-3", message="t03 pushed with tests\nnext: nothing, waiting"),
        ChatMessage(ts_ms=NOW_MS - 1 * SEC, agent="elf-17", message="@elf-7 is /api/routes stable?"),
    ]
    counts = {"santa": 4, **{f"elf-{i}": 20 + i for i in range(1, elves + 1)}}
    return {
        "job_id": JOB,
        "meta": meta,
        "task": meta.task.replace("# Task", "").strip(),
        "plan": plan,
        "board": board,
        "chat": chat,
        "logs": logs,
        "in_flight": in_flight,
        "tool_counts": counts,
        "result": None,
        "now_ms": NOW_MS,
    }


def qa_snapshot(*, state: str = "failed") -> dict:
    """Three elves in SHOWTIME: the QA elf has reported (``failed``/``passed``) or is still testing (``running``)."""
    snap = busy_snapshot(elves=3)
    meta = snap["meta"].model_copy(
        update={
            "status": "showtime",
            "elves_count": 3,
            "tests_passed": True,
            "app_url": "https://3000-01a2600f.archil.app",
            "task_states": {task.id: "completed" for task in snap["plan"].tasks},
            "wave": 4,
            "sandboxes": snap["meta"].sandboxes[:4],
        }
    )
    snap["meta"] = meta
    snap["board"] = [
        BoardEntry(agent="santa", status="done", summary="app live at https://3000-01a2600f.archil.app"),
        *[BoardEntry(agent=f"elf-{i}", status="done", summary=f"t2{i} committed and pushed", task_id=f"t2{i}") for i in range(1, 4)],
    ]
    snap["logs"] = {
        "qa-elf": [LogEvent(ts_ms=NOW_MS - 4 * SEC, agent="qa-elf", tool="bash", duration_ms=310, args={"command": "curl -s $APP/api/routes"})],
    }
    snap["in_flight"] = {}
    report = (
        "QA round 1 failed (6 checks): POST /api/gifts accepts an empty name\n"
        "- @elf-2 [major] POST /api/gifts: empty name accepted (expected: 400; actual: 201)\n"
        "- @elf-3 [minor] UI: no error message (expected: a message; actual: nothing)"
    )
    if state == "passed":
        report = "QA round 1 passed (6 checks): every endpoint and the page work"
    snap["chat"] = [ChatMessage(ts_ms=NOW_MS - 2 * SEC, agent="santa", message="The app is live at https://3000-01a2600f.archil.app")]
    if state in {"failed", "passed"}:
        snap["chat"].append(ChatMessage(ts_ms=NOW_MS - 1 * SEC, agent="qa-elf", message=report))
    return snap
