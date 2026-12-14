"""Receipts for test claims: what tool logs and Santa's integration run can and cannot prove."""

from __future__ import annotations

import pytest

from elves.models import ChatMessage, LogEvent
from elves.receipts import ClaimReceipt, verify_job_receipts
from elves.report import ReportData

PASSED_20 = {"tests_passed": True, "test_counts": {"passed": 20, "failed": 0, "skipped": 0, "total": 20}}
FAILED_2 = {"tests_passed": False, "test_counts": {"passed": 10, "failed": 2, "skipped": 0, "total": 12}}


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


# ----------------------------------------------------------------------------- Santa's run vs an elf's own run (C3)


def test_the_final_integration_run_never_verifies_or_fails_an_elf_claim():
    # tests_passed / test_counts describe Santa's last run after merging, not the elf's own branch earlier on.
    honest = _test_receipt("12 pass, 0 fail", summary=FAILED_2, logs=[_bash("elf-1", "npm test")])
    assert honest.verdict == "unverifiable"
    assert "own run is not recorded" in honest.evidence
    assert _test_receipt("3 pass, 2 fail", summary=FAILED_2).verdict == "unverifiable"
    assert _test_receipt("npm test passed", summary=PASSED_20).verdict == "consistent"  # Santa may have healed it
    assert _test_receipt("20 pass, 0 fail", summary=PASSED_20).verdict == "consistent"  # same count, other run
    assert _test_receipt("8 pass, 0 fail", summary=PASSED_20).verdict == "consistent"
    ran = _test_receipt("8 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", "npm test")])
    assert "20 passed" in ran.evidence and "ran a test command" in ran.evidence
    assert _test_receipt("25 pass, 0 fail", summary=PASSED_20).verdict == "contradicted"  # more than exist


def test_bash_calls_without_a_test_run_contradict_a_counted_claim():
    logs = [_bash("elf-1", "ls lib && cat package.json")]
    for summary in (PASSED_20, FAILED_2, {}):
        assert _test_receipt("12 pass, 0 fail", summary=summary, logs=logs).verdict == "contradicted"
    assert _test_receipt("npm test passed", summary=PASSED_20, logs=logs).verdict == "consistent"  # no count


def test_an_agent_without_bash_calls_is_not_contradicted_for_running_no_tests():
    # A log without any bash call (here only read_file) cannot show that tests were skipped. (The read-only
    # reviewer-<slot> makes no test claims at all: see tests/test_receipts_hardening.py.)
    logs = [LogEvent(ts_ms=500, agent="elf-1", tool="read_file", args={"path": "tests/a.test.js"})]
    receipt = _test_receipt("12 pass, 0 fail", agent="elf-1", summary=PASSED_20, logs=logs)
    assert receipt.verdict == "consistent"


@pytest.mark.parametrize(
    ("message", "summary", "verdict"),
    [
        ("Merged @elf-1. Tests PASSED.", PASSED_20, "verified"),
        ("Merged @elf-1. Tests PASSED.", {"tests_passed": True}, "verified"),
        ("20 pass, 0 fail", PASSED_20, "verified"),
        ("25 pass, 0 fail", PASSED_20, "contradicted"),
        ("18 pass, 0 fail", PASSED_20, "consistent"),
        ("20 pass, 0 fail", {"tests_passed": True}, "consistent"),
        ("20 pass, 0 fail", FAILED_2, "contradicted"),
        ("Merged @elf-1. Tests PASSED.", {}, "unverifiable"),
        ("10 pass, 2 fail", FAILED_2, "verified"),
        ("10 pass, 3 fail", FAILED_2, "consistent"),
        ("10 pass, 2 fail", {"tests_passed": False}, "consistent"),
        ("10 pass, 2 fail", PASSED_20, "unverifiable"),
        ("10 pass, 2 fail", {}, "unverifiable"),
    ],
)
def test_santa_claims_are_checked_against_its_own_integration_run(message, summary, verdict):
    assert _test_receipt(message, agent="santa", summary=summary).verdict == verdict


def test_a_santa_test_command_without_a_recorded_integration_result_is_unverifiable():
    receipt = _test_receipt("20 pass, 0 fail", agent="santa", logs=[_bash("santa", "npm test")])
    assert receipt.verdict == "unverifiable"


# ----------------------------------------------------------------------------- recognising a test run (C2)


@pytest.mark.parametrize(
    "command",
    [
        "npm test",
        "npm t",
        "npm run test",
        "npm run test:unit -- --runInBand",
        "pnpm test",
        "pnpm run test",
        "yarn test",
        "yarn run test",
        "bun test",
        "bun run test",
        "npx jest --ci",
        "npx vitest run",
        "npx mocha tests/",
        "npx playwright test",
        "pnpm exec vitest run",
        "bunx vitest",
        "yarn jest",
        "node --test tests/api.test.js",
        "node --test-reporter=spec tests/api.test.js",
        "pytest -q",
        "python -m pytest -q",
        "python3 -m unittest discover",
        "uv run pytest -q",
        "poetry run pytest -q",
        "cargo test",
        "go test ./...",
        "deno test",
        "make test",
        "tox -e py312",
        "npm install --silent && node --test tests/store.test.js",
        "cd app && npm test",
        "CI=1 NODE_ENV=test npx jest",
        "git fetch -q origin elf-1/store && git merge -q --no-edit origin/elf-1/store; npm test 2>&1 | tail -20",
        "(cd web && npm run test)",
        "npm run lint || npm test",
        "npm ci\nnpm test",
        "timeout 300 npm test",
    ],
)
def test_a_test_runner_in_command_position_is_a_test_run(command):
    receipt = _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", command)])
    assert receipt.verdict == "consistent", receipt.evidence
    assert "elf-1 ran a test command" in receipt.evidence


@pytest.mark.parametrize(
    "command",
    [
        "npm i -D jest",
        "grep -r jest src",
        'git commit -m "add jest tests"',
        "cat jest.config.js",
        "pip install pytest",
        "yarn add -D vitest",
        'git commit -qm "chore(jest): longer timeout"',
    ],
)
def test_a_test_runner_named_anywhere_else_is_not_a_test_run(command):
    receipt = _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", command)])
    assert receipt.verdict == "contradicted", receipt.evidence


def test_a_command_cut_short_in_the_tool_log_is_no_evidence_of_a_missing_test_run():
    # The bridge logs the first 500 characters of a command plus "...": a long chain can lose its test step.
    chained = "git fetch -q origin elf-2/store && git merge -q --no-edit origin/elf-2/store && " * 8 + "npm test"
    logs = [_bash("elf-1", "ls"), _bash("elf-1", chained[:500] + "...")]
    assert _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=logs).verdict == "consistent"


@pytest.mark.parametrize(
    "command",
    [
        "node tests/run.js",  # a project's own runner script
        'bash -lc "npm test"',  # a quoted command is not in command position
        "./scripts/test.sh --ci",
        "npm --prefix app test",
    ],
)
def test_an_unrecognised_way_of_running_tests_is_no_evidence_of_absence(command):
    # "Logged bash calls, none of them a test run" only contradicts a count claim when no logged command even
    # mentions tests: a runner the pattern does not know is not proof that the elf invented its result.
    logs = [_bash("elf-1", "ls src"), _bash("elf-1", command)]
    receipt = _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=logs)
    assert receipt.verdict != "contradicted", receipt
    # Still contradicted when nothing in the log is about tests at all.
    nothing = _test_receipt("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", "ls src")])
    assert nothing.verdict == "contradicted"
