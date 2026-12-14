"""`elves pull` of an `elves hands --repo` session on an empty repository: a bundle without HEAD, Santa's own.

The clone of an empty repository has no commit, so the exit snapshot (SNAPSHOT_SCRIPT's no-parent branch) goes to
``hands-snapshot`` while HEAD stays unborn, and ``git bundle create --all`` writes no HEAD. Refusing every bundle
without a HEAD commit ("this one was replaced or damaged") lost such a session's work: the pull is refs-only again,
with nothing checked out, and the branches the user checks out by hand are inspected like every other tip.
"""

from __future__ import annotations

import subprocess

import pytest

from elves.hands import SETUP_SCRIPT, SNAPSHOT_BRANCH, SNAPSHOT_SCRIPT
from elves.pull import UnsafeBundleError, pull_job
from test_fix_pull_embedded_git_dir import LAYOUTS, _bundle_with_refs
from test_hands import _git, _git_env, _sh, needs_git_sh
from test_pull_hardening import _disk_with


@needs_git_sh
def test_a_hands_session_on_an_empty_repository_can_be_pulled(tmp_path):
    empty = tmp_path / "empty.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(empty)], check=True)
    work, mount = tmp_path / "work", tmp_path / "workshop"
    env = _git_env(tmp_path, ELVES_WORK=work.as_posix(), ELVES_MOUNT=mount.as_posix(), ELVES_REPO=empty.as_posix(),
                   ELVES_REPO_PUBLIC=empty.as_posix())
    setup = _sh(SETUP_SCRIPT, env)
    assert setup.returncode == 0, setup.stderr
    (work / "app.js").write_text("module.exports = 'made in the session, never committed';\n")  # the agent's work
    bundle = mount / "export" / "repo.bundle"
    snap = _sh(SNAPSHOT_SCRIPT, {**env, "ELVES_BRANCH": SNAPSHOT_BRANCH, "ELVES_BUNDLE": bundle.as_posix()})
    assert snap.returncode == 0, snap.stderr
    heads = _git("bundle", "list-heads", bundle.as_posix(), cwd=tmp_path, env=env).splitlines()
    assert [line.split(" ", 1)[1] for line in heads] == [f"refs/heads/{SNAPSHOT_BRANCH}"]  # and no HEAD

    pulled = pull_job(_disk_with("job-hands", bundle.read_bytes()), "job-hands", dest=tmp_path / "pulled")

    assert pulled.commits == 0 and f"origin/{SNAPSHOT_BRANCH}" in pulled.branches
    saved = _git("show", f"origin/{SNAPSHOT_BRANCH}:app.js", cwd=tmp_path / "pulled", env=env)
    assert saved == "module.exports = 'made in the session, never committed';"
    assert _git("config", "--local", "core.symlinks", cwd=tmp_path / "pulled", env=env) == "false"


def test_a_bundle_without_head_still_has_its_branches_inspected(tmp_path):
    _folder, files = LAYOUTS["a bare repository's layout"]
    # `--all` of a bare repository whose HEAD (refs/heads/main) was never born: the bundle has no HEAD
    bundle = _bundle_with_refs(tmp_path, {f"refs/heads/{SNAPSHOT_BRANCH}": {"app.js": "x\n", **files}})

    with pytest.raises(UnsafeBundleError, match=f"embedded git repository evil/ in branch origin/{SNAPSHOT_BRANCH} "):
        pull_job(_disk_with("job-hostile", bundle), "job-hostile", dest=tmp_path / "out")
    assert not (tmp_path / "out").exists()
