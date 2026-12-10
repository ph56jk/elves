"""Offline tests for reusing elf sandboxes across DAG waves: every wave starts from a clean checkout."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from elves import orchestrator

# ----------------------------------------------------------------------------- reusing a checkout


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)


class LocalGitSandbox:
    """Runs sandbox commands with bash in a local clone standing in for ``/work``."""

    def __init__(self, work, root):
        self.work, self.root, self.commands = work, root, []

    def exec(self, command, cwd=None, **kwargs):
        del kwargs
        self.commands.append(command)
        real_cwd = self.work if cwd == orchestrator.WORK else self.root
        proc = subprocess.run(["bash", "-lc", command], cwd=real_cwd, capture_output=True, text=True)
        return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@pytest.fixture
def repos(tmp_path):
    """A bare remote, Santa's clone (pushes main) and an elf clone that worked on ``elf-1/a``."""
    bare, santa, work = tmp_path / "repo.git", tmp_path / "santa", tmp_path / "work"
    _git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    for clone, name in ((santa, "santa"), (work, "elf-1")):
        if clone == santa:
            _git("clone", "-q", str(bare), str(clone), cwd=tmp_path)
        _git_config = {"user.name": name, "user.email": f"{name}@elves.local"}
        if clone == santa:
            for key, value in _git_config.items():
                _git("config", key, value, cwd=clone)
            (clone / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
            (clone / "app.js").write_text("v1\n", encoding="utf-8")
            _git("add", "-A", cwd=clone)
            _git("commit", "-q", "-m", "init", cwd=clone)
            _git("push", "-q", "origin", "main", cwd=clone)
    _git("clone", "-q", str(bare), str(work), cwd=tmp_path)
    _git("config", "user.name", "elf-1", cwd=work)
    _git("config", "user.email", "elf-1@elves.local", cwd=work)
    _git("checkout", "-q", "-b", "elf-1/a", cwd=work)
    (work / "node_modules").mkdir()
    (work / "node_modules" / "cache.txt").write_text("keep me\n", encoding="utf-8")
    return SimpleNamespace(tmp=tmp_path, bare=bare, santa=santa, work=work)


def _advance_main(santa):
    """Another elf's merged wave: main changes app.js and adds lib.js."""
    (santa / "app.js").write_text("v2 from main\n", encoding="utf-8")
    (santa / "lib.js").write_text("lib from main\n", encoding="utf-8")
    _git("add", "-A", cwd=santa)
    _git("commit", "-q", "-m", "wave 1 merged", cwd=santa)
    _git("push", "-q", "origin", "main", cwd=santa)


def _leave_dirty_tree(r):
    (r.work / "app.js").write_text("half-written by a stalled brain\n", encoding="utf-8")
    (r.work / "lib.js").write_text("untracked, in the way of main's lib.js\n", encoding="utf-8")
    (r.work / "scratch.tmp").write_text("junk\n", encoding="utf-8")


def _leave_merge_in_progress(r):
    (r.work / "app.js").write_text("elf's own app.js\n", encoding="utf-8")
    _git("commit", "-q", "-am", "elf work", cwd=r.work)
    _git("fetch", "-q", "origin", cwd=r.work)
    merge = subprocess.run(["git", "merge", "origin/main"], cwd=r.work, capture_output=True, text=True)
    assert merge.returncode != 0 and (r.work / ".git" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("leftovers", [_leave_dirty_tree, _leave_merge_in_progress], ids=["dirty-tree", "merge-in-progress"])
def test_reused_sandbox_discards_a_failed_attempts_leftovers(repos, leftovers):
    """Before the fix ``git checkout -B`` refused here, failing the whole run instead of retrying the task."""
    _advance_main(repos.santa)
    leftovers(repos)
    box = LocalGitSandbox(repos.work, repos.tmp)
    fake_run = SimpleNamespace(elves={"elf-1": box})

    orchestrator._prepare_slot_for_branch(fake_run, "elf-1", "elf-1/b", "main", already_used=True)

    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repos.work).stdout.strip() == "elf-1/b"
    assert _git("status", "--porcelain", cwd=repos.work).stdout == ""
    assert not (repos.work / ".git" / "MERGE_HEAD").exists()
    assert (repos.work / "app.js").read_text(encoding="utf-8") == "v2 from main\n"
    assert (repos.work / "lib.js").read_text(encoding="utf-8") == "lib from main\n"
    assert not (repos.work / "scratch.tmp").exists()
    assert (repos.work / "node_modules" / "cache.txt").exists(), "ignored dependency cache should stay"
    head = _git("rev-parse", "HEAD", cwd=repos.work).stdout
    assert head == _git("rev-parse", "origin/main", cwd=repos.work).stdout
