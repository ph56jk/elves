"""Cross-brain read-only branch review (``--review``) selection, parsing, and revision prompts."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .archil_client import redact_secrets
from .term import terminal_safe

DEFAULT_REVIEW_TIMEOUT_SECONDS = 300
REVIEWER_IDENTITY_PREFIX = "reviewer-"  # pick_reviewer's name when no teammate slot can review (one-elf teams)
_VALID_VERDICTS = frozenset({"approve", "request_changes"})
_VALID_SEVERITIES = frozenset({"high", "medium", "low"})

REVIEW_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "request_changes"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": ["integer", "null"]},
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "summary": {"type": "string"},
                },
                "required": ["file", "line", "severity", "summary"],
            },
        },
    },
    "required": ["verdict", "findings"],
}


class ReviewParseError(ValueError):
    """Reviewer output did not yield a valid review verdict JSON payload."""


@dataclass(frozen=True)
class ReviewFinding:
    """One actionable finding from a peer branch review."""

    file: str
    line: int | None
    severity: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "severity": self.severity,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class ReviewResult:
    """Parsed review decision returned by a peer reviewer."""

    verdict: Literal["approve", "request_changes"]
    findings: list[ReviewFinding]


def _clean(value: Any, limit: int = 240) -> str:
    collapsed = " ".join(redact_secrets(terminal_safe(str(value or ""))).split())
    if len(collapsed) > limit:
        return collapsed[: limit - 3].rstrip() + "..."
    return collapsed


def pick_reviewer(
    author_slot: str,
    author_brain: str,
    agent_brains: Mapping[str, str],
    available_brains: Sequence[str],
) -> tuple[str, str]:
    """Select ``(reviewer_agent_name, reviewer_brain_kind)`` preferring a different brain kind."""
    other_brains = [brain for brain in available_brains if brain != author_brain]
    if other_brains:
        chosen_brain = other_brains[0]
        matching_slot = next(
            (slot for slot in sorted(agent_brains) if slot != author_slot and agent_brains[slot] == chosen_brain),
            None,
        )
        return (matching_slot or f"{REVIEWER_IDENTITY_PREFIX}{author_slot}"), chosen_brain

    other_slot = next((slot for slot in sorted(agent_brains) if slot != author_slot), None)
    return (other_slot or f"{REVIEWER_IDENTITY_PREFIX}{author_slot}"), author_brain


def is_reviewer_identity(name: str) -> bool:
    """True for ``reviewer-<slot>``, the read-only reviewer pick_reviewer names when no teammate slot can review.

    That identity has no task, branch or commits of its own, so reports, patch notes and receipts must not treat
    it as a working elf. (A teammate slot that reviews, ``elf-N``, stays a worker.)
    """
    return str(name).startswith(REVIEWER_IDENTITY_PREFIX)


# What json raises for text it cannot read: a malformed document, or one nested deeper than its scanner allows.
_UNREADABLE_JSON = (ValueError, RecursionError)


def _embedded_json_dicts(text: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    idx = 0
    while idx < len(text):
        start = text.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except _UNREADABLE_JSON:
            idx = start + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
        idx = end
    return found


def _extract_candidate_texts(raw: str) -> list[str]:
    """Texts that may hold the verdict: each stream frame's texts, newest frame first (a reviewer's final answer
    comes after any draft verdict it wrote on the way), then the whole raw output.

    Frames are split on "\\n" only, as the brain runner captured them: ``str.splitlines()`` also breaks at U+2028,
    U+2029 and U+0085, which Claude Code (JSON.stringify) and Codex (serde_json) leave raw inside JSON strings.
    """
    frames: list[list[str]] = []
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            frame = json.loads(stripped)
        except _UNREADABLE_JSON:
            continue
        if not isinstance(frame, dict):
            continue
        texts: list[str] = []
        if isinstance(frame.get("structured_output"), dict):
            texts.append(json.dumps(frame["structured_output"]))
        for key in ("result", "text"):
            val = frame.get(key)
            if isinstance(val, str) and val.strip():
                texts.append(val)
        msg = frame.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            for block in msg["content"]:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    texts.append(block["text"])
        item = frame.get("item")
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            texts.append(item["text"])
        frames.append(texts)
    return [text for texts in reversed(frames) for text in texts] + [raw]


def _review_dicts(candidate: str) -> list[dict[str, Any]]:
    """The verdict-bearing JSON objects in one candidate text, the last one written first."""
    text = candidate.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            if isinstance(parsed.get("structured_output"), dict):
                return [parsed["structured_output"]]
            if "verdict" in parsed:
                return [parsed]
            if isinstance(parsed.get("result"), str):
                try:
                    nested = json.loads(parsed["result"])
                    if isinstance(nested, dict) and "verdict" in nested:
                        return [nested]
                except _UNREADABLE_JSON:
                    pass
    except _UNREADABLE_JSON:
        pass
    # Position order, fenced or not: the embedded scan also finds the objects inside ```json fences, so a draft in a
    # fence never outranks a bare final verdict written after it.
    return [obj for obj in reversed(_embedded_json_dicts(text)) if "verdict" in obj]


def _extract_review_dict(raw: str) -> dict[str, Any]:
    """The last verdict JSON with a valid verdict; else the last one with any verdict (rejected by the caller)."""
    invalid: dict[str, Any] | None = None
    for candidate in _extract_candidate_texts(raw):
        for obj in _review_dicts(candidate):
            if str(obj.get("verdict") or "").strip().lower() in _VALID_VERDICTS:
                return obj
            if invalid is None:
                invalid = obj
    if invalid is not None:
        return invalid
    raise ReviewParseError("Reviewer output did not contain a valid JSON object with 'verdict'.")


def parse_review_output(raw: str) -> ReviewResult:
    """Parse, validate, and sanitize reviewer JSON output into a :class:`ReviewResult`."""
    if not raw or not str(raw).strip():
        raise ReviewParseError("Reviewer produced empty output.")
    data = _extract_review_dict(str(raw))
    verdict_raw = str(data.get("verdict") or "").strip().lower()
    if verdict_raw not in _VALID_VERDICTS:
        raise ReviewParseError(f"Invalid review verdict {data.get('verdict')!r}; expected 'approve' or 'request_changes'.")
    raw_findings = data.get("findings")
    if raw_findings is None:
        raw_findings = []
    if not isinstance(raw_findings, list):
        raise ReviewParseError("'findings' in review JSON must be a list.")

    findings: list[ReviewFinding] = []
    for item in raw_findings[:25]:
        if not isinstance(item, dict):
            continue
        file_val = _clean(item.get("file") or "-", limit=120) or "-"
        raw_line = item.get("line")
        line_val = raw_line if isinstance(raw_line, int) and not isinstance(raw_line, bool) and raw_line > 0 else None
        sev_raw = str(item.get("severity") or "medium").strip().lower()
        severity = sev_raw if sev_raw in _VALID_SEVERITIES else "medium"
        summary = _clean(item.get("summary") or "Review requested changes.", limit=240) or "Review requested changes."
        findings.append(ReviewFinding(file=file_val, line=line_val, severity=severity, summary=summary))

    verdict: Literal["approve", "request_changes"] = "approve" if verdict_raw == "approve" else "request_changes"
    return ReviewResult(verdict=verdict, findings=findings)


def format_review_findings_prompt(
    branch: str,
    reviewer: str,
    reviewer_brain: str,
    findings: Sequence[ReviewFinding],
    owned_files: Sequence[str],
) -> str:
    """Build the single-round author revision prompt from review findings."""
    finding_lines = [
        f"- [{f.severity}] {f.file}" + (f":{f.line}" if f.line is not None else "") + f" — {f.summary}"
        for f in findings
    ] or ["- Review requested changes on your branch; inspect and polish your owned files."]
    owned = "\n".join(f"- {path}" for path in owned_files) or "- only the files assigned to your task"
    return (
        f"Peer reviewer `{reviewer}` ({reviewer_brain}) reviewed your branch `{branch}` and requested changes "
        "(this is your single revision round before merge):\n\n"
        + "\n".join(finding_lines)
        + "\n\nEdit ONLY these files you own:\n"
        + owned
        + f"\n\nFix the findings cleanly, run your tests, commit, and push with `git push origin {branch}`."
    )
