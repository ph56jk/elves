"""Offline tests for the first-run preflight checks (no Archil, no Claude)."""

from __future__ import annotations

import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import archil
import pytest

from elves import preflight
from elves.config import ConfigError, Settings
from elves.preflight import PreflightError

KEY = "key-real-1234567890"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID", *preflight.ANTHROPIC_AUTH_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


# ----------------------------------------------------------------------------- ARCHIL_API_KEY


def test_missing_key_without_env_file_says_to_copy_the_example(tmp_path):
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(Settings(), tmp_path / ".env")
    assert "ARCHIL_API_KEY is not set" in str(caught.value)
    assert str(tmp_path / ".env") in str(caught.value)
    assert "cp .env.example .env" in caught.value.hint


def test_missing_key_with_env_file_names_that_file(tmp_path):
    env = _env(tmp_path, "ELVES_DISK_ID=\n")
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(Settings(), env)
    assert f"is not set in {env}" in str(caught.value)
    assert ".env.example" in str(caught.value)


def test_default_env_file_is_resolved_against_the_current_directory(tmp_path):
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(Settings())
    assert str(tmp_path / ".env") in str(caught.value)


def test_placeholder_key_from_env_example_is_rejected_before_any_network_call(tmp_path):
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(Settings(archil_api_key="key-..."), tmp_path / ".env")
    assert "placeholder" in str(caught.value)


def test_preflight_error_is_a_config_error_with_a_hint():
    exc = PreflightError("message", "do this")
    assert isinstance(exc, ConfigError)
    assert exc.hint == "do this"


def test_real_key_passes(tmp_path):
    preflight.check_archil_key(Settings(archil_api_key=KEY), tmp_path / ".env")


# ----------------------------------------------------------------------------- ARCHIL_REGION


def test_unknown_region_lists_the_valid_ones():
    with pytest.raises(PreflightError) as caught:
        preflight.check_region(Settings(archil_region="us-east-1"))
    assert "ARCHIL_REGION='us-east-1'" in str(caught.value)
    assert "aws-us-east-1" in str(caught.value)
    assert "unset ARCHIL_REGION" in caught.value.hint


def test_known_regions_come_from_the_installed_sdk():
    assert "aws-us-east-1" in preflight.known_regions()
    preflight.check_region(Settings())


def test_region_check_is_skipped_when_the_sdk_hides_its_table(monkeypatch):
    monkeypatch.setattr(preflight, "known_regions", lambda: ())
    preflight.check_region(Settings(archil_region="anything"))


# ----------------------------------------------------------------------------- shell vs .env


def test_key_exported_only_in_the_shell_is_reported_by_name_only(tmp_path, monkeypatch):
    env = _env(tmp_path, "ELVES_DISK_ID=dsk-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", "key-shell-secret-123456")
    assert preflight.shell_only_settings(env) == ["ARCHIL_API_KEY"]
    with pytest.raises(PreflightError) as caught:
        preflight.check_env_file_matches_shell(env)
    assert "ARCHIL_API_KEY" in str(caught.value)
    assert "key-shell-secret" not in str(caught.value) + caught.value.hint
    assert "unset ARCHIL_API_KEY" in caught.value.hint


def test_same_value_in_shell_and_file_is_fine(tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    monkeypatch.setenv("ARCHIL_API_KEY", KEY)
    assert preflight.shell_only_settings(env) == []


def test_different_values_in_shell_and_file_are_reported(tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nARCHIL_REGION=aws-eu-west-1\n")
    monkeypatch.setenv("ARCHIL_REGION", "aws-us-west-2")
    assert preflight.shell_only_settings(env) == ["ARCHIL_REGION"]


def test_exported_default_region_matches_a_file_without_region(tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    monkeypatch.setenv("ARCHIL_REGION", preflight.DEFAULT_REGION)
    assert preflight.shell_only_settings(env) == []


def test_missing_env_file_with_shell_key_is_reported(tmp_path):
    environ = {"ARCHIL_API_KEY": KEY}
    assert preflight.shell_only_settings(tmp_path / "missing.env", environ) == ["ARCHIL_API_KEY"]


# ----------------------------------------------------------------------------- check_run and the bridge


def test_check_run_requires_the_disk_id(tmp_path):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    with pytest.raises(ConfigError, match="ELVES_DISK_ID is not set"):
        preflight.check_run(Settings(archil_api_key=KEY), env, mock=True)


def test_check_run_passes_for_a_complete_mock_setup(tmp_path):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-1\n")
    preflight.check_run(Settings(archil_api_key=KEY, elves_disk_id="dsk-1"), env, mock=True)


def test_real_run_needs_the_bridge_command_but_mock_does_not(tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-1\n")
    settings = Settings(archil_api_key=KEY, elves_disk_id="dsk-1")
    monkeypatch.setattr(preflight, "bridge_command", lambda: None)
    preflight.check_run(settings, env, mock=True)
    with pytest.raises(PreflightError) as caught:
        preflight.check_run(settings, env, mock=False)
    assert "MCP bridge" in str(caught.value)
    assert "uv sync" in caught.value.hint


def test_bridge_command_prefers_the_script_next_to_python(tmp_path, monkeypatch):
    fake_python = tmp_path / "bin" / "python"
    fake_python.parent.mkdir()
    (fake_python.parent / "elves").write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "executable", str(fake_python))
    assert preflight.bridge_command() == str(fake_python.parent / "elves")


def test_bridge_command_falls_back_to_path(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(preflight.shutil, "which", lambda name: "/opt/bin/elves" if name == "elves" else None)
    assert preflight.bridge_command() == "/opt/bin/elves"


# ----------------------------------------------------------------------------- Claude Code


def test_missing_claude_binary_is_not_reported_as_not_logged_in():
    text = preflight.claude_auth_problem(None, installed=False, environ={})
    assert "not installed" in text
    assert "claude.ai" in text
    assert "not logged in" not in text


def test_not_logged_in_and_wrong_method_keep_the_claude_ai_wording():
    assert "not logged in with a claude.ai account." in preflight.claude_auth_problem(None, installed=True, environ={})
    text = preflight.claude_auth_problem("api_key", environ={})
    assert "(auth method: api_key)" in text and "not installed" not in text


def test_ignored_anthropic_variables_are_named_but_never_shown():
    environ = {"ANTHROPIC_API_KEY": "sk-ant-secret-value", "CLAUDE_CODE_USE_BEDROCK": "1", "UNRELATED": "x"}
    text = preflight.claude_auth_problem(None, installed=True, environ=environ)
    assert "ANTHROPIC_API_KEY, CLAUDE_CODE_USE_BEDROCK is set in your shell" in text
    assert "sk-ant-secret-value" not in text
    notices = preflight.claude_notices(environ)
    assert notices == [
        "Note: ANTHROPIC_API_KEY, CLAUDE_CODE_USE_BEDROCK is set in your shell; "
        "Elves ignores it and uses your claude.ai login."
    ]
    assert preflight.claude_notices({}) == []


def test_installed_check_uses_path(monkeypatch):
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    assert "not installed" in preflight.claude_auth_problem(None, environ={})
    monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/local/bin/claude")
    assert "not logged in" in preflight.claude_auth_problem(None, environ={})


# ----------------------------------------------------------------------------- the workshop disk


def test_open_disk_404_explains_region_and_reset():
    settings = Settings(archil_api_key=KEY, elves_disk_id="dsk-gone", archil_region="aws-eu-west-1")

    def opener(_settings):
        raise archil.ArchilApiError("disk not found", 404, "not_found")

    with pytest.raises(PreflightError) as caught:
        preflight.open_disk_or_explain(settings, opener)
    assert "dsk-gone" in str(caught.value) and "aws-eu-west-1" in str(caught.value)
    assert "ARCHIL_REGION" in caught.value.hint and "uv run elves init" in caught.value.hint


def test_open_disk_other_archil_errors_pass_through():
    def opener(_settings):
        raise archil.ArchilApiError("boom", 500, "internal")

    with pytest.raises(archil.ArchilApiError):
        preflight.open_disk_or_explain(Settings(archil_api_key=KEY, elves_disk_id="dsk-1"), opener)


def test_open_disk_returns_the_disk():
    disk = object()
    assert preflight.open_disk_or_explain(Settings(), lambda _s: disk) is disk


def test_pick_workshop_disk():
    one = SimpleNamespace(id="dsk-1")
    assert preflight.pick_workshop_disk([], "aws-us-east-1") is None
    assert preflight.pick_workshop_disk([one], "aws-us-east-1") is one
    with pytest.raises(PreflightError) as caught:
        preflight.pick_workshop_disk([one, SimpleNamespace(id="dsk-2")], "aws-us-east-1")
    assert "dsk-1, dsk-2" in str(caught.value)
    assert "ELVES_DISK_ID=" in caught.value.hint


def test_save_disk_id_failure_says_which_line_to_add(tmp_path, monkeypatch):
    def broken(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", ".env.tmp")

    monkeypatch.setattr(preflight, "update_env_disk_id", broken)
    with pytest.raises(PreflightError) as caught:
        preflight.save_disk_id(tmp_path / ".env", "dsk-new")
    assert "dsk-new is ready" in str(caught.value)
    assert caught.value.hint.endswith("ELVES_DISK_ID=dsk-new")


def test_save_disk_id_writes_the_line(tmp_path):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=\n")
    preflight.save_disk_id(env, "dsk-new")
    assert env.read_text(encoding="utf-8") == f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-new\n"


# ----------------------------------------------------------------------------- sandboxes and Ctrl+C


def test_describe_sandboxes_groups_by_job():
    boxes = [
        SimpleNamespace(labels={"app": "elves", "job": "job-b"}),
        SimpleNamespace(labels={"app": "elves", "job": "job-a"}),
        SimpleNamespace(labels={"app": "elves", "job": "job-b"}),
        SimpleNamespace(kwargs={"labels": {"job": "job-c"}}),
    ]
    assert preflight.describe_sandboxes(boxes) == "4 sandbox(es) from 3 job(s): job-a (1), job-b (2), job-c (1)"
    assert preflight.describe_sandboxes([]) == "no Elves sandboxes"


def test_cleanup_guard_warns_once_then_quits_and_restores_the_handler():
    before = signal.getsignal(signal.SIGINT)
    warnings: list[str] = []
    restore = preflight.guard_cleanup_from_ctrl_c("job-7", warnings.append)
    try:
        handler = signal.getsignal(signal.SIGINT)
        assert handler is not before
        handler(signal.SIGINT, None)  # first extra Ctrl+C: keep cleaning up
        assert len(warnings) == 1 and "uv run elves cleanup --job job-7" in warnings[0]
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGINT, None)
    finally:
        restore()
    assert signal.getsignal(signal.SIGINT) is before


# ----------------------------------------------------------------------------- brain runner (bridge never came up)


def test_brain_that_never_calls_a_tool_fails_with_the_real_cause(tmp_path):
    from fakes import MemDisk

    from elves.brain_runner import BrainSpec, run_brain

    spec = BrainSpec(
        agent="elf-1",
        command=[sys.executable, "-c", "print('I would have done it')"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        retry_on_zero_tools=True,
    )
    result = run_brain(spec, MemDisk(), "job-1")
    assert result.retries == 1
    assert not result.ok
    assert "MCP bridge" in result.error


def test_proxy_and_ca_settings_reach_the_brains_but_credentials_do_not():
    from elves.brain_runner import clean_claude_env

    base = {
        "PATH": "/bin",
        "HTTPS_PROXY": "http://proxy.local:3128",
        "NODE_EXTRA_CA_CERTS": "/etc/ssl/corp.pem",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "ARCHIL_API_KEY": "key-secret-123456",
    }
    env = clean_claude_env(base)
    assert env["HTTPS_PROXY"] == "http://proxy.local:3128"
    assert env["NODE_EXTRA_CA_CERTS"] == "/etc/ssl/corp.pem"
    assert "ANTHROPIC_API_KEY" not in env and "ARCHIL_API_KEY" not in env


def test_missing_env_file_message_shows_where_elves_looked(tmp_path):
    from elves.config import Settings
    from elves.preflight import PreflightError, check_archil_key

    with pytest.raises(PreflightError) as caught:
        check_archil_key(Settings(), ".env")
    assert str((tmp_path / ".env").resolve()) in str(caught.value)
