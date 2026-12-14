"""Error and edge paths of `elves pull`: oversize bundles, missing HEAD, patch-notes failures, cleanup undo.

The undo helpers (``_discard``/``_force_remove``) are the "leave the destination exactly as it was" contract,
so they are pinned directly: file children are unlinked, symlink children are never followed, and read-only
files are made writable before the retry (the Windows case these helpers exist for).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import elves.patch_notes
from elves.pull import MAX_BUNDLE_BYTES, _discard, _force_remove, bundle_key, pull_job
from fakes import MemDisk

IDENT = ["-c", "user.name=santa", "-c", "user.email=santa@elves.local"]


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    res = subprocess.run(["git", "-C", str(repo), *IDENT, *args], input=data, capture_output=True, check=True)
    return res.stdout.decode("utf-8").strip()


def _bundle_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """A bare repo with one commit holding ``files``; the caller decides which refs the bundle carries."""
    repo = tmp_path / "src.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    entries = []
    for path, text in sorted(files.items()):
        obj = _git(repo, "hash-object", "-w", "--stdin", data=text.encode("utf-8"))
        entries.append(f"100644 blob {obj}\t{path}")
    tree = _git(repo, "mktree", data=("\n".join(entries) + "\n").encode("utf-8"))
    commit = _git(repo, "commit-tree", tree, "-m", "feat: elf work")
    _git(repo, "update-ref", "refs/heads/main", commit)
    return repo


def _bundle_bytes(repo: Path, *refs: str) -> bytes:
    out = repo.parent / "out.bundle"
    _git(repo, "bundle", "create", str(out), *refs)
    return out.read_bytes()


def _disk_with(job_id: str, bundle: bytes) -> MemDisk:
    disk = MemDisk()
    disk.put_object(bundle_key(job_id), bundle, "application/octet-stream")
    return disk


# ----------------------------------------------------------------------------- bundle download failures


def test_pull_refuses_an_oversize_bundle_before_downloading_a_byte(tmp_path):
    class HugeDisk:
        get_calls = 0

        def head_object(self, key):
            return SimpleNamespace(key=key, size=MAX_BUNDLE_BYTES + 1)

        def get_object(self, key):
            HugeDisk.get_calls += 1
            raise AssertionError("an oversize object must never be downloaded")

    dest = tmp_path / "out"
    with pytest.raises(ValueError, match="too large to pull"):
        pull_job(HugeDisk(), "job-1", dest=dest)
    assert HugeDisk.get_calls == 0  # the size is checked before any of the object is read
    assert not dest.exists() and os.listdir(tmp_path) == []


# ----------------------------------------------------------------------------- a bundle without a HEAD commit


def test_pull_of_a_bundle_without_a_head_commit_imports_its_refs_only(tmp_path):
    repo = _bundle_repo(tmp_path, {"app.py": "print('hi')\n"})
    commit = _git(repo, "rev-parse", "main")
    _git(repo, "update-ref", "-d", "refs/heads/main")
    _git(repo, "update-ref", "refs/heads/elf-1", commit)
    # only an elf branch, no main: the clone has no default branch, so HEAD never resolves to a commit (`elves hands
    # --repo` of an empty repository writes such a bundle, see test_fix_pull_hands_without_head.py)
    bundle = _bundle_bytes(repo, "refs/heads/elf-1")
    disk = _disk_with("job-orphan", bundle)

    result = pull_job(disk, "job-orphan", dest=tmp_path / "out")

    assert result.commits == 0  # no HEAD to count, but the objects and refs did arrive
    assert "origin/elf-1" in result.branches and "feat: elf work" in result.graph  # the orphaned work stays visible
    # nothing was checked out, but the objects are there for a manual `git checkout`, which writes plain-file
    # symlinks: the setting is persisted whatever HEAD is, and the branch was inspected (test_fix_pull_embedded_git_dir)
    assert list((tmp_path / "out").iterdir()) == [tmp_path / "out" / ".git"]
    assert _git(tmp_path / "out", "config", "--local", "core.symlinks") == "false"


# ----------------------------------------------------------------------------- patch notes must never break a pull


def test_pull_survives_a_patch_notes_read_failure(tmp_path, monkeypatch):
    repo = _bundle_repo(tmp_path, {"app.py": "print('hi')\n"})
    disk = _disk_with("job-pn", _bundle_bytes(repo, "--all"))

    def broken_read(_disk, _job_id):
        raise RuntimeError("disk flaked out")

    monkeypatch.setattr(elves.patch_notes, "read_patch_notes", broken_read)
    result = pull_job(disk, "job-pn", dest=tmp_path / "out")

    assert result.patch_notes_path is None
    assert (tmp_path / "out" / "app.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_pull_does_not_overwrite_the_repos_own_patch_notes(tmp_path):
    repo = _bundle_repo(tmp_path, {"PATCH_NOTES.md": "# repo version\n", "app.py": "print('hi')\n"})
    disk = _disk_with("job-pn2", _bundle_bytes(repo, "--all"))
    disk.put_object(elves.patch_notes.patch_notes_key("job-pn2"), "# disk version\n", "text/markdown")

    result = pull_job(disk, "job-pn2", dest=tmp_path / "out")

    # the checked-out repository is the source of truth; the disk copy never overwrites it
    assert (tmp_path / "out" / "PATCH_NOTES.md").read_text(encoding="utf-8") == "# repo version\n"
    assert result.patch_notes_path is None


# ----------------------------------------------------------------------------- the undo helpers


def test_discard_of_a_missing_target_is_a_no_op(tmp_path):
    _discard(tmp_path / "never-created", created=True)  # must not raise
    assert not (tmp_path / "never-created").exists()


def test_discard_unlinks_files_and_symlinks_without_following_them(tmp_path):
    target = tmp_path / "dest"
    target.mkdir()
    (target / "checked-out.txt").write_text("partial")
    (target / "sub").mkdir()
    (target / "sub" / "inner.txt").write_text("partial")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("precious")
    try:
        (target / "link-out").symlink_to(outside, target_is_directory=True)
    except OSError as exc:  # Windows without Developer Mode or admin rights: WinError 1314
        pytest.skip(f"this account cannot create symlinks: {exc}")

    _discard(target, created=False)  # the empty pre-existing directory itself stays

    assert target.exists() and os.listdir(target) == []
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "precious"  # never followed the symlink


def test_discard_created_removes_the_whole_target(tmp_path):
    target = tmp_path / "dest"
    target.mkdir()
    (target / "file.txt").write_text("partial")

    _discard(target, created=True)

    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are a Linux/macOS concept")
def test_force_remove_makes_a_read_only_file_writable_and_retries(tmp_path):
    victim = tmp_path / "pack-file.pack"
    victim.write_text("pack")
    victim.chmod(0o444)  # git writes read-only pack files, which Windows refuses to delete

    calls: list[str] = []
    _force_remove(calls.append, str(victim), OSError("read-only"))

    assert calls == [str(victim)]  # the removal is retried exactly once, after the chmod
    assert stat.S_IMODE(victim.stat().st_mode) & stat.S_IWRITE
