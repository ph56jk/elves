"""Stricter receipts claims: what is not a claim is not checked, and indirect evidence is never ``verified``."""

from __future__ import annotations

import json

from elves.models import ChatMessage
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
