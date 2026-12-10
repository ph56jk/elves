"""Offline tests for the QA elf loop: it always ends, counts its repairs honestly, and ships repaired code."""

from __future__ import annotations

import io
import json
import re

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.orchestrator import MAX_HEAL_ROUNDS, run_job
from elves.mock_elf import build_mock_plan
from elves.qa import MAX_QA_ROUNDS, QA_FIX_UNVERIFIED
from elves.report import normalize_qa_rounds

from fakes import MemDisk, ScriptedClient

FAILING = {
    "passed": False,
    "checks_run": 4,
    "findings": [
        {
            "severity": "major",
            "endpoint_or_area": "GET /api/wishes",
            "summary": "list is empty after POST",
            "expected": "the new wish",
            "actual": "[]",
            "suspected_files": ["server.js"],
        }
    ],
    "summary": "wishes are not saved",
}
PASSING = {"passed": True, "checks_run": 4, "findings": [], "summary": "all good"}


@pytest.fixture
def harness(monkeypatch):
    state = {"heal_prompts": [], "qa_calls": [], "repair_ok": True, "test_fail_until_heals": 0, "heals": 0}

    def fake_brains(specs, disk, job_id, cancel=None, **kwargs):
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    def fake_heal(**kw):
        state["heal_prompts"].append(kw["prompt"])
        state["heals"] += 1
        ok = state["repair_ok"]
        return BrainRunResult(agent="santa", exit_code=0 if ok else 1, tool_calls=1, error=None if ok else "boom")

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))

    def run(reports, *, mock=True):
        def qa(prompt, url, plan, round_num):
            state["qa_calls"].append(round_num)
            report = reports[min(len(state["qa_calls"]), len(reports)) - 1]
            if isinstance(report, Exception):
                raise report
            return report

        client = ScriptedClient(state)  # the sandbox fake reads test_fail_until_heals / heals from here
        disk = MemDisk()
        result = run_job(
            Settings(),
            "QA loop",
            elves=2,
            mock=mock,
            client=client,
            disk=disk,
            console=Console(file=io.StringIO(), width=200),
            verify_url=True,
            keep_alive_minutes=0,
            qa_runner=qa,
        )
        summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
        return result, summary, client.created[0], disk

    state["run"] = run
    return state


def bundles(santa) -> int:
    return sum(1 for command in santa.commands if command.startswith("git bundle create"))


def test_qa_that_never_passes_stops_after_the_last_round(harness):
    result, summary, santa, _ = harness["run"]([FAILING])
    assert result.status == "done", result.error  # QA never fails a finished job
    assert harness["qa_calls"] == list(range(1, MAX_QA_ROUNDS + 1))
    assert len(harness["heal_prompts"]) == MAX_QA_ROUNDS - 1  # one repair between two QA runs
    assert [r["status"] for r in summary["qa_rounds"]] == ["failed"] * MAX_QA_ROUNDS
    # The fix was deployed but QA still failed afterwards: it is not reported as repaired.
    assert [f["repaired"] for f in summary["qa_rounds"][0]["findings"]] == [QA_FIX_UNVERIFIED]
    assert [f["repaired"] for f in summary["qa_rounds"][-1]["findings"]] == [False]
    shown = normalize_qa_rounds(summary["qa_rounds"])
    assert [f["repair"] for f in shown[0]["findings"]] == [QA_FIX_UNVERIFIED]
    assert bundles(santa) == 2  # re-exported after the QA repair was pushed, so `elves pull` gets it


def test_finding_counts_as_repaired_once_the_next_round_passes(harness):
    result, summary, _, _ = harness["run"]([FAILING, PASSING])
    assert result.status == "done", result.error
    assert harness["qa_calls"] == [1, 2]
    assert [r["status"] for r in summary["qa_rounds"]] == ["failed", "passed"]
    assert summary["qa_rounds"][0]["findings"][0]["repaired"] is True
    assert normalize_qa_rounds(summary["qa_rounds"])[0]["findings"][0]["repair"] == "repaired"


def test_qa_repair_prompt_numbers_qa_repairs_on_their_own(harness):
    """After two integration repairs the QA repair said "repair round 3 of 2"; it is QA repair 1 of 1."""
    harness["test_fail_until_heals"] = MAX_HEAL_ROUNDS  # integration needs both repair rounds
    result, summary, _, _ = harness["run"]([FAILING, PASSING], mock=False)
    assert result.status == "done", result.error
    assert len(harness["heal_prompts"]) == MAX_HEAL_ROUNDS + 1
    rounds = [re.search(r"repair round (\d+) of (\d+)", prompt).groups() for prompt in harness["heal_prompts"]]
    assert rounds == [("1", "2"), ("2", "2"), ("1", str(MAX_QA_ROUNDS - 1))]
    assert summary["heal_rounds"] == MAX_HEAL_ROUNDS + 1  # the total still counts every Santa repair


def test_qa_runner_crash_ends_qa_without_repairs(harness):
    result, summary, santa, _ = harness["run"]([RuntimeError("[bold]no json[/bold]")])
    assert result.status == "done", result.error
    assert harness["qa_calls"] == [1] and harness["heal_prompts"] == []
    assert summary["qa_rounds"] == []
    assert bundles(santa) == 1


def test_failed_qa_repair_is_not_reported_as_a_fix(harness):
    harness["repair_ok"] = False
    result, summary, santa, _ = harness["run"]([FAILING])
    assert result.status == "done", result.error
    assert harness["qa_calls"] == [1] and len(harness["heal_prompts"]) == 1
    assert summary["qa_rounds"][0]["findings"][0]["repaired"] is False
    assert bundles(santa) == 1  # nothing new was pushed
