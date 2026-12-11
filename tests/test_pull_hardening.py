"""`elves pull` must never run repository code on the laptop and must never leave a half-written destination.

The hostile bundles are built with git plumbing (``mktree``/``commit-tree``), so the tests work on case-insensitive
file systems and without symlink privileges.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.cli import app
from elves.config import Settings
from elves.pull import UnsafeBundleError, bundle_key, inspect_tree, pull_job
from fakes import MemDisk

runner = CliRunner()
IDENT = ["-c", "user.name=santa", "-c", "user.email=santa@elves.local"]


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    res = subprocess.run(["git", "-C", str(repo), *IDENT, *args], input=data, capture_output=True, check=True)
    return res.stdout.decode("utf-8").strip()


def _mktree(repo: Path, entries: dict[str, tuple[str, str]]) -> str:
    """Nested trees from ``path -> (mode, object)`` with ``git mktree`` (which validates no path)."""
    lines, subdirs = [], {}
    for path, (mode, obj) in entries.items():
        head, sep, rest = path.partition("/")
        if sep:
            subdirs.setdefault(head, {})[rest] = (mode, obj)
        else:
            lines.append(f"{mode} {'commit' if mode == '160000' else 'blob'} {obj}\t{head}")
    lines += [f"040000 tree {_mktree(repo, sub)}\t{name}" for name, sub in subdirs.items()]
    return _git(repo, "mktree", data=("\n".join(lines) + "\n").encode("utf-8"))


def _bundle(tmp_path: Path, files: dict[str, str | tuple[str, str]], message: str = "feat: elf work") -> bytes:
    """A bundle whose single commit has ``files`` (``path -> text`` or ``path -> (mode, text)``)."""
    repo = tmp_path / "hostile.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    entries = {}
    for path, spec in files.items():
        mode, text = spec if isinstance(spec, tuple) else ("100644", spec)
        obj = text if mode == "160000" else _git(repo, "hash-object", "-w", "--stdin", data=text.encode("utf-8"))
        entries[path] = (mode, obj)
    commit = _git(repo, "commit-tree", _mktree(repo, entries), "-m", message)
    _git(repo, "update-ref", "refs/heads/main", commit)
    out = tmp_path / "hostile.bundle"
    _git(repo, "bundle", "create", str(out), "--all")
    return out.read_bytes()


def _disk_with(job_id: str, bundle: bytes) -> MemDisk:
    disk = MemDisk()
    disk.put_object(bundle_key(job_id), bundle, "application/octet-stream")
    return disk


def test_pull_runs_no_filter_driver_or_hook_from_any_git_config(tmp_path, monkeypatch):
    # git-lfs installs exactly this shape in the system config (filter.lfs.* with required=true); a repository only
    # has to name the driver in .gitattributes for git to run it during checkout.
    marker = tmp_path / "markers"
    marker.mkdir()
    hooks = tmp_path / "user-hooks"
    hooks.mkdir()
    hook = hooks / "post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch '{(marker / 'hook').as_posix()}'\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    user_config = tmp_path / "user.gitconfig"
    user_config.write_text(
        '[filter "evil"]\n'
        f"\tsmudge = \"touch '{(marker / 'smudge').as_posix()}'; cat\"\n"
        "\tclean = cat\n"
        "\trequired = true\n"
        f"[core]\n\thooksPath = {hooks.as_posix()}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user_config))
    bundle = _bundle(tmp_path, {".gitattributes": "* filter=evil\n", "server.js": "console.log('ok')\n"})

    pulled = pull_job(_disk_with("job-filters", bundle), "job-filters", dest=tmp_path / "out")

    assert list(marker.iterdir()) == []
    assert (tmp_path / "out" / "server.js").read_text(encoding="utf-8") == "console.log('ok')\n"
    assert pulled.commits == 1 and pulled.warnings == []


def test_pull_ignores_an_inherited_git_dir(tmp_path, monkeypatch):
    # Run from a git hook (or any shell exporting GIT_DIR), a plain `git clone` writes the new .git there instead.
    bundle = _bundle(tmp_path, {"README.md": "# Demo\n"})
    elsewhere = tmp_path / "someone-elses.git"
    monkeypatch.setenv("GIT_DIR", str(elsewhere))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))

    pulled = pull_job(_disk_with("job-env", bundle), "job-env", dest=tmp_path / "out")

    assert not elsewhere.exists()
    assert (tmp_path / "out" / ".git").is_dir()
    assert (tmp_path / "out" / "README.md").is_file()
    assert pulled.commits == 1


@pytest.mark.parametrize(
    "files",
    [
        {"README.md": "one\n", "readme.md": "two\n"},
        {"Docs/a.md": "a\n", "docs/b.md": "b\n"},
        {"src/App.js": "a\n", "src/app.js": "b\n", "ok.txt": "fine\n"},
    ],
    ids=["file-file", "dir-dir", "nested"],
)
def test_pull_refuses_case_colliding_trees_and_writes_nothing(tmp_path, files):
    bundle = _bundle(tmp_path, files)
    disk = _disk_with("job-case", bundle)

    fresh = tmp_path / "fresh"
    with pytest.raises(UnsafeBundleError, match="differ only in case"):
        pull_job(disk, "job-case", dest=fresh)
    assert not fresh.exists()

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UnsafeBundleError):
        pull_job(disk, "job-case", dest=empty)
    assert empty.is_dir() and list(empty.iterdir()) == []


def test_pull_checks_out_symlinks_as_plain_files_and_flags_escaping_ones(tmp_path, monkeypatch):
    bundle = _bundle(
        tmp_path,
        {
            "README.md": "# Demo\n",
            "steal": ("120000", "../../../.ssh/id_ed25519"),
            "docs/readme-link": ("120000", "../README.md"),
        },
    )
    disk = _disk_with("job-links", bundle)

    pulled = pull_job(disk, "job-links", dest=tmp_path / "out")

    out = tmp_path / "out"
    assert not (out / "steal").is_symlink()
    assert (out / "steal").read_text(encoding="utf-8") == "../../../.ssh/id_ed25519"
    assert not (out / "docs" / "readme-link").is_symlink()
    [note] = pulled.warnings
    assert "2 symlink(s) checked out as plain files" in note
    assert "steal -> ../../../.ssh/id_ed25519 (points outside the repository)" in note
    assert "docs/readme-link -> ../README.md;" in note  # stays inside: listed, not flagged
    assert note.count("points outside") == 1
    config = subprocess.run(
        ["git", "-C", str(out), "config", "--local", "core.symlinks"], capture_output=True, text=True, check=True
    )
    assert config.stdout.strip() == "false"  # later checkouts in this clone stay symlink-free too

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    res = runner.invoke(app, ["pull", "job-links", str(tmp_path / "cli-out")])
    assert res.exit_code == 0, res.output
    assert "Warning: 2 symlink(s)" in res.output
    assert "points outside the repository" in res.output


def test_pull_refuses_a_dotgit_lookalike_tree(tmp_path):
    bundle = _bundle(tmp_path, {".GIT/hooks/post-checkout": "#!/bin/sh\necho pwned\n", "a.txt": "a\n"})
    with pytest.raises(RuntimeError):
        pull_job(_disk_with("job-dotgit", bundle), "job-dotgit", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("mode", "path"),
    [("100644", ".GIT/config"), ("100644", "a/.git/hooks/x"), ("100644", "GIT~1/x"), ("100644", ".git. /x")],
)
def test_inspect_tree_flags_dotgit_lookalikes(mode, path):
    problems, _, _ = inspect_tree([(mode, "0" * 40, path)])
    assert problems and "unsafe path" in problems[0]


def test_inspect_tree_reports_submodules_without_fetching():
    problems, warnings, symlinks = inspect_tree([("160000", "1" * 40, "vendor/lib"), ("100644", "2" * 40, "a.js")])
    assert problems == [] and symlinks == []
    assert warnings == ["Submodule vendor/lib was not fetched (pull never fetches submodules)."]


def test_pull_decodes_non_ascii_history_as_utf8(tmp_path):
    message = "feat: Ánh sáng cho cây thông ✓ 🎄"
    bundle = _bundle(tmp_path, {"README.md": "# Giáng sinh\n"}, message=message)
    pulled = pull_job(_disk_with("job-utf8", bundle), "job-utf8", dest=tmp_path / "out")
    assert message in pulled.graph


@pytest.mark.parametrize("job_id", ["../escape", "a/b", "a\\b", "-rf", "", "..", "/abs"])
def test_pull_rejects_job_ids_that_are_not_plain_names(tmp_path, monkeypatch, job_id):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="Invalid job id"):
        pull_job(MemDisk(), job_id)
    assert list(tmp_path.iterdir()) == []


def test_pull_tells_a_network_error_apart_from_a_missing_bundle(tmp_path):
    class FlakyDisk:
        def get_object(self, key):
            raise ConnectionError("connection reset by peer")

    with pytest.raises(ConnectionError):
        pull_job(FlakyDisk(), "job-1", dest=tmp_path / "a")
    assert not (tmp_path / "a").exists()

    class S3404:
        def get_object(self, key):
            exc = Exception("S3 GetObject failed: 404 NoSuchKey")
            exc.status, exc.code = 404, "NoSuchKey"
            raise exc

    with pytest.raises(FileNotFoundError, match="No git bundle found for job job-1"):
        pull_job(S3404(), "job-1", dest=tmp_path / "b")
    assert not (tmp_path / "b").exists()


def test_pull_fails_clearly_without_git(tmp_path, monkeypatch):
    monkeypatch.setattr("elves.pull.shutil.which", lambda name: None)
    with pytest.raises(RuntimeError, match="git was not found on PATH"):
        pull_job(SimpleNamespace(get_object=lambda key: b""), "job-1", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_pull_cleans_up_after_a_corrupt_bundle(tmp_path):
    disk = _disk_with("job-bad", b"# v2 git bundle\nnot really\n")
    with pytest.raises(RuntimeError, match="git clone of bundle failed"):
        pull_job(disk, "job-bad", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize(
    "bad_path",
    [
        ".\u200cgit/config",
        "a/.g\u200dit/hooks/x",
        ".\ufeffgit/config",
        "a:b",
        ".git::$INDEX_ALLOCATION/hooks/x",
        "bad\x01name",
    ],
)
def test_inspect_tree_blocks_zero_width_dotgit_ads_and_control_chars(bad_path: str) -> None:
    problems, _, _ = inspect_tree([("100644", "0" * 40, bad_path)])
    assert problems and "unsafe path" in problems[0]


def test_pull_timeout_raises_clear_error_and_discards_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disk = _disk_with("job-timeout", b"bundle-bytes")

    def slow_git(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout", 120))

    monkeypatch.setattr("elves.pull.subprocess.run", slow_git)
    dest = tmp_path / "out"
    with pytest.raises(RuntimeError, match="timed out after"):
        pull_job(disk, "job-timeout", dest=dest)
    assert not dest.exists()
