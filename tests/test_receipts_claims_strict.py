"""Stricter receipts claims: what is not a claim is not checked, and indirect evidence is never ``verified``."""

from __future__ import annotations

import json

from elves.models import BoardEntry, ChatMessage
from elves.receipts import BundleFacts, verify_job_receipts
from elves.report import ReportData, collect_report_data
from tests.fakes import E2EHarness

FACTS = BundleFacts(
    available=True,
    commit_shas=frozenset({"1a2b3c4" + "0" * 33}),
    branches=frozenset({"main", "elf-1/store-r2"}),
    head_files=frozenset({"package.json", "src/store.js", "tests/store.test.js"}),
)
SUMMARY = {
    "status": "done",
    "tests_passed": True,
    "test_counts": {"passed": 12, "failed": 0, "skipped": 0, "total": 12},
    "app_url": "https://3000-demo.example.invalid",
}


def _chat_claims(rep, index: int) -> list[tuple[str, str]]:
    return [(c.kind, c.verdict) for c in rep.by_chat_index().get(index, [])]


# ----------------------------------------------------------------------------------- Santa's orchestrator notices


def test_santa_orchestrator_notices_are_not_checked_as_santa_claims():
    # The templates orchestrator.py posts as "santa": retries, brain switches, reviews, ownership and post-run checks,
    # repair rounds and rejected plans. They quote failure reasons and reviewer notes, not claims of Santa's.
    notices = [
        "@elf-1 failed store on claude: elf-1 did not push origin/elf-1/store; nothing to merge. Retrying it with claude.",
        "@elf-1 switched from claude to codex for store (attempt 2): elf-1 did not push origin/elf-1/store; nothing to merge",
        "@elf-1 review (claude) requested changes on elf-1/store-r2: the README says 40 passed, 0 failed; add a test",
        "Review skipped for elf-1/store-r2 (claude): reviewer exited with code 1",
        "Review (claude) approved elf-1/store-r2.",
        "Ownership check: @elf-1 (elf-1/store-r2) touched outside owns: README.md",
        "WARNING: Post-run check failed for elf-1 (codex): empty working directory contains 1 unexpected item(s): notes.txt",
        "Repair round 1: merging origin/elf-1/store-r2 into main produced conflicts",
        "Plan attempt 1 rejected (3s): store (elf-1) neither depends on nor provides for another task; connect every "
        "task. Replanning...",
    ]
    own = ["Merged @elf-1/store-r2. Tests PASSED.", "The app is live at https://3000-demo.example.invalid"]
    data = ReportData(
        job_id="20261214-santa-notices",
        summary=SUMMARY,
        chat=[ChatMessage(ts_ms=1000 + i, agent="santa", message=text) for i, text in enumerate(notices + own)],
    )
    rep = verify_job_receipts(data, bundle_facts=FACTS)
    assert {i: _chat_claims(rep, i) for i in range(len(notices)) if _chat_claims(rep, i)} == {}
    # Santa's own merge, test and app URL claims are still checked.
    assert _chat_claims(rep, len(notices)) == [("branch", "verified"), ("tests", "verified")]
    assert _chat_claims(rep, len(notices) + 1) == [("app_url", "verified")]
    assert rep.contradicted == 0


def test_e2e_reviewer_notes_quoted_by_santa_are_not_santa_claims(monkeypatch):
    h = E2EHarness(monkeypatch)

    def review_runner(*, slot, **_kw):
        if slot == "elf-2":
            finding = {"file": "src/api.js", "line": 8, "severity": "medium",
                       "summary": "the README says 40 passed, 0 failed but no test sends an empty wish"}
            return json.dumps({"verdict": "request_changes", "findings": [finding]})
        return json.dumps({"verdict": "approve", "findings": []})

    h.run(enable_review=True, review_runner=review_runner, revision_runner=lambda **_kw: None)
    h.assert_clean_exit("done")
    data = collect_report_data(h.world.disk, h.job_id)
    notices = [i for i, m in enumerate(data.chat) if m.agent == "santa" and m.message.startswith(("@elf-2 review", "Review ("))]
    assert len(notices) == 3, h.chat_text()
    assert [(i, _chat_claims(data.receipts, i)) for i in notices] == [(i, []) for i in notices]
    merged = next(i for i, m in enumerate(data.chat) if m.agent == "santa" and m.message.startswith("Merged @"))
    assert {verdict for _kind, verdict in _chat_claims(data.receipts, merged)} == {"verified"}


# ------------------------------------------------------------------------------------------- file delivery claims

FILE_FACTS = BundleFacts(available=True, head_files=frozenset({"package.json", "server.js", "src/api.js", "src/app.js"}))


def _file_claims(*messages: str, agent: str = "elf-2") -> list[tuple[str, str]]:
    data = ReportData(
        job_id="20261214-file-claims",
        chat=[ChatMessage(ts_ms=1000 + i, agent=agent, message=text) for i, text in enumerate(messages)],
    )
    return [(c.claim, c.verdict) for c in verify_job_receipts(data, bundle_facts=FILE_FACTS).claims if c.kind == "file"]


def test_a_file_path_that_ends_a_sentence_is_a_claim_but_a_longer_name_is_not_cut():
    assert _file_claims("I pushed src/api.js.") == [("src/api.js", "verified")]
    assert _file_claims("I pushed src/ghost.js. Done.") == [("src/ghost.js", "contradicted")]
    assert _file_claims("I pushed src/api.js.map and src/app.js.bak") == []


def test_a_file_named_in_a_negated_clause_is_not_a_delivery_claim():
    waited = "@santa waited 4 times for elf-1/store to be pushed; it never arrived, so tests that need src/store.js skip."
    assert _file_claims(waited) == []
    for negated in (
        "pushed src/api.js; I did not touch src/store.js",
        "pushed src/api.js; didn't need src/store.js",
        "pushed src/api.js; never edited src/store.js",
        "pushed src/api.js; not yet wired to src/store.js",
        "pushed src/api.js. I waited for src/store.js, then stubbed it.",
        "pushed src/api.js. Still waiting for src/store.js from @elf-1.",
        "pushed src/api.js; no longer touching src/store.js",
    ):
        assert _file_claims(negated) == [("src/api.js", "verified")], negated
    # A negation only covers its own clause, and a later plain mention of the same file still counts.
    assert _file_claims("I did not finish yesterday. Now I pushed src/api.js") == [("src/api.js", "verified")]
    assert _file_claims("did not push src/api.js yet. Now I pushed src/api.js") == [("src/api.js", "verified")]


def test_a_basename_only_file_match_is_consistent_and_an_exact_path_verified():
    assert _file_claims("pushed app.js") == [("app.js", "consistent")]
    assert _file_claims("pushed src/app.js and server.js") == [("src/app.js", "verified"), ("server.js", "verified")]


# ------------------------------------------------------------------------------------------------ QA round claims


def _qa_claims(*rounds: dict) -> list[tuple[str, str]]:
    data = ReportData(
        job_id="20261214-qa-claims",
        summary={"qa_rounds": list(rounds)},
        chat=[ChatMessage(ts_ms=1000, agent="qa-elf", message="QA round 1 passed (15 checks): all checks pass")],
    )
    return [(c.verdict, c.evidence) for c in verify_job_receipts(data).claims if c.kind == "qa"]


def test_a_passed_qa_round_without_a_recorded_check_count_is_only_consistent():
    assert _qa_claims({"round": 1, "passed": True, "findings": []}) == [
        ("consistent", "QA round 1 recorded as passed; no check count recorded")
    ]
    assert _qa_claims({"round": 1, "status": "passed", "checks": ["contract", "happy path"]})[0][0] == "consistent"
    assert _qa_claims({"round": 1, "passed": True, "checks_run": 15}) == [
        ("verified", "QA round 1 passed (15 checks recorded)")
    ]
    assert _qa_claims({"round": 1, "passed": True, "checks_run": 14})[0][0] == "contradicted"


# ---------------------------------------------------------------------------------------------- board done claims


def _done_claims(*agents: str, branches: list[str], commits: dict[str, list[str]], **summary) -> dict[str, tuple[str, str]]:
    data = ReportData(
        job_id="20261214-board-done",
        summary={"merged_branches": branches, "commits_by_agent": commits, **summary},
        board=[BoardEntry(agent=agent, status="done", summary="done") for agent in agents],
    )
    return {c.agent: (c.verdict, c.evidence) for c in verify_job_receipts(data).claims if c.kind == "done"}


def test_board_done_is_verified_only_by_attributed_commits_and_knows_every_branch_shape():
    claims = _done_claims(
        "elf-1", "elf-2", "elf-3", "elf-4", "elf-5", "elf-6",
        branches=["elf-1", "elf-2-api", "elf-3/ui", "Elf-4/Docs"],
        commits={"elf-1": ["1a2b3c4 feat: store"], "elf-5": ["5e6f7a8 feat: docs"]},
    )
    assert claims == {
        "elf-1": ("verified", "1 commit(s) / branch present"),  # the legacy bare branch, named after the elf
        "elf-2": ("consistent", "branch present but no commits attributed to elf-2"),  # the flat <agent>-<task> shape
        "elf-3": ("consistent", "branch present but no commits attributed to elf-3"),
        "elf-4": ("consistent", "branch present but no commits attributed to elf-4"),  # compared lower-cased
        "elf-5": ("verified", "1 commit(s) attributed to elf-5"),
        "elf-6": ("contradicted", "no commits or branch recorded for elf-6"),
    }
    # Other elves' branches never count: elf-12/x and elf-10-api are not elf-1's.
    assert _done_claims("elf-1", branches=["elf-12/x", "elf-10-api"], commits={"elf-12": ["9b8c7d6 feat: x"]}) == {
        "elf-1": ("contradicted", "no commits or branch recorded for elf-1")
    }


# --------------------------------------------------------------------------------------- reviewer-only identities


def _review(verdict: str, reviewer: str = "reviewer-elf-1") -> dict:
    return {"agent": "elf-1", "author_brain": "claude", "branch": "elf-1/store", "task_id": "store",
            "reviewer": reviewer, "reviewer_brain": "codex", "verdict": verdict, "findings": [], "revised": False}


def test_a_reviewer_identity_board_done_is_checked_against_the_recorded_reviews():
    def done(reviews):
        claims = _done_claims("reviewer-elf-1", branches=["elf-1/store"], commits={"elf-1": ["1a2b3c4 feat: store"]},
                              reviews=reviews)
        return claims["reviewer-elf-1"]

    assert done([_review("approve")]) == ("verified", "review by reviewer-elf-1 recorded (approve)")
    assert done([_review("request_changes")]) == ("verified", "review by reviewer-elf-1 recorded (request_changes)")
    # No finished review of its own: nothing to check the done against, but never "no commits" contradicted.
    for reviews in ([_review("skipped")], [_review("approve", reviewer="reviewer-elf-2")], [], None):
        assert done(reviews) == ("unverifiable", "no finished review by reviewer-elf-1 recorded"), reviews


def test_a_reviewer_identity_quoting_the_authors_files_makes_no_file_claims():
    quote = "Reviewed elf-1/store: src/store.js has no test for an empty wish; src/ghost.js is referenced but absent."
    assert _file_claims(quote, agent="reviewer-elf-1") == []
    assert _file_claims("pushed src/api.js", agent="elf-2") == [("src/api.js", "verified")]
