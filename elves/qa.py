"""Automated QA elf reports: structured parsing, ownership attribution, and prompts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import WorkshopPlan

MAX_QA_ROUNDS = 2
# Repair status of a finding whose fix Santa deployed but no later QA round has confirmed yet.
QA_FIX_UNVERIFIED = "fix deployed, not re-verified"
PROMPT_DIR = Path(__file__).parent / "prompts"
_ELF_AGENT = re.compile(r"elf-\d+")


class QAFinding(BaseModel):
    """One concrete problem found while testing the running application."""

    model_config = ConfigDict(strict=True)

    severity: Literal["critical", "major", "minor"]
    endpoint_or_area: str
    summary: str
    expected: str
    actual: str
    suspected_files: list[str] = Field(default_factory=list)
    owner_agent: str | None = None


class QAReport(BaseModel):
    """Structured result returned by the QA elf."""

    model_config = ConfigDict(strict=True)

    passed: bool
    checks_run: int = Field(ge=0)
    findings: list[QAFinding] = Field(default_factory=list)
    summary: str


# Written out in full (no $defs / $ref) so Claude Code's --json-schema validator accepts it.
QA_REPORT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "checks_run": {"type": "integer", "minimum": 0},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
                    "endpoint_or_area": {"type": "string"},
                    "summary": {"type": "string"},
                    "expected": {"type": "string"},
                    "actual": {"type": "string"},
                    "suspected_files": {"type": "array", "items": {"type": "string"}},
                    "owner_agent": {"type": ["string", "null"]},
                },
                "required": [
                    "severity",
                    "endpoint_or_area",
                    "summary",
                    "expected",
                    "actual",
                    "suspected_files",
                ],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["passed", "checks_run", "findings", "summary"],
    "additionalProperties": False,
}


def _decode_json_objects(text: str) -> list[dict[str, Any]]:
    """Decode a JSON object, or objects embedded in noisy text, without guessing at strings."""
    stripped = text.strip()
    if not stripped:
        return []
    try:
        value = json.loads(stripped)
    except ValueError:
        value = None
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]

    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text, index)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            objects.append(candidate)
    return objects


def _looks_like_report(value: dict[str, Any]) -> bool:
    return "passed" in value and "checks_run" in value and "summary" in value


def _extract_report_dict(value: dict[str, Any], depth: int = 0) -> dict[str, Any] | None:
    if depth > 8:
        return None
    if value.get("is_error") is True:
        raise ValueError(f"Claude reported an error: {str(value.get('result', ''))[:300]}")
    if _looks_like_report(value):
        return value
    for key in ("structured_output", "result"):
        child = value.get(key)
        if isinstance(child, dict):
            found = _extract_report_dict(child, depth + 1)
            if found is not None:
                return found
        elif isinstance(child, str) and child.strip():
            for nested in reversed(_decode_json_objects(child)):
                found = _extract_report_dict(nested, depth + 1)
                if found is not None:
                    return found
    return None


def parse_qa_report(raw_stdout: str) -> QAReport:
    """Parse the QA report from Claude JSON-output envelope shapes or noisy/fenced JSON.

    Raises ``ValueError`` when no usable report object can be found or validated.
    """
    if not isinstance(raw_stdout, str) or not raw_stdout.strip():
        raise ValueError("QA output is empty")
    objects = _decode_json_objects(raw_stdout)
    for obj in reversed(objects):
        data = _extract_report_dict(obj)
        if data is None:
            continue
        try:
            return QAReport.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"QA report JSON does not match the schema: {exc}") from exc
    raise ValueError(f"no QA report JSON object found in output: {raw_stdout[:200]!r}")


def _normalized_repo_path(path: str) -> str:
    """Normalize a repository-relative path for ownership matching; unsafe paths never match."""
    raw = path.strip().replace("\\", "/")
    if not raw or raw.startswith("/"):
        return ""
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


def _owned_by(task_owns: list[str], suspected_file: str) -> bool:
    for owned_raw in task_owns:
        owned = _normalized_repo_path(owned_raw)
        if owned and (suspected_file == owned or suspected_file.startswith(owned + "/")):
            return True
    return False


def attribute_findings(report: QAReport, plan: WorkshopPlan) -> QAReport:
    """Return a copy of ``report`` with findings attributed to the one clean owner, when possible."""
    attributed: list[QAFinding] = []
    for finding in report.findings:
        owners: set[str] = set()
        for raw_path in finding.suspected_files:
            suspected = _normalized_repo_path(raw_path)
            if not suspected:
                continue
            for task in plan.tasks:
                if _owned_by(task.owns, suspected):
                    owners.add(task.agent)
        owner = next(iter(owners)) if len(owners) == 1 else None
        attributed.append(finding.model_copy(update={"owner_agent": owner}))
    return report.model_copy(update={"findings": attributed})


def _mention(finding: QAFinding) -> str:
    owner = finding.owner_agent or ""
    return f"@{owner} " if _ELF_AGENT.fullmatch(owner) else ""


def format_qa_chat_message(report: QAReport, round_num: int) -> str:
    """Format a concise chat message for Santa and the elves; never invent owner mentions."""
    if report.passed:
        message = f"QA round {round_num} passed ({report.checks_run} checks): {report.summary}"
        if not report.findings:
            return message
        return f"{message} ({len(report.findings)} non-blocking finding(s) noted)"

    lines = [f"QA round {round_num} failed ({report.checks_run} checks): {report.summary}"]
    if not report.findings:
        lines.append("No detailed findings were returned.")
    for finding in report.findings:
        lines.append(
            f"- {_mention(finding)}[{finding.severity}] {finding.endpoint_or_area}: {finding.summary} "
            f"(expected: {finding.expected}; actual: {finding.actual})"
        )
    return "\n".join(lines)


def _ownership_layout(plan: WorkshopPlan) -> str:
    lines: list[str] = []
    for task in plan.tasks:
        owned = ", ".join(f"`{path}`" for path in task.owns) or "no files"
        lines.append(f"- {task.agent} ({task.id}: {task.title}): {owned}")
    return "\n".join(lines)


def render_qa_prompt(
    app_url: str,
    plan: WorkshopPlan,
    round_num: int,
    max_rounds: int = MAX_QA_ROUNDS,
) -> str:
    """Render the QA elf prompt for one verification round against the public application."""
    template = (PROMPT_DIR / "qa_elf.md").read_text(encoding="utf-8")
    return template.format(
        app_url=app_url,
        contract=plan.contract,
        ownership_layout=_ownership_layout(plan),
        round_num=round_num,
        max_rounds=max_rounds,
    )
