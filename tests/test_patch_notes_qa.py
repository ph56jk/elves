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
