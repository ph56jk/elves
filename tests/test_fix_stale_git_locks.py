"""A retry on a reused sandbox survives the git lock files its failed attempt left behind.

A git command killed mid-way (a hook that hung until the bridge's bash timeout, a stalled brain's last commit, a
checkout cut off) leaves ``.git/index.lock`` or ``.git/HEAD.lock``. ``_prepare_slot_for_branch`` promises to discard
what "a failed, stalled or killed brain left behind", but its ``git reset --hard`` refused to run with the lock in
place, and the OrchestratorError ended the whole job instead of starting the retry it was preparing.

Real git on a local clone (tests/test_wave_lifecycle.py's LocalGitSandbox).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from elves import orchestrator
from test_wave_lifecycle import LocalGitSandbox, _advance_main, _git, repos  # noqa: F401  (pytest fixture)


@pytest.mark.parametrize("lock", ["index.lock", "HEAD.lock"])
def test_a_reused_sandbox_drops_stale_git_locks_before_the_retry(repos, lock):  # noqa: F811
    _advance_main(repos.santa)
    (repos.work / "app.js").write_text("half-committed by a killed brain\n", encoding="utf-8")
    (repos.work / ".git" / lock).write_text("", encoding="utf-8")  # what a killed `git commit`/checkout leaves
    box = LocalGitSandbox(repos.work, repos.tmp)

    orchestrator._prepare_slot_for_branch(
        SimpleNamespace(elves={"elf-1": box}), "elf-1", "elf-1/b-r2", "main", already_used=True
    )

    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repos.work).stdout.strip() == "elf-1/b-r2"
    assert not (repos.work / ".git" / lock).exists()
    assert _git("status", "--porcelain", cwd=repos.work).stdout.strip() == ""
