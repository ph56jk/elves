"""Offline tests for the Typer command line interface."""

from pathlib import Path
from types import SimpleNamespace
import re

import archil
import pytest
from typer.testing import CliRunner

from elves import __version__, archil_client, orchestrator
import elves.report as report_module
from elves.cli import app
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, RunResult
from elves.orchestrator import OrchestratorError
from elves.workshop import write_job_meta, write_task

from fakes import MemDisk

API_KEY = "key-test-123456789"
DISK_ID = "dsk-test"


def _forbid_real_archil_client(*args, **kwargs):
    raise AssertionError("offline CLI tests must not create a real Archil client")


@pytest.fixture(autouse=True)
def isolated_offline_environment(monkeypatch, tmp_path):
    """Keep dotenv state, the repository .env, the terminal size and Archil out of every test."""
    for name in (
        "ARCHIL_API_KEY",
        "ARCHIL_REGION",
        "ELVES_DISK_ID",
        "ELVES_MODEL",
        "ELVES_SANTA_MODEL",
        "ELVES_SANTA_EFFORT",
        "ELVES_ELF_EFFORT",
        "FORCE_COLOR",
        "CLICOLOR_FORCE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(archil, "Archil", _forbid_real_archil_client)


@pytest.fixture
def runner():
    return CliRunner()


def _write_env(tmp_path: Path, *, api_key: str | None = API_KEY, disk_id: str | None = DISK_ID) -> Path:
    env_file = tmp_path / ".env"
    lines = []
    if api_key is not None:
        lines.append(f"ARCHIL_API_KEY={api_key}")
    if disk_id is not None:
        lines.append(f"ELVES_DISK_ID={disk_id}")
    env_file.write_text("\n".join(lines) + ("\n" if lines else ""))
    return env_file


def _patch_open_workshop_disk(monkeypatch, disk):
    seen = []

    def fake_open_workshop_disk(settings):
        seen.append(settings)
        return disk

    monkeypatch.setattr(archil_client, "open_workshop_disk", fake_open_workshop_disk)
    return seen


def _seed_watch_job(disk: MemDisk, job_id: str) -> None:
    write_task(disk, job_id, "Build a tiny app")
    write_job_meta(
        disk,
        JobMetadata(
            job_id=job_id,
            task="Build a tiny app",
            created_at="2026-12-10T10:00:00+00:00",
            status="done",
            mode="mock",
            elves_count=2,
            duration_seconds=42,
            tests_passed=True,
            app_url="https://app.invalid",
        ),
    )
    disk.put_object(
        f"jobs/{job_id}/board/elf-1.json",
        BoardEntry(agent="elf-1", status="done", summary="api ready", updated_ms=1).model_dump_json(),
        "application/json",
    )
    disk.put_object(
        f"jobs/{job_id}/chat/1700000000000-elf-1.json",
        ChatMessage(ts_ms=1_700_000_000_000, agent="elf-1", message="hello @elf-2", mentions=["elf-2"]).model_dump_json(),
        "application/json",
    )
    disk.put_object(
        f"jobs/{job_id}/logs/elf-1.jsonl",
        LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test"}, duration_ms=120).model_dump_json()
        + "\n",
        "application/jsonl",
    )


def test_version_prints_the_package_version(runner):
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == f"elves {__version__}\n"


def test_help_lists_every_public_command(runner):
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    # Typer forces colour on GitHub Actions, so strip ANSI codes before matching.
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    for command in ("init", "cleanup", "run", "watch", "jobs", "report"):
        assert re.search(rf"^│ {command}(?:\s|│)", output, re.MULTILINE), command
    assert not re.search(r"^│ bridge(?:\s|│)", output, re.MULTILINE)


def test_init_without_archil_key_fails_friendly(runner, tmp_path):
    env_file = _write_env(tmp_path, api_key=None, disk_id=None)

    result = runner.invoke(app, ["init", "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert "ARCHIL_API_KEY is not set" in result.output
    assert ".env.example" in result.output
    assert "Traceback" not in result.output


def test_init_with_existing_disk_id_verifies_that_disk(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path, disk_id="dsk-existing")
    before = env_file.read_bytes()
    opened = []

    def fake_open_workshop_disk(settings):
        opened.append(settings)
        return SimpleNamespace(id=settings.elves_disk_id)

    def forbidden_create(settings):
        raise AssertionError("create_workshop_disk must not be called for an existing ELVES_DISK_ID")

    monkeypatch.setattr(archil_client, "open_workshop_disk", fake_open_workshop_disk)
    monkeypatch.setattr(archil_client, "create_workshop_disk", forbidden_create)

    result = runner.invoke(app, ["init", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Workshop disk ready:" in result.output
    assert "dsk-existing" in result.output
    assert len(opened) == 1
    assert opened[0].archil_api_key == API_KEY
    assert API_KEY not in result.output
    assert env_file.read_bytes() == before


def test_init_creates_a_disk_and_rewrites_only_the_disk_id_line(runner, tmp_path, monkeypatch):
    secret_key = "key-should-not-leak-123456789"
    before = (
        b"# local offline test config\n"
        + f"ARCHIL_API_KEY={secret_key}\n".encode()
        + b"ELVES_DISK_ID=\n"
        + b"MY_ELVES_DISK_ID=do-not-touch\n"
        + b"ARCHIL_REGION=aws-us-east-1\n"
    )
    env_file = tmp_path / ".env"
    env_file.write_bytes(before)
    created = []

    def fake_create_workshop_disk(settings):
        created.append(settings)
        return "dsk-created", SimpleNamespace(id="dsk-created")

    def forbidden_open(settings):
        raise AssertionError("open_workshop_disk must not be called when ELVES_DISK_ID is empty")

    monkeypatch.setattr(archil_client, "create_workshop_disk", fake_create_workshop_disk)
    monkeypatch.setattr(archil_client, "find_workshop_disks", lambda settings: [])
    monkeypatch.setattr(archil_client, "open_workshop_disk", forbidden_open)

    result = runner.invoke(app, ["init", "--env-file", str(env_file)])

    expected = before.replace(b"ELVES_DISK_ID=\n", b"ELVES_DISK_ID=dsk-created\n", 1)
    assert result.exit_code == 0
    assert env_file.read_bytes() == expected
    assert len(created) == 1
    assert created[0].archil_api_key == secret_key
    assert "Created workshop disk" in result.output
    assert "dsk-created" in result.output
    assert secret_key not in result.output
    assert "do-not-touch" not in result.output


def test_jobs_lists_modern_jobs_newest_first_and_legacy_jobs_last(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    disk = MemDisk()
    write_job_meta(
        disk,
        JobMetadata(
            job_id="modern-old",
            task="old task",
            created_at="2026-12-10T09:00:00+00:00",
            status="done",
            mode="mock",
            report_url="https://report.invalid",
        ),
    )
    write_job_meta(
        disk,
        JobMetadata(
            job_id="modern-new",
            task="new task",
            created_at="2026-12-10T10:00:00+00:00",
            status="running",
            mode="claude",
            app_url="https://app.invalid",
        ),
    )
    disk.put_object("jobs/legacy-job/task.md", "# Task\n\nlegacy task\n", "text/markdown")
    opened = _patch_open_workshop_disk(monkeypatch, disk)

    result = runner.invoke(app, ["jobs", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert len(opened) == 1
    assert opened[0].elves_disk_id == DISK_ID
    for needle in ("modern-new", "modern-old", "legacy-job", "legacy task", "running", "done"):
        assert needle in result.output
    assert result.output.index("modern-new") < result.output.index("modern-old") < result.output.index("legacy-job")


def test_jobs_with_an_empty_disk_prints_no_jobs_yet(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    _patch_open_workshop_disk(monkeypatch, MemDisk())

    result = runner.invoke(app, ["jobs", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert result.output == "No jobs yet.\n"


def test_report_prints_the_fresh_share_link(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    disk = MemDisk()
    _patch_open_workshop_disk(monkeypatch, disk)
    published = []
    url = "https://share.invalid/jobs/job-1/result/report.html"

    def fake_publish_report(disk_arg, job_arg):
        published.append((disk_arg, job_arg))
        return url

    monkeypatch.setattr(report_module, "publish_report", fake_publish_report)

    result = runner.invoke(app, ["report", "job-1", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert published == [(disk, "job-1")]
    assert result.output == f"Report for job-1: {url}\n"


def test_report_errors_are_friendly(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    _patch_open_workshop_disk(monkeypatch, MemDisk())

    def failing_publish_report(disk, job):
        raise RuntimeError("share service exploded")

    monkeypatch.setattr(report_module, "publish_report", failing_publish_report)

    result = runner.invoke(app, ["report", "job-1", "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert "Could not build the report: RuntimeError: share service exploded" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    ("extra_args", "expected_job"),
    [([], None), (["--job", "job-42"], "job-42")],
    ids=["all-jobs", "one-job"],
)
def test_cleanup_uses_the_client_and_passes_the_job_filter(
    runner, tmp_path, monkeypatch, extra_args, expected_job
):
    env_file = _write_env(tmp_path)
    client = object()
    created_with = []
    cleanup_calls = []

    def fake_create_client(settings):
        created_with.append(settings)
        return client

    def fake_cleanup_sandboxes(client_arg, *, job_id=None):
        cleanup_calls.append((client_arg, job_id))
        return ["sbx-1", "sbx-2"], []

    monkeypatch.setattr(archil_client, "create_client", fake_create_client)
    monkeypatch.setattr(archil_client, "cleanup_sandboxes", fake_cleanup_sandboxes)

    result = runner.invoke(app, ["cleanup", *extra_args, "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert result.output == "Deleted 2 sandbox(es).\n"
    assert len(created_with) == 1
    assert created_with[0].archil_api_key == API_KEY
    assert cleanup_calls == [(client, expected_job)]


def test_watch_once_renders_one_frame_from_the_seeded_disk(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    disk = MemDisk()
    _seed_watch_job(disk, "job-1")
    opened = _patch_open_workshop_disk(monkeypatch, disk)

    result = runner.invoke(app, ["watch", "job-1", "--once", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert len(opened) == 1
    for needle in (
        "Job job-1",
        "Build a tiny app",
        "Status: done",
        "mode=mock",
        "elves=2",
        "elapsed=42s",
        "tests=pass",
        "https://app.invalid",
        "elf-1",
        "api ready",
        "✓ done",  # 80 columns: a finished elf shows its own summary ("api ready") rather than its last tool call
        "hello @elf-2",
    ):
        assert needle in result.output


def test_run_success_passes_options_and_prints_the_result(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)
    calls = []

    def fake_run_job(settings, task, **kwargs):
        calls.append((settings, task, kwargs))
        return RunResult(
            job_id="job-1",
            status="done",
            duration_seconds=12.3,
            tests_passed=True,
            app_url="https://app.invalid",
            dashboard_url="https://dash.invalid/live.html",
            report_url="https://report.invalid",
            keep_alive_minutes=5,
            cost_usd=0.076,
            sandbox_minutes=24.0,
            keep_alive_cost_usd=0.0158,
        )

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)

    result = runner.invoke(
        app,
        [
            "run",
            "Build thing",
            "--elves",
            "4",
            "--repo",
            "https://repo.invalid/project.git",
            "--mock",
            "--keep-alive",
            "5",
            "--timeout",
            "99",
            "--env-file",
            str(env_file),
        ],
    )

    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert "Elves run summary: job-1" in lines[1] and lines[-1].strip("─") == ""
    for row in (
        " Status     done, tests passed",
        " App        https://app.invalid",
        " Dashboard  https://dash.invalid/live.html",
        " Report     https://report.invalid",
        " Time       12s",
        " Cost       ~$0.076 Archil compute estimate (24.0 sandbox-min; keep-alive adds up to ~$0.016)",
        " Stays up   about 5 min (app and dashboard), then Archil deletes it",
    ):
        assert row in lines, row
    assert "offline" not in result.output and "Traceback" not in result.output
    assert len(calls) == 1
    settings, task, kwargs = calls[0]
    assert settings.archil_api_key == API_KEY
    assert settings.elves_disk_id == DISK_ID
    assert task == "Build thing"
    assert kwargs["elves"] == 4
    assert kwargs["repo_url"] == "https://repo.invalid/project.git"
    assert kwargs["mock"] is True
    assert kwargs["keep_alive_minutes"] == 5
    assert kwargs["brain_timeout"] == 99
    assert kwargs["env_file"] == env_file.resolve()


def test_run_missing_disk_id_fails_before_starting_the_orchestrator(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path, disk_id=None)
    calls = []

    def forbidden_run_job(*args, **kwargs):
        calls.append((args, kwargs))
        return RunResult(job_id="job-1", status="done")

    monkeypatch.setattr(orchestrator, "run_job", forbidden_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert calls == []
    assert "ELVES_DISK_ID is not set" in result.output
    assert "elves init" in result.output
    assert "Traceback" not in result.output


def test_run_orchestrator_error_is_friendly_and_exits_one(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)

    def failing_run_job(*args, **kwargs):
        raise OrchestratorError("elves failed: elf-1: boom")

    monkeypatch.setattr(orchestrator, "run_job", failing_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert "elves failed: elf-1: boom" in result.output
    assert "Traceback" not in result.output


def test_run_non_done_result_exits_one(runner, tmp_path, monkeypatch):
    env_file = _write_env(tmp_path)

    def fake_run_job(*args, **kwargs):
        return RunResult(job_id="job-1", status="failed", duration_seconds=1.2, error="integration failed")

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert "Elves run summary: job-1" in result.output
    assert " Status     failed" in result.output and " Time       1s" in result.output
    assert " Error      integration failed" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("value", ["0", "20", "nope"])
def test_run_elves_rejects_invalid_values_before_loading_settings(runner, tmp_path, monkeypatch, value):
    env_file = _write_env(tmp_path)
    calls = []

    def fake_run_job(*args, **kwargs):
        calls.append((args, kwargs))
        return RunResult(job_id="job-1", status="done")

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--elves", value, "--env-file", str(env_file)])

    assert result.exit_code == 1
    assert "--elves must be between 1 and 19 or 'auto'" in result.output
    assert calls == []
    assert "Traceback" not in result.output


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("19", 19), ("auto", "auto"), (" AUTO ", "auto")])
def test_run_elves_accepts_valid_values(runner, tmp_path, monkeypatch, value, expected):
    env_file = _write_env(tmp_path)
    seen = []

    def fake_run_job(settings, task, **kwargs):
        seen.append(kwargs["elves"])
        return RunResult(job_id="job-1", status="done")

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--elves", value, "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert seen == [expected]
