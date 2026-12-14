"""Receipts on hostile or unusual input: it stays fast, and what is a claim stays checked."""

from __future__ import annotations

import time

import pytest

from elves.models import ChatMessage, LogEvent
from elves.receipts import _TEST_CMD_RE, BundleFacts, _cut_short_in_log, verify_job_receipts
from elves.report import ReportData

PASSED_20 = {"tests_passed": True, "test_counts": {"passed": 20, "failed": 0, "skipped": 0, "total": 20}}
FAILED_2 = {"tests_passed": False, "test_counts": {"passed": 10, "failed": 2, "skipped": 0, "total": 12}}
FILE_FACTS = BundleFacts(
    available=True, head_files=frozenset({"package.json", "server.js", "src/api.js", "tests/api.test.js"})
)


def _bash(agent: str, command: str) -> LogEvent:
    return LogEvent(ts_ms=500, agent=agent, tool="bash", args={"command": command}, ok=True)


def _receipts(*messages: str, agent: str = "elf-1", summary=None, logs=None, facts=None):
    data = ReportData(
        job_id="20261214-hardening",
        summary=summary or {},
        chat=[ChatMessage(ts_ms=1000 + i, agent=agent, message=m) for i, m in enumerate(messages)],
        tool_logs={agent: logs} if logs else {},
    )
    return verify_job_receipts(data, bundle_facts=facts)


def _seconds(fn) -> tuple[float, object]:
    start = time.perf_counter()
    result = fn()
    return time.perf_counter() - start, result


def _kind(rep, kind: str) -> list[tuple[str, str]]:
    return [(c.claim, c.verdict) for c in rep.claims if c.kind == kind]


# ----------------------------------------------------------------------------- test commands in the tool log: a linear scan, and more ways of running tests


@pytest.mark.parametrize(
    "planted",
    [
        ";a=" * 40_000,  # an env-assignment prefix that backtracked over the whole line: about 47 s
        "\n" * 120_000,  # every newline starts a match attempt; none may re-scan the newlines after it
        "time\n" * 24_000,
        "sudo -'" * 17_000,
        'a="' + ";b=" * 40_000,
        "./" + "a/" * 60_000,
    ],
    ids=["env-assignments", "newlines", "prefix-words", "prefix-flags", "open-quote", "path"],
)
def test_a_planted_tool_log_line_cannot_stall_the_test_command_scan(planted):
    # Any sandbox of the job can write logs/<agent>.jsonl (up to 16 MiB), and receipts run on every live refresh with
    # the GIL held, so the scan of one 120 KB line must stay linear.
    seconds, _ = _seconds(lambda: _TEST_CMD_RE.search(planted))
    assert seconds < 1.0
    seconds, rep = _seconds(lambda: _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", planted)]))
    assert seconds < 2.0
    assert [c.kind for c in rep.claims] == ["tests"]


@pytest.mark.parametrize(
    "command",
    [
        "time npm test",
        "env CI=1 npm test",
        "if npm test; then echo ok; fi",
        "{ npm test; } 2>&1 | tail -5",
        "! npm test",
        'for f in tests/*.js; do node --test "$f"; done',
        "npx -y jest",
        "npx --yes vitest run",
        "./node_modules/.bin/jest --ci",
        ".venv/bin/pytest -q",
        ".venv/bin/python -m pytest -q",
        "python3.12 -m pytest -q",
        "pnpm vitest run",
        "npm test>out.txt 2>&1",
        "sudo -E npm test",
        "nohup npm test &",
        'FOO="a b" npm test',
    ],
)
def test_more_ways_of_running_tests_are_test_runs(command):
    assert _TEST_CMD_RE.search(command), command
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", command)])
    assert [(c.verdict, c.evidence) for c in rep.claims if c.kind == "tests"] == [
        ("consistent", "own-branch claim; final integration run passed (20 passed); elf-1 ran a test command")
    ]


@pytest.mark.parametrize(
    "command",
    ["npm i -D jest", "grep -r jest src/ > out.txt", "pip install pytest", "yarn add -D vitest", "cat jest.config.js"],
)
def test_naming_a_test_runner_is_still_no_test_run(command):
    assert not _TEST_CMD_RE.search(command), command


# ----------------------------------------------------------------------------- commands the tool log cut short


def test_a_command_redacted_after_the_cut_still_counts_as_cut_short():
    # BridgeCore._audit cuts a string argument to 500 characters plus "..." first and redacts secrets afterwards, so a
    # cut command that held a secret is logged shorter than 500 characters. Its test step may be past the cut.
    logged = (
        "git -c http.extraHeader='Authorization: token [REDACTED]' fetch -q origin elf-2/store && "
        + "git merge -q --no-edit origin/elf-2/store && " * 8
        + "git mer..."
    )
    assert len(logged) < 500
    assert _cut_short_in_log(logged)
    assert not _cut_short_in_log("echo waiting...")  # a short command that merely ends in dots is complete
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", logged)])
    assert [c.verdict for c in rep.claims if c.kind == "tests"] == ["consistent"]
