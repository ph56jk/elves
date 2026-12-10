"""Offline security and isolation tests for the bridge, configuration, and report.

These tests use only in-memory or tmp_path fakes. They never call Archil, Claude, or the network.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from elves.archil_client import redact_secrets
from elves.brain_runner import build_claude_brain_cmd, clean_claude_env, write_mcp_config
from elves.bridge import BridgeCore, resolve_sandbox_path
from elves.config import Settings, update_env_disk_id
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, TaskSpec, WorkshopPlan
from elves.report import ReportData, render_report_html

from fakes import FakeResult, MemDisk

ANTHROPIC_TOKEN = "sk-ant-api03-abcdefgh12345"
ARCHIL_TOKEN = "key-0123456789abcdef"
BEARER_TOKEN = "Bearer abcdefghijklmnop"
GITHUB_PAT = "ghp_abcdefghijklmnopqrstuvwxyz"
GITHUB_SERVER_TOKEN = "ghs_abcdefghijklmnopqrstuvwxyz"
ALL_TOKENS = [ANTHROPIC_TOKEN, ARCHIL_TOKEN, BEARER_TOKEN, GITHUB_PAT, GITHUB_SERVER_TOKEN]


class RootedFiles:
    """Fake sandbox file transport rooted at one temporary directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.remote_reads: list[str] = []
        self.remote_writes: list[str] = []

    def _local(self, remote: str) -> Path:
        if not remote.startswith("/"):
            raise AssertionError(f"sandbox paths must be absolute, got {remote!r}")
        root = self.root.resolve()
        candidate = (self.root / remote.lstrip("/")).resolve()
        if candidate != root and root not in candidate.parents:
            raise AssertionError(f"fake sandbox path escapes its root: {remote!r}")
        return candidate

    def upload_file(self, local_path, remote_path, *, mode=None):
        self.remote_writes.append(remote_path)
        target = self._local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local_path).read_bytes())

    def download_file(self, remote_path, local_path):
        self.remote_reads.append(remote_path)
        source = self._local(remote_path)
        if not source.exists():
            raise FileNotFoundError(remote_path)
        Path(local_path).write_bytes(source.read_bytes())


class RootedSandbox:
    """Fake sandbox whose file API is rooted in tmp_path and whose exec calls are controllable."""

    def __init__(self, root: Path) -> None:
        self.files = RootedFiles(root)
        self.exec_calls: list[tuple[str, dict]] = []
        self.error: Exception | None = None

    def exec(self, command, **kwargs):
        self.exec_calls.append((command, kwargs))
        if self.error is not None:
            error = self.error
            self.error = None
            raise error
        if 'python3 -c "$ELVES_SCRIPT"' in command:
            env = dict(kwargs.get("env") or {})
            env["ELVES_PATH"] = str(self.files._local(env["ELVES_PATH"]))
            done = subprocess.run(
                [sys.executable, "-c", env["ELVES_SCRIPT"]],
                env=env,
                capture_output=True,
                text=True,
            )
            return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)
        return FakeResult(stdout="ok\n")


@pytest.fixture
def isolated_bridge(tmp_path, monkeypatch):
    """BridgeCore plus a host cwd deep enough that a mistaken relative write remains detectable."""
    host_cwd = tmp_path / "deep" / "nested" / "host-cwd"
    host_cwd.mkdir(parents=True)
    monkeypatch.chdir(host_cwd)
    sandbox_root = tmp_path / "sandbox-root"
    sandbox = RootedSandbox(sandbox_root)
    disk = MemDisk()
    core = BridgeCore(sandbox, disk, job_id="security-job", agent="elf-1", cwd="/work")
    return SimpleNamespace(core=core, sandbox=sandbox, disk=disk, root=sandbox_root, host_cwd=host_cwd, tmp=tmp_path)


# --------------------------------------------------------------------------- sandbox paths


def test_resolve_sandbox_path_rejects_nul_bytes():
    with pytest.raises(ValueError, match="NUL"):
        resolve_sandbox_path("/work", "bad\0path")
    with pytest.raises(ValueError, match="NUL"):
        resolve_sandbox_path("/work", "/etc/passwd\0extra")


def test_resolve_sandbox_path_normalizes_parent_segments():
    with pytest.raises(ValueError, match="outside"):
        resolve_sandbox_path("/work", "../../etc/x")
    assert resolve_sandbox_path("/work/deep", "../src/../generated.js") == "/work/generated.js"
    assert resolve_sandbox_path("/work", "a//b/./c") == "/work/a/b/c"


def test_resolve_sandbox_path_preserves_absolute_sandbox_paths():
    assert resolve_sandbox_path("/work", "/etc/passwd") == "/etc/passwd"
    assert resolve_sandbox_path("/work", "/work/../tmp/file") == "/tmp/file"


# --------------------------------------------------------------------------- Claude process isolation


def test_clean_claude_env_strips_anthropic_credentials_but_keeps_path():
    base = {
        "PATH": "/usr/bin:/bin",
        "ELVES_TEST_VALUE": "kept",
        "ANTHROPIC_API_KEY": ANTHROPIC_TOKEN,
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth-token-value",
        "ANTHROPIC_AUTH_TOKEN": "auth-token-value",
    }
    env = clean_claude_env(base)
    assert env == {"PATH": "/usr/bin:/bin", "ELVES_TEST_VALUE": "kept"}
    for variable in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        assert variable not in env
    assert base["ANTHROPIC_API_KEY"] == ANTHROPIC_TOKEN


def test_claude_brain_command_disables_local_tools_and_never_uses_bare(tmp_path):
    config = tmp_path / "mcp.json"
    cmd = build_claude_brain_cmd("repair the build", config, "sonnet")
    assert "--bare" not in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__elves__*"
    assert cmd[cmd.index("--mcp-config") + 1] == str(config)
    assert cmd[cmd.index("--model") + 1] == "sonnet"


# --------------------------------------------------------------------------- secret redaction


def test_redact_secrets_inside_json_shell_commands_and_tracebacks():
    all_values = {
        "anthropic": ANTHROPIC_TOKEN,
        "archil": ARCHIL_TOKEN,
        "bearer": BEARER_TOKEN,
        "github_pat": GITHUB_PAT,
        "github_server": GITHUB_SERVER_TOKEN,
    }
    text = "\n".join(
        [
            json.dumps(all_values),
            "curl "
            + " ".join(f"-H 'x-{name}: {value}'" for name, value in all_values.items())
            + " https://service.invalid",
            "Traceback (most recent call last):",
            "RuntimeError: " + " | ".join(all_values.values()),
        ]
    )
    redacted = redact_secrets(text)
    for token in ALL_TOKENS:
        assert token not in redacted
    expected_replacements = sum(text.count(token) for token in ALL_TOKENS)
    assert redacted.count("[REDACTED]") == expected_replacements
    assert '"anthropic"' in redacted
    assert "curl -H" in redacted and "Traceback" in redacted


def test_redact_secrets_leaves_normal_text_alone():
    normal = " ".join(
        [
            "monkey-abcdefgh",
            "apikey-abcdefgh",
            "key-short",
            "bearer of wayward bears",
            "sk-anteater",
            "ghz_abcdefghijklmnopqrstuvwxyz",
            "ordinary log output",
        ]
    )
    assert redact_secrets(normal) == normal


# --------------------------------------------------------------------------- bridge filesystem and audit isolation


def test_bridge_bash_is_sent_to_the_sandbox_not_executed_on_the_host(isolated_bridge):
    command = "printf compromised > host-was-here"
    result = isolated_bridge.core.bash(command)
    assert "exit_code: 0" in result
    assert isolated_bridge.sandbox.exec_calls[0][0] == command
    assert isolated_bridge.sandbox.exec_calls[0][1]["cwd"] == "/work"
    assert not (isolated_bridge.host_cwd / "host-was-here").exists()
    assert list(isolated_bridge.host_cwd.rglob("*")) == []


def test_bridge_file_tools_only_touch_the_fake_sandbox_root(isolated_bridge):
    decoy = isolated_bridge.tmp / "deep" / "etc" / "x"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("host contents", encoding="utf-8")

    blocked = isolated_bridge.core.write_file("../../etc/x", "blocked")
    assert blocked.startswith("ERROR:")
    assert decoy.read_text(encoding="utf-8") == "host contents"

    result = isolated_bridge.core.write_file("sub/../etc/x", "sandbox contents")
    assert "Wrote" in result
    sandbox_file = isolated_bridge.root / "work" / "etc" / "x"
    assert sandbox_file.read_text(encoding="utf-8") == "sandbox contents"
    assert decoy.read_text(encoding="utf-8") == "host contents"

    read = isolated_bridge.core.read_file("sub/../etc/x")
    assert "sandbox contents" in read
    assert "host contents" not in read

    edited = isolated_bridge.core.edit_file("sub/../etc/x", "sandbox", "edited")
    assert "1 replacement" in edited
    assert sandbox_file.read_text(encoding="utf-8") == "edited contents"
    assert decoy.read_text(encoding="utf-8") == "host contents"

    assert list(isolated_bridge.host_cwd.rglob("*")) == []
    assert {path for path in isolated_bridge.tmp.rglob("x")} == {decoy, sandbox_file}
    assert isolated_bridge.sandbox.files.remote_writes == ["/work/etc/x", "/work/etc/x"]
    # Reads go through the bridge's bounded read helper (run in the sandbox), not the unbounded download API.
    helper_reads = [
        kwargs["env"]["ELVES_PATH"]
        for _, kwargs in isolated_bridge.sandbox.exec_calls
        if "ELVES_LIMIT" in (kwargs.get("env") or {})
    ]
    assert helper_reads == ["/work/etc/x", "/work/etc/x"]
    assert isolated_bridge.sandbox.files.remote_reads == []


def test_bridge_audit_log_redacts_secret_commands_and_errors(isolated_bridge):
    ok = isolated_bridge.core.bash(f"echo {ARCHIL_TOKEN}")
    assert "exit_code: 0" in ok

    isolated_bridge.sandbox.error = RuntimeError(f"backend exploded with {ANTHROPIC_TOKEN}")
    failed = isolated_bridge.core.bash(f"printenv {GITHUB_PAT}")
    assert failed.startswith("ERROR: RuntimeError")

    raw = isolated_bridge.disk.store["jobs/security-job/logs/elf-1.jsonl"].decode("utf-8")
    for token in (ARCHIL_TOKEN, ANTHROPIC_TOKEN, GITHUB_PAT):
        assert token not in raw
    entries = [json.loads(line) for line in raw.splitlines()]
    assert len(entries) == 2
    assert entries[0]["args"]["command"] == "echo [REDACTED]"
    assert entries[1]["args"]["command"] == "printenv [REDACTED]"
    assert entries[1]["error"] == "RuntimeError: backend exploded with [REDACTED]"
    assert entries[0]["ok"] is True and entries[1]["ok"] is False


# --------------------------------------------------------------------------- local configuration secrets


def test_update_env_disk_id_preserves_bytes_mode_and_does_not_log_content(tmp_path, capsys, caplog):
    env_path = tmp_path / ".env"
    original = b"".join(
        [
            b"# keep BYTEWISE_CANARY and " + ANTHROPIC_TOKEN.encode() + b"\r\n",
            b"ARCHIL_API_KEY=" + ARCHIL_TOKEN.encode() + b"\r\n",
            b"QUOTED='spaces and " + GITHUB_PAT.encode() + b"'\r\n",
            b"ELVES_DISK_ID=old-disk\r\n",
            b"TRAILING=no-newline",
        ]
    )
    env_path.write_bytes(original)
    os.chmod(env_path, 0o600)

    capsys.readouterr()
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        update_env_disk_id(env_path, "new-disk")

    expected = original.replace(b"ELVES_DISK_ID=old-disk", b"ELVES_DISK_ID=new-disk")
    assert env_path.read_bytes() == expected
    if os.name != "nt":
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    assert not (tmp_path / ".env.tmp").exists()

    stdout, stderr = capsys.readouterr()
    emitted = stdout + stderr + "\n".join(record.getMessage() for record in caplog.records)
    for token in (ANTHROPIC_TOKEN, ARCHIL_TOKEN, GITHUB_PAT):
        assert token not in emitted
    assert "BYTEWISE_CANARY" not in emitted


def test_settings_repr_and_str_never_contain_the_api_key():
    settings = Settings(archil_api_key=ARCHIL_TOKEN)
    assert ARCHIL_TOKEN not in repr(settings)
    assert ARCHIL_TOKEN not in str(settings)
    assert "<set>" in repr(settings)


def test_mcp_config_carries_no_key_material(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_TOKEN)
    monkeypatch.setenv("ARCHIL_API_KEY", ARCHIL_TOKEN)
    env_file = tmp_path / ".env"
    env_file.write_text(f"ARCHIL_API_KEY={ARCHIL_TOKEN}\nANTHROPIC_API_KEY={ANTHROPIC_TOKEN}\n", encoding="utf-8")

    config_path = write_mcp_config(
        tmp_path,
        elves_bin="elves",
        job_id="security-job",
        agent="elf-1",
        sandbox_id="sbx-1",
        cwd="/work",
        env_file=str(env_file),
    )
    raw = config_path.read_text(encoding="utf-8")
    for token in (ANTHROPIC_TOKEN, ARCHIL_TOKEN):
        assert token not in raw

    config = json.loads(raw)
    server = config["mcpServers"]["elves"]
    assert server["command"] == "elves"
    assert server["args"] == [
        "bridge",
        "--job",
        "security-job",
        "--agent",
        "elf-1",
        "--sandbox",
        "sbx-1",
        "--cwd",
        "/work",
        "--env-file",
        str(env_file),
    ]


# --------------------------------------------------------------------------- report HTML escaping


def test_report_escapes_script_payloads_in_task_chat_board_tool_args_and_contract():
    payloads = {
        "task": "<script>evil-task</script>",
        "chat": "<script>evil-chat</script>",
        "board": "<script>evil-board</script>",
        "tool": "<script>evil-tool</script>",
        "contract": "<script>evil-contract</script>",
    }
    plan = WorkshopPlan(
        summary="security report test",
        contract="# Contract\n\n" + payloads["contract"],
        tasks=[TaskSpec(id="api", agent="elf-1", title="API", instructions="test", owns=["server.js"])],
    )
    data = ReportData(
        job_id="security-job",
        task=payloads["task"],
        meta=JobMetadata(
            job_id="security-job",
            task=payloads["task"],
            created_at="2026-12-10T00:00:00+00:00",
            status="done",
            app_url="javascript:evil-meta",
        ),
        plan=plan,
        summary={"status": "done", "tests_passed": True, "app_url": "javascript:evil-summary"},
        board=[BoardEntry(agent="elf-1", status="done", summary=payloads["board"])],
        chat=[ChatMessage(ts_ms=1_700_000_000_000, agent="elf-1", message=payloads["chat"], mentions=[])],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": payloads["tool"]}, duration_ms=7)
            ]
        },
    )

    html = render_report_html(data)
    assert "<script" not in html.lower()
    for name, payload in payloads.items():
        assert payload not in html
        assert f"&lt;script&gt;evil-{name}&lt;/script&gt;" in html
    assert 'href="javascript:' not in html
    assert '<a href=' not in html


def test_report_does_not_turn_javascript_urls_into_links():
    data = ReportData(
        job_id="security-job",
        task="link safety",
        meta=JobMetadata(job_id="security-job", task="link safety", created_at="now", app_url="javascript:evil"),
        summary={"app_url": "javascript:evil"},
    )
    html = render_report_html(data)
    assert 'href="javascript:' not in html
    assert '<a href="javascript:evil"' not in html
    assert "javascript:evil" in html


# --------------------------------------------------------------------------- containment for every path tool

ESCAPING_PATHS = ["..", "../secret.txt", "../../etc/passwd", "src/../../tmp/x", "./../work-evil/x"]
PATH_TOOLS = {
    "read_file": lambda core, path: core.read_file(path),
    "write_file": lambda core, path: core.write_file(path, "pwned"),
    "edit_file": lambda core, path: core.edit_file(path, "a", "b"),
    "list_files": lambda core, path: core.list_files(path),
    "grep": lambda core, path: core.grep("password", path),
}


@pytest.mark.parametrize("path", ESCAPING_PATHS)
@pytest.mark.parametrize("tool", list(PATH_TOOLS))
def test_every_path_tool_rejects_relative_escapes_before_touching_the_sandbox(isolated_bridge, tool, path):
    out = PATH_TOOLS[tool](isolated_bridge.core, path)

    assert out.startswith("ERROR:") and "outside the allowed working roots" in out
    assert isolated_bridge.sandbox.files.remote_reads == []
    assert isolated_bridge.sandbox.files.remote_writes == []
    assert isolated_bridge.sandbox.exec_calls == []  # not even a listing helper or symlink scan ran
    raw = isolated_bridge.disk.store["jobs/security-job/logs/elf-1.jsonl"].decode("utf-8")
    (entry,) = [json.loads(line) for line in raw.splitlines()]
    assert entry["tool"] == tool and entry["ok"] is False
