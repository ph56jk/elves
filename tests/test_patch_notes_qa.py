"""The QA lines of PATCH_NOTES.md "Known issues" say what the recorded QA rounds actually show."""

from __future__ import annotations

import pytest

from elves.models import TaskSpec, WorkshopPlan
from elves.patch_notes import render_patch_notes
from elves.report import ReportData


def _known_issues(qa_rounds: list) -> list[str]:
    report = ReportData(
        job_id="20261214-qa-notes",
        task="Build a tiny API",
        plan=WorkshopPlan(
            summary="One elf builds the API.",
            contract="# Contract",
            tasks=[TaskSpec(id="api", agent="elf-1", title="API", instructions="Write the API", owns=["server.js"])],
        ),
        summary={"status": "done", "tests_passed": True, "qa_rounds": qa_rounds},
    )
    section = render_patch_notes(report).split("\n## Known issues\n", 1)[1].split("\n## ", 1)[0]
    return [line for line in section.splitlines() if line.strip()]


def test_a_passed_round_that_ran_zero_checks_says_zero_checks():
    rounds = [{"round": 1, "passed": True, "status": "passed", "checks_run": 0, "findings": []}]
    assert _known_issues(rounds) == ["- No open QA findings (QA round 1 passed, 0 checks)."]


@pytest.mark.parametrize("checks_run", [True, -1, "6", None])
def test_a_passed_round_without_a_usable_check_count_states_no_count(checks_run):
    rounds = [{"round": 1, "passed": True, "status": "passed", "checks_run": checks_run, "findings": []}]
    assert _known_issues(rounds) == ["- No open QA findings (QA round 1 passed)."]


@pytest.mark.parametrize(
    ("round_entry", "note"),
    [
        ({"checks_run": 1}, "1 check"),
        ({"checks_run": 14, "checks": ["contract"]}, "14 checks"),
        ({"checks": ["contract", "security"]}, "2 check category/categories"),
        ({"checks": {"contract": "ok", "a11y": "ok"}}, "2 check category/categories"),
        ({"checks_run": ["contract"]}, "1 check category/categories"),
    ],
)
def test_a_passed_round_counts_checks_run_or_else_its_named_check_categories(round_entry, note):
    rounds = [{"round": 2, "passed": True, "status": "passed", "findings": [], **round_entry}]
    assert _known_issues(rounds) == [f"- No open QA findings (QA round 2 passed, {note})."]


FINDING = {"owner": "elf-1", "severity": "high", "summary": "POST /api returns 500", "repaired": False}


def test_a_last_round_that_failed_without_findings_is_a_known_issue():
    rounds = [{"round": 1, "passed": False, "status": "failed", "checks_run": 6, "findings": []}]
    assert _known_issues(rounds) == ["- QA round 1 failed without detailed findings."]


def test_a_last_round_that_failed_without_findings_follows_the_earlier_findings():
    rounds = [
        {"round": 1, "passed": False, "status": "failed", "checks_run": 6, "findings": [FINDING]},
        {"round": 2, "passed": False, "status": "failed", "checks_run": 6, "findings": []},
    ]
    assert _known_issues(rounds) == [
        "- QA round 1: @elf-1 POST /api returns 500 (not repaired)",
        "- QA round 2 failed without detailed findings.",
    ]


def test_a_last_round_without_a_recorded_result_or_findings_is_not_left_out():
    # Nothing recorded says it failed, so the line says what is known, not "did not pass".
    rounds = [{"round": 1, "checks_run": 3, "findings": []}]
    assert _known_issues(rounds) == [
        "- QA round 1 has no recorded result (status: unknown) and no detailed findings."
    ]


@pytest.mark.parametrize("status", ["PASSED", "ok", "pass"])
def test_a_last_round_recorded_as_passed_is_no_known_issue_whatever_its_status_text(status):
    # Receipts count passed=True (or a "passed" status in any case) as a passed round; the patch notes of the same
    # report must not say it did not pass.
    rounds = [{"round": 1, "passed": True, "status": status, "checks_run": 6, "findings": []}]
    issues = _known_issues(rounds)
    assert not any(word in line for line in issues for word in ("did not pass", "no recorded result", "failed")), issues


@pytest.mark.parametrize(
    "rounds",
    [
        [{"round": 1, "passed": False, "status": "failed", "checks_run": 6, "findings": [FINDING]}],
        [
            {"round": 1, "passed": False, "status": "failed", "checks_run": 6, "findings": []},
            {"round": 2, "passed": True, "status": "passed", "checks_run": 6, "findings": []},
        ],
    ],
)
def test_no_failed_without_findings_line_when_the_last_round_has_findings_or_passed(rounds):
    assert not any("without detailed findings" in line for line in _known_issues(rounds))


@pytest.mark.parametrize("status", ["passed\n", " passed", "passed ", " PASSED\t"])
def test_a_padded_passed_status_reads_as_passed_in_the_patch_notes_and_in_receipts(status):
    # The patch notes normalised the status, receipts compared it raw: "passed\n" was a passed round in the patch
    # notes and a contradicted "QA round 1 passed" in the receipts of the same report.
    from elves.models import ChatMessage
    from elves.receipts import verify_job_receipts

    rounds = [{"round": 1, "status": status, "checks_run": 6, "findings": []}]
    assert _known_issues(rounds) == ["- No open QA findings (QA round 1 passed, 6 checks)."]
    data = ReportData(
        job_id="20261214-qa-notes",
        summary={"status": "done", "qa_rounds": rounds},
        chat=[ChatMessage(ts_ms=1, agent="qa-elf", message="QA round 1 passed (6 checks): all good")],
    )
    assert [c.verdict for c in verify_job_receipts(data).claims if c.kind == "qa"] == ["verified"]


def test_a_round_recorded_as_passed_with_another_status_text_has_no_open_findings_line():
    rounds = [{"round": 1, "passed": True, "status": "PASSED", "checks_run": 6, "findings": []}]
    assert _known_issues(rounds) == ["- No open QA findings (QA round 1 passed, 6 checks)."]
