"""The QA chat-message variants Santa and the elves actually read, and the parser's recursion guard."""

from __future__ import annotations

import pytest

from elves.qa import QAFinding, QAReport, format_qa_chat_message, parse_qa_report


def _finding() -> QAFinding:
    return QAFinding(
        severity="minor",
        endpoint_or_area="/api/gifts",
        summary="sort order is unstable",
        expected="stable order",
        actual="reorders on refresh",
    )


def test_passed_round_with_nonblocking_findings_says_so():
    report = QAReport(passed=True, checks_run=12, findings=[_finding(), _finding()], summary="app works")
    message = format_qa_chat_message(report, 2)
    assert message == "QA round 2 passed (12 checks): app works (2 non-blocking finding(s) noted)"


def test_passed_round_without_findings_has_no_suffix():
    report = QAReport(passed=True, checks_run=12, findings=[], summary="app works")
    assert format_qa_chat_message(report, 2) == "QA round 2 passed (12 checks): app works"


def test_failed_round_without_findings_says_none_were_returned():
    report = QAReport(passed=False, checks_run=7, findings=[], summary="app does not start")
    lines = format_qa_chat_message(report, 1).splitlines()
    assert lines[0] == "QA round 1 failed (7 checks): app does not start"
    assert lines[1] == "No detailed findings were returned."
    assert len(lines) == 2  # no invented finding bullets


def test_parse_does_not_recurse_forever_on_pathologically_nested_envelopes():
    import json

    payload = json.dumps({"passed": True, "checks_run": 1, "summary": "x", "findings": []})
    for _ in range(12):  # string-nested envelopes, deeper than the recursion guard allows
        payload = json.dumps({"result": payload})
    with pytest.raises(ValueError, match="no QA report JSON object found"):
        parse_qa_report(payload)  # must give up, not hang or blow the stack


def test_report_is_found_through_the_result_key_when_structured_output_is_unrelated():
    import json

    report = {"passed": True, "checks_run": 5, "summary": "fine", "findings": []}
    envelope = {
        "structured_output": {"unrelated": True},  # not report-shaped: the scan must move on
        "result": json.dumps(report),
    }
    parsed = parse_qa_report(json.dumps(envelope))
    assert parsed.passed is True and parsed.checks_run == 5


def test_a_report_buried_in_noise_is_found_and_invalid_braces_are_skipped():
    noise = 'log line {broken json\nmore {1: "not json either"}\n{"passed": true, "checks_run": 3, "summary": "ok", "findings": []}\ntail'
    parsed = parse_qa_report(noise)
    assert parsed.passed is True and parsed.checks_run == 3


def test_completely_unusable_output_raises_with_a_preview():
    with pytest.raises(ValueError, match="no QA report JSON object found"):
        parse_qa_report("plain prose, no json at all")
