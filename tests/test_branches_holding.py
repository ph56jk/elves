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
from types import SimpleNamespace

import pytest

from elves.orchestrator import _branches_holding

from fakes import FakeResult, guard_candidates, guard_keep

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
    assert guard_candidates(santa.commands[0]) == ["elf-1/store", "elf-1/store-r2", "elf-3/ui"]


def test_each_candidate_is_checked_against_main_and_its_own_kept_branches():
    santa = _Santa(FakeResult(stdout=""))
    keep = {"elf-2/api": ["elf-1/store", "elf-3/ui", "elf-1/store"], "elf-1/store": []}
    assert _branches_holding(santa, "elf-3/ui", ["elf-2/api", "elf-1/store"], "main", keep) == []
    assert guard_keep(santa.commands[0]) == {"elf-2/api": ["main", "elf-1/store", "elf-3/ui"], "elf-1/store": ["main"]}
    assert "git merge-base --all refs/remotes/origin/elf-2/api refs/remotes/origin/elf-3/ui" in santa.commands[0]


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


@pytest.fixture
def shared_upstream(tmp_path):
    """main <- elf-1/store (store's attempt; done, or failed after its READY), merged by elf-2/api and elf-3/ui, which
    then commit their own work: the shape of a soft handoff with two dependents."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="Elves Test", GIT_AUTHOR_EMAIL="elves@example.invalid", GIT_COMMITTER_NAME="Elves Test",
        GIT_COMMITTER_EMAIL="elves@example.invalid", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    work = tmp_path / "work"

    def git(*args: str, cwd: Path = work) -> None:
        subprocess.run([GIT, *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=60)

    def commit(name: str) -> None:
        (work / name).write_text(name + "\n", encoding="utf-8")
        git("add", name)
        git("commit", "-q", "-m", name)

    def branch(name: str, *merges: str, files: tuple[str, ...] = ()) -> None:
        git("checkout", "-q", "-b", name, "main")
        for other in merges:
            git("merge", "-q", "--no-ff", "--no-edit", other)
        for file in files:
            commit(file)
        git("push", "-q", "origin", name)

    git("init", "-q", "--bare", str(tmp_path / "origin.git"), cwd=tmp_path)
    git("clone", "-q", str(tmp_path / "origin.git"), str(work), cwd=tmp_path)
    git("checkout", "-q", "-b", "main")
    commit("contract.md")
    git("push", "-q", "origin", "main")
    branch("elf-1/store", files=("store.js",))
    branch("elf-2/api", "elf-1/store", files=("api.js",))
    branch("elf-3/ui", "elf-1/store", files=("ui.js",))
    return SimpleNamespace(git=git, commit=commit, branch=branch, fetch=lambda: git("fetch", "-q", "origin"),
                           santa=_RealShell(work, env), env=env)


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_siblings_that_merged_the_same_done_upstream_hold_nothing_of_each_other(shared_upstream):
    """Cycle-8 code judge: elf-2/api pushed and failed; elf-3/ui merged only the done store, yet their merge base (the
    store commit, not in main yet) made Santa run ui again. Store's branch is kept: will be merged, and api's upstream."""
    repo = shared_upstream
    repo.fetch()
    keep = {"elf-2/api": ["elf-1/store", "elf-1/store"]}  # will be merged + api's upstream
    assert _branches_holding(repo.santa, "elf-3/ui", ["elf-2/api"], "main", keep) == []
    assert _branches_holding(repo.santa, "elf-3/ui", ["elf-2/api"], "main") == ["elf-2/api"]  # the old answer


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_a_retry_that_resumed_its_own_attempt_holds_nothing_of_the_dependents(shared_upstream):
    """Cycle-8 code judge: store's retry merged its own failed attempt, which api and ui had merged too; the shared
    commit is store's own work, so the retry must not be failed for holding api or ui (that failed the whole job)."""
    repo = shared_upstream
    repo.branch("elf-1/store-r2", "elf-1/store", files=("store-fix.js",))
    repo.fetch()
    keep = {"elf-2/api": ["elf-1/store", "elf-1/store-r2"], "elf-3/ui": ["elf-1/store", "elf-1/store-r2"]}
    assert _branches_holding(repo.santa, "elf-1/store-r2", ["elf-2/api", "elf-3/ui"], "main", keep) == []


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_a_branch_that_merged_a_teammates_own_commits_is_still_held(shared_upstream):
    """The true positives stay: ui merged api's attempt (api's own commit), and a retry of api that resumed its own
    turned-down attempt still carries the failed store commit, which only store's discarded branch has."""
    repo = shared_upstream
    repo.branch("elf-3/ui-r2", "elf-2/api", files=("ui2.js",))
    repo.branch("elf-2/api-r2", "elf-2/api", files=("api2.js",))
    repo.branch("elf-1/store-r2", files=("store2.js",))  # store's retry started over: the failed commit is not in it
    repo.fetch()
    assert _branches_holding(repo.santa, "elf-3/ui-r2", ["elf-2/api"], "main", {"elf-2/api": ["elf-1/store"]}) == [
        "elf-2/api"
    ]
    assert _branches_holding(repo.santa, "elf-2/api-r2", ["elf-1/store"], "main", {"elf-1/store": ["elf-1/store-r2"]}) == [
        "elf-1/store"
    ]


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_every_merge_base_is_checked_not_only_the_one_git_picks(shared_upstream):
    """api committed before it merged a newer store commit; ui merged that store commit, then api's first commit
    only. ui and api then have two merge bases: the store commit (kept) and api's own. Plain `git merge-base` names
    the newer one, the store commit, so only `--all` sees that ui holds api's own commit."""
    repo = shared_upstream

    def at(minute: int) -> None:  # explicit dates: git breaks the tie between merge bases by commit date
        repo.env["GIT_AUTHOR_DATE"] = repo.env["GIT_COMMITTER_DATE"] = f"2027-01-01T00:{minute:02d}:00Z"

    def push(name: str) -> None:
        repo.git("push", "-q", "origin", name)

    at(1)
    repo.git("checkout", "-q", "-b", "elf-2/api-early", "main")
    repo.commit("api-early.js")
    push("elf-2/api-early")
    at(2)
    repo.git("checkout", "-q", "-b", "elf-1/store-x", "main")
    repo.commit("store-x.js")
    push("elf-1/store-x")
    at(3)
    repo.git("checkout", "-q", "-b", "elf-2/api-late", "elf-2/api-early")
    repo.git("merge", "-q", "--no-ff", "--no-edit", "elf-1/store-x")
    push("elf-2/api-late")
    at(4)
    repo.git("checkout", "-q", "-b", "elf-3/ui-x", "main")
    repo.git("merge", "-q", "--no-ff", "--no-edit", "elf-1/store-x")
    at(5)
    repo.git("merge", "-q", "--no-ff", "--no-edit", "elf-2/api-early")
    push("elf-3/ui-x")
    repo.fetch()
    keep = {"elf-2/api-late": ["elf-1/store-x"]}
    assert _branches_holding(repo.santa, "elf-3/ui-x", ["elf-2/api-late"], "main", keep) == ["elf-2/api-late"]


@pytest.mark.skipif(BASH is None or GIT is None, reason="real git and bash are not available")
def test_an_upstream_holds_nothing_of_a_failed_dependent_that_merged_it(shared_upstream):
    """Failures settle first, so the store is checked against api's failed attempt, which merged the store: their merge
    base is the store's own tip. api builds on the store, so the store's branch is among api's kept refs."""
    repo = shared_upstream
    repo.fetch()
    assert _branches_holding(repo.santa, "elf-1/store", ["elf-2/api"], "main", {"elf-2/api": ["elf-1/store"]}) == []
    assert _branches_holding(repo.santa, "elf-1/store", ["elf-2/api"], "main") == ["elf-2/api"]  # without it
