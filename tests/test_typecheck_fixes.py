"""Regression tests for real bugs found by static type checking (mypy/pyright).

``BrainRunResult`` had no ``output`` attribute, yet ``elves/orchestrator.py`` parses reviewer
verdicts with ``parse_review_output(brain_res.output)``: every subprocess reviewer review raised
``AttributeError``, which the orchestrator's broad ``except`` swallowed as a skipped review.
"""

from __future__ import annotations

import json
import sys

from elves.brain_runner import OUTPUT_CAPTURE_BYTES, BrainRunResult, BrainSpec, run_brain
from elves.review import parse_review_output

from fakes import MemDisk


def _spec(script: str, tmp_path, **kwargs) -> BrainSpec:
    return BrainSpec(
        agent="reviewer-elf-1",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=20,
        env={},
        **kwargs,
    )


def test_run_brain_output_feeds_parse_review_output_like_the_orchestrator(tmp_path):
    """The reviewer brain's captured stdout must carry its verdict to ``parse_review_output``."""
    verdict = json.dumps({"verdict": "approve", "findings": []})
    script = (
        "import json\n"
        "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'reviewing'}]}}))\n"
        f"print(json.dumps({{'type': 'result', 'is_error': False, 'result': {verdict!r}}}))\n"
    )
    result = run_brain(_spec(script, tmp_path), MemDisk(), "review-job")

    assert result.ok
    # Exactly what orchestrator.py does with a finished reviewer brain:
    review = parse_review_output(result.output)
    assert review.verdict == "approve"


def test_run_brain_output_includes_codex_item_text_frames(tmp_path):
    """Codex-style frames keep the verdict in item text, not a result frame."""
    verdict = json.dumps({"verdict": "request_changes", "findings": [
        {"file": "src/api.js", "line": 8, "severity": "high", "summary": "sql injection"}]})
    script = (
        "import json\n"
        f"print(json.dumps({{'type': 'item.completed', 'item': {{'item_type': 'agent_message', 'text': {verdict!r}}}}}))\n"
    )
    result = run_brain(_spec(script, tmp_path), MemDisk(), "review-job")

    review = parse_review_output(result.output)
    assert review.verdict == "request_changes"
    assert review.findings[0].severity == "high"


def test_run_brain_output_capture_is_bounded_and_keeps_the_end(tmp_path):
    """A spammy brain must not grow memory without bound; the verdict lines are at the end."""
    noise_lines = OUTPUT_CAPTURE_BYTES // 64 + 100  # enough 64-byte lines to overflow the budget
    script = (
        "print('start-marker')\n"
        f"for _ in range({noise_lines}):\n"
        "    print('n' * 64)\n"
        "print('end-marker')\n"
    )
    result = run_brain(_spec(script, tmp_path), MemDisk(), "review-job")

    assert result.exit_code == 0
    assert len(result.output) <= OUTPUT_CAPTURE_BYTES
    assert result.output.endswith("end-marker")
    assert "start-marker" not in result.output


def test_brain_run_result_output_defaults_to_empty_string():
    """Callers that build results by hand (doctor, orchestrator fallbacks) get empty output."""
    assert BrainRunResult(agent="elf-1").output == ""
    assert BrainRunResult(agent="elf-1", exit_code=-1, error="missing").output == ""
