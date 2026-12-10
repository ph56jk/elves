"""Regression tests: a sandbox must not be able to exhaust the laptop's disk or memory through the bridge.

``sandbox.files.download_file`` streams ``cat`` output to the laptop with no limit, so ``read_file`` on a huge
(sparse) file or ``edit_file`` on ``/dev/zero`` used to fill the laptop. Reads now go through a helper that runs in
the sandbox, checks the opened file with ``fstat`` and never prints more than ``MAX_FILE_BYTES``.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from elves import bridge as bridge_module
from elves.bridge import BridgeCore

from fakes import FakeResult, MemDisk


def run_read_helper(path: str, limit: int) -> subprocess.CompletedProcess:
    script = bridge_module._READ_SCRIPT
    env = {**os.environ, "ELVES_SCRIPT": script, "ELVES_PATH": path, "ELVES_LIMIT": str(limit)}
    return subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=20)


# ----------------------------------------------------------------------------- the in-sandbox read helper
def test_read_helper_round_trips_exact_bytes(tmp_path):
    data = b"one\r\ntwo\n\x00\xff binary \xe2\x9d\x84"
    target = tmp_path / "f.bin"
    target.write_bytes(data)

    done = run_read_helper(str(target), 1000)

    assert done.returncode == 0, done.stderr
    assert base64.b64decode(done.stdout) == data


def test_read_helper_refuses_a_file_over_the_limit_without_printing_it(tmp_path):
    target = tmp_path / "big.txt"
    target.write_bytes(b"x" * 2000)

    done = run_read_helper(str(target), 1000)

    assert done.returncode == 3
    assert done.stdout == ""
    assert "too large" in done.stderr


def test_read_helper_refuses_a_directory(tmp_path):
    done = run_read_helper(str(tmp_path), 1000)

    assert done.returncode != 0
    assert done.stdout == ""


def test_read_helper_reports_a_missing_file_as_exit_2(tmp_path):
    done = run_read_helper(str(tmp_path / "missing.txt"), 1000)

    assert done.returncode == 2
    assert done.stdout == ""


@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="needs /dev/zero (POSIX)")
def test_read_helper_refuses_dev_zero():
    done = run_read_helper("/dev/zero", 1000)

    assert done.returncode == 3
    assert done.stdout == ""
    assert "not a regular file" in done.stderr


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo (POSIX)")
def test_read_helper_does_not_block_on_a_fifo(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)

    done = run_read_helper(str(fifo), 1000)  # would hang without O_NONBLOCK (no writer)

    assert done.returncode == 3
    assert done.stdout == ""


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="needs Linux /proc")
def test_read_helper_caps_reads_even_when_st_size_understates_the_content():
    # /proc files are regular files with st_size 0 but real content: the read loop must enforce the limit itself.
    done = run_read_helper("/proc/self/status", 16)

    assert done.returncode == 3
    assert done.stdout == ""


# ----------------------------------------------------------------------------- bridge tools
class NoDownloadFiles:
    def __init__(self, root: Path) -> None:
        self.root = root

    def local(self, remote: str) -> Path:
        return self.root / remote.lstrip("/")

    def upload_file(self, local_path, remote_path, *, mode=None):
        target = self.local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local_path).read_bytes())

    def download_file(self, remote_path, local_path):  # pragma: no cover - must never be reached
        raise AssertionError("the bridge must not use the unbounded download_file API")


class HelperSandbox:
    """Runs the bridge's helper scripts locally under ``root``; ``links`` scripts the symlink scan per path."""

    def __init__(self, root: Path, links: dict[str, list[dict]] | None = None) -> None:
        self.files = NoDownloadFiles(root)
        self.links = links or {}
        self.calls: list[dict] = []

    def exec(self, command, **kwargs):
        env = dict(kwargs.get("env") or {})
        self.calls.append(dict(env))  # as sent by the bridge (sandbox paths), before local path mapping
        if "ELVES_DEPTH" in env:
            return FakeResult(stdout=json.dumps(self.links.get(env["ELVES_PATH"], [])) + "\n")
        if 'python3 -c "$ELVES_SCRIPT"' in command:
            env["ELVES_PATH"] = str(self.files.local(env["ELVES_PATH"]))
            done = subprocess.run(
                [sys.executable, "-c", env["ELVES_SCRIPT"]], env={**os.environ, **env}, capture_output=True, text=True
            )
            return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)
        return FakeResult(stdout="ok\n")

    def read_helper_calls(self) -> list[str]:
        return [env["ELVES_PATH"] for env in self.calls if "ELVES_LIMIT" in env]


def make_core(sandbox) -> BridgeCore:
    return BridgeCore(sandbox, MemDisk(), job_id="bounds-job", agent="elf-1", cwd="/work")


def test_read_and_edit_still_work_for_normal_files(tmp_path):
    sandbox = HelperSandbox(tmp_path)
    core = make_core(sandbox)
    core.write_file("a.txt", "alpha\r\nbeta\n")

    assert core.read_file("a.txt") == "1\talpha\n2\tbeta"
    assert "1 replacement" in core.edit_file("a.txt", "beta", "gamma")
    assert (tmp_path / "work" / "a.txt").read_bytes() == b"alpha\r\ngamma\n"


def test_read_file_refuses_a_file_over_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_module, "MAX_FILE_BYTES", 1000)
    sandbox = HelperSandbox(tmp_path)
    core = make_core(sandbox)
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "big.txt").write_bytes(b"x" * 5000)

    out = core.read_file("big.txt")

    assert out.startswith("ERROR:") and "too large" in out
    assert sandbox.read_helper_calls() == ["/work/big.txt"]


def test_edit_file_refuses_a_file_over_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge_module, "MAX_FILE_BYTES", 1000)
    sandbox = HelperSandbox(tmp_path)
    core = make_core(sandbox)
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "big.txt").write_bytes(b"x" * 5000)

    out = core.edit_file("big.txt", "x", "y")

    assert out.startswith("ERROR:") and "too large" in out
    assert (tmp_path / "work" / "big.txt").read_bytes() == b"x" * 5000


def test_edit_file_rejects_absolute_paths_outside_the_working_roots_before_reading(tmp_path):
    sandbox = HelperSandbox(tmp_path)
    core = make_core(sandbox)

    out = core.edit_file("/dev/zero", "a", "b")

    assert out.startswith("ERROR:") and "outside the allowed working roots" in out
    assert sandbox.read_helper_calls() == []


def test_edit_file_rejects_a_symlink_that_escapes_the_working_tree_before_reading(tmp_path):
    sandbox = HelperSandbox(tmp_path, links={"/work/zero.txt": [{"index": 1, "target": "/dev/zero"}]})
    core = make_core(sandbox)

    out = core.edit_file("zero.txt", "a", "b")

    assert out.startswith("ERROR:") and "escapes /work" in out
    assert sandbox.read_helper_calls() == []
