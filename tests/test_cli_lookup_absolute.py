"""Brain CLIs start from absolute PATH folders only, never from the folder `elves pull JOB .` checked agent files into.

On Windows, `shutil.which` and CreateProcess resolve a relative PATH entry ('.', '', 'tools', an unexpanded
'%LOCALAPPDATA%\\bin') against the current folder. They do so even with the CLI's NoDefaultCurrentDirectoryInExePath
guard, which only keeps the current folder itself out of the search. So an agent-committed claude.exe, codex.exe or
node.exe ran on the laptop: in `elves run`'s login probe, `elves hands`, `elves doctor` and the codex checks.
d7c50b0 closed the same hole for git. Every file here is an empty placeholder, and nothing is started.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from elves import brain_runner, hands
from elves.brains import base

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows program lookup: PATHEXT, .exe and npm .cmd shims")
_REAL_WHICH = shutil.which  # conftest hides installed brain CLIs from every test; PATH here names only tmp folders

NPM_NODE_SHIM = '@ECHO off\r\nSETLOCAL\r\nSET "_prog=node"\r\n"%_prog%"  "%dp0%\\node_modules\\fakecli\\cli.js" %*\r\n'


def _plant(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")
        (folder / name).chmod(0o755)


def _inside(path: str, folder: Path) -> bool:
    return Path(os.path.abspath(path)).resolve().is_relative_to(folder.resolve())


def _system32() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")


@pytest.fixture
def pulled(tmp_path, monkeypatch):
    """The current folder is a pulled agent tree; PATH names a folder inside it first, then the real install."""
    tree = tmp_path / "pulled-job"
    installed = tmp_path / "installed"
    for folder in (tree / "tools", tree, installed):
        _plant(folder, "claude", "claude.exe", "codex.exe", "node.exe")
    monkeypatch.setattr(shutil, "which", _REAL_WHICH)
    monkeypatch.chdir(tree)
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")  # what cli.main() sets
    monkeypatch.setenv("PATH", os.pathsep.join(["tools", "", ".", str(installed)]))
    return tree, installed


def test_which_absolute_skips_empty_and_relative_path_entries(pulled, monkeypatch):
    tree, installed = pulled
    found = base.which_absolute("claude")
    assert found is not None and not _inside(found, tree), found
    assert os.path.samefile(found, installed / Path(found).name)
    monkeypatch.setenv("PATH", os.pathsep.join(["tools", "", "."]))
    assert base.which_absolute("claude") is None
    assert base.which_absolute("claude", path=str(installed)) is not None


@windows_only
def test_brain_clis_resolve_to_the_installed_copy_not_the_pulled_one(pulled):
    tree, installed = pulled
    for name in ("claude", "codex"):
        resolved = base.resolve_cli_binary(name)
        assert not _inside(resolved, tree), f"{name} resolved into the pulled folder: {resolved}"
        assert os.path.samefile(resolved, installed / f"{name}.exe")
    argv = base.spawn_argv(["claude", "-p", "hi"])
    assert os.path.samefile(argv[0], installed / "claude.exe") and argv[1:] == ["-p", "hi"]


@windows_only
def test_a_cli_reachable_only_through_the_pulled_folder_is_not_started(pulled, monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(["tools", _system32()]))
    assert base.resolve_cli_binary("claude") == "claude"
    with pytest.raises(FileNotFoundError, match="relative PATH entry"):
        base.spawn_argv(["claude", "auth", "status"])
    started: list[list[str]] = []

    def spy(argv, **kwargs):
        started.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout='{"loggedIn": true, "authMethod": "claude.ai"}', stderr="")

    monkeypatch.setattr(brain_runner.subprocess, "run", spy)
    assert brain_runner.claude_login_method() is None  # `elves run` says Claude Code is not installed
    assert started == []


@windows_only
def test_an_npm_shim_runs_the_installed_node_not_the_pulled_one(pulled, tmp_path):
    tree, installed = pulled
    npm = tmp_path / "npm"
    _plant(npm / "node_modules" / "fakecli", "cli.js")
    (npm / "codex.cmd").write_text(NPM_NODE_SHIM, encoding="utf-8")
    argv = base.spawn_argv([str(npm / "codex.cmd"), "exec", "hi"])
    assert not _inside(argv[0], tree), argv
    assert os.path.samefile(argv[0], installed / "node.exe")
    assert argv[1:] == [str(npm / "node_modules" / "fakecli" / "cli.js"), "exec", "hi"]


@windows_only
def test_elves_hands_starts_the_installed_claude(pulled, monkeypatch):
    tree, installed = pulled
    seen: list[list[str]] = []

    class _Proc:
        def wait(self) -> int:
            return 0

    def fake_popen(argv, **kwargs):
        seen.append(list(argv))
        return _Proc()

    monkeypatch.setattr(hands.subprocess, "Popen", fake_popen)
    assert hands.launch_interactive(["claude", "--tools", ""], cwd=str(tree), env={"PATH": os.environ["PATH"]}) == 0
    assert not _inside(seen[0][0], tree), seen
    assert os.path.samefile(seen[0][0], installed / "claude.exe") and seen[0][1:] == ["--tools", ""]
