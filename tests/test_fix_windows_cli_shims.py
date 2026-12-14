"""Windows: a brain's command line must never be carried through cmd.exe by an npm/pnpm/yarn ``.cmd`` shim.

npm installs ``claude.cmd`` and ``codex.cmd``. Windows starts a batch file through cmd.exe, which ends the command at
the first line break (dropping every later argument), expands %NAME% and treats & | < > as operators. A multi-line
``-p`` prompt therefore reached Claude as its first line only, without ``--tools ""`` or ``--strict-mcp-config``,
and a bare ``claude`` (the Claude adapter, the QA elf, ``check_auth``) was not found at all, because CreateProcess
only tries ``.exe``.

The ``real_cmd`` tests run the real cmd.exe and Node.js, so they only run on Windows with Node.js installed. They
point PATH at a temporary directory, so no real ``claude`` can ever be started.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path, PosixPath
from types import SimpleNamespace

import pytest

import elves.brains.base as base
from elves import hands, orchestrator, santa
from elves.brain_runner import BrainSpec, build_claude_brain_cmd, run_brain, run_brains_parallel
from elves.brains.base import UnsafeBatchArgumentError, spawn_argv
from elves.brains.claude import ClaudeAdapter
from elves.config import Settings
from elves.hands import build_hands_claude_cmd, launch_interactive

from fakes import MemDisk

PROMPT = 'Line one of the brief\nline two: 100% done, see %PATH% & "quoted" text\nline three'
SCHEMA = '{"type": "object", "description": "a & b > c"}'

NPM_NODE_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\fakecli\cli.js" %*
"""

NPM_EXE_SHIM = r"""@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0
"%dp0%\node_modules\@anthropic-ai\claude-code\bin\claude.exe"   %*
"""

PNPM_SHIM = r"""@SETLOCAL
@IF NOT DEFINED NODE_PATH (
  @SET "NODE_PATH=C:\pnpm\global\5\node_modules"
) ELSE (
  @SET "NODE_PATH=%NODE_PATH%;C:\pnpm\global\5\node_modules"
)
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe"  "%~dp0\global\5\node_modules\@anthropic-ai\claude-code\cli.js" %*
) ELSE (
  @SET PATHEXT=%PATHEXT:;.JS;=;%
  node  "%~dp0\global\5\node_modules\@anthropic-ai\claude-code\cli.js" %*
)
"""

# Records the arguments it got, then answers the way `claude -p` does.
ARGV_DUMP_JS = """
const fs = require("fs"), path = require("path");
fs.writeFileSync(path.join(__dirname, "argv.json"), JSON.stringify(process.argv.slice(2)));
process.stdout.write(JSON.stringify({type: "result", subtype: "success", is_error: false, result: "{}"}) + "\\n");
"""


def _touch(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\r\n" if path.suffix.lower() in (".cmd", ".bat") else "\n")
    return path


def _npm_claude_exe(root: Path) -> tuple[Path, Path]:
    """An npm ``claude.cmd`` shim of Claude Code's native ``claude.exe`` (what npm installs today)."""
    shim = _touch(root / "npm" / "claude.cmd", NPM_EXE_SHIM)
    exe = _touch(root / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
    return shim, exe


@pytest.fixture
def windows(monkeypatch):
    """spawn_argv's Windows branch. Only Windows can run it: it reads npm shims with Windows path semantics
    (backslashes, drive letters), and with os.name == "nt" pathlib picks WindowsPath, which POSIX cannot instantiate."""
    if sys.platform != "win32":
        pytest.skip("needs Windows path semantics (npm .cmd shims); runs on Windows")
    monkeypatch.setattr(base.os, "name", "nt")


def _which(mapping: dict[str, str]):
    return lambda name, *args, **kwargs: mapping.get(name)


# --------------------------------------------------------------------------------------- spawn_argv itself
def test_an_npm_shim_of_a_native_exe_is_replaced_by_that_exe(tmp_path, windows):
    shim, exe = _npm_claude_exe(tmp_path)
    assert spawn_argv([str(shim), "-p", PROMPT, "--tools", ""]) == [str(exe), "-p", PROMPT, "--tools", ""]


def test_an_npm_shim_of_a_node_script_runs_node_with_that_script(tmp_path, windows, monkeypatch):
    shim = _touch(tmp_path / "npm" / "codex.cmd", NPM_NODE_SHIM)
    script = _touch(tmp_path / "npm" / "node_modules" / "fakecli" / "cli.js")
    monkeypatch.setattr(base.shutil, "which", _which({"node": "/opt/node/node.exe"}))
    assert spawn_argv([str(shim), "exec", PROMPT]) == ["/opt/node/node.exe", str(script), "exec", PROMPT]
    node = _touch(tmp_path / "npm" / "node.exe")  # like the shim, prefer a node.exe next to it
    assert spawn_argv([str(shim), "exec"]) == [str(node), str(script), "exec"]


def test_a_pnpm_shim_is_resolved_too(tmp_path, windows, monkeypatch):
    shim = _touch(tmp_path / "pnpm" / "claude.CMD", PNPM_SHIM)
    script = _touch(tmp_path / "pnpm" / "global" / "5" / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js")
    monkeypatch.setattr(base.shutil, "which", _which({"node": "/opt/node/node.exe"}))
    assert spawn_argv([str(shim), "-p", PROMPT]) == ["/opt/node/node.exe", str(script), "-p", PROMPT]


def test_a_shim_that_points_at_another_shim_is_followed(tmp_path, windows):
    _, exe = _npm_claude_exe(tmp_path)
    outer = _touch(tmp_path / "yarn" / "bin" / "claude.cmd", '@"%~dp0\\..\\..\\npm\\claude.cmd"   %*\n')
    assert spawn_argv([str(outer), "-p", PROMPT]) == [str(exe), "-p", PROMPT]


def test_a_bare_name_is_looked_up_the_way_a_shell_would(tmp_path, windows, monkeypatch):
    shim, exe = _npm_claude_exe(tmp_path)
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(shim)}))
    assert spawn_argv(["claude", "auth", "status"]) == [str(exe), "auth", "status"]
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(exe)}))  # the native installer's claude.exe
    assert spawn_argv(["claude", "-p", PROMPT]) == [str(exe), "-p", PROMPT]
    monkeypatch.setattr(base.shutil, "which", _which({}))
    assert spawn_argv(["claude", "-p", PROMPT]) == ["claude", "-p", PROMPT]  # not installed: Popen reports it


def test_an_unknown_batch_file_only_gets_arguments_cmd_passes_on_intact(tmp_path, windows):
    other = _touch(tmp_path / "bin" / "claude.bat", "@echo off\nC:\\tools\\claude-real.exe %*\n")
    assert spawn_argv([str(other), "auth", "status"]) == [str(other), "auth", "status"]
    for unsafe in (
        PROMPT,
        "two\nlines",
        "100%PATH%",
        'a "quoted" word',
        "a & b",
        "a > b",
        "a | b",
        "a !delayed! expansion",
        "an (opening parenthesis",
        "a )closing parenthesis",
    ):
        with pytest.raises(UnsafeBatchArgumentError, match="batch file"):
            spawn_argv([str(other), "-p", unsafe])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot create the PosixPath this test needs; the test above runs there")
def test_unknown_batch_file_rejects_delayed_expansion_and_block_chars_off_windows(tmp_path, monkeypatch):
    """The unsafe-character half is pure argument validation, so it must be exercised in the Linux suite too.

    Windows runs it in the test above, natively: Python 3.13 refuses to create a PosixPath there."""
    monkeypatch.setattr(base.os, "name", "nt")
    monkeypatch.setattr(base, "Path", PosixPath)  # the unknown-batch branch never needs Windows path semantics
    other = _touch(tmp_path / "bin" / "claude.bat", "@echo off\nC:\\tools\\claude-real.exe %*\n")
    for unsafe in ("a !delayed! expansion", "an (opening parenthesis", "a )closing parenthesis"):
        with pytest.raises(UnsafeBatchArgumentError, match="batch file"):
            spawn_argv([str(other), "-p", unsafe])


def test_outside_windows_the_command_is_untouched(monkeypatch):
    monkeypatch.setattr(base.os, "name", "posix")
    monkeypatch.setattr(base.shutil, "which", lambda *a, **k: pytest.fail("no lookup outside Windows"))
    assert spawn_argv(["claude", "-p", PROMPT]) == ["claude", "-p", PROMPT]


# ---------------------------------------------------------------------------- the call sites (simulated)
def test_the_planner_never_runs_claude_through_its_npm_shim(tmp_path, windows, monkeypatch):
    shim, exe = _npm_claude_exe(tmp_path)
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(shim)}))
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return santa.subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(santa.subprocess, "run", fake_run)
    santa.run_claude_json(PROMPT, SCHEMA, "sonnet", 30)
    assert seen[0][0] == str(exe)
    assert seen[0][1:3] == ["-p", PROMPT]


def test_the_qa_elf_finds_an_npm_installed_claude(tmp_path, windows, monkeypatch):
    _, exe = _npm_claude_exe(tmp_path)
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(tmp_path / "npm" / "claude.cmd")}))
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        raise OSError("stop here")

    monkeypatch.setattr(orchestrator.subprocess, "run", fake_run)
    run = SimpleNamespace(job_id="job-1", santa=SimpleNamespace(id="sbx-santa"), settings=Settings())
    with pytest.raises(orchestrator.OrchestratorError, match="QA elf could not run"):
        orchestrator._run_live_qa(run, "Check the app.\nThen report.", brain_dir=str(tmp_path), env_file=None)
    assert seen and seen[0][0] == str(exe)  # a bare "claude" is not found by CreateProcess


def test_claude_auth_checks_find_an_npm_installed_claude(tmp_path, windows, monkeypatch):
    _, exe = _npm_claude_exe(tmp_path)
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(tmp_path / "npm" / "claude.cmd")}))
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        return base.subprocess.CompletedProcess(argv, 0, stdout='{"loggedIn": true, "authMethod": "claude.ai"}')

    monkeypatch.setattr(base.subprocess, "run", fake_run)
    assert ClaudeAdapter().check_auth().logged_in is True
    assert seen == [[str(exe), "auth", "status"]]


def test_safe_hands_never_runs_claude_through_its_npm_shim(tmp_path, windows, monkeypatch):
    shim, exe = _npm_claude_exe(tmp_path)
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(shim)}))
    seen: list[list[str]] = []

    class FakeClaudeProcess:
        def __init__(self, argv, **kwargs):
            seen.append(list(argv))

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(hands.subprocess, "Popen", FakeClaudeProcess)
    command = build_hands_claude_cmd(tmp_path / "mcp-hands.json", system_prompt="# brief\nline two", prompt=PROMPT)
    assert launch_interactive(command, cwd=str(tmp_path), env={"PATH": str(shim.parent)}) == 0
    assert seen == [[str(exe), *command[1:]]]


def test_a_brain_behind_an_unknown_batch_file_fails_with_the_reason(tmp_path, windows):
    other = _touch(tmp_path / "bin" / "claude.bat", "@echo off\nC:\\tools\\claude-real.exe %*\n")
    spec = BrainSpec(agent="elf-1", command=[str(other), "-p", PROMPT], cwd=str(tmp_path), timeout_seconds=30)
    results = run_brains_parallel([spec], MemDisk(), "job-1")
    assert results["elf-1"].ok is False
    assert "batch file" in (results["elf-1"].error or "")


# ----------------------------------------------------------------- the real cmd.exe and Node.js (Windows)
NODE = shutil.which("node")
real_cmd = pytest.mark.skipif(os.name != "nt" or NODE is None, reason="needs Windows cmd.exe and Node.js")


@pytest.fixture
def npm_claude(tmp_path, monkeypatch):
    """An npm-style ``claude.cmd`` whose program records its arguments; nothing else is on PATH."""
    shim = _touch(tmp_path / "npm" / "claude.cmd", NPM_NODE_SHIM)
    _touch(tmp_path / "npm" / "node_modules" / "fakecli" / "cli.js", ARGV_DUMP_JS)
    monkeypatch.setenv("PATH", os.pathsep.join([str(shim.parent), str(Path(NODE).parent)]))
    monkeypatch.setattr(base.shutil, "which", _which({"claude": str(shim), "node": NODE}))

    def received() -> list[str]:
        return json.loads((tmp_path / "npm" / "node_modules" / "fakecli" / "argv.json").read_text(encoding="utf-8"))

    return received


@real_cmd
def test_an_elf_prompt_reaches_an_npm_installed_claude_intact(tmp_path, npm_claude):
    command = build_claude_brain_cmd(PROMPT, tmp_path / "mcp.json", "sonnet", effort="low")
    result = run_brain(BrainSpec(agent="elf-1", command=command, cwd=str(tmp_path), timeout_seconds=60), MemDisk(), "j")
    assert npm_claude() == command[1:]  # before the fix: ["-p", "Line one of the brief"]
    assert result.exit_code == 0


@real_cmd
def test_the_planner_prompt_reaches_an_npm_installed_claude_intact(npm_claude):
    santa.run_claude_json(PROMPT, SCHEMA, "sonnet", 60, effort="low")
    received = npm_claude()
    assert received[received.index("-p") + 1] == PROMPT
    assert received[received.index("--json-schema") + 1] == SCHEMA
    assert {"--strict-mcp-config", "--disable-slash-commands"} <= set(received)
    assert received[received.index("--tools") + 1] == ""


@real_cmd
def test_the_claude_adapter_starts_an_npm_installed_claude(tmp_path, npm_claude):
    invocation = ClaudeAdapter().prepare_invocation(
        PROMPT, workdir=tmp_path / "brain", elves_bin="elves", job_id="j", agent="elf-1", sandbox_id="sbx",
        sandbox_cwd="/work", env_file=None,
    )
    assert invocation.command[0] == "claude"  # a bare name: CreateProcess alone would not find claude.cmd
    spec = BrainSpec(agent="elf-1", command=invocation.command, cwd=invocation.cwd, env=invocation.env, timeout_seconds=60)
    assert run_brain(spec, MemDisk(), "j").exit_code == 0
    assert npm_claude() == invocation.command[1:]


@real_cmd
def test_safe_hands_claude_gets_its_first_message_and_flags_intact(tmp_path, npm_claude):
    command = build_hands_claude_cmd(tmp_path / "mcp-hands.json", system_prompt="# brief\nline two", prompt=PROMPT)
    assert launch_interactive(command, cwd=str(tmp_path), env=dict(os.environ)) == 0
    # Before the fix: only the first line of the message, without --tools "" (no local tools) or --strict-mcp-config.
    assert npm_claude() == command[1:]
