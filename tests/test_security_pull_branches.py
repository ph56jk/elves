"""Branch-scope filesystem safety for repositories imported with ``elves pull``."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from elves.pull import bundle_key, pull_job

from fakes import MemDisk

IDENT = ["-c", "user.name=santa", "-c", "user.email=santa@elves.local"]


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    res = subprocess.run(["git", "-C", str(repo), *IDENT, *args], input=data, capture_output=True, check=True)
    return res.stdout.decode("utf-8").strip()


def _commit_single_file_tree(repo: Path, *, filename: str, mode: str, text: str, message: str) -> str:
    obj = _git(repo, "hash-object", "-w", "--stdin", data=text.encode("utf-8"))
    tree = _git(repo, "mktree", data=f"{mode} blob {obj}\t{filename}\n".encode("utf-8"))
    return _git(repo, "commit-tree", tree, "-m", message)


def _bundle_with_symlink_only_on_side_branch(tmp_path: Path, symlink_target: Path) -> bytes:
    repo = tmp_path / "side-branch.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    main = _commit_single_file_tree(repo, filename="README.md", mode="100644", text="# safe\n", message="main")
    evil = _commit_single_file_tree(
        repo, filename="link", mode="120000", text=str(symlink_target), message="plant symlink"
    )
    _git(repo, "update-ref", "refs/heads/main", main)
    _git(repo, "update-ref", "refs/heads/evil", evil)
    bundle = tmp_path / "side-branch.bundle"
    _git(repo, "bundle", "create", str(bundle), "--all")
    return bundle.read_bytes()


def test_pull_disables_symlinks_even_when_only_a_non_head_branch_has_one(tmp_path):
    job = "job-side-symlink"
    victim = tmp_path / "outside-the-checkout"
    disk = MemDisk()
    disk.put_object(bundle_key(job), _bundle_with_symlink_only_on_side_branch(tmp_path, victim), "application/octet-stream")
    dest = tmp_path / "pulled"

    pull_job(disk, job, dest=dest)

    empty_config = tmp_path / "empty.gitconfig"
    empty_config.write_bytes(b"")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(empty_config))
    checkout = subprocess.run(
        ["git", "-C", str(dest), "checkout", "-q", "evil"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert checkout.returncode == 0, checkout.stderr
    if os.name != "nt":
        assert not (dest / "link").is_symlink()
    configured = subprocess.run(
        ["git", "-C", str(dest), "config", "--get", "core.symlinks"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert configured.stdout.strip() == "false"
