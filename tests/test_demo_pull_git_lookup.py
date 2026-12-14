"""opus4-phase8 (22:31): `elves demo --pull` checked for git with shutil.which, which follows relative PATH entries
('.', '', 'tools', an unexpanded %VAR%) against the current folder, while pull imports the bundle only with a git
found in an absolute PATH entry (pull._git_executable). With git reachable only through a relative entry the check
passed, the whole replay ran, and the pull then failed. The check now uses pull's own lookup."""

from __future__ import annotations

import os
import shutil

import pytest

from elves.demo import DemoError, pull_target


def test_demo_pull_refuses_before_the_replay_when_git_is_reachable_only_through_a_relative_path_entry(
    tmp_path, monkeypatch
):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake = tools / ("git.exe" if os.name == "nt" else "git")
    fake.write_bytes(b"")  # never started: both lookups only look for the file
    fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "tools")
    assert shutil.which("git") is not None, "the old check found this git through the relative entry"
    with pytest.raises(DemoError, match="--pull needs git in a folder on PATH given as a full path"):
        pull_target(tmp_path / "code")

    monkeypatch.setenv("PATH", str(tools))  # the same git, through an absolute entry
    assert pull_target(tmp_path / "code") == (tmp_path / "code").resolve()
