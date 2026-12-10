"""Offline checks that test-run output from many runners becomes pass/fail/skip counts (and nothing else does)."""

from __future__ import annotations

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import run_job
from elves.report_visuals import format_test_counts, parse_test_counts

from fakes import FakeResult, MemDisk, ScriptedClient


def counts(passed, failed, skipped, total=None):
    return {"passed": passed, "failed": failed, "skipped": skipped, "total": passed + failed + skipped if total is None else total}


RUNNER_OUTPUTS = {
    "node --test TAP": (
        "TAP version 13\n# Subtest: adds\nok 1 - adds\n1..1\n# tests 23\n# suites 4\n# pass 21\n# fail 1\n"
        "# cancelled 0\n# skipped 1\n# todo 0\n# duration_ms 52.1\n",
        counts(21, 1, 1),
    ),
    "node --test spec (Node 22+, colors)": (
        "\x1b[32m✔ adds (0.5ms)\x1b[39m\n\x1b[34mℹ tests 34\x1b[39m\n\x1b[34mℹ suites 2\x1b[39m\n"
        "\x1b[34mℹ pass 31\x1b[39m\n\x1b[34mℹ fail 1\x1b[39m\n\x1b[34mℹ cancelled 1\x1b[39m\n"
        "\x1b[34mℹ skipped 0\x1b[39m\n\x1b[34mℹ todo 1\x1b[39m\n\x1b[34mℹ duration_ms 81.2\x1b[39m\n",
        counts(31, 2, 1),  # cancelled counts as failed, todo as skipped: the parts add up to the total
    ),
    "npm test running two node suites": (
        "> app@1.0.0 test\n> node --test api && node --test ui\n\n# tests 3\n# pass 3\n# fail 0\n"
        "# tests 2\n# pass 1\n# fail 1\nnpm ERR! Test failed.  See above for more details.\n",
        counts(4, 1, 0),
    ),
    "pytest with errors and a decoy failure message": (
        "tests/test_a.py ..F.s\nFAILED tests/test_a.py::test_c - assert '3 passed in 1s'\n"
        "=========== 1 failed, 3 passed, 1 skipped, 2 warnings, 1 error in 0.41s ===========\n",
        counts(3, 2, 1),
    ),
    "pytest -q": ("....\n4 passed in 0.02s\n", counts(4, 0, 0)),
    "pytest long run with xfail/xpass": ("== 2 passed, 1 xfailed, 1 xpassed in 75.12s (0:01:15) ==\n", counts(3, 0, 1)),
    "pytest no tests": ("============ no tests ran in 0.01s ============\n", counts(0, 0, 0)),
    "jest": (
        "PASS src/a.test.js\nFAIL src/b.test.js\nTest Suites: 1 failed, 1 passed, 2 total\n"
        "Tests:       1 failed, 1 skipped, 2 todo, 5 passed, 9 total\nSnapshots:   0 total\nTime:        1.2 s\n",
        counts(5, 1, 3),
    ),
    "jest suite that could not run": ("Test Suites: 1 failed, 1 total\nTests:       0 total\n", counts(0, 0, 0)),
    "vitest": (
        " ✓ src/a.test.ts (3)\n\n Test Files  1 failed | 2 passed (3)\n      Tests  1 failed | 10 passed | 2 skipped (13)\n"
        "   Start at  12:00:00\n   Duration  1.23s\n",
        counts(10, 1, 2),
    ),
    "vitest todo": ("      Tests  2 passed | 1 todo (3)\n", counts(2, 0, 1)),
    "mocha": ("  api\n    ✓ works\n\n  12 passing (34ms)\n  2 pending\n  1 failing\n\n  1) api\n", counts(12, 1, 2)),
    "unittest failed": (
        "..s.F\n======\nFAIL: test_x\n" + "-" * 70 + "\nRan 5 tests in 0.002s\n\nFAILED (failures=1, skipped=1)\n",
        counts(3, 1, 1),
    ),
    "unittest ok": ("Ran 3 tests in 0.000s\n\nOK\n", counts(3, 0, 0)),
    "cargo test, two binaries": (
        "test result: ok. 5 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
        "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n",
        counts(7, 0, 1),
    ),
    "bun test": (" 5 pass\n 1 fail\n 1 skip\n 12 expect() calls\nRan 7 tests across 2 files. [50.00ms]\n", counts(5, 1, 1)),
    "deno test": ("running 3 tests\nok | 2 passed | 1 failed | 1 ignored (20ms)\n", counts(2, 1, 1)),
    "go test -v": (
        "=== RUN   TestA\n--- PASS: TestA (0.00s)\n=== RUN   TestB\n    --- PASS: TestB/sub (0.00s)\n"
        "--- FAIL: TestB (0.00s)\nFAIL\n",
        counts(1, 1, 0),
    ),
    "bare TAP with SKIP and TODO": (
        "TAP version 14\nok 1 - first\nok 2 - skipped # SKIP missing file\nnot ok 3 - boom\nnot ok 4 - later # TODO\n",
        counts(1, 1, 2),
    ),
    "CRLF and carriage-return progress": ("\rRunning...\rTests:       3 passed, 3 total\r\nTime: 1s\r\n", counts(3, 0, 0)),
}


@pytest.mark.parametrize("name", sorted(RUNNER_OUTPUTS))
def test_parse_test_counts_understands_each_runner(name):
    output, expected = RUNNER_OUTPUTS[name]
    assert parse_test_counts(output) == expected


@pytest.mark.parametrize(
    "noise",
    [
        "Build: 2 failed attempts, retrying\n3 passed checks\n",  # the old line scan read these as test results
        "ok\n",  # a bare "ok" from any command
        "ok  \texample.com/pkg\t0.012s\n",  # go test without -v: no counts are printed
        "--- FAIL: TestB (0.00s)\nFAIL\n",  # go test failures without -v: passes are invisible, so no counts
        "npm error Missing script: \"test\"\n",
        "",
    ],
)
def test_parse_test_counts_ignores_lines_that_are_not_a_runner_summary(noise):
    assert parse_test_counts(noise) is None


def test_format_test_counts_handles_zero_and_malformed_counts():
    assert format_test_counts(counts(0, 0, 0)) == "no tests ran"
    assert format_test_counts(counts(2, 1, 0)) == "2 passed · 1 failed · 0 skipped"
    assert format_test_counts({"passed": True, "failed": 0, "skipped": 0}) == ""
    assert format_test_counts({"passed": -1, "failed": 0, "skipped": 0}) == ""
    assert format_test_counts(None) == ""


# ----------------------------------------------------------------------------- orchestrator wiring


def test_test_counts_describe_the_last_test_run_only(monkeypatch):
    """A failing run with counts, then a passing rerun whose output has none: the old counts must not stay."""
    state = {"heals": 0}
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2)
                                                  for s in specs},
    )

    def fake_heal(**_kw):
        state["heals"] += 1
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    original = orchestrator.exec_with_retry

    def fake_exec(box, command, **kwargs):
        if command.startswith("npm test"):
            if state["heals"] == 0:
                return FakeResult(exit_code=1, stdout="# tests 3\n# pass 2\n# fail 1\n")
            return FakeResult(stdout="all good\n")
        return original(box, command, **kwargs)

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    disk = MemDisk()
    result = run_job(Settings(), "Build a tiny Secret Santa app", elves=2, client=ScriptedClient(state), disk=disk,
                     console=Console(file=io.StringIO(), force_terminal=False, width=200), verify_url=False,
                     keep_alive_minutes=0, mock=False)
    assert result.status == "done", result.error
    assert state["heals"] == 1 and result.tests_passed is True
    assert result.test_counts is None
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["test_counts"] is None
