import json
import sys
from types import ModuleType, SimpleNamespace

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
import elves.orchestrator as orchestrator
import elves.report as report_module
from elves.cli import app
from elves.config import Settings
from elves.report import ReportData

runner = CliRunner()


@pytest.fixture
def offline_settings(monkeypatch):
    settings = Settings(archil_api_key="test-key", elves_disk_id="test-disk")
    monkeypatch.setattr(cli, "load_settings", lambda _env_file: settings)
    return settings


@pytest.fixture
def run_job_capture(monkeypatch, offline_settings):
    captured = {}

    def fake_run_job(settings, task, **kwargs):
        captured["settings"] = settings
        captured["task"] = task
        captured["kwargs"] = kwargs
        return SimpleNamespace(job_id="job-test", status="done", duration_seconds=0.0, app_url=None, report_url=None)

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)
    return captured


@pytest.fixture
def doctor_capture(monkeypatch, offline_settings):
    captured = {}
    report = SimpleNamespace(
        ok=True,
        to_dict=lambda: {"ok": True, "checks": [{"name": "cli", "ok": True, "detail": "installed"}]},
    )
    doctor_module = ModuleType("elves.doctor")

    def fake_run_doctor(settings, **kwargs):
        captured["settings"] = settings
        captured["kwargs"] = kwargs
        return report

    doctor_module.run_doctor = fake_run_doctor
    doctor_module.format_doctor_table = lambda doctor_report: "doctor table"
    monkeypatch.setitem(sys.modules, "elves.doctor", doctor_module)
    captured["report"] = report
    captured["module"] = doctor_module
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
    assert run_job_capture["kwargs"]["elves"] == "auto"
    assert run_job_capture["kwargs"]["team"] is None
    assert run_job_capture["kwargs"]["santa_brain"] == "claude"
    assert run_job_capture["kwargs"]["allow_contained"] is False
    assert run_job_capture["kwargs"]["enable_qa"] is True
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
            "--team",
            "claude:2,codex:2",
            "--santa",
            "claude",
            "--allow-contained",
            "--no-qa",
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
    assert kwargs["team"] == "claude:2,codex:2"
    assert kwargs["santa_brain"] == "claude"
    assert kwargs["allow_contained"] is True
    assert kwargs["enable_qa"] is False
    assert kwargs["repo_url"] == "https://example.invalid/repo.git"
    assert kwargs["mock"] is True
    assert kwargs["keep_alive_minutes"] == 7
    assert kwargs["brain_timeout"] == 42
    assert kwargs["env_file"] == env_file.resolve()


@pytest.mark.parametrize("value", ["0", "20", "nope"])
def test_invalid_elves_values_fail_before_settings_or_run_job(monkeypatch, run_job_capture, value):
    def forbidden_load_settings(_env_file):
        raise AssertionError("load_settings must not run for an invalid --elves value")

    monkeypatch.setattr(cli, "load_settings", forbidden_load_settings)
    result = runner.invoke(app, ["run", "Build a tiny app", "--elves", value])
    assert_failed(result, "--elves must be between 1 and 19 or 'auto'")
    assert "task" not in run_job_capture


def test_elves_auto_is_forwarded_as_auto(run_job_capture):
    result = runner.invoke(app, ["run", "Build a tiny app", "--elves", "auto"])
    assert result.exit_code == 0, result.output
    assert run_job_capture["kwargs"]["elves"] == "auto"


def test_best_of_one_is_inactive_and_runs_normally(run_job_capture):
    result = runner.invoke(app, ["run", "Build one implementation", "--best-of", "1"])
    assert result.exit_code == 0, result.output
    assert run_job_capture["task"] == "Build one implementation"
    assert "best_of" not in run_job_capture["kwargs"]


def test_best_of_above_one_fails_before_starting_a_run(run_job_capture):
    result = runner.invoke(app, ["run", "Build several implementations", "--best-of", "2"])
    assert_failed(result, "--best-of is not available yet")
    assert "orchestrator support" in result.stderr
    assert "best-of 2 uses 1 extra fork" in result.stderr
    assert "task" not in run_job_capture


def test_best_of_zero_is_rejected_by_typer(run_job_capture):
    result = runner.invoke(app, ["run", "Build a tiny app", "--best-of", "0"])
    normalized_output = " ".join(result.output.split())
    assert result.exit_code == 2
    assert "Invalid value for '--best-of'" in normalized_output
    assert "greater than or equal to 1" in normalized_output
    assert "task" not in run_job_capture


def test_run_uncaught_error_uses_short_friendly_format(monkeypatch, offline_settings):
    def failing_run_job(*args, **kwargs):
        raise ConnectionError("backend [worker-1] closed\nretry later")

    monkeypatch.setattr(orchestrator, "run_job", failing_run_job)
    result = runner.invoke(app, ["run", "Build a tiny app"])
    assert_failed(result, "Network connection failed")
    assert "backend [worker-1] closed retry later" in result.stderr
    assert "Hint: Check your network connection" in result.stderr
    assert "Traceback" not in result.output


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


def test_doctor_offline_skips_credential_requirements(tmp_path, doctor_capture, offline_settings):
    offline_settings.archil_api_key = None
    offline_settings.elves_disk_id = None
    missing_env = tmp_path / "missing.env"

    result = runner.invoke(app, ["doctor", "--offline", "--env-file", str(missing_env)])

    assert result.exit_code == 0, result.output
    assert result.stdout == "doctor table\n"
    assert result.stderr == ""
    assert doctor_capture["settings"] is offline_settings
    assert doctor_capture["kwargs"]["offline"] is True
    assert doctor_capture["kwargs"]["brains"] is None
    assert doctor_capture["kwargs"]["env_file"] is None


@pytest.mark.parametrize(
    ("field", "variable"),
    [("archil_api_key", "ARCHIL_API_KEY"), ("elves_disk_id", "ELVES_DISK_ID")],
)
def test_doctor_live_requires_archil_credentials(doctor_capture, offline_settings, field, variable):
    setattr(offline_settings, field, None)

    result = runner.invoke(app, ["doctor"])

    assert_failed(result, variable)
    assert "kwargs" not in doctor_capture


def test_doctor_brain_list_and_existing_env_file_are_forwarded(tmp_path, doctor_capture):
    env_file = tmp_path / "doctor.env"
    env_file.write_text("ARCHIL_API_KEY=unused-in-tests\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["doctor", "--offline", "--brains", " claude,codex ", "--env-file", str(env_file)],
    )

    assert result.exit_code == 0, result.output
    assert doctor_capture["kwargs"]["brains"] == ["claude", "codex"]
    assert doctor_capture["kwargs"]["env_file"] == env_file.resolve()


@pytest.mark.parametrize("brains", ["", "   ", "claude,,codex", ","])
def test_doctor_rejects_empty_brain_values(doctor_capture, brains):
    result = runner.invoke(app, ["doctor", "--offline", "--brains", brains])

    assert_failed(result, "--brains")
    assert "empty" in result.stderr
    assert "kwargs" not in doctor_capture


def test_doctor_json_output_is_machine_readable(doctor_capture):
    result = runner.invoke(app, ["doctor", "--offline", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == doctor_capture["report"].to_dict()
    assert "\x1b[" not in result.stdout
    assert result.stderr == ""


def test_doctor_unhealthy_report_exits_one_after_printing(doctor_capture):
    doctor_capture["report"].ok = False

    result = runner.invoke(app, ["doctor", "--offline"])

    assert result.exit_code == 1
    assert result.stdout == "doctor table\n"
    assert result.stderr == ""


def test_doctor_errors_are_friendly(doctor_capture):
    def failing_run_doctor(*args, **kwargs):
        raise RuntimeError("doctor exploded")

    doctor_capture["module"].run_doctor = failing_run_doctor
    result = runner.invoke(app, ["doctor", "--offline"])

    assert_failed(result, "RuntimeError: doctor exploded")
    assert "Traceback" not in result.output


def test_report_markdown_prints_the_rendered_report(monkeypatch, offline_settings):
    disk = object()
    seen = []

    def fake_open_workshop_disk(settings):
        return disk

    def fake_collect_report_data(disk_arg, job_arg):
        seen.append((disk_arg, job_arg))
        return ReportData(job_id=job_arg, task="Build markdown report")

    def forbidden_publish_report(disk_arg, job_arg):
        raise AssertionError("--markdown must not publish the HTML report")

    monkeypatch.setattr(archil_client, "open_workshop_disk", fake_open_workshop_disk)
    monkeypatch.setattr(report_module, "collect_report_data", fake_collect_report_data)
    monkeypatch.setattr(report_module, "publish_report", forbidden_publish_report)

    result = runner.invoke(app, ["report", "job-md", "--markdown"])

    assert result.exit_code == 0, result.output
    assert seen == [(disk, "job-md")]
    assert result.stdout.startswith("# Build markdown report\n")
    assert "## Stats" in result.stdout
    assert result.stderr == ""
