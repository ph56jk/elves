"""`elves receipts` must start git by its absolute path, as `elves pull` does: never a git.exe from the current folder.

receipts imports the job's bundle with pull's hardened git runner, but started it by the bare name "git" (and its
streamed HEAD listing hard-coded "git" too). Windows looks a bare name up in the current folder first, and receipts
may well run inside a pulled job folder, where an agent-committed git.exe would then have run on the laptop.
"""

from __future__ import annotations

import os
import subprocess

from elves.receipts import inspect_bundle_facts
from test_pull_hardening import _bundle, _disk_with


def test_receipts_start_git_by_its_absolute_path_only(tmp_path, monkeypatch):
    disk = _disk_with("job-r", _bundle(tmp_path, {"README.md": "# app\n"}))
    started: list[str] = []
    real_popen = subprocess.Popen

    class SpyPopen(real_popen):  # subprocess.run starts its process through Popen too
        def __init__(self, args, *rest, **kwargs):
            started.append(str(args[0]))
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", SpyPopen)

    facts = inspect_bundle_facts(disk, "job-r")

    assert facts.available and facts.head_files_complete and "README.md" in facts.head_files
    assert started and all(os.path.isabs(exe) for exe in started), started


def test_receipts_without_git_say_the_bundle_is_unavailable(tmp_path, monkeypatch):
    disk = _disk_with("job-r", _bundle(tmp_path, {"README.md": "# app\n"}))
    monkeypatch.setenv("PATH", str(tmp_path / "no-git-here"))

    assert inspect_bundle_facts(disk, "job-r").available is False


def test_receipts_look_for_git_before_downloading_the_bundle(tmp_path, monkeypatch):
    """Without git the bundle cannot be read, so its download (up to 1 GiB) is not even started."""
    disk = _disk_with("job-r", _bundle(tmp_path, {"README.md": "# app\n"}))
    reads: list[str] = []
    real_get = disk.get_object
    monkeypatch.setattr(disk, "get_object", lambda key: reads.append(key) or real_get(key))
    monkeypatch.setenv("PATH", str(tmp_path / "no-git-here"))

    assert inspect_bundle_facts(disk, "job-r").available is False
    assert reads == []
