"""Regression tests: a failed integration step is reported as the step that really failed.

The install/test loop looked only at exit codes and always said "integration tests failed": an install that
failed (the tests never ran) and a test command Archil stopped at its 300 s timeout (status ``timed_out``,
no exit code, output ending in ``# fail 0``) got the same words, and Santa's repair prompts chased failing tests."""

from __future__ import annotations

import io
import re

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import MAX_HEAL_ROUNDS, run_job

from fakes import FakeResult, MemDisk, ScriptedClient, ScriptedSandbox

# "merge-descriptors" is a real Express dependency: an install error naming it must not get the merge-conflict hint.
NPM_404 = "npm ERR! 404 Not Found - GET https://registry.npmjs.org/merge-descriptorz - Not found"
# `node --test` prints its results and then waits on a server a test left listening, until Archil stops it.
PASSED_THEN_HUNG = "ok 1 - GET /health\nok 2 - POST /api/wishes\n# pass 2\n# fail 0\n"
QA_FAILING = {
    "passed": False,
    "checks_run": 2,
    "findings": [
        {"severity": "major", "endpoint_or_area": "GET /", "summary": "blank page", "expected": "a list", "actual": ""}
    ],
    "summary": "blank page",
}
QA_PASSING = {"passed": True, "checks_run": 2, "findings": [], "summary": "all good"}


def _run(monkeypatch, answer, *, mock=False, qa_reports=None):
    """Run a job whose brains succeed; ``answer(command, prompts)`` may replace the sandbox's reply to a command."""
    prompts: list[str] = []

    def heal(**kw):
        prompts.append(kw["prompt"])
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    def brains(specs, disk, job_id, cancel=None, **kw):
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", heal)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    real = ScriptedSandbox.exec

    def exec_(self, command, **kwargs):
        reply = answer(command, prompts)
        if reply is None:
            return real(self, command, **kwargs)
        self.commands.append(command)
        return reply

    monkeypatch.setattr(ScriptedSandbox, "exec", exec_)
    out = io.StringIO()
    qa_runner = None
    if qa_reports:
        qa_runner = lambda prompt, url, plan, round_num: qa_reports[min(round_num, len(qa_reports)) - 1]  # noqa: E731
    result = run_job(
        Settings(),
        "Build a tiny test app",
        elves=2,
        client=ScriptedClient({"heals": 0}),
        disk=MemDisk(),
        console=Console(file=out, width=200, force_terminal=False),
        verify_url=qa_runner is not None,
        keep_alive_minutes=0,
        mock=mock,
        qa_runner=qa_runner,
    )
    return result, " ".join(out.getvalue().split()), prompts


def _problems(prompts: list[str]) -> list[str]:
    """The failure kind each repair prompt names (the line under "# Problem")."""
    return [re.search(r"# Problem\n\n(.*?)\n", p).group(1) for p in prompts]


@pytest.mark.parametrize("mock", [True, False], ids=["mock", "live"])
def test_a_failing_install_is_reported_as_an_install_failure(monkeypatch, mock):
    ran_tests = []

    def answer(command, prompts):
        if command.startswith("npm install"):
            return FakeResult(exit_code=1, stderr=NPM_404)
        if command.startswith("npm test"):
            ran_tests.append(command)
        return None

    result, console, prompts = _run(monkeypatch, answer, mock=mock)

    assert result.status == "failed"
    assert result.error.startswith("OrchestratorError: integration install failed:\n"), result.error
    assert NPM_404 in result.error and not ran_tests
    assert _problems(prompts) == ([] if mock else ["install failed after merging all branches"] * MAX_HEAL_ROUNDS)
    hint = console.split("Hint: ", 1)[1]
    assert "install output" in hint
    assert "integration test command" not in hint and "smaller task" not in hint  # not the tests or merge hint


@pytest.mark.parametrize("exit_code", [None, 137])  # the SDK's exit_code is Optional: a stopped command may have none
def test_a_test_run_archil_stopped_is_reported_as_a_timeout(monkeypatch, exit_code):
    def answer(command, prompts):
        if command.startswith("npm test"):
            return FakeResult(exit_code=exit_code, status="timed_out", stdout=PASSED_THEN_HUNG)
        return None

    result, console, prompts = _run(monkeypatch, answer)

    assert result.status == "failed"
    assert result.error.startswith(
        "OrchestratorError: integration tests timed out (still running after 300 s):\n"
    ), result.error
    assert "# fail 0" in result.error
    # The heal flow is unchanged (both rounds still run), but Santa is told why the passing run failed.
    kind = "tests timed out (still running after 300 s) after merging all branches"
    assert _problems(prompts) == [kind] * MAX_HEAL_ROUNDS
    assert all("server, timer or watcher" in p for p in prompts)
    assert "server, timer or watcher" in console.split("Hint: ", 1)[1]


def test_failing_tests_keep_their_wording(monkeypatch):
    def answer(command, prompts):
        if command.startswith("npm test"):
            return FakeResult(exit_code=1, stdout="not ok 1 - GET /health")
        return None

    result, console, prompts = _run(monkeypatch, answer)

    assert result.error.startswith("OrchestratorError: integration tests failed:\nnot ok 1"), result.error
    assert _problems(prompts) == ["tests failed after merging all branches"] * MAX_HEAL_ROUNDS
    assert all("server, timer or watcher" not in p for p in prompts)
    assert "integration test command" in console.split("Hint: ", 1)[1]


@pytest.mark.parametrize(
    ("broken", "warning"),
    [
        (("npm install", FakeResult(exit_code=1, stderr=NPM_404)), "the integration install failed after the QA repair"),
        (
            ("npm test", FakeResult(exit_code=None, status="timed_out", stdout=PASSED_THEN_HUNG)),
            "the integration tests timed out (still running after 300 s) after the QA repair",
        ),
    ],
    ids=["install-failed", "tests-timed-out"],
)
def test_the_qa_repair_check_names_the_failed_step(monkeypatch, broken, warning):
    prefix, reply = broken

    def answer(command, prompts):  # mock mode never repairs the integration: a prompt means the QA repair ran
        return reply if prompts and command.startswith(prefix) else None

    result, console, prompts = _run(monkeypatch, answer, mock=True, qa_reports=[QA_FAILING, QA_PASSING])

    assert result.status == "done", result.error  # QA problems never fail a finished job
    assert len(prompts) == 1
    assert warning in console
    assert "QA repair left the integration tests failing" not in console
