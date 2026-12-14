"""CLI behaviour on a fresh machine: init, run preflight and cleanup (offline; Archil and Claude are faked)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import archil
import pytest
from typer.testing import CliRunner

from elves import archil_client, orchestrator
from elves.cli import app
from elves.models import RunResult

KEY = "key-test-123456789"


def _forbid_real_archil_client(*args, **kwargs):
    raise AssertionError("offline CLI tests must not create a real Archil client")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(archil, "Archil", _forbid_real_archil_client)


@pytest.fixture
def runner():
    return CliRunner()


def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def _one_line(text: str) -> str:
    return " ".join(text.split())


# ----------------------------------------------------------------------------- init


def test_init_with_placeholder_key_fails_without_calling_archil(runner, tmp_path):
    env = _env(tmp_path, "ARCHIL_API_KEY=key-...\nELVES_DISK_ID=\n")
    result = runner.invoke(app, ["init", "--env-file", str(env)])
    assert result.exit_code == 1
    assert "placeholder" in result.output
    assert "What to do next:" in result.output
    assert "Traceback" not in result.output


def test_init_without_env_file_says_to_copy_the_example(runner, tmp_path):
    result = runner.invoke(app, ["init"])
    out = _one_line(result.output)
    assert result.exit_code == 1
    assert "ARCHIL_API_KEY is not set" in out
    assert "cp .env.example .env" in out


def test_init_without_a_key_prints_the_error_then_the_three_step_guide(runner, tmp_path):
    result = runner.invoke(app, ["init"])
    out = _one_line(result.output)
    assert result.exit_code == 1
    assert "ARCHIL_API_KEY is not set" in out
    assert "What to do next:" in out
    assert out.index("ARCHIL_API_KEY is not set") < out.index("What to do next:")
    assert "0. No Archil key yet? elves demo" in out
    assert "1. Set ARCHIL_API_KEY in .env" in out
    assert "2. Create the shared workshop disk: elves init." in out
    assert '3. Try scripted elves on Archil: elves run --mock "Build a tiny app".' in out
    assert "Exit: 1" not in out


def test_init_with_unknown_region_names_the_variable(runner, tmp_path):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nARCHIL_REGION=us-east-1\n")
    result = runner.invoke(app, ["init", "--env-file", str(env)])
    out = _one_line(result.output)
    assert result.exit_code == 1
    assert "ARCHIL_REGION='us-east-1' is not an Archil region" in out
    assert "aws-us-east-1" in out
    assert "What to do next:" not in out


def test_init_reuses_an_existing_workshop_disk_instead_of_creating_another(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=\n")

    def forbidden_create(settings):
        raise AssertionError("must not create a second elves-workshop disk")

    monkeypatch.setattr(archil_client, "find_workshop_disks", lambda settings: [SimpleNamespace(id="dsk-old")])
    monkeypatch.setattr(archil_client, "create_workshop_disk", forbidden_create)

    result = runner.invoke(app, ["init", "--env-file", str(env)])

    assert result.exit_code == 0, result.output
    assert "Found the existing workshop disk dsk-old" in result.output
    assert env.read_text(encoding="utf-8") == f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-old\n"


def test_init_refuses_to_guess_between_several_workshop_disks(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=\n")
    found = [SimpleNamespace(id="dsk-a"), SimpleNamespace(id="dsk-b")]
    monkeypatch.setattr(archil_client, "find_workshop_disks", lambda settings: found)

    result = runner.invoke(app, ["init", "--env-file", str(env)])

    assert result.exit_code == 1
    assert "dsk-a, dsk-b" in _one_line(result.output)
    assert env.read_text(encoding="utf-8").endswith("ELVES_DISK_ID=\n")


def test_init_with_a_disk_id_from_another_region_explains_the_way_out(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-elsewhere\nARCHIL_REGION=aws-eu-west-1\n")

    def not_found(settings):
        raise archil.ArchilApiError("disk not found", 404, "not_found")

    monkeypatch.setattr(archil_client, "open_workshop_disk", not_found)

    result = runner.invoke(app, ["init", "--env-file", str(env)])
    out = _one_line(result.output)

    assert result.exit_code == 1
    assert "ELVES_DISK_ID=dsk-elsewhere was not found in region aws-eu-west-1" in out
    assert "empty the ELVES_DISK_ID= line" in out


def test_init_that_cannot_write_env_prints_the_line_to_add(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=\n")
    monkeypatch.setattr(archil_client, "find_workshop_disks", lambda settings: [])
    monkeypatch.setattr(archil_client, "create_workshop_disk", lambda settings: ("dsk-new", object()))

    def read_only(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(env) + ".tmp")

    import elves.preflight as preflight

    monkeypatch.setattr(preflight, "update_env_disk_id", read_only)

    result = runner.invoke(app, ["init", "--env-file", str(env)])
    out = _one_line(result.output)

    assert result.exit_code == 1
    assert "dsk-new is ready" in out
    assert "ELVES_DISK_ID=dsk-new" in out
    assert "network" not in out.lower()


# ----------------------------------------------------------------------------- run preflight


def _forbidden_run_job(*args, **kwargs):
    raise AssertionError("run_job must not start when preflight fails")


def test_run_accepts_a_key_that_only_lives_in_the_shell_without_leaking_it(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, "ELVES_DISK_ID=dsk-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", "key-from-the-shell-123456")
    seen = {}

    def fake_run_job(settings, task_text, **kwargs):
        seen["key"] = settings.archil_api_key
        return SimpleNamespace(job_id="j-shell", status="done", duration_seconds=1.0, app_url=None, report_url=None)

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)

    result = runner.invoke(app, ["run", "Build thing", "--mock", "--env-file", str(env)])
    out = _one_line(result.output)

    assert result.exit_code == 0, result.output
    assert seen["key"] == "key-from-the-shell-123456"
    assert "key-from-the-shell" not in out


def test_run_refuses_the_placeholder_key(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, "ARCHIL_API_KEY=key-...\nELVES_DISK_ID=dsk-1\n")
    monkeypatch.setattr(orchestrator, "run_job", _forbidden_run_job)
    result = runner.invoke(app, ["run", "Build thing", "--env-file", str(env)])
    assert result.exit_code == 1
    assert "placeholder" in result.output


def test_real_run_without_the_bridge_command_fails_before_any_sandbox(runner, tmp_path, monkeypatch):
    import elves.preflight as preflight

    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-1\n")
    monkeypatch.setattr(preflight, "bridge_command", lambda: None)
    monkeypatch.setattr(orchestrator, "run_job", _forbidden_run_job)
    result = runner.invoke(app, ["run", "Build thing", "--env-file", str(env)])
    assert result.exit_code == 1
    assert "MCP bridge" in _one_line(result.output)


def test_empty_shell_variable_does_not_hide_the_key_in_env(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", "")
    seen = []

    def fake_run_job(settings, task, **kwargs):
        seen.append(settings.archil_api_key)
        return RunResult(job_id="job-1", status="done")

    monkeypatch.setattr(orchestrator, "run_job", fake_run_job)
    result = runner.invoke(app, ["run", "Build thing", "--mock", "--env-file", str(env)])
    assert result.exit_code == 0, result.output
    assert seen == [KEY]


# ----------------------------------------------------------------------------- cleanup


def test_cleanup_reports_failed_deletes_and_exits_one(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    monkeypatch.setattr(archil_client, "create_client", lambda settings: object())
    monkeypatch.setattr(archil_client, "cleanup_sandboxes", lambda client, job_id=None: (["sbx-1"], ["sbx-2"]))

    result = runner.invoke(app, ["cleanup", "--job", "job-1", "--env-file", str(env)])
    out = _one_line(result.output)

    assert result.exit_code == 1
    assert "Deleted 1 sandbox(es)." in out
    assert "Could not delete 1 sandbox(es): sbx-2" in out


def test_cleanup_that_finds_nothing_names_the_region(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nARCHIL_REGION=aws-eu-west-1\n")
    monkeypatch.setattr(archil_client, "create_client", lambda settings: object())
    monkeypatch.setattr(archil_client, "cleanup_sandboxes", lambda client, job_id=None: ([], []))

    result = runner.invoke(app, ["cleanup", "--job", "job-1", "--env-file", str(env)])

    assert result.exit_code == 0
    assert "none labelled app=elves, job=job-1 in aws-eu-west-1" in _one_line(result.output)


def test_cleanup_of_every_job_asks_first_in_a_terminal(runner, tmp_path, monkeypatch):
    import elves.cli as cli

    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    boxes = [SimpleNamespace(id="s1", labels={"job": "job-a"}), SimpleNamespace(id="s2", labels={"job": "job-b"})]
    deleted = []
    monkeypatch.setattr(archil_client, "create_client", lambda settings: object())
    monkeypatch.setattr(archil_client, "list_elves_sandboxes", lambda client, job_id=None: boxes)
    monkeypatch.setattr(
        archil_client,
        "cleanup_sandboxes",
        lambda client, job_id=None, only_ids=None: deleted.append((job_id, only_ids)) or (["s1", "s2"], []),
    )
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    refused = runner.invoke(app, ["cleanup", "--env-file", str(env)], input="n\n")
    assert refused.exit_code == 1
    assert "2 sandbox(es) from 2 job(s): job-a (1), job-b (1)" in _one_line(refused.output)
    assert deleted == []

    accepted = runner.invoke(app, ["cleanup", "--env-file", str(env)], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert deleted == [(None, {"s1", "s2"})]  # exactly the sandboxes the question listed


def test_cleanup_yes_skips_the_question(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    monkeypatch.setattr(archil_client, "create_client", lambda settings: object())

    def forbidden_list(*args, **kwargs):
        raise AssertionError("--yes must not list or ask")

    monkeypatch.setattr(archil_client, "list_elves_sandboxes", forbidden_list)
    monkeypatch.setattr(archil_client, "cleanup_sandboxes", lambda client, job_id=None: (["s1"], []))
    result = runner.invoke(app, ["cleanup", "--yes", "--env-file", str(env)])
    assert result.exit_code == 0
    assert "Deleted 1 sandbox(es)." in result.output


def test_cleanup_sandboxes_uses_safe_delete_and_returns_failures(monkeypatch):
    class Box:
        def __init__(self, sid, ok):
            self.id, self.ok = sid, ok

    monkeypatch.setattr(archil_client, "safe_delete_sandbox", lambda box: box.ok)
    client = SimpleNamespace(sandboxes=SimpleNamespace(list=lambda labels: [Box("a", True), Box("b", False)]))
    assert archil_client.cleanup_sandboxes(client) == (["a"], ["b"])
