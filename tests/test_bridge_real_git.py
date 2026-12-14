"""Real-git regression harness: bare origin + clone + push through the host's actual ``git``.

The fake sandbox shells accept command lines real git rejects — that is how ``_pushed_head`` could ship
``git rev-parse --short HEAD refs/remotes/origin/<branch>`` (``--short`` implies single-revision verify, so
real git exits 128 "Needed a single revision") and break ``chat_say(attach_commit=True)`` for every pushed
commit. The happy-path regression lives in ``tests/test_fix_attach_commit_real_git.py`` with the bridge fix;
this file pins the refusal contracts, ``elves pull`` and the receipts SHA lookup against real git output.
Everything here uses subprocess real git; the whole module skips without git and a POSIX shell.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from elves.bridge import BridgeCore
from elves.models import ChatMessage, JobMetadata
from elves.pull import bundle_key, pull_job
from elves.receipts import _is_plausible_sha, inspect_bundle_facts, verify_job_receipts
from elves.report import ReportData

from fakes import FakeResult, MemDisk
from posix_shell import posix_shell

SHELL = posix_shell()
pytestmark = pytest.mark.skipif(shutil.which("git") is None or SHELL is None, reason="needs git and a POSIX shell")

_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Elves Test",
    "GIT_AUTHOR_EMAIL": "elves@example.invalid",
    "GIT_COMMITTER_NAME": "Elves Test",
    "GIT_COMMITTER_EMAIL": "elves@example.invalid",
}


@pytest.fixture(autouse=True)
def _git_isolation(tmp_path, monkeypatch):
    """Machine-independent repos: a developer ~/.gitconfig (gpgsign, hooks, aliased init) must not leak in.

    An empty file rather than os.devnull: ``nul`` is not a path MSYS git reads portably on Windows.
    """
    empty = tmp_path / "gitconfig-empty"
    empty.write_bytes(b"")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git_env() -> dict[str, str]:
    # Built per call so the per-test isolation fixture above is picked up.
    return {**os.environ, **_GIT_IDENTITY}


def _git(*args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=_git_env(), capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


class LocalShellSandbox:
    """Sandbox double that really executes the bridge's shell command strings on the host.

    ``_pushed_head`` builds one shell command and runs it through the sandbox; only a real shell plus
    real git can pin the exact CLI semantics (what FakeGit accepts is whatever its author believed).
    """

    def __init__(self) -> None:
        self.commands: list[str] = []

    def exec(self, command: str, *, cwd=None, env=None, timeout_seconds=None, **_):
        self.commands.append(command)
        merged = dict(os.environ)
        if env:
            merged.update({k: str(v) for k, v in env.items()})
        done = subprocess.run(
            [SHELL, "-c", command],
            cwd=cwd,
            env=merged,
            capture_output=True,
            text=True,
            timeout=timeout_seconds or 60,
            check=False,
        )
        return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)


def _clone_with_pushed_branch(tmp_path: Path, branch: str = "elf-1/draw") -> tuple[Path, Path]:
    """``(bare_origin, clone)`` where ``branch`` has one commit pushed and fetched."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], env=_git_env(), check=True, capture_output=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], env=_git_env(), check=True, capture_output=True)
    _git("checkout", "-q", "-b", branch, cwd=clone)
    (clone / "lib").mkdir()
    (clone / "lib" / "draw.js").write_text("export function draw() {}\n", encoding="utf-8")
    (clone / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
    _git("add", "-A", cwd=clone)
    _git("commit", "-q", "-m", "feat: draw", cwd=clone)
    _git("push", "-q", "origin", branch, cwd=clone)
    _git("fetch", "-q", "origin", cwd=clone)
    return origin, clone


def _bridge(clone: Path, agent: str = "elf-1") -> tuple[BridgeCore, MemDisk]:
    disk = MemDisk()
    core = BridgeCore(
        LocalShellSandbox(), disk, job_id="job-real-git", agent=agent, cwd=str(clone), team=["elf-1", "santa"]
    )
    return core, disk


def _chat_messages(disk: MemDisk) -> list[dict]:
    keys = [k for k in disk.store if k.startswith("jobs/job-real-git/chat/")]
    return [json.loads(disk.store[k]) for k in sorted(keys)]


# --------------------------------------------------------------------------- chat_say attach_commit


def test_attach_commit_refuses_when_head_is_not_pushed(tmp_path):
    """The guard must keep firing after the fix: a commit only in the clone is not pushed work."""
    _origin, clone = _clone_with_pushed_branch(tmp_path)
    (clone / "wip.js").write_text("// work in progress\n", encoding="utf-8")
    _git("add", "-A", cwd=clone)
    _git("commit", "-q", "-m", "wip: not yet pushed", cwd=clone)
    core, disk = _bridge(clone)

    out = core.chat_say("claiming unpushed work", attach_commit=True)

    assert out.startswith("ERROR:"), f"unpushed HEAD must not produce a verified handoff: {out}"
    assert "push" in out.lower()
    assert _chat_messages(disk) == []


def test_attach_commit_refuses_when_origin_branch_is_behind_or_ahead(tmp_path):
    """A HEAD that matches no current origin ref is not 'what was pushed', either direction."""
    origin, clone = _clone_with_pushed_branch(tmp_path)
    # Move origin ahead through a second clone so our pushed-at-checkout HEAD no longer matches.
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], env=_git_env(), check=True, capture_output=True)
    _git("checkout", "-q", "elf-1/draw", cwd=other)
    (other / "other.js").write_text("// someone else\n", encoding="utf-8")
    _git("add", "-A", cwd=other)
    _git("commit", "-q", "-m", "other: moved the branch", cwd=other)
    _git("push", "-q", "origin", "elf-1/draw", cwd=other)
    core = BridgeCore(
        LocalShellSandbox(), MemDisk(), job_id="job-real-git", agent="elf-1", cwd=str(clone), team=None
    )
    _git("fetch", "-q", "origin", cwd=clone)  # clone now knows origin/elf-1/draw moved ahead of HEAD

    out = core.chat_say("stale claim", attach_commit=True)

    assert out.startswith("ERROR:"), f"stale HEAD must not verify: {out}"


# --------------------------------------------------------------------------- pull (real git bundle)


def _committing_repo(tmp_path: Path) -> tuple[Path, bytes, str, str]:
    """A repo with a merged elf branch and its ``--all`` bundle; returns (repo, bundle, head_sha, elf_sha)."""
    repo = tmp_path / "src"
    repo.mkdir()
    _git("init", "-q", "-b", "main", str(repo))
    (repo / "lib").mkdir()
    (repo / "lib" / "draw.js").write_text("export function draw() {}\n", encoding="utf-8")
    (repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "chore: init", cwd=repo)
    _git("checkout", "-q", "-b", "elf-1/draw", cwd=repo)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "draw.test.js").write_text("import { draw } from '../lib/draw.js';\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "feat: draw tests", cwd=repo)
    elf_sha = _git("rev-parse", "HEAD", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)
    _git("merge", "--no-ff", "-q", "-m", "Merge elf-1/draw", "elf-1/draw", cwd=repo)
    head_sha = _git("rev-parse", "HEAD", cwd=repo)
    bundle = tmp_path / "repo.bundle"
    _git("bundle", "create", str(bundle), "--all", cwd=repo)
    return repo, bundle.read_bytes(), head_sha, elf_sha


def test_pull_job_roundtrip_matches_real_git_truth(tmp_path):
    _repo, bundle_bytes, head_sha, elf_sha = _committing_repo(tmp_path)
    disk = MemDisk()
    job_id = "job-real-pull"
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")

    pulled = pull_job(disk, job_id, dest=tmp_path / "exported")

    real_count = int(_git("rev-list", "--count", "HEAD", cwd=tmp_path / "exported"))
    assert pulled.commits == real_count == 3
    # Branch names exactly as real git reports them in a clone-from-bundle: remote refs keep their
    # ``origin/`` prefix (there is no local ``elf-1/draw`` until it is checked out).
    # ``origin/HEAD`` (short name ``origin``) is a pointer, not a branch: the pull leaves it out of the list.
    real_branches = set(_git("branch", "-a", "--format=%(refname:short)", cwd=tmp_path / "exported").splitlines())
    assert set(pulled.branches) == real_branches - {"origin"}
    assert "origin/elf-1/draw" in pulled.branches
    assert "main" in pulled.branches
    # The merge graph carries the real short SHAs real git would print.
    assert head_sha[:7] in pulled.graph
    assert elf_sha[:7] in pulled.graph
    checked_out = tmp_path / "exported"
    assert (checked_out / "tests" / "draw.test.js").read_text(encoding="utf-8").startswith("import { draw }")
    # HEAD of the checkout is the real merge commit.
    assert _git("rev-parse", "HEAD", cwd=checked_out) == head_sha


# --------------------------------------------------------------------------- receipts SHA lookup


def test_receipts_sha_lookup_matches_real_git_and_contradicts_foreign_shas(tmp_path):
    _repo, bundle_bytes, head_sha, elf_sha = _committing_repo(tmp_path)
    disk = MemDisk()
    job_id = "job-real-receipts"
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")

    facts = inspect_bundle_facts(disk, job_id)

    assert facts.available
    assert facts.commit_shas == {
        sha.lower()
        for sha in _git("log", "--all", "--format=%H", cwd=tmp_path / "src").splitlines()
    }
    assert {head_sha, elf_sha} <= facts.commit_shas
    assert facts.branches == {"main", "elf-1/draw"}
    assert {"lib/draw.js", "package.json", "tests/draw.test.js"} <= facts.head_files

    # A real commit that exists on this machine but NOT in the bundle must be contradicted.
    # Receipts deliberately ignores all-digit (and short all-alpha) tokens as implausible SHAs, and real
    # git SHAs are random hex (~4% all-digit at 7 chars): amend until the foreign SHA is a plausible one.
    _git("checkout", "-q", "-b", "elf-1/late", cwd=tmp_path / "src")
    foreign_sha = ""
    for attempt in range(20):
        (tmp_path / "src" / "late.js").write_text(f"// after the bundle, take {attempt}\n", encoding="utf-8")
        _git("add", "-A", cwd=tmp_path / "src")
        if attempt:
            _git("commit", "-q", "--amend", "--no-edit", cwd=tmp_path / "src")
        else:
            _git("commit", "-q", "-m", "late: after bundling", cwd=tmp_path / "src")
        foreign_sha = _git("rev-parse", "HEAD", cwd=tmp_path / "src")
        if _is_plausible_sha(foreign_sha[:7]):
            break
    assert _is_plausible_sha(foreign_sha[:7]), "could not roll a plausible foreign SHA in 20 tries"
    assert foreign_sha not in facts.commit_shas

    data = ReportData(
        job_id=job_id,
        meta=JobMetadata(job_id=job_id, task="Demo", created_at="now", status="done"),
        summary={"status": "done"},
        board=[],
        chat=[
            ChatMessage(ts_ms=1000, agent="elf-1", message=f"draw tests pushed at {elf_sha[:7]}"),
            ChatMessage(ts_ms=2000, agent="elf-1", message=f"late work pushed at {foreign_sha[:7]}"),
        ],
        tool_logs={},
    )

    rep = verify_job_receipts(data, bundle_facts=facts)

    verdicts = {(c.kind, c.claim): c.verdict for c in rep.claims if c.kind == "commit"}
    verified = [claim for (_kind, claim), verdict in verdicts.items() if verdict == "verified"]
    contradicted = [claim for (_kind, claim), verdict in verdicts.items() if verdict == "contradicted"]
    assert any(elf_sha[:7] in claim for claim in verified), verdicts
    assert any(foreign_sha[:7] in claim for claim in contradicted), verdicts
