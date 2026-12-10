"""Offline integration checks for the demo script, example tasks, Markdown reports and friendly errors."""

from pathlib import Path
import subprocess

import archil
import pytest

from elves.config import ConfigError
from elves.errors import MAX_ERROR_CHARS, format_friendly_error
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, TaskSpec, WorkshopPlan
from elves.orchestrator import OrchestratorError
from elves.report import ReportData
from elves.report_md import render_report_markdown
from elves.task_loader import MAX_TASK_FILE_CHARS, resolve_task

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_TASKS = sorted((REPO_ROOT / "examples").glob("*.md"))


def test_demo_script_has_valid_bash_syntax_without_executing_it():
    result = subprocess.run(
        ["bash", "-n", "demo.sh"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr == ""


def test_examples_directory_contains_markdown_tasks():
    assert EXAMPLE_TASKS
    assert all(path.is_file() for path in EXAMPLE_TASKS)


@pytest.mark.parametrize("example", EXAMPLE_TASKS, ids=lambda path: path.name)
def test_every_example_markdown_file_loads_as_a_task(example):
    raw = example.read_text(encoding="utf-8")
    loaded = resolve_task(None, example)

    assert loaded == raw.strip()
    assert loaded.startswith("# ")
    assert len(loaded) <= MAX_TASK_FILE_CHARS
    assert "npm install && npm start" in loaded
    assert "port 3000" in loaded
    assert "node:test" in loaded


def _plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="Build the API and browser UI in parallel",
        contract="The API exposes health and items endpoints. The UI uses those endpoints and keeps errors readable.",
        tasks=[
            TaskSpec(
                id="api",
                agent="elf-1",
                title="API",
                instructions="Implement the health and items endpoints with tests",
                owns=["server.js", "test/api.test.js"],
            ),
            TaskSpec(
                id="ui",
                agent="elf-2",
                title="UI",
                instructions="Implement the static browser interface",
                owns=["public/index.html", "public/app.js"],
            ),
        ],
    )


def _full_report_data() -> ReportData:
    return ReportData(
        job_id="job-full",
        task="Build a tiny tasks app",
        meta=JobMetadata(
            job_id="job-full",
            task="Build a tiny tasks app",
            created_at="2026-12-10T10:00:00+00:00",
            status="done",
            mode="claude",
            elves_count=2,
            duration_seconds=123,
            tests_passed=True,
            app_url="https://app.invalid",
        ),
        plan=_plan(),
        summary={
            "status": "done",
            "tests_passed": True,
            "duration_seconds": 123,
            "app_url": "https://app.invalid",
            "sandboxes_used": 3,
            "merge_conflicts": [],
            "heal_rounds": 0,
            "step_timings": {"init_s": 3, "work_s": 90, "integrate_s": 30},
            "commits_by_agent": {
                "elf-1": ["abc1234 feat: add api"],
                "elf-2": ["def5678 feat: add ui"],
                "santa": ["aaaa000 merge elf branches"],
            },
        },
        board=[
            BoardEntry(agent="santa", status="done", summary="merged and verified"),
            BoardEntry(agent="elf-1", status="done", summary="api ready"),
            BoardEntry(agent="elf-2", status="done", summary="ui ready"),
        ],
        chat=[
            ChatMessage(ts_ms=1_700_000_000_000, agent="santa", message="@elf-1 take the api"),
            ChatMessage(ts_ms=1_700_000_001_000, agent="elf-1", message="@elf-2 the endpoints are ready"),
        ],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1, agent="elf-1", tool="write_file", args={"path": "server.js"}, duration_ms=300),
                LogEvent(ts_ms=2, agent="elf-1", tool="bash", args={"command": "npm test"}, duration_ms=900),
            ],
            "elf-2": [
                LogEvent(ts_ms=3, agent="elf-2", tool="write_file", args={"path": "public/app.js"}, duration_ms=250)
            ],
        },
    )


def _assert_clean_markdown(markdown: str) -> None:
    assert markdown.startswith("# ")
    assert markdown.endswith("\n")
    assert "None" not in markdown
    assert "{" not in markdown
    assert "}" not in markdown
    assert "\r" not in markdown


def test_markdown_report_renders_a_full_job_cleanly():
    markdown = render_report_markdown(_full_report_data())

    _assert_clean_markdown(markdown)
    for needle in (
        "# Build a tiny tasks app",
        "Job job-full · mode claude · 2026-12-10T10:00:00+00:00",
        "| Status | done |",
        "| Elves | 2 |",
        "| Sandboxes | 3 |",
        "| Time | 123s |",
        "| Tests | PASS |",
        "| App URL | https://app.invalid |",
        "init 3s · work 90s · integrate 30s",
        "| elf-1 | done | api ready | server.js, test/api.test.js |",
        "### CONTRACT.md",
        "The API exposes health and items endpoints.",
    ):
        assert needle in markdown


def test_markdown_report_renders_a_failed_job_cleanly():
    data = ReportData(
        job_id="job-failed",
        task="Build a tiny tasks app",
        meta=JobMetadata(
            job_id="job-failed",
            task="Build a tiny tasks app",
            created_at="2026-12-10T11:00:00+00:00",
            status="failed",
            mode="mock",
            elves_count=2,
            duration_seconds=44,
            tests_passed=False,
        ),
        plan=_plan(),
        summary={
            "status": "failed",
            "tests_passed": False,
            "duration_seconds": 44,
            "merge_conflicts": [],
            "heal_rounds": 0,
            "error": "integration tests failed\nnot ok 1 - health endpoint",
        },
        board=[BoardEntry(agent="elf-1", status="failed", summary="tests failing")],
    )

    markdown = render_report_markdown(data)

    _assert_clean_markdown(markdown)
    assert "| Status | failed |" in markdown
    assert "| Tests | FAIL |" in markdown
    assert "## Error" in markdown
    assert "integration tests failed\nnot ok 1 - health endpoint" in markdown


def test_markdown_report_renders_a_repaired_job_cleanly():
    data = _full_report_data()
    data.job_id = "job-repaired"
    data.task = "Repair and merge a tiny tasks app"
    data.summary = dict(data.summary)
    data.summary.update(
        {
            "merge_conflicts": ["elf-2"],
            "heal_rounds": 1,
            "step_timings": {"init_s": 3, "work_s": 90, "integrate_s": 45, "report_s": 2},
        }
    )
    data.board.append(BoardEntry(agent="santa", status="done", summary="repaired one merge conflict"))

    markdown = render_report_markdown(data)

    _assert_clean_markdown(markdown)
    assert "| Status | done |" in markdown
    assert "| Tests | PASS |" in markdown
    assert "| Merge conflicts | 1 |" in markdown
    assert "| Repair rounds | 1 |" in markdown
    assert "integrate 45s" in markdown
    assert "repaired one merge conflict" in markdown


def test_markdown_report_renders_an_empty_job_cleanly():
    markdown = render_report_markdown(ReportData(job_id="job-empty"))

    _assert_clean_markdown(markdown)
    for needle in (
        "# job-empty",
        "| Status | unknown |",
        "| Tests | - |",
        "no step timings recorded",
        "no board entries",
        "no messages",
        "no notable agent activity",
        "no plan stored",
    ):
        assert needle in markdown


@pytest.mark.parametrize(
    ("exc", "message_needles", "hint_needles"),
    [
        (
            ConfigError("ELVES_DISK_ID is not set. Run `elves init` to create the workshop disk."),
            ["ELVES_DISK_ID", "not set"],
            ["elves init"],
        ),
        (
            OrchestratorError("Claude Code is not logged in with a claude.ai account"),
            ["The job failed", "not logged in"],
            ["claude.ai account", "log in"],
        ),
        (
            archil.ArchilApiError("requested disk does not exist", 404, "not_found"),
            ["disk or sandbox"],
            ["ELVES_DISK_ID", "elves init"],
        ),
        (
            TimeoutError("timed out waiting for the sandbox to answer"),
            ["Network operation timed out", "sandbox"],
            ["network connection", "try again"],
        ),
    ],
    ids=["missing-disk-id", "claude-not-logged-in", "archil-api-error", "timeout"],
)
def test_format_friendly_error_turns_realistic_failures_into_actionable_one_line_messages(
    exc, message_needles, hint_needles
):
    message, hint = format_friendly_error(exc)

    assert hint is not None
    assert len(message) <= MAX_ERROR_CHARS
    assert len(hint) <= MAX_ERROR_CHARS
    assert "\n" not in message
    assert "\n" not in hint
    for needle in message_needles:
        assert needle.lower() in message.lower()
    for needle in hint_needles:
        assert needle.lower() in hint.lower()
