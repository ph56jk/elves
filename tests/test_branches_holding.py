"""``orchestrator._branches_holding``: Santa's check that a branch holds no commit of an attempt that is not merged.

Soft handoffs let an elf merge a teammate's branch after its READY, before that attempt is known to succeed; the wave
loop runs this check before it merges a finished task (see ``tests/test_scheduler_waves_e2e.py`` and
``tests/test_e2e_faults.py``). Here the shell command runs against real git (skipped without git and bash) and the
fail-safe answers are pinned.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from elves.orchestrator import _branches_holding

from fakes import FakeResult

BASH = shutil.which("bash")
GIT = shutil.which("git")


class _Santa:
    def __init__(self, answer: FakeResult) -> None:
        self.answer = answer
        self.commands: list[str] = []

    def exec(self, command, **kwargs):
        self.commands.append(command)
        return self.answer


def test_no_candidates_means_no_command():
    santa = _Santa(FakeResult(stdout=""))
    assert _branches_holding(santa, "elf-2/api", [], "main") == []
    assert santa.commands == []


def test_the_held_candidates_come_back_in_candidate_order_and_unknown_names_are_ignored():
    santa = _Santa(FakeResult(stdout="elf-3/ui\nnoise\nelf-1/store\n"))
    held = _branches_holding(santa, "elf-2/api", ["elf-1/store", "elf-1/store-r2", "elf-3/ui"], "main")
    assert held == ["elf-1/store", "elf-3/ui"]
    assert santa.commands[0].startswith("for b in elf-1/store elf-1/store-r2 elf-3/ui; do ")


def test_a_check_that_fails_counts_every_candidate_as_held():
    """Santa would rather run a task again than merge a failed attempt it could not rule out."""
    santa = _Santa(FakeResult(exit_code=128, stdout="", stderr="fatal: not a git repository"))
    assert _branches_holding(santa, "elf-2/api", ["elf-1/store", "elf-3/ui"], "main") == ["elf-1/store", "elf-3/ui"]


class _RealShell:
    """Runs the command the way a sandbox does (``bash -c`` in the checkout), in a local clone."""

    def __init__(self, cwd: Path, env: dict[str, str]) -> None:
        self.cwd, self.env = cwd, env

    def exec(self, command, **kwargs):
        proc = subprocess.run(
            [BASH, "-c", command], cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=60
        )
        return FakeResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_the_command_tells_merged_attempts_from_clean_branches_in_real_git(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="Elves Test",
        GIT_AUTHOR_EMAIL="elves@example.invalid",
        GIT_COMMITTER_NAME="Elves Test",
        GIT_COMMITTER_EMAIL="elves@example.invalid",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    work = tmp_path / "work"

    def git(*args: str, cwd: Path = work) -> None:
        subprocess.run([GIT, *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=60)

    def commit(name: str) -> None:
        (work / name).write_text(name + "\n", encoding="utf-8")
        git("add", name)
        git("commit", "-q", "-m", name)

    git("init", "-q", "--bare", str(tmp_path / "origin.git"), cwd=tmp_path)
    git("clone", "-q", str(tmp_path / "origin.git"), str(work), cwd=tmp_path)
    git("checkout", "-q", "-b", "main")
    commit("contract.md")
    git("push", "-q", "origin", "main")
    git("checkout", "-q", "-b", "elf-1/store", "main")  # the upstream attempt that failed after its READY
    commit("store.js")
    git("push", "-q", "origin", "elf-1/store")
    git("checkout", "-q", "-b", "elf-2/api", "main")  # merged it, then did its own work
    git("merge", "-q", "--no-edit", "elf-1/store")
    commit("api.js")
    git("push", "-q", "origin", "elf-2/api")
    git("checkout", "-q", "-b", "elf-3/ui", "main")  # fast-forwarded to it and committed nothing of its own
    git("merge", "-q", "--ff-only", "elf-1/store")
    git("push", "-q", "origin", "elf-3/ui")
    git("checkout", "-q", "-b", "elf-4/docs", "main")  # never merged it
    commit("docs.md")
    git("push", "-q", "origin", "elf-4/docs")
    git("fetch", "-q", "origin")
    santa = _RealShell(work, env)

    assert _branches_holding(santa, "elf-2/api", ["elf-1/store", "elf-9/never-pushed"], "main") == ["elf-1/store"]
    assert _branches_holding(santa, "elf-3/ui", ["elf-1/store"], "main") == ["elf-1/store"]
    assert _branches_holding(santa, "elf-4/docs", ["elf-1/store"], "main") == []

    # Commits that main already has are not "unmerged": once the attempt is in main, holding it is harmless.
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-edit", "elf-1/store")
    git("push", "-q", "origin", "main")
    git("fetch", "-q", "origin")
    assert _branches_holding(santa, "elf-2/api", ["elf-1/store"], "main") == []
