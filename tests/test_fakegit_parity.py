"""FakeGit must answer the git forms Elves sends exactly like real git does, or offline tests hide real bugs.

``bridge._pushed_head`` once ran ``git rev-parse --short HEAD refs/remotes/origin/<branch>``: real git dies
("fatal: Needed a single revision", exit 128) because ``--short`` implies ``--verify``, which takes one
revision, but FakeGit printed two short SHAs, so every offline E2E passed while ``chat_say(attach_commit=True)``
failed on every real run. Each case runs in a real repository (skipped without git) and in a FakeArchil sandbox,
and compares the exit code, the first stderr line and the shape of stdout.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from fakes import FakeArchil

CASES = [
    "rev-parse --short HEAD HEAD",
    "rev-parse --short=10 HEAD HEAD",
    "rev-parse --verify HEAD HEAD",
    "rev-parse --verify --quiet HEAD HEAD",
    "rev-parse --short",
    "rev-parse --verify",
    "rev-parse HEAD HEAD",
    "rev-parse --short HEAD",
    "rev-parse --short=10 HEAD",
    "rev-parse --verify HEAD",
]


def _shape(code: int, out: str, err: str) -> tuple[int, str, list[int]]:
    first_err = next((line for line in err.splitlines() if line.strip()), "")
    return code, first_err, [len(line) for line in out.splitlines()]


def _fake_answers() -> dict[str, tuple[int, str, list[int]]]:
    box = FakeArchil().bystander(job="fakegit-parity")
    setup = box.exec("mkdir -p /r && cd /r && git init -q && git config user.name elves && git config user.email e@x.invalid "
                     "&& echo a > a.txt && git add -A && git commit -qm init")
    assert setup.exit_code == 0, setup.stderr
    answers = {}
    for case in CASES:
        res = box.exec(f"git {case}", cwd="/r")
        answers[case] = _shape(res.exit_code, res.stdout, res.stderr)
    return answers


@pytest.mark.skipif(shutil.which("git") is None, reason="needs real git")
def test_fakegit_rev_parse_matches_real_git(tmp_path):
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir()
    home.mkdir()
    # No inherited GIT_DIR & co. (set under `git rebase --exec`: `git init` would re-init the developer's repository)
    # and no user or system config.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    git = ["git", "-c", "user.name=elves", "-c", "user.email=elves@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q", str(repo)], check=True, env=env)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run([*git, "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run([*git, "-C", str(repo), "commit", "-qm", "init"], check=True, env=env)
    real = {}
    for case in CASES:
        res = subprocess.run([*git, "-C", str(repo), *case.split()], capture_output=True, text=True, env=env)
        real[case] = _shape(res.returncode, res.stdout, res.stderr)

    assert _fake_answers() == real


def test_fakegit_rejects_two_revisions_with_short_like_real_git():
    """The bug class, pinned without real git: ``--short`` / ``--verify`` with two revisions must fail."""
    answers = _fake_answers()
    assert answers["rev-parse --short HEAD HEAD"] == (128, "fatal: Needed a single revision", [])
    assert answers["rev-parse --verify --quiet HEAD HEAD"] == (1, "", [])
    assert answers["rev-parse HEAD HEAD"] == (0, "", [40, 40])
