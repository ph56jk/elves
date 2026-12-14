"""Receipts commit truth: what counts as a recorded commit, and what the git bundle inspection may cost the laptop."""

from __future__ import annotations

from elves.models import ChatMessage
from elves.receipts import BundleFacts, verify_job_receipts
from elves.report import ReportData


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
