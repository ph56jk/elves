"""Regression tests for the minimal brain-process environment (P0-3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from elves.brain_runner import build_claude_brain_cmd, clean_claude_env
from elves.config import load_settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import _build_task_spec

SECRET_ENV_VARS = (
    "ARCHIL_API_KEY",
    "GITHUB_TOKEN",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_AUTH_TOKEN",
)


def test_clean_claude_env_uses_minimal_allowlist_with_fake_base():
    base = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/test-home",
        "USER": "test-user",
        "LOGNAME": "test-user",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "xterm-256color",
        "SHELL": "/bin/sh",
        "TMPDIR": "/tmp/test-tmp",
        "XDG_CONFIG_HOME": "/tmp/xdg-config",
        "XDG_CACHE_HOME": "/tmp/xdg-cache",
        "CLAUDE_CONFIG_DIR": "/tmp/claude-config",
        "ELVES_DISK_ID": "dsk-test",
        "ARCHIL_API_KEY": "archil-secret",
        "GITHUB_TOKEN": "github-secret",
        "ANTHROPIC_API_KEY": "anthropic-secret",
        "CLAUDE_CODE_OAUTH_TOKEN": "claude-oauth-secret",
        "ANTHROPIC_AUTH_TOKEN": "anthropic-auth-secret",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "NPM_TOKEN": "npm-secret",
        "PYTHONPATH": "/tmp/injected-pythonpath",
        "NO_COLOR": "1",
    }

    env = clean_claude_env(base)

    assert env == {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/test-home",
        "USER": "test-user",
        "LOGNAME": "test-user",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "xterm-256color",
        "SHELL": "/bin/sh",
        "TMPDIR": "/tmp/test-tmp",
        "XDG_CONFIG_HOME": "/tmp/xdg-config",
        "XDG_CACHE_HOME": "/tmp/xdg-cache",
        "CLAUDE_CONFIG_DIR": "/tmp/claude-config",
        "ELVES_DISK_ID": "dsk-test",
    }
    for name in SECRET_ENV_VARS:
        assert name not in env
    for name in ("AWS_SECRET_ACCESS_KEY", "NPM_TOKEN", "PYTHONPATH", "NO_COLOR"):
        assert name not in env


def test_load_settings_reads_env_file_without_mutating_process_environment(tmp_path, monkeypatch):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID", "UNRELATED_SECRET"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / "test.env"
    env_file.write_text(
        "ARCHIL_API_KEY=file-archil-key\n"
        "ARCHIL_REGION=file-region\n"
        "ELVES_DISK_ID=dsk-file\n"
        "UNRELATED_SECRET=file-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARCHIL_REGION", "process-region")

    settings = load_settings(env_file)

    assert settings.archil_api_key == "file-archil-key"
    assert settings.archil_region == "process-region"
    assert settings.elves_disk_id == "dsk-file"
    assert "ARCHIL_API_KEY" not in os.environ
    assert "ELVES_DISK_ID" not in os.environ
    assert "UNRELATED_SECRET" not in os.environ


def _wave_specs(run, plan, task, *, mock, brain_dir, brain_timeout, env_file, brain_kind="claude"):
    """The specs run_job starts for wave 1: one _build_task_spec call per task, as _execute_task_waves makes them."""
    return [
        _build_task_spec(
            run, plan, t, task, slot=t.agent, branch=t.agent, brain_kind=brain_kind, attempt=1, mock=mock,
            brain_dir=brain_dir, brain_timeout=brain_timeout, env_file=env_file,
        )[0]
        for t in plan.tasks
    ]


@pytest.mark.parametrize("mock", [False, True])
def test_brain_specs_have_clean_env_and_pass_env_file_to_the_credential_consumer(tmp_path, monkeypatch, mock):
    env_file = tmp_path / "bridge.env"
    env_file.write_text("ARCHIL_API_KEY=file-archil-key\nELVES_DISK_ID=dsk-file\n", encoding="utf-8")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/tmp/test-home")
    monkeypatch.setenv("ARCHIL_API_KEY", "process-archil-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "process-github-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "process-anthropic-secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "process-oauth-secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "process-auth-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "process-aws-secret")

    run = SimpleNamespace(
        job_id="job-env-test",
        settings=SimpleNamespace(elves_model="sonnet", elves_elf_effort="medium"),
        elves={"elf-1": SimpleNamespace(id="sbx-1")},
    )
    specs = _wave_specs(
        run,
        build_mock_plan("Build a test app", 1),
        "Build a test app",
        mock=mock,
        brain_dir=str(tmp_path),
        brain_timeout=60,
        env_file=env_file,
    )

    assert len(specs) == 1
    env = specs[0].env
    assert env is not None
    for name in SECRET_ENV_VARS:
        assert name not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/tmp/test-home"

    if mock:
        args = specs[0].command
    else:
        config = json.loads((tmp_path / "mcp-elf-1.json").read_text(encoding="utf-8"))
        args = config["mcpServers"]["elves"]["args"]
        assert "process-archil-secret" not in json.dumps(config)
    assert Path(args[args.index("--env-file") + 1]).resolve() == env_file.resolve()


@pytest.mark.parametrize("brain_kind", ["claude", "codex"])
def test_wave_elves_keep_the_proxy_and_ca_variables_santa_keeps(tmp_path, monkeypatch, brain_kind):
    """Behind a proxy or TLS inspection, Santa planned but every wave elf failed to connect: the elves' adapters
    built their env with filter_env(), which dropped the network names clean_claude_env() keeps."""
    from elves.brain_runner import _KEEP_ENV_EXACT
    from elves.brains.base import NETWORK_ENV_NAMES

    network = {name: f"value-of-{name}" for name in NETWORK_ENV_NAMES}
    for name, value in network.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "process-anthropic-secret")
    run = SimpleNamespace(
        job_id="job-env-test",
        settings=SimpleNamespace(elves_model="sonnet", elves_elf_effort=None),
        elves={"elf-1": SimpleNamespace(id="sbx-1")},
    )
    monkeypatch.setattr("elves.brains.codex.resolve_cli_binary", lambda name: name, raising=False)
    [spec] = _wave_specs(
        run, build_mock_plan("x", 1), "x", mock=False, brain_dir=str(tmp_path), brain_timeout=60, env_file=None,
        brain_kind=brain_kind,
    )
    env = {key.upper() if os.name == "nt" else key: value for key, value in (spec.env or {}).items()}
    for name, value in network.items():
        assert env.get(name.upper() if os.name == "nt" else name) == (
            os.environ.get(name)
        ), f"{brain_kind} wave elf lost {name}"
    assert "ANTHROPIC_API_KEY" not in env
    assert set(NETWORK_ENV_NAMES) <= set(_KEEP_ENV_EXACT), "Santa's and the elves' allowlists must keep the same names"


def test_build_claude_brain_cmd_adds_effort_only_when_provided(tmp_path):
    config = tmp_path / "mcp.json"

    default_cmd = build_claude_brain_cmd("do it", config, "sonnet")
    effort_cmd = build_claude_brain_cmd("do it", config, "sonnet", effort="high")
    empty_effort_cmd = build_claude_brain_cmd("do it", config, "sonnet", effort="")

    assert "--effort" not in default_cmd
    assert effort_cmd[effort_cmd.index("--effort") + 1] == "high"
    assert "--effort" not in empty_effort_cmd
