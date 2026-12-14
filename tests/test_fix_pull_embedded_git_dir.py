"""`elves pull` must refuse a tree that holds a folder git would take for a repository of its own.

git discovers a repository in any folder with ``HEAD`` + ``objects`` + ``refs`` (or ``HEAD`` + ``commondir``) and
honours that folder's config: a ``core.fsmonitor`` there runs a command on a plain ``git status``, which shell prompts
and editors run on their own as soon as someone opens the folder. The pull used to check such a tree out; with real
git 2.56, a ``git status`` inside the pulled folder then ran the command the agent had planted.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from elves.pull import UnsafeBundleError, embedded_git_dirs, pull_job
from test_pull_hardening import _disk_with, _git, _mktree

HEAD = "ref: refs/heads/main\n"
CONFIG = '[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = ..\n\tfsmonitor = "echo pwned; false"\n'
GITLINK = "1" * 40


def _bundle_with_refs(tmp_path: Path, trees: dict[str, dict[str, str | tuple[str, str]]]) -> bytes:
    """A bundle whose every ref (``refs/heads/main``, ``refs/remotes/origin/elf-1/task``, ...) points at a commit of
    its own tree, given as ``path -> text`` or ``path -> (mode, text)`` (a gitlink's text is the commit it names)."""
    repo = tmp_path / "hostile.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    for ref, files in trees.items():
        entries = {}
        for path, spec in files.items():
            mode, text = spec if isinstance(spec, tuple) else ("100644", spec)
            entries[path] = (mode, text if mode == "160000" else _git(repo, "hash-object", "-w", "--stdin",
                                                                         data=text.encode("utf-8")))
        commit = _git(repo, "commit-tree", _mktree(repo, entries), "-m", f"feat: {ref}")
        _git(repo, "update-ref", ref, commit)
    out = tmp_path / "hostile.bundle"
    _git(repo, "bundle", "create", str(out), "--all")
    return out.read_bytes()


LAYOUTS = {
    "a bare repository's layout": (
        "evil",
        {"evil/HEAD": HEAD, "evil/config": CONFIG, "evil/objects/info/keep": "", "evil/refs/heads/keep": ""},
    ),
    "deeper down, in other letter case": (
        "src/vendor/Evil",
        {
            "src/vendor/Evil/head": HEAD,
            "src/vendor/Evil/Config": CONFIG,
            "src/vendor/Evil/OBJECTS/keep": "",
            "src/vendor/Evil/Refs/keep": "",
        },
    ),
    "HEAD with a commondir naming the rest": (
        "d",
        {"d/HEAD": HEAD, "d/commondir": "../x\n", "x/config": CONFIG, "x/objects/keep": "", "x/refs/keep": ""},
    ),
    "objects and refs as plain files": ("evil", {"evil/HEAD": HEAD, "evil/objects": "", "evil/refs": ""}),
    "objects and refs as (empty) submodule folders": (
        "evil",
        {"evil/HEAD": HEAD, "evil/objects": ("160000", GITLINK), "evil/refs": ("160000", GITLINK)},
    ),
}


@pytest.mark.parametrize("folder, files", LAYOUTS.values(), ids=list(LAYOUTS))
def test_pull_refuses_an_embedded_git_repository_and_writes_nothing(tmp_path, folder, files):
    bundle = _bundle_with_refs(tmp_path, {"refs/heads/main": {"app.js": "console.log('ok')\n", **files}})

    with pytest.raises(UnsafeBundleError, match=f"embedded git repository {folder}/ "):
        pull_job(_disk_with("job-nested", bundle), "job-nested", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "ref, where",
    [("refs/remotes/origin/elf-1/task", "branch origin/elf-1/task"), ("refs/tags/v1", "tag v1")],
    ids=["an elf branch", "a tag"],
)
def test_pull_refuses_an_embedded_git_repository_at_another_ref(tmp_path, ref, where):
    # The elves' branches come with the code and a clone brings the tags: a later `git switch` must not plant one.
    _folder, files = LAYOUTS["a bare repository's layout"]
    bundle = _bundle_with_refs(
        tmp_path,
        {"refs/heads/main": {"app.js": "console.log('ok')\n"}, ref: {"app.js": "console.log('ok')\n", **files}},
    )

    with pytest.raises(UnsafeBundleError, match=f"embedded git repository evil/ in {where} "):
        pull_job(_disk_with("job-branch", bundle), "job-branch", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_clean_elf_branch_still_pulls(tmp_path):
    bundle = _bundle_with_refs(
        tmp_path,
        {
            "refs/heads/main": {"app.js": "console.log('ok')\n"},
            "refs/remotes/origin/elf-1/task": {"app.js": "console.log('ok')\n", "docs/HEAD.md": "# head\n"},
        },
    )

    pulled = pull_job(_disk_with("job-clean", bundle), "job-clean", dest=tmp_path / "out")

    assert "origin/elf-1/task" in pulled.branches
    assert (tmp_path / "out" / "app.js").is_file()


@pytest.mark.parametrize(
    "paths",
    [
        ["HEAD", "objects/keep", "refs/keep", "config"],  # the root: the real .git beside them wins
        ["docs/HEAD", "docs/index.md"],  # a HEAD alone
        ["vendor/objects/keep", "vendor/refs/keep", "vendor/config"],  # no HEAD
        ["vendor/HEAD", "vendor/objects/keep"],  # no refs
        ["vendor/HEAD/objects/keep", "vendor/refs/keep"],  # objects is not beside HEAD
    ],
)
def test_folders_that_git_would_not_take_for_a_repository_pass(paths):
    assert embedded_git_dirs(paths) == []
