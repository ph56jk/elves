"""`elves hands`: one sandbox as the only hands of an interactive Claude Code session (offline, with fakes).

Nothing here calls Archil or Claude: the client, sandbox and disk are in-memory fakes and the Claude Code launcher
is a stand-in that inspects what it would have been given. The setup and snapshot shell scripts are also run for
real against local git (in a scratch HOME) so the bundle that `elves pull` imports is known to work.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from elves import hands
from elves.bridge import TOOL_NAMES, BridgeCore
from elves.cli import app
from elves.config import Settings
from elves.hands import (
    SETUP_SCRIPT,
    SNAPSHOT_BRANCH,
    SNAPSHOT_SCRIPT,
    HandsError,
    HandsOptions,
    HandsResult,
    build_hands_claude_cmd,
    display_command,
    env_file_gaps,
    exit_code_for,
    hands_env,
    hands_mcp_config,
    hands_system_prompt,
    launch_interactive,
    run_hands,
)
from elves.watch import fetch_watch_snapshot, render_watch_view
from elves.workshop import list_jobs, read_job_meta

from fakes import FakeResult, FakeSandbox, MemDisk

SECRET = "key-hands-secret-1234567890"
TOKEN_URL = "https://elf:ghp_abcdefghijklmnop123456@github.com/north/pole.git"


# ----------------------------------------------------------------------------- fakes


class HandsBox(FakeSandbox):
    """A sandbox that records every exec (with its env) and can fail setup, snapshot, expose or delete."""

    def __init__(self, client: "HandsClient", **kwargs) -> None:
        super().__init__()
        self.client = client
        self.kwargs = kwargs
        self.labels = kwargs.get("labels", {})
        self.calls: list[tuple[str, dict]] = []
        self.exposed: list[int] = []

    def exec(self, command, **kwargs):
        self.commands.append(command)
        env = kwargs.get("env") or {}
        self.calls.append((command, env))
        script = env.get("ELVES_SCRIPT")
        if script == SETUP_SCRIPT and self.client.fail_setup:
            return FakeResult(exit_code=128, stderr=f"fatal: could not read from {env.get('ELVES_REPO')}")
        if script == SNAPSHOT_SCRIPT:
            if self.client.fail_snapshot:
                return FakeResult(exit_code=3, stderr="/work is not a git repository")
            return FakeResult(stdout="0123456789abcdef0123456789abcdef01234567\n")
        return FakeResult(stdout="ok\n")

    def expose_port(self, port):
        if self.client.fail_expose:
            raise RuntimeError("expose refused")
        self.exposed.append(port)
        return f"{port}-{self.id}.sandbox.example"

    def delete(self):
        if self.client.fail_delete:
            raise RuntimeError("permission denied")
        self.deleted = True

    def scripts(self, script: str) -> list[dict]:
        return [env for _, env in self.calls if env.get("ELVES_SCRIPT") == script]


class HandsClient:
    """``client.sandboxes.create`` plus the ``created`` list that cleanup_job_sandboxes falls back to."""

    def __init__(self, **failures) -> None:
        self.created: list[HandsBox] = []
        self.fail_setup = failures.get("fail_setup", False)
        self.fail_snapshot = failures.get("fail_snapshot", False)
        self.fail_expose = failures.get("fail_expose", False)
        self.fail_delete = failures.get("fail_delete", False)
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = HandsBox(outer, **kwargs)
                outer.created.append(box)
                return box

        self.sandboxes = _Boxes()


class FakeClaude:
    """Stands in for the interactive `claude` process and checks what it was given while the sandbox is live."""

    def __init__(self, client: HandsClient, disk: MemDisk, *, exit_code: int = 0, raises: BaseException | None = None,
                 use_bridge: bool = True) -> None:
        self.client, self.disk = client, disk
        self.exit_code, self.raises, self.use_bridge = exit_code, raises, use_bridge
        self.calls: list[dict] = []

    def __call__(self, command, *, cwd, env):
        config_path = Path(command[command.index("--mcp-config") + 1])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        args = config["mcpServers"]["elves"]["args"]
        child_env = Path(args[args.index("--env-file") + 1])
        box = self.client.created[-1]
        job = box.labels["job"]
        seen = {
            "command": list(command),
            "cwd": cwd,
            "env": dict(env),
            "config": config,
            "config_path": config_path,
            "child_env_path": child_env,
            "child_env_text": child_env.read_text(encoding="utf-8"),
            "cwd_entries": sorted(os.listdir(cwd)),
            "deleted_during_session": box.deleted,
            "meta_status": read_job_meta(self.disk, job).status,
        }
        self.calls.append(seen)
        if self.use_bridge:  # one tool call, exactly as the bridge Claude starts would make it
            core = BridgeCore(box, self.disk, job_id=job, agent="hands", cwd="/work", team=["hands"])
            core.board_update("working", "running the tests")
            core.bash("npm test")
        if self.raises is not None:
            raise self.raises
        return self.exit_code


def _settings() -> Settings:
    return Settings(archil_api_key=SECRET, elves_disk_id="disk-hands")


def _env_file(tmp_path: Path, *, key: str | None = SECRET) -> Path:
    path = tmp_path / ".env"
    lines = ["ARCHIL_REGION=aws-us-east-1", "ELVES_DISK_ID=disk-hands"]
    if key:
        lines.insert(0, f"ARCHIL_API_KEY={key}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _consoles() -> tuple[Console, Console, io.StringIO, io.StringIO]:
    out_buf, err_buf = io.StringIO(), io.StringIO()
    return Console(file=out_buf, width=400), Console(file=err_buf, width=400), out_buf, err_buf


def _run(tmp_path, options=None, *, client=None, disk=None, launcher=None, waiter=None, interactive=True,
         claude_login=lambda: "claude.ai", env_key: str | None = SECRET):
    client = client or HandsClient()
    disk = disk or MemDisk()
    out, err, out_buf, err_buf = _consoles()
    launcher = launcher if launcher is not None else FakeClaude(client, disk)
    result = run_hands(
        _settings(),
        options or HandsOptions(),
        env_file=_env_file(tmp_path, key=env_key),
        interactive=interactive,
        out=out,
        err=err,
        client=client,
        disk=disk,
        launcher=launcher,
        waiter=waiter,
        claude_login=claude_login,
        elves_bin="/venv/bin/elves",
    )
    return result, client, disk, launcher, out_buf.getvalue(), err_buf.getvalue()


def _disk_text(disk: MemDisk) -> str:
    return "\n".join(value.decode("utf-8", "replace") for value in disk.store.values())


# ----------------------------------------------------------------------------- command line and config


def test_claude_command_has_no_local_tools_and_only_the_elves_bridge():
    cmd = build_hands_claude_cmd("/tmp/mcp-hands.json", system_prompt="brief", prompt="build a sleigh tracker", model="opus")
    assert cmd[:2] == ["claude", "build a sleigh tracker"]  # the operand comes before the multi-value options
    assert cmd[cmd.index("--tools") + 1] == ""  # every built-in tool removed: no Bash, Read, Edit, Write, WebFetch
    assert cmd[cmd.index("--mcp-config") + 1] == "/tmp/mcp-hands.json"
    assert "--strict-mcp-config" in cmd  # user, project and plugin MCP servers are ignored
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__elves__*"
    assert cmd[cmd.index("--append-system-prompt") + 1] == "brief"
    assert cmd[cmd.index("--model") + 1] == "opus"
    for flag in ("-p", "--print", "--bare", "--dangerously-skip-permissions", "--permission-mode"):
        assert flag not in cmd
    plain = build_hands_claude_cmd("/tmp/c.json", system_prompt="brief")
    assert plain[1] == "--tools" and "--model" not in plain
    assert "<safe-hands brief>" in display_command(plain) and "brief'" not in display_command(plain)


def test_mcp_config_starts_the_real_bridge_command_and_holds_no_secret():
    config = hands_mcp_config("/venv/bin/elves", job_id="20261210-0900Z-hands", sandbox_id="sbx-9", env_file="/home/u/.env")
    server = config["mcpServers"]["elves"]
    assert server["command"] == "/venv/bin/elves"
    assert server["args"] == [
        "bridge", "--job", "20261210-0900Z-hands", "--agent", "hands", "--sandbox", "sbx-9",
        "--cwd", "/work", "--env-file", "/home/u/.env", "--team", "hands",
    ]
    assert "key-" not in json.dumps(config) and "env" not in server  # no credential is ever written into the JSON
    bridge = typer.main.get_command(app).commands["bridge"]
    ctx = bridge.make_context("bridge", list(server["args"][1:]))  # `elves bridge` accepts exactly these options
    assert ctx.params["agent"] == "hands" and ctx.params["sandbox"] == "sbx-9" and ctx.params["team"] == "hands"


def test_claude_environment_drops_every_secret_but_keeps_the_terminal_working():
    base = {
        "PATH": "/usr/bin", "HOME": "/home/u", "TERM": "xterm-256color", "COLORTERM": "truecolor",
        "TERM_PROGRAM": "iTerm.app", "LANG": "en_US.UTF-8", "CLAUDE_CONFIG_DIR": "/home/u/.claude",
        "HTTPS_PROXY": "http://proxy:3128", "ELVES_DISK_ID": "disk-1",
        "ARCHIL_API_KEY": SECRET, "ANTHROPIC_API_KEY": "sk-ant-zzzzzzzzzz", "OPENAI_API_KEY": "sk-x",
        "GITHUB_TOKEN": "ghp_xxxxxxxxxx", "AWS_SECRET_ACCESS_KEY": "x", "ELVES_SECRET": "x", "SSH_AUTH_SOCK": "/tmp/a",
    }
    env = hands_env(base)
    for kept in ("PATH", "HOME", "TERM", "COLORTERM", "TERM_PROGRAM", "LANG", "CLAUDE_CONFIG_DIR", "HTTPS_PROXY", "ELVES_DISK_ID"):
        assert env[kept] == base[kept]
    for dropped in ("ARCHIL_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY",
                    "ELVES_SECRET", "SSH_AUTH_SOCK"):
        assert dropped not in env


def test_system_prompt_tells_the_model_where_its_hands_are():
    text = hands_system_prompt(job_id="j1", ttl_minutes=45, repo_url=TOKEN_URL, app_url="https://3000-x.example", port=3000)
    assert "no local tools" in text and "mcp__elves__" in text
    assert all(tool in text for tool in TOOL_NAMES)
    assert "/work" in text and "https://[REDACTED]@github.com/north/pole.git" in text and "ghp_" not in text
    assert "0.0.0.0:3000" in text and "https://3000-x.example" in text
    assert "45 minutes" in text and SNAPSHOT_BRANCH in text and "elves pull j1" in text and "elves watch j1" in text
    plain = hands_system_prompt(job_id="j2", ttl_minutes=10, snapshot=False, keep=True)
    assert "No sandbox port is public" in plain and "fresh git repository" in plain
    assert "elves pull" not in plain and "stays up after the session" in plain


# ----------------------------------------------------------------------------- the interactive session


def test_interactive_session_creates_one_labelled_sandbox_and_deletes_it_on_exit(tmp_path):
    result, client, disk, claude, out, err = _run(tmp_path, HandsOptions(prompt="make a wish list", ttl_minutes=45))

    assert len(client.created) == 1
    box = client.created[0]
    job = result.job_id
    assert re.fullmatch(r"\d{8}-\d{4}Z-hands", job)
    labels = box.kwargs["labels"]
    assert labels["app"] == "elves" and labels["job"] == job and labels["agent"] == "hands" and labels["mode"] == "hands"
    assert re.fullmatch(r"[0-9a-f]{8}", labels["run"])
    assert box.kwargs["max_ttl_seconds"] == 45 * 60 and box.kwargs["on_timeout"] == "delete"
    (mount,) = box.kwargs["mounts"]
    assert mount.path == "/workshop" and mount.subdirectory == f"jobs/{job}"  # only this session's folder
    assert box.kwargs["name"] == f"elves-{job.lower()}"

    (call,) = claude.calls
    assert call["command"][1] == "make a wish list"
    assert call["deleted_during_session"] is False and call["meta_status"] == "running"
    assert call["cwd_entries"] == []  # empty directory: no project settings, hooks, CLAUDE.md or .mcp.json
    assert call["config"]["mcpServers"]["elves"]["args"][1:9] == [
        "--job", job, "--agent", "hands", "--sandbox", box.id, "--cwd", "/work",
    ]
    assert SECRET in call["child_env_text"]  # the bridge's private env file, never the brain's environment
    assert "ARCHIL_API_KEY" not in call["env"] and SECRET not in json.dumps(call["env"])
    assert SECRET not in json.dumps(call["config"]) and SECRET not in " ".join(call["command"])

    assert result.status == "done" and result.exit_code == 0 and exit_code_for(result) == 0
    assert result.deleted and box.deleted and box.stopped and not result.leftover_sandboxes
    assert not call["config_path"].exists() and not call["child_env_path"].exists()  # temp files removed
    assert result.snapshot_commit == "0123456789abcdef0123456789abcdef01234567"
    assert result.bundle_key == f"jobs/{job}/result/repo.bundle"
    (snapshot_env,) = box.scripts(SNAPSHOT_SCRIPT)
    assert snapshot_env["ELVES_BUNDLE"] == "/workshop/result/repo.bundle" and snapshot_env["ELVES_BRANCH"] == SNAPSHOT_BRANCH

    meta = read_job_meta(disk, job)
    assert meta.mode == "hands" and meta.status == "done" and meta.team == {"hands": "claude"}
    assert meta.sandboxes[0].sandbox_id == box.id and meta.sandboxes[0].ended_ms is not None
    assert "elves hands" in disk.get_object(f"jobs/{job}/task.md").decode()
    board = json.loads(disk.get_object(f"jobs/{job}/board/hands.json"))
    assert board["status"] == "done" and "deleted" in board["summary"]
    audit = disk.get_object(f"jobs/{job}/logs/hands.jsonl").decode()
    assert '"tool": "bash"' in audit and "npm test" in box.commands  # the tool ran in the sandbox

    assert f"elves watch {job}" in out and f"elves pull {job}" in out and f"Deleted sandbox {box.id}" in out
    assert "--tools ''" in out and "--strict-mcp-config" in out and "mcp__elves__*" in out
    assert "Archil compute estimate" in out
    assert SECRET not in out + err and SECRET not in _disk_text(disk)


def test_a_hands_session_shows_up_in_jobs_and_watch(tmp_path):
    result, _, disk, *_ = _run(tmp_path)
    (job,) = list_jobs(disk)
    assert job.job_id == result.job_id and job.mode == "hands"
    buffer = io.StringIO()
    Console(file=buffer, width=200).print(render_watch_view(fetch_watch_snapshot(disk, result.job_id)))
    frame = buffer.getvalue()
    assert "mode=hands" in frame and "hands [claude]" in frame and "npm test" in frame


def test_claude_exit_code_is_passed_through(tmp_path):
    client, disk = HandsClient(), MemDisk()
    result, *_ = _run(tmp_path, client=client, disk=disk, launcher=FakeClaude(client, disk, exit_code=3))
    assert result.status == "done" and exit_code_for(result) == 3 and client.created[0].deleted


def test_repo_is_cloned_in_the_sandbox_with_credentials_kept_out_of_prompts_and_disk(tmp_path):
    result, client, disk, claude, out, err = _run(tmp_path, HandsOptions(repo_url=TOKEN_URL))
    (setup,) = client.created[0].scripts(SETUP_SCRIPT)
    assert setup["ELVES_REPO"] == TOKEN_URL  # git needs the real URL, inside the sandbox only
    assert setup["ELVES_REPO_PUBLIC"] == "https://[REDACTED]@github.com/north/pole.git"
    assert setup["ELVES_WORK"] == "/work" and setup["ELVES_MOUNT"] == "/workshop"
    prompt = claude.calls[0]["command"][claude.calls[0]["command"].index("--append-system-prompt") + 1]
    assert "[REDACTED]@github.com/north/pole.git" in prompt
    for text in (prompt, out, err, _disk_text(disk)):
        assert "ghp_abcdefghijklmnop123456" not in text


def test_port_is_exposed_and_handed_to_the_model(tmp_path):
    result, client, disk, claude, out, _ = _run(tmp_path, HandsOptions(port=3000))
    box = client.created[0]
    assert box.exposed == [3000] and result.app_url == f"https://3000-{box.id}.sandbox.example"
    prompt = claude.calls[0]["command"][claude.calls[0]["command"].index("--append-system-prompt") + 1]
    assert result.app_url in prompt and "0.0.0.0:3000" in prompt
    assert read_job_meta(disk, result.job_id).app_url == result.app_url and result.app_url in out


def test_a_port_that_cannot_be_exposed_is_a_warning_not_a_failure(tmp_path):
    result, client, *_rest, out, _ = _run(tmp_path, HandsOptions(port=3000), client=HandsClient(fail_expose=True))
    assert result.status == "done" and result.app_url is None and "Could not expose port 3000" in out


def test_keep_leaves_the_sandbox_up_until_its_ttl(tmp_path):
    result, client, disk, _, out, _ = _run(tmp_path, HandsOptions(keep=True))
    assert result.kept and not result.deleted and not client.created[0].deleted
    assert result.bundle_key is not None  # the code is still saved at exit
    assert f"elves cleanup --job {result.job_id}" in out and exit_code_for(result) == 0
    assert read_job_meta(disk, result.job_id).sandboxes[0].ended_ms is None


def test_no_snapshot_skips_the_bundle(tmp_path):
    result, client, *_ = _run(tmp_path, HandsOptions(snapshot=False))
    assert result.bundle_key is None and client.created[0].scripts(SNAPSHOT_SCRIPT) == [] and result.deleted


def test_ctrl_c_or_sigterm_during_the_session_still_cleans_up(tmp_path):
    client, disk = HandsClient(), MemDisk()
    claude = FakeClaude(client, disk, raises=KeyboardInterrupt())
    result, *_rest, out, _ = _run(tmp_path, client=client, disk=disk, launcher=claude)
    assert result.status == "cancelled" and exit_code_for(result) == 130
    assert client.created[0].deleted and not claude.calls[0]["config_path"].exists()
    assert read_job_meta(disk, result.job_id).status == "cancelled" and "Interrupted; cleaning up." in out


def test_a_failed_clone_deletes_the_sandbox_and_explains_without_the_token(tmp_path):
    client, disk = HandsClient(fail_setup=True), MemDisk()
    claude = FakeClaude(client, disk)
    with pytest.raises(HandsError) as caught:
        _run(tmp_path, HandsOptions(repo_url=TOKEN_URL), client=client, disk=disk, launcher=claude)
    message = f"{caught.value} {caught.value.hint}"
    assert "Could not clone" in message and "HTTPS URL" in message and "ghp_abcdefghijklmnop123456" not in message
    assert claude.calls == [] and client.created[0].deleted
    meta = read_job_meta(disk, client.created[0].labels["job"])
    assert meta.status == "failed" and client.created[0].scripts(SNAPSHOT_SCRIPT) == []


def test_a_failed_snapshot_is_a_warning_and_the_sandbox_is_still_deleted(tmp_path):
    result, client, *_rest, out, _ = _run(tmp_path, client=HandsClient(fail_snapshot=True))
    assert result.deleted and result.bundle_key is None and "Could not save a snapshot" in out


def test_a_sandbox_that_cannot_be_deleted_is_reported_with_the_cleanup_command(tmp_path):
    result, client, *_rest, out, _ = _run(tmp_path, client=HandsClient(fail_delete=True))
    box = client.created[0]
    assert not result.deleted and result.leftover_sandboxes == [box.id] and exit_code_for(result) == 1
    assert f"elves cleanup --job {result.job_id}" in out


# ----------------------------------------------------------------------------- --print-config


def test_print_config_prints_pure_json_and_holds_the_sandbox_until_released(tmp_path):
    waited: list[int] = []
    client, disk = HandsClient(), MemDisk()

    def waiter(ttl_seconds):
        waited.append(ttl_seconds)
        assert not client.created[0].deleted  # the sandbox is live while the other client uses it
        raise KeyboardInterrupt  # Ctrl+C is the normal way out of this mode

    result, _, _, _, out, err = _run(
        tmp_path, HandsOptions(print_config=True, ttl_minutes=30), client=client, disk=disk,
        launcher=lambda *a, **k: pytest.fail("Claude Code must not start with --print-config"), waiter=waiter,
    )
    config = json.loads(out)  # stdout is only the JSON, so `elves hands --print-config > mcp.json` works
    args = config["mcpServers"]["elves"]["args"]
    assert config["mcpServers"]["elves"]["command"] == "/venv/bin/elves"
    assert args[args.index("--env-file") + 1] == str((tmp_path / ".env").resolve())
    assert args[args.index("--sandbox") + 1] == client.created[0].id and result.config == config
    assert waited == [30 * 60]
    assert "--strict-mcp-config" in err and "Press Enter or Ctrl+C" in err and "built-in tools" in err
    assert result.status == "done" and result.deleted and result.bundle_key and exit_code_for(result) == 0
    assert read_job_meta(disk, result.job_id).team == {"hands": "mcp client"}
    assert SECRET not in out + err


def test_print_config_with_keep_returns_at_once_and_leaves_the_sandbox(tmp_path):
    result, client, disk, _, out, err = _run(
        tmp_path, HandsOptions(print_config=True, keep=True),
        waiter=lambda ttl: pytest.fail("--keep must not wait"),
    )
    assert json.loads(out)["mcpServers"]["elves"]["args"][2] == result.job_id
    assert result.kept and not client.created[0].deleted and result.bundle_key is None
    assert read_job_meta(disk, result.job_id).status == "running"  # the client is still working
    assert f"elves cleanup --job {result.job_id}" in err


def test_print_config_refuses_settings_the_env_file_does_not_have_before_any_sandbox(tmp_path):
    client, disk = HandsClient(), MemDisk()
    with pytest.raises(HandsError) as caught:
        _run(tmp_path, HandsOptions(print_config=True), client=client, disk=disk, env_key=None)
    assert "ARCHIL_API_KEY" in str(caught.value) and SECRET not in str(caught.value)
    assert client.created == [] and disk.store == {}
    settings = _settings()
    assert env_file_gaps(settings, _env_file(tmp_path)) == []
    assert env_file_gaps(settings, _env_file(tmp_path, key="key-other-0000000000")) == ["ARCHIL_API_KEY"]
    assert env_file_gaps(settings.model_copy(update={"archil_region": "aws-eu-west-1"}), _env_file(tmp_path)) == [
        "ARCHIL_REGION"
    ]


# ----------------------------------------------------------------------------- refusals before any sandbox


@pytest.mark.parametrize(
    "options, needle",
    [
        (HandsOptions(ttl_minutes=0), "--ttl must be between 1 and 1440"),
        (HandsOptions(ttl_minutes=1441), "--ttl must be between 1 and 1440"),
        (HandsOptions(port=0), "--port must be between 1 and 65535"),
        (HandsOptions(port=70000), "--port must be between 1 and 65535"),
        (HandsOptions(repo_url="  "), "--repo must not be empty"),
        (HandsOptions(prompt="   "), "PROMPT must not be empty"),
        (HandsOptions(prompt="--dangerously-skip-permissions"), "must not start with '-'"),
        (HandsOptions(print_config=True, prompt="hi"), "cannot be combined with --print-config"),
        (HandsOptions(print_config=True, model="opus"), "your MCP client chooses its own model"),
    ],
)
def test_bad_options_fail_before_any_sandbox_exists(tmp_path, options, needle):
    client, disk = HandsClient(), MemDisk()
    with pytest.raises(HandsError, match=re.escape(needle)):
        _run(tmp_path, options, client=client, disk=disk)
    assert client.created == [] and disk.store == {}


def test_interactive_mode_needs_a_terminal(tmp_path):
    client, disk = HandsClient(), MemDisk()
    with pytest.raises(HandsError) as caught:
        _run(tmp_path, client=client, disk=disk, interactive=False)
    assert "needs a terminal" in str(caught.value) and "--print-config" in caught.value.hint
    assert client.created == [] and disk.store == {}


@pytest.mark.parametrize("method", [None, "api_key", "oauth_token"])
def test_interactive_mode_needs_a_claude_ai_login(tmp_path, method):
    client, disk = HandsClient(), MemDisk()
    with pytest.raises(HandsError) as caught:
        _run(tmp_path, client=client, disk=disk, claude_login=lambda: method)
    assert "claude.ai" in str(caught.value) and "--print-config" in caught.value.hint
    assert client.created == [] and disk.store == {}


def test_missing_archil_key_fails_before_any_sandbox_exists(tmp_path):
    client, disk = HandsClient(), MemDisk()
    out, err, *_ = _consoles()
    with pytest.raises(Exception, match="ARCHIL_API_KEY"):
        run_hands(Settings(elves_disk_id="d"), HandsOptions(), env_file=tmp_path / "missing.env", interactive=True,
                  out=out, err=err, client=client, disk=disk, launcher=lambda *a, **k: 0,
                  claude_login=lambda: "claude.ai", elves_bin="elves")
    assert client.created == []


# ----------------------------------------------------------------------------- process handling and the CLI


def test_launch_interactive_returns_the_child_exit_code_and_restores_ctrl_c():
    before = signal.getsignal(signal.SIGINT)
    code = launch_interactive([sys.executable, "-c", "import sys; sys.exit(3)"], cwd=os.getcwd(), env=dict(os.environ))
    assert code == 3 and signal.getsignal(signal.SIGINT) is before


def test_an_interrupted_create_is_found_by_its_run_label_and_deleted(tmp_path):
    client, disk = HandsClient(), MemDisk()
    real_create = client.sandboxes.create

    def create_then_interrupt(**kwargs):
        real_create(**kwargs)  # Archil made the sandbox, but Ctrl+C arrived before the call returned
        raise KeyboardInterrupt

    client.sandboxes.create = create_then_interrupt
    result, *_rest, out, _ = _run(tmp_path, client=client, disk=disk)
    (orphan,) = client.created
    assert result.status == "cancelled" and result.sandbox_id is None
    assert orphan.deleted and result.leftover_sandboxes == [] and exit_code_for(result) == 130
    assert read_job_meta(disk, result.job_id).status == "cancelled"


def test_exit_codes():
    assert exit_code_for(HandsResult(job_id="j", status="done", sandbox_id="s", deleted=True, exit_code=0)) == 0
    assert exit_code_for(HandsResult(job_id="j", status="done", sandbox_id="s", deleted=True, exit_code=2)) == 2
    assert exit_code_for(HandsResult(job_id="j", status="cancelled", sandbox_id="s", deleted=True)) == 130
    assert exit_code_for(HandsResult(job_id="j", status="done", sandbox_id="s", deleted=False)) == 1
    assert exit_code_for(HandsResult(job_id="j", status="kept", sandbox_id="s", kept=True)) == 0


def test_cli_registers_hands_and_reports_bad_options_without_a_traceback(tmp_path):
    runner = CliRunner()
    result = runner.invoke(app, ["hands", "--ttl", "0", "--env-file", str(_env_file(tmp_path))])
    assert result.exit_code == 1 and "--ttl must be between 1 and 1440" in result.output
    assert "Traceback" not in result.output
    assert "hands" in typer.main.get_command(app).commands


def test_cli_passes_the_session_exit_code_through(tmp_path, monkeypatch):
    seen = {}

    def fake_run_hands(settings, options, **kwargs):
        seen["options"] = options
        return HandsResult(job_id="j", status="done", sandbox_id="s", deleted=True, exit_code=4)

    monkeypatch.setattr(hands, "run_hands", fake_run_hands)
    result = CliRunner().invoke(
        app, ["hands", "fix the tests", "--repo", "https://example.com/r.git", "--port", "8000", "--ttl", "15",
              "--model", "sonnet", "--keep", "--no-snapshot", "--env-file", str(_env_file(tmp_path))],
    )
    assert result.exit_code == 4
    assert seen["options"] == HandsOptions(
        prompt="fix the tests", repo_url="https://example.com/r.git", port=8000, ttl_minutes=15, model="sonnet",
        keep=True, snapshot=False,
    )


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_bridge_env_file_is_private(tmp_path):
    client, disk = HandsClient(), MemDisk()
    modes = []

    def launcher(command, *, cwd, env):
        config = json.loads(Path(command[command.index("--mcp-config") + 1]).read_text())
        args = config["mcpServers"]["elves"]["args"]
        child_env = Path(args[args.index("--env-file") + 1])
        modes.append((child_env.stat().st_mode & 0o777, child_env.parent.stat().st_mode & 0o777))
        return 0

    _run(tmp_path, client=client, disk=disk, launcher=launcher)
    assert modes == [(0o600, 0o700)]


# ----------------------------------------------------------------------------- the shell scripts, for real


def _git_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_GLOBAL=str(home / ".gitconfig"), GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


def _sh(script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True, timeout=120)


def _git(*args: str, cwd: Path, env: dict[str, str]) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


needs_git_sh = pytest.mark.skipif(not (shutil.which("git") and shutil.which("sh")), reason="needs git and sh")


@needs_git_sh
def test_setup_and_snapshot_scripts_produce_a_bundle_elves_pull_can_clone(tmp_path):
    work, mount = tmp_path / "work", tmp_path / "workshop"
    env = _git_env(tmp_path, ELVES_WORK=work.as_posix(), ELVES_MOUNT=mount.as_posix(), ELVES_REPO="", ELVES_REPO_PUBLIC="")
    setup = _sh(SETUP_SCRIPT, env)
    assert setup.returncode == 0, setup.stderr
    assert (mount / "result").is_dir() and _git("log", "--format=%s", cwd=work, env=env) == "elves hands: empty start"

    # The agent commits one file and leaves another uncommitted and untracked, plus an ignored one.
    (work / ".gitignore").write_text("node_modules/\n")
    (work / "app.js").write_text("module.exports = 1;\n")
    _git("add", "-A", cwd=work, env=env)
    _git("commit", "-q", "-m", "feat: app", cwd=work, env=env)
    (work / "wip.js").write_text("// half done\n")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "big.js").write_text("x\n")
    status_before = _git("status", "--porcelain", cwd=work, env=env)

    bundle = mount / "result" / "repo.bundle"
    snap_env = {**env, "ELVES_BRANCH": SNAPSHOT_BRANCH, "ELVES_BUNDLE": bundle.as_posix()}
    snap = _sh(SNAPSHOT_SCRIPT, snap_env)
    assert snap.returncode == 0, snap.stderr
    commit = snap.stdout.split()[-1]
    assert re.fullmatch(r"[0-9a-f]{40}", commit) and bundle.is_file()
    # The checked-out branch, its history and the index are untouched: the snapshot lives on its own branch.
    assert _git("status", "--porcelain", cwd=work, env=env) == status_before
    assert _git("log", "-1", "--format=%s", "main", cwd=work, env=env) == "feat: app"
    assert _git("rev-parse", SNAPSHOT_BRANCH, cwd=work, env=env) == commit

    clone = tmp_path / "pulled"
    _git("clone", "-q", bundle.as_posix(), clone.as_posix(), cwd=tmp_path, env=env)
    files = _git("ls-tree", "-r", "--name-only", f"origin/{SNAPSHOT_BRANCH}", cwd=clone, env=env).split()
    assert files == [".gitignore", "app.js", "wip.js"]  # uncommitted work saved, ignored files left out
    assert _git("log", "-1", "--format=%s", f"origin/{SNAPSHOT_BRANCH}", cwd=clone, env=env).startswith(
        "elves hands: snapshot"
    )
    assert _git("log", "-1", "--format=%s", "HEAD", cwd=clone, env=env) == "feat: app"  # a normal checkout of main


@needs_git_sh
def test_setup_script_clones_a_repo_and_rewrites_the_stored_remote(tmp_path):
    source = tmp_path / "source"
    env = _git_env(tmp_path)
    source.mkdir()
    _git("init", "-q", "-b", "main", cwd=source, env=env)
    (source / "README.md").write_text("# North Pole\n")
    _git("add", "-A", cwd=source, env=env)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=source, env=env)

    work, mount = tmp_path / "work", tmp_path / "workshop"
    env.update(ELVES_WORK=work.as_posix(), ELVES_MOUNT=mount.as_posix(), ELVES_REPO=source.as_posix(),
               ELVES_REPO_PUBLIC="https://[REDACTED]@example.invalid/north/pole.git")
    done = _sh(SETUP_SCRIPT, env)
    assert done.returncode == 0, done.stderr
    assert (work / "README.md").read_text() == "# North Pole\n"
    assert _git("remote", "get-url", "origin", cwd=work, env=env) == "https://[REDACTED]@example.invalid/north/pole.git"

    missing = _sh(SETUP_SCRIPT, {**env, "ELVES_WORK": (tmp_path / "w2").as_posix(), "ELVES_REPO": (tmp_path / "nope").as_posix()})
    assert missing.returncode != 0


@needs_git_sh
def test_snapshot_script_refuses_a_workdir_that_is_not_a_repository(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    env = _git_env(tmp_path, ELVES_WORK=plain.as_posix(), ELVES_BRANCH=SNAPSHOT_BRANCH,
                   ELVES_BUNDLE=(tmp_path / "b.bundle").as_posix(), GIT_CEILING_DIRECTORIES=tmp_path.as_posix())
    done = _sh(SNAPSHOT_SCRIPT, env)
    assert done.returncode == 3 and "not a git repository" in done.stderr
