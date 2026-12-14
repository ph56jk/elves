"""``chat_say(attach_commit=True)`` against a REAL git, not the fakes.

``_pushed_head`` asked ``git rev-parse --short HEAD refs/remotes/origin/<branch>``. ``--short`` implies ``--verify``,
which takes one revision only, so real git always answered "fatal: Needed a single revision" (exit 128) and every
verified handoff was refused with "origin/<branch> not found". The fakes accept two revisions, so only a real git
shows it.

The sandbox below runs each command in a local POSIX shell (Git for Windows' ``sh.exe`` on Windows), as an Archil
sandbox runs it, inside a clone of a local bare repository.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from elves.bridge import BridgeCore
from fakes import FakeResult, MemDisk


def _posix_shell() -> str | None:
    if os.name != "nt":
        return shutil.which("sh")
    git = shutil.which("git")
    if git is None:
        return None
    for base in Path(git).resolve().parents[:3]:  # <root>/cmd/git.exe, <root>/mingw64/bin/git.exe, ...
        for shell in (base / "bin" / "sh.exe", base / "usr" / "bin" / "sh.exe"):
            if shell.is_file():
                return str(shell)
    return None


SHELL = _posix_shell()
pytestmark = pytest.mark.skipif(shutil.which("git") is None or SHELL is None, reason="needs git and a POSIX shell")


class LocalShellSandbox:
    """``exec`` runs the command in a real shell, as an Archil sandbox does."""

    def exec(self, command, *, cwd=None, timeout_seconds=None, **_):
        done = subprocess.run([SHELL, "-c", command], cwd=cwd, capture_output=True, text=True, timeout=60)
        return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=elf-1", "-c", "user.email=elf-1@elves.local", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_bytes(b"module.exports = {}\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", f"feat: {name}")
    return _git(work, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A clone whose branch ``elf-1/store`` is pushed to its bare origin; the user's git config is not read."""
    empty = tmp_path / "gitconfig"
    empty.write_bytes(b"")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "elf-1/store")
    _commit(work, "store.js")
    _git(work, "push", "-q", "origin", "elf-1/store")
    return work


def _posted(core: BridgeCore) -> list[str]:
    return [json.loads(value)["message"] for key, value in core.disk.store.items() if "/chat/" in key]


def test_attach_commit_names_the_pushed_head(clone):
    core = BridgeCore(LocalShellSandbox(), MemDisk(), "job-1", "elf-1", cwd=str(clone))
    head = _git(clone, "rev-parse", "HEAD")
    answer = core.chat_say("@elf-2 store ready", attach_commit=True)
    assert "not found" not in answer  # before the fix: "origin/elf-1/store not found" on every call
    assert _posted(core) == [f"@elf-2 store ready [pushed elf-1@{head[:7]}]"]


def test_attach_commit_still_refuses_an_unpushed_or_missing_branch(clone):
    core = BridgeCore(LocalShellSandbox(), MemDisk(), "job-1", "elf-1", cwd=str(clone))
    pushed = _git(clone, "rev-parse", "HEAD")
    head = _commit(clone, "api.js")
    unpushed = core.chat_say("@elf-2 v2 ready", attach_commit=True)
    assert f"HEAD {head[:7]} is not pushed (origin/elf-1/store is at {pushed[:7]})" in unpushed
    _git(clone, "checkout", "-q", "-b", "elf-1/api")
    assert "origin/elf-1/api not found" in core.chat_say("@elf-2 v3 ready", attach_commit=True)
    assert _posted(core) == []  # refused handoffs are never posted
