"""Time-bound regression tests for large synthetic jobs (offline, in-memory only)."""

from __future__ import annotations

import io
import json
import time
from datetime import datetime, timezone

import pytest
from rich.console import Console

from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, SandboxUsage, TaskSpec, WorkshopPlan
from elves.receipts import verify_job_receipts
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.watch import replay_job
from elves.workshop import job_prefix, write_job_meta, write_plan, write_result, write_task
from fakes import MemDisk

ELVES = 19
CHAT_LINES = 20_000
TOOL_EVENTS = 50_000
SPAN_MS = 3_600_000
T0_MS = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
CREATED_AT = datetime.fromtimestamp(T0_MS / 1000, tz=timezone.utc).isoformat()
AGENTS = [f"elf-{index}" for index in range(1, ELVES + 1)]


def _chat_messages() -> list[ChatMessage]:
    # SHA-looking claims make receipt badges visible on most rows. Claims grow with chat size, which is what
    # exposed the quadratic receipt-verdict regrouping in the HTML chat renderer.
    return [
        ChatMessage(
            ts_ms=T0_MS + 10_000 + index * 170,
            agent=AGENTS[index % ELVES],
            message=f"pushed abcdef{index % 4096:04x} while updating module {index % 97}",
        )
        for index in range(CHAT_LINES)
    ]


def _tool_logs() -> dict[str, list[LogEvent]]:
    logs: dict[str, list[LogEvent]] = {agent: [] for agent in AGENTS}
    tools = ("write_file", "edit_file", "read_file", "grep", "bash")
    for index in range(TOOL_EVENTS):
        agent = AGENTS[index % ELVES]
        if index % 20 == 0:
            tool = "board_update"
            args: dict[str, object] = {"status": "working", "summary": f"step {index}"}
        else:
            tool = tools[index % len(tools)]
            if tool == "bash":
                args = {"command": f"python -m pytest tests/test_mod{index % 97}.py"}
            elif tool == "grep":
                args = {"pattern": f"needle{index % 31}"}
            else:
                args = {"path": f"src/module{index % 97}/file{index % 211}.py"}
        logs[agent].append(
            LogEvent(
                ts_ms=T0_MS + 10_000 + index * 69,
                agent=agent,
                tool=tool,
                duration_ms=25,
                ok=index % 997 != 0,
                args=args,
            )
        )
    return logs


def _plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="Build the large synthetic job",
        contract="All modules integrate cleanly",
        tasks=[
            TaskSpec(
                id=f"task-{index}",
                agent=agent,
                title=f"Module {index}",
                instructions=f"Implement module {index}",
                owns=[f"src/module{index}/"],
            )
            for index, agent in enumerate(AGENTS, start=1)
        ],
    )


def _meta() -> JobMetadata:
    return JobMetadata(
        job_id="perf-large",
        task="Large synthetic performance job",
        created_at=CREATED_AT,
        mode="claude",
        elves_count=ELVES,
        status="done",
        duration_seconds=SPAN_MS / 1000,
        tests_passed=True,
        team={agent: "claude" for agent in AGENTS},
        sandboxes=[
            SandboxUsage(agent="santa", sandbox_id="sb-santa", started_ms=T0_MS, ended_ms=T0_MS + SPAN_MS),
            *[
                SandboxUsage(agent=agent, sandbox_id=f"sb-{agent}", started_ms=T0_MS + 5_000, ended_ms=T0_MS + SPAN_MS - 10_000)
                for agent in AGENTS
            ],
        ],
    )


def _summary() -> dict[str, object]:
    return {
        "status": "done",
        "duration_seconds": SPAN_MS / 1000,
        "tests_passed": True,
        "test_counts": {"passed": 500, "failed": 0, "skipped": 0, "total": 500},
        "step_timings": {"init_s": 2.0, "plan_s": 8.0, "spawn_s": 5.0, "work_s": 3_500.0, "integrate_s": 60.0},
        "commits_by_agent": {
            agent: [f"abcdef{(index * ELVES + offset) % 4096:034x} integrate module {index}" for offset in range(3)]
            for index, agent in enumerate(AGENTS)
        },
        "elf_results": {
            agent: {"brain": "claude", "ok": True, "seconds": 3_000.0, "tool_calls": TOOL_EVENTS // ELVES}
            for agent in AGENTS
        },
    }


def _report_data() -> ReportData:
    data = ReportData(
        job_id="perf-large",
        task="Large synthetic performance job",
        meta=_meta(),
        plan=_plan(),
        summary=_summary(),
        board=[
            BoardEntry(agent=agent, status="done", summary=f"module {index} done", updated_ms=T0_MS + SPAN_MS - 20_000, brain="claude")
            for index, agent in enumerate(AGENTS, start=1)
        ],
        chat=_chat_messages(),
        tool_logs=_tool_logs(),
    )
    # Verification is part of collection, not of the render pass being measured here. The extracted claims are
    # still realistic and numerous (one per chat line), so HTML rendering must index them once rather than per row.
    data.receipts = verify_job_receipts(data)
    return data


@pytest.fixture(scope="module")
def large_report_data() -> ReportData:
    return _report_data()


def _scaled_report_data(data: ReportData, scale: int = 40) -> ReportData:
    """A same-shaped smaller input for measured scaling bounds (the large job is 40x this one)."""
    scaled = ReportData(
        job_id=data.job_id,
        task=data.task,
        meta=data.meta,
        plan=data.plan,
        summary=data.summary,
        board=data.board,
        chat=data.chat[::scale],
        tool_logs={agent: events[::scale] for agent, events in data.tool_logs.items()},
    )
    scaled.receipts = verify_job_receipts(scaled)
    return scaled


@pytest.fixture(scope="module")
def small_report_data(large_report_data: ReportData) -> ReportData:
    return _scaled_report_data(large_report_data)


def _seed_replay_disk(disk: MemDisk, chat: list[ChatMessage], logs: dict[str, list[LogEvent]]) -> None:
    job_id = "perf-large"
    write_task(disk, job_id, "Large synthetic performance job")
    write_plan(disk, job_id, _plan())
    write_job_meta(disk, _meta())
    write_result(disk, job_id, _summary())
    for message in chat:
        disk.put_object(
            f"{job_prefix(job_id)}/chat/{message.ts_ms}-{message.agent}.json",
            json.dumps(message.model_dump()),
            "application/json",
        )
    for agent, events in logs.items():
        payload = "".join(json.dumps(event.model_dump()) + "\n" for event in events)
        disk.put_object(f"{job_prefix(job_id)}/logs/{agent}.jsonl", payload, "application/jsonl")
    for index, agent in enumerate(AGENTS, start=1):
        entry = BoardEntry(agent=agent, status="done", summary=f"module {index} done", updated_ms=T0_MS + SPAN_MS - 20_000)
        disk.put_object(f"{job_prefix(job_id)}/board/{agent}.json", json.dumps(entry.model_dump()), "application/json")


def test_watch_replay_large_job_is_time_bounded(large_report_data: ReportData) -> None:
    disk = MemDisk()
    _seed_replay_disk(disk, large_report_data.chat, large_report_data.tool_logs)
    console = Console(file=io.StringIO(), width=160, height=50, force_terminal=False, color_system=None)

    started = time.perf_counter()
    final = replay_job(
        disk,
        "perf-large",
        speed=200.0,
        interval=0.05,
        console=console,
        max_frames=160,
        sleep_fn=lambda _seconds: None,
    )
    elapsed = time.perf_counter() - started

    assert final["meta"] is not None and final["meta"].status == "done"
    assert sum(final["tool_counts"].values()) == TOOL_EVENTS
    assert elapsed < 5.0, f"large replay took {elapsed:.2f}s for 160 frames"


def _html_seconds(data: ReportData) -> float:
    started = time.perf_counter()
    render_report_html(data, now_ms=T0_MS + SPAN_MS)
    return time.perf_counter() - started


def test_html_report_large_job_is_time_bounded(large_report_data: ReportData, small_report_data: ReportData) -> None:
    small_before = _html_seconds(small_report_data)

    started = time.perf_counter()
    html = render_report_html(large_report_data, now_ms=T0_MS + SPAN_MS)
    elapsed = time.perf_counter() - started

    small_after = _html_seconds(small_report_data)
    baseline = (small_before + small_after) / 2

    assert html.count('class="msg"') == CHAT_LINES
    assert 'class="swimlane-svg"' in html
    # 40x input should cost close to 40x time. Five times that ratio still passes constant-factor
    # slowdowns on loaded CI, while the quadratic receipt-verdict regrouping was orders of magnitude over it.
    budget = baseline * 200
    assert elapsed < budget, f"large HTML render took {elapsed:.2f}s (scaled budget {budget:.2f}s)"


def test_markdown_report_large_job_is_time_bounded(large_report_data: ReportData) -> None:
    started = time.perf_counter()
    markdown = render_report_markdown(large_report_data, now_ms=T0_MS + SPAN_MS)
    elapsed = time.perf_counter() - started

    assert markdown.count("pushed abcdef") == CHAT_LINES
    assert elapsed < 5.0, f"large Markdown report render took {elapsed:.2f}s"
