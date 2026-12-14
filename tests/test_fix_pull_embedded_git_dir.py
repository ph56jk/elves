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


def _bundle_with_refs(
    tmp_path: Path, trees: dict[str, dict[str, str | tuple[str, str]]], *, at_tree: tuple[str, ...] = ()
) -> bytes:
    """A bundle whose every ref (``refs/heads/main``, ``refs/remotes/origin/elf-1/task``, ...) points at a commit of
    its own tree, given as ``path -> text`` or ``path -> (mode, text)`` (a gitlink's text is the commit it names).

    A ref in ``at_tree`` names the tree itself instead (``refs/tags/annotated...``: an annotated tag of the tree)."""
    repo = tmp_path / "hostile.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    for ref, files in trees.items():
        entries = {}
        for path, spec in files.items():
            mode, text = spec if isinstance(spec, tuple) else ("100644", spec)
            entries[path] = (mode, text if mode == "160000" else _git(repo, "hash-object", "-w", "--stdin",
                                                                         data=text.encode("utf-8")))
        tree = _mktree(repo, entries)
        if ref in at_tree and ref.startswith("refs/tags/annotated"):
            _git(repo, "tag", "-a", "-m", "fixtures", ref.removeprefix("refs/tags/"), tree)
        else:
            _git(repo, "update-ref", ref, tree if ref in at_tree else _git(repo, "commit-tree", tree, "-m", ref))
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
    "ref, where, at_tree",
    [
        ("refs/remotes/origin/elf-1/task", "branch origin/elf-1/task", False),
        ("refs/tags/v1", "tag v1", False),
        ("refs/tags/fixtures", "tag fixtures", True),
        ("refs/tags/annotated", "tag annotated", True),
        ("refs/remotes/origin/elf-2/x", "branch origin/elf-2/x", True),
    ],
    ids=["an elf branch", "a tag", "a tag naming a tree", "an annotated tag of a tree", "a remote ref naming a tree"],
)
def test_pull_refuses_an_embedded_git_repository_at_another_ref(tmp_path, ref, where, at_tree):
    # The elves' branches come with the code and a clone brings the tags: a later `git switch`, or a
    # `git checkout REF -- .` of a ref that names a tree, must not plant one either.
    _folder, files = LAYOUTS["a bare repository's layout"]
    bundle = _bundle_with_refs(
        tmp_path,
        {"refs/heads/main": {"app.js": "console.log('ok')\n"}, ref: {"app.js": "console.log('ok')\n", **files}},
        at_tree=(ref,) if at_tree else (),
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


def _rebundle(tmp_path: Path) -> bytes:
    out = tmp_path / "hostile.bundle"
    _git(tmp_path / "hostile.git", "bundle", "create", str(out), "--all")
    return out.read_bytes()


def test_a_ref_whose_name_is_not_utf8_is_checked_too(tmp_path):
    # git allows any byte above 0x7f in a ref name; refs are peeled by object id, never by a decoded name.
    _folder, files = LAYOUTS["a bare repository's layout"]
    _bundle_with_refs(
        tmp_path,
        {"refs/heads/main": {"app.js": "ok\n"}, "refs/tags/plain": {"app.js": "ok\n", **files}},
    )
    repo = tmp_path / "hostile.git"
    _git(repo, "pack-refs", "--all")
    packed = repo / "packed-refs"
    packed.write_bytes(packed.read_bytes().replace(b"refs/tags/plain", b"refs/tags/pl\xffin"))

    with pytest.raises(UnsafeBundleError, match="embedded git repository evil/ in tag pl"):
        pull_job(_disk_with("job-bytes", _rebundle(tmp_path)), "job-bytes", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_tree_nested_deeper_than_git_walks_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("elves.pull._MAX_TREE_DEPTH", 2)
    bundle = _bundle_with_refs(
        tmp_path,
        {"refs/heads/main": {"app.js": "ok\n"}, "refs/remotes/origin/elf-1/task": {"a/b/c/deep.txt": "deep\n"}},
    )

    with pytest.raises(UnsafeBundleError, match="a/b/c/ in branch origin/elf-1/task is nested deeper than 2 folders"):
        pull_job(_disk_with("job-deep", bundle), "job-deep", dest=tmp_path / "out")


def test_a_tag_of_a_blob_beside_clean_refs_still_pulls(tmp_path):
    _bundle_with_refs(
        tmp_path,
        {"refs/heads/main": {"app.js": "ok\n"}, "refs/tags/v1": {"app.js": "ok\n", "lib/x.js": "x\n"}},
    )
    repo = tmp_path / "hostile.git"
    _git(repo, "update-ref", "refs/tags/notes", _git(repo, "hash-object", "-w", "--stdin", data=b"release notes\n"))

    pull_job(_disk_with("job-blob", _rebundle(tmp_path)), "job-blob", dest=tmp_path / "out")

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
