"""Regression tests: ``grep`` on a path that does not exist says so, as ``list_files`` does.

``_GREP_SCRIPT`` had no existence check: ``os.walk`` on a missing directory yields nothing, so the helper exited 0 with
no output and grep answered "(no matches)". An elf that mistyped a directory, or grepped one that only arrives with a
teammate's merge, concluded that the code did not exist. The e2e fake (``tests/fakes.py``) already answered
"missing path" with exit 2 for both helpers, so only the real script shows the difference.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from elves.bridge import BridgeCore

from fakes import FakeArchil, FakeResult, MemDisk


class LocalHelperSandbox:
    """Runs the bridge's real helper scripts with this Python, sandbox paths mapped under ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def exec(self, command, **kwargs):
        env = dict(kwargs.get("env") or {})
        env["ELVES_PATH"] = str(self.root / env["ELVES_PATH"].lstrip("/"))
        done = subprocess.run(
            [sys.executable, "-c", env["ELVES_SCRIPT"]], env={**os.environ, **env}, capture_output=True, text=True,
            timeout=60,
        )
        return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)


@pytest.fixture
def core(tmp_path):
    src = tmp_path / "work" / "src"
    src.mkdir(parents=True)
    (src / "store.js").write_text("export function createStore() {}\n", encoding="utf-8")
    return BridgeCore(LocalHelperSandbox(tmp_path), MemDisk(), job_id="j", agent="elf-1", cwd="/work")


@pytest.mark.parametrize("missing", ["lib", "src/stroe.js", "/work/app/frontend"])
def test_grep_on_a_missing_path_is_an_error_like_list_files(core, missing):
    found = core.grep("createStore", missing)
    listed = core.list_files(missing)

    assert found.startswith("ERROR: RuntimeError: missing path: "), found  # was "(no matches)"
    assert listed.startswith("ERROR: RuntimeError: missing path: "), listed


def test_grep_on_existing_paths_is_unchanged(core):
    assert core.grep("createStore", "src") == "store.js:1:export function createStore() {}"
    assert core.grep("createStore", "src/store.js") == "store.js:1:export function createStore() {}"
    assert core.grep("zzz", "src") == "(no matches)"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo (POSIX)")
def test_grep_on_a_path_that_is_neither_a_file_nor_a_directory_is_an_error(core, tmp_path):
    os.mkfifo(tmp_path / "work" / "pipe")

    found = core.grep("createStore", "pipe")

    assert found.startswith("ERROR: RuntimeError: not a regular file or directory: "), found


def test_the_e2e_fake_answers_a_missing_path_the_way_the_real_script_now_does(core):
    world = FakeArchil()
    box = world.bystander(job="j", agent="elf-1")  # any running fake sandbox: only its helper emulation is used
    fake = BridgeCore(box, world.disk, job_id="j", agent="elf-1", cwd="/work")

    assert fake.grep("createStore", "lib") == "ERROR: RuntimeError: missing path: /work/lib"
    assert core.grep("createStore", "lib").startswith("ERROR: RuntimeError: missing path: ")
    assert fake.list_files("lib") == "ERROR: RuntimeError: missing path: /work/lib"
