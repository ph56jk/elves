"""Receipts for test claims: what tool logs and Santa's integration run can and cannot prove."""

from __future__ import annotations

from elves.models import ChatMessage, LogEvent
from elves.receipts import ClaimReceipt, verify_job_receipts
from elves.report import ReportData

PASSED_20 = {"tests_passed": True, "test_counts": {"passed": 20, "failed": 0, "skipped": 0, "total": 20}}


def _bash(agent: str, command: str, *, ok: bool = True) -> LogEvent:
    return LogEvent(ts_ms=500, agent=agent, tool="bash", args={"command": command}, ok=ok)


def _test_receipt(
    message: str, *, agent: str = "elf-1", summary: dict | None = None, logs: list[LogEvent] | None = None
) -> ClaimReceipt:
    """The single ``tests`` receipt of one chat message."""
    data = ReportData(
        job_id="20261214-test-claims",
        summary=summary or {},
        chat=[ChatMessage(ts_ms=1000, agent=agent, message=message)],
        tool_logs={agent: logs} if logs else {},
    )
    claims = [c for c in verify_job_receipts(data).claims if c.kind == "tests"]
    assert len(claims) == 1, claims
    return claims[0]


# ----------------------------------------------------------------------------- tool logs (C1)


def test_a_test_command_in_the_tool_log_is_not_a_passing_run():
    # The bridge logs ok=True for every bash call that returned, whatever its exit code: this npm test may have failed.
    logs = [_bash("elf-1", "npm test")]
    receipt = _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=logs)
    assert receipt.verdict == "consistent"
    assert "passing" not in receipt.evidence
    assert _test_receipt("12 pass, 0 fail", logs=logs).verdict == "consistent"  # no final result either


def test_a_failed_bridge_call_is_not_a_test_failure():
    # ok=False only means the call itself failed (timeout, transport): it says nothing about the tests.
    logs = [_bash("elf-1", "npm test", ok=False)]
    assert _test_receipt("3 pass, 2 fail", summary=PASSED_20, logs=logs).verdict == "unverifiable"
    assert _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=logs).verdict == "consistent"
