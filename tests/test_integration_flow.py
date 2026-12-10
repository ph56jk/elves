"""Whole-pipeline tests with scripted sandboxes: Claude mode, merge conflicts, failing tests, repair rounds."""

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import MAX_HEAL_ROUNDS, run_job

from fakes import MemDisk, ScriptedClient

TASK = "Build a tiny Secret Santa app"


def quiet():
    return Console(file=io.StringIO(), force_terminal=False, width=120)


@pytest.fixture
def wiring(monkeypatch):
    """Fake Claude: no planning call, brains that succeed, a Santa repair brain that records its prompts."""
    state: dict = {"heals": 0, "prompts": [], "specs": []}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))

    def fake_brains(specs, disk, job_id, cancel=None):
        state["specs"] = specs
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=7, duration_seconds=1.0) for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)

    def fake_heal(
        *, prompt, mcp_config, model, job_id, disk, cwd, timeout_seconds=600, cancel_event=None, effort=None
    ):
        state["effort"] = effort
        state["heals"] += 1
        state["healed"] = True
        state["prompts"].append((prompt, model, json.loads(mcp_config.read_text())))
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=3)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return state


def go(state, **kwargs):
    client, disk = ScriptedClient(state), MemDisk()
    result = run_job(Settings(), TASK, elves=2, client=client, disk=disk, console=quiet(), verify_url=False,
                     keep_alive_minutes=0, mock=kwargs.pop("mock", False), **kwargs)
    return result, client, disk


def test_planning_attempts_are_recorded_in_the_result(wiring, monkeypatch):
    def fake_plan(task, tree, n, model, **kw):
        kw["on_attempt"]({"attempt": 1, "seconds": 42.0, "output_tokens": 1500, "num_turns": 1, "problems": []})
        assert kw["effort"] == "medium"  # ELVES_SANTA_EFFORT default reaches the planning call
        return build_mock_plan(task, n)

    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.plan_attempts == [{"attempt": 1, "seconds": 42.0, "output_tokens": 1500, "num_turns": 1,
                                     "problems": []}]
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["plan_attempts"][0]["output_tokens"] == 1500 and "plan_s" in summary["step_timings"]


def test_commits_are_attributed_to_their_author_and_the_plan_lists_handoffs(wiring):
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    logs = [c for box in client.created for c in box.commands if c.startswith("git log --format")]
    elf2 = next(c for c in logs if "origin/elf-2" in c)
    assert "--no-merges --author=elf-2@elves.local" in elf2  # elf-2 merged elf-1's branch; not its commits
    chat = [json.loads(v) for k, v in disk.store.items() if "/chat/" in k]
    plan_msg = next(m["message"] for m in chat if m["message"].startswith("Plan ready"))
    assert "Handoffs: @elf-1 -> @elf-2" in plan_msg


def test_clean_claude_run_builds_prompts_and_publishes_a_report(wiring):
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.heal_rounds == 0 and result.merge_conflicts == [] and result.tests_passed is True
    assert result.merged_branches == ["elf-1", "elf-2"]
    assert result.sandboxes_used == 3
    assert set(result.step_timings) >= {"init_s", "plan_s", "spawn_s", "work_s", "integrate_s", "showtime_s", "total_s"}
    assert result.commits_by_agent["elf-1"] == ["abc1234 feat: some work"]
    assert result.report_url and result.report_url.startswith("https://share.invalid/")
    # elf brains were built as real Claude commands with the right model and flags
    spec = wiring["specs"][0]
    assert spec.command[0] == "claude" and "--bare" not in spec.command and spec.retry_on_zero_tools is True
    assert spec.command[spec.command.index("--model") + 1] == "sonnet"
    prompt = spec.command[spec.command.index("-p") + 1]
    assert "elf-1" in prompt and "Files you own" in prompt and TASK in prompt
    # report and summary exist on the disk, and every sandbox is gone
    assert f"jobs/{result.job_id}/result/report.html" in disk.store
    assert all(box.deleted for box in client.created)
    santa = client.created[0]
    assert b"node_modules/" in santa.files.uploaded["/work/.gitignore"]
    assert any("origin/elf-1" in c and "merge" in c for c in santa.commands)


def test_merge_conflict_is_repaired_by_santa(wiring):
    wiring["conflict"] = True
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.merge_conflicts == ["elf-2"] and result.heal_rounds == 1 and wiring["heals"] == 1
    prompt, model, cfg = wiring["prompts"][0]
    assert model == "opus" and "conflict" in prompt and "repair round 1 of 2" in prompt
    assert wiring["effort"] == "medium"  # ELVES_SANTA_EFFORT default reaches the repair brain
    server = cfg["mcpServers"]["elves"]["args"]
    assert "santa" in server and "--sandbox" in server
    assert result.merged_branches == ["elf-1", "elf-2"]
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["merge_conflicts"] == ["elf-2"] and summary["heal_rounds"] == 1
    chat = [json.loads(v)["message"] for k, v in disk.store.items() if "/chat/" in k]
    assert any("Repair round 1" in m for m in chat) and any("repaired" in m for m in chat)


def test_failing_tests_get_one_repair_round_then_pass(wiring):
    wiring["test_fail_until_heals"] = 1
    result, _, _ = go(wiring)
    assert result.status == "done" and result.heal_rounds == 1 and result.tests_passed is True
    assert "tests failed" in wiring["prompts"][0][0] and "not ok 1" in wiring["prompts"][0][0]


def test_repairs_stop_after_two_rounds(wiring):
    wiring["test_fail_until_heals"] = 99
    result, client, _ = go(wiring)
    assert result.status == "failed" and "integration tests failed" in result.error
    assert result.heal_rounds == MAX_HEAL_ROUNDS == wiring["heals"] == 2
    assert all(box.deleted for box in client.created)  # a failed run still cleans up and still gets a report
    assert result.report_url


def test_mock_mode_never_calls_santa(wiring):
    wiring["conflict"] = True
    result, client, _ = go(wiring, mock=True)
    assert result.status == "failed" and "merge of elf-2 failed" in result.error
    assert wiring["heals"] == 0 and all(box.deleted for box in client.created)


def test_failed_repair_brain_fails_the_job(wiring, monkeypatch):
    wiring["test_fail_until_heals"] = 99
    monkeypatch.setattr(
        orchestrator, "heal_with_santa", lambda **kw: BrainRunResult(agent="santa", exit_code=1, error="claude crashed")
    )
    result, client, _ = go(wiring)
    assert result.status == "failed" and "repair round 1 failed" in result.error
    assert all(box.deleted for box in client.created)


@pytest.mark.parametrize("method", [None, "oauth_token", "api_key"])
def test_claude_mode_refuses_anything_but_the_subscription_login(wiring, monkeypatch, method):
    from elves.orchestrator import OrchestratorError

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: method)
    client = ScriptedClient(wiring)
    with pytest.raises(OrchestratorError, match="claude.ai"):
        run_job(Settings(), TASK, client=client, disk=MemDisk(), console=quiet(), mock=False)
    assert client.created == []  # nothing was created
