from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import elves.cli as cli
import elves.orchestrator as orchestrator
from elves.cli import app
from elves.config import Settings

runner = CliRunner()


@pytest.fixture
def run_job_capture(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        cli,
        "load_settings",
        lambda _env_file: Settings(archil_api_key="test-key", elves_disk_id="test-disk"),
    )

    def fake_run_job(settings, task, **kwargs):
        captured["settings"] = settings
        captured["task"] = task
        captured["kwargs"] = kwargs
        return SimpleNamespace(job_id="job-test", status="done", duration_seconds=0.0, app_url=None, report_url=None)

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)
    return captured


def assert_failed(result, needle):
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert needle in result.stderr
    assert result.stderr.count("\n") == 1


def test_positional_task_is_passed_to_run_job(run_job_capture):
    result = runner.invoke(app, ["run", "Build a tiny app"])
    assert result.exit_code == 0, result.output
    assert run_job_capture["task"] == "Build a tiny app"
    assert run_job_capture["kwargs"]["elves"] == 3
    assert run_job_capture["kwargs"]["mock"] is False


def test_task_file_is_passed_to_run_job(tmp_path, run_job_capture):
    path = tmp_path / "task.md"
    path.write_text("\n  Build the file task.  \n", encoding="utf-8")
    result = runner.invoke(app, ["run", "--task-file", str(path)])
    assert result.exit_code == 0, result.output
    assert run_job_capture["task"] == "Build the file task."


def test_existing_run_options_are_forwarded_unchanged(tmp_path, run_job_capture):
    env_file = tmp_path / "custom.env"
    result = runner.invoke(
        app,
        [
            "run",
            "Build with options",
            "--elves",
            "5",
            "--repo",
            "https://example.invalid/repo.git",
            "--mock",
            "--keep-alive",
            "7",
            "--timeout",
            "42",
            "--env-file",
            str(env_file),
        ],
    )
    assert result.exit_code == 0, result.output
    kwargs = run_job_capture["kwargs"]
    assert kwargs["elves"] == 5
    assert kwargs["repo_url"] == "https://example.invalid/repo.git"
    assert kwargs["mock"] is True
    assert kwargs["keep_alive_minutes"] == 7
    assert kwargs["brain_timeout"] == 42
    assert kwargs["env_file"] == env_file.resolve()


def test_task_and_task_file_together_fail(tmp_path, run_job_capture):
    path = tmp_path / "task.md"
    path.write_text("file task", encoding="utf-8")
    result = runner.invoke(app, ["run", "inline task", "--task-file", str(path)])
    assert_failed(result, "exactly one task source")
    assert "task" not in run_job_capture


def test_neither_task_nor_task_file_fails(run_job_capture):
    result = runner.invoke(app, ["run"])
    assert_failed(result, "exactly one task source")
    assert "task" not in run_job_capture


def test_missing_task_file_fails_cleanly(tmp_path, run_job_capture):
    result = runner.invoke(app, ["run", "--task-file", str(tmp_path / "missing-task.md")])
    assert_failed(result, "Task file not found")
    assert "task" not in run_job_capture


def test_empty_task_file_fails_cleanly(tmp_path, run_job_capture):
    path = tmp_path / "empty.md"
    path.write_text("  \n\t", encoding="utf-8")
    result = runner.invoke(app, ["run", "--task-file", str(path)])
    assert_failed(result, "empty after stripping")
    assert "task" not in run_job_capture
