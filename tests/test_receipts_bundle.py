"""Receipts commit truth: what counts as a recorded commit, and what the git bundle inspection may cost the laptop."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import elves.receipts as receipts
from elves.models import ChatMessage
from elves.pull import bundle_key
from elves.receipts import BundleFacts, inspect_bundle_facts, verify_job_receipts
from elves.report import ReportData
from tests.fakes import MemDisk

JOB = "20261214-receipts-bundle"
IDENT = ["-c", "user.name=santa", "-c", "user.email=santa@elves.local"]


def _git(repo: Path, *args: str, data: bytes | None = None) -> str:
    res = subprocess.run(["git", "-C", str(repo), *IDENT, *args], input=data, capture_output=True, check=True)
    return res.stdout.decode("utf-8").strip()


def _bare_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "santa.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    return repo


def _file_tree(repo: Path, name: str = "README.md") -> str:
    blob = _git(repo, "hash-object", "-w", "--stdin", data=b"hello\n")
    return _git(repo, "mktree", data=f"100644 blob {blob}\t{name}\n".encode())


def _commit(repo: Path, tree: str, message: str, *parents: str) -> str:
    return _git(repo, "commit-tree", tree, *(arg for parent in parents for arg in ("-p", parent)), "-m", message)


def _tree_bomb(repo: Path, depth: int) -> str:
    """A tree of 10**depth paths (``3/1/4/f``...) made of depth + 2 objects: each level names the one below ten times."""
    tree = _file_tree(repo, "f")
    for _ in range(depth):
        tree = _git(repo, "mktree", data="".join(f"040000 tree {tree}\t{i}\n" for i in range(10)).encode())
    return tree


def _disk_with_bundle(tmp_path: Path, repo: Path) -> MemDisk:
    bundle = tmp_path / "repo.bundle"
    _git(repo, "bundle", "create", str(bundle), "--all")
    disk = MemDisk()
    disk.put_object(bundle_key(JOB), bundle.read_bytes(), "application/octet-stream")
    return disk


def _commit_verdicts(data: ReportData, facts: BundleFacts | None = None) -> dict[str, tuple[str, str]]:
    rep = verify_job_receipts(data, bundle_facts=facts)
    return {c.claim: (c.verdict, c.evidence) for c in rep.claims if c.kind == "commit"}


def _chat(*messages: str) -> list[ChatMessage]:
    return [ChatMessage(ts_ms=1000 + i, agent="elf-1", message=text) for i, text in enumerate(messages)]


def test_a_sha_quoted_in_an_agent_written_subject_is_not_a_recorded_commit():
    # Only the SHA that leads a recorded commit line or a merge-graph line is a commit; the rest is agent text.
    summary = {
        "commits_by_agent": {"elf-1": ["1a2b3c4 fix: same as c0ffee1"]},
        "merge_graph": "*   5e6f7a8 (HEAD -> main) Merge elf-1/store: see deadbee1\n|\\\n| * 1a2b3c4 fix: same as c0ffee1",
    }
    data = ReportData(
        job_id="20261214-subject-sha",
        summary=summary,
        chat=_chat("READY store c0ffee1", "merged at deadbee1", "pushed 1a2b3c4 and merged 5e6f7a8"),
    )
    verdicts = _commit_verdicts(data)
    assert verdicts["commit c0ffee1"][0] == "contradicted"
    assert verdicts["commit deadbee1"][0] == "contradicted"
    assert verdicts["commit 1a2b3c4"][0] == "verified"
    assert verdicts["commit 5e6f7a8"][0] == "verified"


def test_with_the_bundle_inspected_only_its_commits_are_truth():
    data = ReportData(
        job_id="20261214-bundle-sha",
        summary={"commits_by_agent": {"elf-1": ["1a2b3c4 fix: same as c0ffee1"]}},
        chat=_chat("READY store c0ffee1", "pushed 1a2b3c4"),
    )
    facts = BundleFacts(available=True, commit_shas=frozenset({"1a2b3c4" + "0" * 33}))
    verdicts = _commit_verdicts(data, facts)
    assert verdicts["commit c0ffee1"] == ("contradicted", "commit c0ffee1 not found in git bundle")
    assert verdicts["commit 1a2b3c4"] == ("verified", "commit 1a2b3c4 present in git bundle")


def test_a_claim_longer_than_a_recorded_abbreviated_sha_is_not_verified():
    data = ReportData(
        job_id="20261214-long-claim",
        summary={"commits_by_agent": {"elf-1": ["c0ffee1 add store"]}},
        chat=_chat("pushed at c0ffee1234", "commit c0ffee1 is in"),
    )
    verdicts = _commit_verdicts(data)
    assert verdicts["commit c0ffee1234"] == (
        "unverifiable",
        "commit c0ffee1234 extends a recorded short SHA, but no full bundle history is available",
    )
    assert verdicts["commit c0ffee1"] == ("verified", "commit c0ffee1 present in recorded commits")

    # The bundle records full SHAs, so a longer claim that starts one of them is proven.
    facts = BundleFacts(available=True, commit_shas=frozenset({"c0ffee1234" + "a" * 30}))
    assert _commit_verdicts(data, facts)["commit c0ffee1234"][0] == "verified"


def test_commits_reachable_only_from_remote_tracking_refs_are_bundle_truth(tmp_path):
    # Santa's bundle holds refs/heads/main plus refs/remotes/origin/elf-N/* for the branches it fetched; the commits
    # of a branch that was never merged are reachable from its remote-tracking ref only.
    repo = _bare_repo(tmp_path)
    tree = _file_tree(repo)
    base = _commit(repo, tree, "init")
    first = _commit(repo, tree, "store: first", base)
    tip = _commit(repo, tree, "store: second", first)
    _git(repo, "update-ref", "refs/heads/main", base)
    _git(repo, "update-ref", "refs/remotes/origin/elf-2/store", tip)

    facts = inspect_bundle_facts(_disk_with_bundle(tmp_path, repo), JOB)
    assert facts.available
    assert {base, first, tip} <= facts.commit_shas
    assert {"main", "elf-2/store"} <= facts.branches
    assert facts.head_files == {"README.md"}  # HEAD (main) of the bare mirror is still listed

    data = ReportData(job_id=JOB, chat=_chat(f"pushed at {first[:12]}"))
    assert _commit_verdicts(data, facts)[f"commit {first[:12]}"] == ("verified", f"commit {first[:7]} present in git bundle")


@pytest.mark.parametrize("separator", ["\u2028", "\x85", "\u2029"])
def test_a_ref_name_cannot_forge_a_commit_or_a_branch_of_the_bundle(tmp_path, separator):
    # `git bundle list-heads` ends each record with "\n" and puts one space between SHA and ref; a ref name may hold
    # U+2028, U+0085, U+2029 or a Unicode space (git check-ref-format accepts them), so an elf can push a branch
    # whose name splitlines() and split() read as a second "<sha> <ref>" record.
    repo = _bare_repo(tmp_path)
    first = _commit(repo, _file_tree(repo), "init")
    _git(repo, "update-ref", "refs/heads/main", first)
    forged = "c0ffee1" + "0" * 33
    _git(repo, "update-ref", f"refs/remotes/origin/elf-1/x{separator}{forged}\u3000refs/remotes/origin/elf-2/api", first)

    facts = inspect_bundle_facts(_disk_with_bundle(tmp_path, repo), JOB)
    assert facts.available
    assert first in facts.commit_shas
    assert forged not in facts.commit_shas
    assert "elf-2/api" not in facts.branches
    data = ReportData(
        job_id=JOB, summary={"status": "done"}, chat=[ChatMessage(ts_ms=1, agent="elf-2", message="pushed elf-2/api at c0ffee1")]
    )
    verdicts = {c.claim: c.verdict for c in verify_job_receipts(data, bundle_facts=facts).claims}
    assert verdicts == {"commit c0ffee1": "contradicted", "branch elf-2/api": "contradicted"}


def test_a_tree_bomb_bundle_is_cut_off_instead_of_listed_whole(tmp_path):
    # A bundle of a few hundred bytes whose HEAD lists a million paths: the listing stops at the cap.
    repo = _bare_repo(tmp_path)
    commit = _commit(repo, _tree_bomb(repo, 6), "one commit, a million paths")
    _git(repo, "update-ref", "refs/heads/main", commit)

    facts = inspect_bundle_facts(_disk_with_bundle(tmp_path, repo), JOB)
    assert len(facts.head_files) == 0  # no partial list either
    assert facts.head_files_complete is False
    assert facts.available and commit in facts.commit_shas and "main" in facts.branches


def test_the_listing_byte_cap_and_the_commit_cap_hold(tmp_path, monkeypatch):
    repo = _bare_repo(tmp_path)
    tree = _tree_bomb(repo, 2)  # 100 paths of 6 bytes each with the NUL (0/0/f)
    commits = [_commit(repo, tree, "c0")]
    for i in range(1, 4):
        commits.append(_commit(repo, tree, f"c{i}", commits[-1]))
    _git(repo, "update-ref", "refs/heads/main", commits[-1])
    disk = _disk_with_bundle(tmp_path, repo)

    facts = inspect_bundle_facts(disk, JOB)
    assert len(facts.head_files) == 100 and "9/9/f" in facts.head_files and facts.head_files_complete
    assert set(commits) <= facts.commit_shas

    monkeypatch.setattr(receipts, "MAX_TREE_LISTING_BYTES", 300)
    monkeypatch.setattr(receipts, "MAX_BUNDLE_COMMITS", 2)
    capped = inspect_bundle_facts(disk, JOB)
    assert capped.head_files == frozenset() and capped.head_files_complete is False
    assert capped.commit_shas == {commits[3], commits[2]}  # git log stops after the newest two


def test_file_claims_are_not_contradicted_when_the_head_tree_could_not_be_listed_whole():
    """A capped listing (tree bomb) leaves head_files empty: that is no file truth, so nothing is 'not found'."""
    facts = BundleFacts(available=True, commit_shas=frozenset({"a" * 40}), head_files_complete=False)
    data = ReportData(job_id=JOB, chat=[ChatMessage(ts_ms=1, agent="elf-1", message="pushed src/store.js and tests")])
    claims = [c for c in verify_job_receipts(data, bundle_facts=facts).claims if c.kind == "file"]
    assert [c.verdict for c in claims] == ["unverifiable"], claims

    data.summary = {"ownership_checks": [{"agent": "elf-1", "branch": "elf-1/store", "touched": ["src/store.js"]}]}
    claims = [c for c in verify_job_receipts(data, bundle_facts=facts).claims if c.kind == "file"]
    assert [c.verdict for c in claims] == ["verified"], claims


def test_file_claims_are_not_contradicted_when_the_bundle_has_no_head_commit(tmp_path):
    """A bundle without HEAD (`elves hands` on an empty repository writes one) has no HEAD tree to look a file up in:
    an empty listing of it is no file truth, so a file on the elf's branch is not "not found in bundle HEAD"."""
    repo = _bare_repo(tmp_path)
    src = _git(repo, "mktree", data=f"040000 tree {_file_tree(repo, 'store.js')}\tsrc\n".encode())
    tip = _commit(repo, src, "store")
    _git(repo, "update-ref", "refs/remotes/origin/elf-1/store", tip)
    bundle = tmp_path / "repo.bundle"
    _git(repo, "bundle", "create", str(bundle), "refs/remotes/origin/elf-1/store")  # no HEAD in the bundle
    disk = MemDisk()
    disk.put_object(bundle_key(JOB), bundle.read_bytes(), "application/octet-stream")

    facts = inspect_bundle_facts(disk, JOB)
    assert facts.available and tip in facts.commit_shas and "elf-1/store" in facts.branches
    assert facts.head_files == frozenset()

    data = ReportData(job_id=JOB, chat=[ChatMessage(ts_ms=1, agent="elf-1", message="pushed src/store.js and tests")])
    claims = [c for c in verify_job_receipts(data, bundle_facts=facts).claims if c.kind == "file"]
    assert [(c.verdict, c.evidence) for c in claims] == [
        ("unverifiable", "the git bundle has no HEAD commit, and there is no touched-files list")
    ], claims

    data.summary = {"ownership_checks": [{"agent": "elf-1", "branch": "elf-1/store", "touched": ["src/store.js"]}]}
    claims = [c for c in verify_job_receipts(data, bundle_facts=facts).claims if c.kind == "file"]
    assert [c.verdict for c in claims] == ["verified"], claims
