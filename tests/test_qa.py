import json
import re

import pytest

from elves.models import TaskSpec, WorkshopPlan
from elves.qa import (
    MAX_QA_ROUNDS,
    QA_REPORT_JSON_SCHEMA,
    QAFinding,
    QAReport,
    attribute_findings,
    format_qa_chat_message,
    parse_qa_report,
    render_qa_prompt,
)

CONTRACT = (
    "# Contract\n\n"
    "GET /api/items returns status 200 and JSON shape {\"items\": []}. "
    "GET / returns HTML with element id item-form. Unknown items return 404."
)


def make_plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="tiny app",
        contract=CONTRACT,
        tasks=[
            TaskSpec(id="api", agent="elf-1", title="API", instructions="i", owns=["lib/", "server.js"]),
            TaskSpec(id="tests", agent="elf-2", title="tests", instructions="i", owns=["tests/"]),
            TaskSpec(id="ui", agent="elf-3", title="UI", instructions="i", owns=["public/"]),
        ],
    )


def finding(
    endpoint="/api/items",
    *,
    owner=None,
    files=None,
    severity="major",
    expected="HTTP 200 with the contract payload",
    actual="HTTP 500",
) -> QAFinding:
    return QAFinding(
        severity=severity,
        endpoint_or_area=endpoint,
        summary=f"{endpoint} is broken",
        expected=expected,
        actual=actual,
        suspected_files=list(files or []),
        owner_agent=owner,
    )


def report_payload() -> dict:
    return {
        "passed": False,
        "checks_run": 8,
        "summary": "The items API does not satisfy the contract.",
        "findings": [
            {
                "severity": "major",
                "endpoint_or_area": "GET /api/items",
                "summary": "The list route crashes.",
                "expected": "HTTP 200 with an items array",
                "actual": "HTTP 500 with an HTML error page",
                "suspected_files": ["server.js"],
            }
        ],
    }


# --------------------------------------------------------------------------- schema


def test_qa_schema_is_fully_inline_and_describes_the_report():
    def walk(node):
        if isinstance(node, dict):
            assert "$defs" not in node
            assert "$ref" not in node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(QA_REPORT_JSON_SCHEMA)
    assert QA_REPORT_JSON_SCHEMA["type"] == "object"
    assert set(QA_REPORT_JSON_SCHEMA["required"]) == {"passed", "checks_run", "findings", "summary"}
    finding_schema = QA_REPORT_JSON_SCHEMA["properties"]["findings"]["items"]
    assert finding_schema["properties"]["severity"]["enum"] == ["critical", "major", "minor"]
    assert "owner_agent" in finding_schema["properties"]


def test_model_defaults_are_independent_lists():
    first = QAFinding(
        severity="minor", endpoint_or_area="/", summary="s", expected="e", actual="a"
    )
    second = QAFinding(
        severity="minor", endpoint_or_area="/", summary="s", expected="e", actual="a"
    )
    first.suspected_files.append("server.js")
    assert second.suspected_files == []
    assert first.owner_agent is None
    report = QAReport(passed=True, checks_run=1, summary="ok")
    assert report.findings == []


# --------------------------------------------------------------------------- parse_qa_report


def test_parse_structured_output_envelope():
    raw = json.dumps({"type": "result", "is_error": False, "structured_output": report_payload()})
    report = parse_qa_report(raw)
    assert report.passed is False
    assert report.checks_run == 8
    assert report.findings[0].endpoint_or_area == "GET /api/items"
    assert report.findings[0].suspected_files == ["server.js"]


def test_parse_result_as_dict_and_stringified_json():
    payload = report_payload()
    from_dict = parse_qa_report(json.dumps({"result": payload}))
    from_string = parse_qa_report(json.dumps({"result": json.dumps(payload)}))
    assert from_dict.summary == payload["summary"]
    assert from_string.summary == payload["summary"]


def test_parse_fenced_result_noise_and_raw_report_json():
    payload = report_payload()
    fenced = "QA finished\n```json\n" + json.dumps(payload) + "\n```\n"
    noisy = 'startup {"noise": true}\n' + fenced + '\ntrailer {"seconds": 2}'
    for raw in (
        json.dumps({"result": fenced}),
        noisy,
        json.dumps(payload),
    ):
        report = parse_qa_report(raw)
        assert report.passed is False
        assert report.findings[0].actual == "HTTP 500 with an HTML error page"


def test_parse_noise_wrapped_json_decoder_fallback():
    raw = 'warning {"startup": true}\n' + json.dumps(report_payload()) + '\nmetrics {"seconds": 1}'
    assert parse_qa_report(raw).checks_run == 8


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json at all",
        json.dumps({"result": "no object here"}),
        json.dumps([1, 2, 3]),
        json.dumps({"passed": "yes", "checks_run": 8, "summary": "wrong type"}),
        json.dumps({"passed": True, "checks_run": -1, "summary": "negative count"}),
    ],
)
def test_parse_invalid_input_raises_value_error(raw):
    with pytest.raises(ValueError):
        parse_qa_report(raw)


def test_parse_claude_error_envelope_raises_value_error():
    with pytest.raises(ValueError, match="boom"):
        parse_qa_report(json.dumps({"is_error": True, "result": "boom"}))


# --------------------------------------------------------------------------- attribute_findings


def test_attribute_findings_exact_files_and_directory_prefixes():
    report = QAReport(
        passed=False,
        checks_run=5,
        summary="failures",
        findings=[
            finding("drawing", files=["lib/draw.js"]),
            finding("frontend", files=["public/main.js"]),
            finding("exact server", files=["server.js"]),
            finding("unmatched", files=["missing/thing.js"]),
        ],
    )
    attributed = attribute_findings(report, make_plan())
    assert [item.owner_agent for item in attributed.findings] == ["elf-1", "elf-3", "elf-1", None]
    assert all(item.owner_agent is None for item in report.findings)  # the input report is not mutated


def test_attribute_findings_normalizes_paths_and_rejects_ambiguity():
    report = QAReport(
        passed=False,
        checks_run=5,
        summary="failures",
        findings=[
            finding("normalized", files=["./lib\\draw.js"]),
            finding("ambiguous", files=["lib/draw.js", "public/main.js"]),
            finding("unsafe", files=["../lib/draw.js"]),
            finding("similar prefix", files=["libx/draw.js"]),
        ],
    )
    attributed = attribute_findings(report, make_plan())
    assert [item.owner_agent for item in attributed.findings] == ["elf-1", None, None, None]


# --------------------------------------------------------------------------- format_qa_chat_message


def test_format_pass_message_is_concise_and_exact():
    report = QAReport(passed=True, checks_run=17, summary="all contract checks passed")
    assert format_qa_chat_message(report, 1) == "QA round 1 passed (17 checks): all contract checks passed"


def test_format_failure_mentions_only_real_attributed_elves_with_evidence():
    report = QAReport(
        passed=False,
        checks_run=12,
        summary="two contract violations",
        findings=[
            finding("GET /api/items", owner="elf-1", files=["server.js"], expected="HTTP 200", actual="HTTP 500"),
            finding("public/main.js", owner="elf-3", files=["public/main.js"], expected="asset loads", actual="404"),
            finding("unknown route", owner=None, expected="HTTP 404", actual="HTTP 200"),
        ],
    )
    message = format_qa_chat_message(report, 2)
    assert message.startswith("QA round 2 failed (12 checks): two contract violations")
    assert re.findall(r"@[A-Za-z0-9_-]+", message) == ["@elf-1", "@elf-3"]
    assert "@elf-2" not in message
    assert "GET /api/items" in message and "expected: HTTP 200" in message and "actual: HTTP 500" in message
    assert "public/main.js" in message and "unknown route" in message


def test_format_failure_without_attribution_invents_no_mentions():
    report = QAReport(
        passed=False,
        checks_run=3,
        summary="one failure",
        findings=[finding("GET /missing", owner=None)],
    )
    assert re.findall(r"@[A-Za-z0-9_-]+", format_qa_chat_message(report, 1)) == []


# --------------------------------------------------------------------------- render_qa_prompt


def test_render_qa_prompt_includes_url_round_contract_and_ownership_layout():
    url = "https://3000-demo.example.app"
    prompt = render_qa_prompt(url, make_plan(), 1)
    assert url in prompt
    assert "QA round 1 of 2" in prompt
    assert "CONTRACT.md" in prompt and CONTRACT in prompt
    assert "curl" in prompt and "node -e" in prompt and "fetch(...)" in prompt
    assert "suspected_files" in prompt
    assert "`lib/`" in prompt and "`public/`" in prompt and "elf-1" in prompt and "elf-3" in prompt


def test_render_qa_prompt_uses_the_supplied_round_limits():
    prompt = render_qa_prompt("https://example.invalid", make_plan(), 2, max_rounds=MAX_QA_ROUNDS)
    assert "QA round 2 of 2" in prompt
