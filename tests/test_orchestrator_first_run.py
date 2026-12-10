"""Orchestrator behaviour a first-time user sees: Claude checks, friendly failures, Ctrl+C and cleanup messages."""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from elves import orchestrator, preflight
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import OrchestratorError, run_job
from elves.santa import PlanningError

from fakes import MemDisk, ScriptedClient, ScriptedSandbox

TASK = "Build a tiny test app"


def recording_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=400)


def output(console: Console) -> str:
    return " ".join(console.file.getvalue().split())


def wiring(monkeypatch, *, plan_error=None, brains=None):
    def fake_plan(task, tree, n, model, **kw):
        if plan_error is not None:
            raise plan_error
        return build_mock_plan(task, n)

    def fake_brains(specs, disk, job_id, cancel=None):
        if brains is not None:
            return brains(specs)
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(
        orchestrator, "heal_with_santa", lambda **kw: BrainRunResult(agent="santa", exit_code=0, tool_calls=1)
    )


def go(client, console, **kwargs):
    options = dict(elves=2, client=client, disk=MemDisk(), console=console, verify_url=False, keep_alive_minutes=0,
                   mock=False)
    options.update(kwargs)
    return run_job(Settings(), TASK, **options)


# ----------------------------------------------------------------------------- Claude Code


def test_missing_claude_is_reported_as_not_installed(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: None)
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    client = ScriptedClient({})
    with pytest.raises(OrchestratorError, match="not installed"):
        go(client, recording_console())
    assert client.created == []


def test_ignored_anthropic_key_is_mentioned_when_login_is_wrong(monkeypatch):
    for var in preflight.ANTHROPIC_AUTH_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-appear-123")
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "api_key")
    with pytest.raises(OrchestratorError) as caught:
        go(ScriptedClient({}), recording_console())
    assert "ANTHROPIC_API_KEY is set in your shell" in str(caught.value)
    assert "sk-ant-should-not-appear" not in str(caught.value)


def test_logged_in_run_notes_that_anthropic_variables_are_ignored(monkeypatch):
    for var in preflight.ANTHROPIC_AUTH_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-appear-123")
    wiring(monkeypatch)
    console = recording_console()
    result = go(ScriptedClient({}), console)
    assert result.status == "done", result.error
    assert "ANTHROPIC_API_KEY is set in your shell; Elves ignores it" in output(console)
    assert "sk-ant-should-not-appear" not in output(console)


# ----------------------------------------------------------------------------- per-run labels


def test_every_sandbox_carries_this_runs_label(monkeypatch):
    wiring(monkeypatch)
    client = ScriptedClient({})
    result = go(client, recording_console())
    assert result.status == "done", result.error
    tokens = {box.kwargs["labels"].get("run") for box in client.created}
    assert len(tokens) == 1 and None not in tokens
    assert {box.kwargs["labels"]["agent"] for box in client.created} == {"santa", "elf-1", "elf-2"}


def test_final_cleanup_leaves_another_run_with_the_same_job_id_alone(monkeypatch):
    wiring(monkeypatch)
    client = ScriptedClient({})
    stranger = ScriptedSandbox({})
    seen_labels = []

    def list_by_labels(labels):
        seen_labels.append(dict(labels))
        stranger.kwargs = {"labels": {"app": "elves", "job": labels["job"], "agent": "elf-1", "run": "other-run"}}
        candidates = client.created + [stranger]
        return [
            box
            for box in candidates
            if all(box.kwargs["labels"].get(key) == value for key, value in labels.items())
            and not box.deleted
        ]

    client.sandboxes.list = list_by_labels
    result = go(client, recording_console())

    assert result.status == "done", result.error
    assert seen_labels and all("run" in labels for labels in seen_labels)
    assert stranger.deleted is False
    assert all(box.deleted for box in client.created)


# ----------------------------------------------------------------------------- friendly failures


def test_in_run_failures_use_the_friendly_message_and_hint(monkeypatch):
    wiring(monkeypatch, plan_error=PlanningError("Santa took longer than 600s to plan"))
    console = recording_console()
    result = go(ScriptedClient({}), console)
    text = output(console)
    assert result.status == "failed"
    assert f"Job {result.job_id} failed. Santa could not produce a valid plan" in text
    assert "Hint: Try again; if planning keeps failing, simplify or clarify the task." in text


def test_error_text_with_brackets_is_printed_literally(monkeypatch):
    wiring(monkeypatch, plan_error=PlanningError("bad [/fake] markup [bold]in output"))
    console = recording_console()
    result = go(ScriptedClient({}), console)
    assert result.status == "failed"
    assert "bad [/fake] markup [bold]in output" in output(console)


def test_lost_network_during_cleanup_tells_the_user_what_to_run(monkeypatch):
    wiring(monkeypatch)
    client = ScriptedClient({})

    def offline(labels):
        raise ConnectionError("network is unreachable")

    client.sandboxes.list = offline
    console = recording_console()
    result = go(client, console)
    text = output(console)
    assert f"run `uv run elves cleanup --job {result.job_id}` when the network is back" in text


def test_santa_that_could_not_be_deleted_is_not_reported_as_cleaned_up(monkeypatch):
    wiring(monkeypatch)
    monkeypatch.setattr(orchestrator, "safe_delete_sandbox", lambda box: box.kwargs["labels"]["agent"] != "santa")
    client = ScriptedClient({})
    client.sandboxes.list = lambda labels: [b for b in client.created if b.kwargs["labels"]["agent"] == "santa"]
    monkeypatch.setattr(
        orchestrator,
        "cleanup_job_sandboxes",
        lambda client_arg, job_id, keep_ids=None, run_token=None: ([], [client.created[0].id]),
    )
    console = recording_console()
    result = go(client, console)
    text = output(console)
    assert result.status == "done"
    assert "and Santa" not in text
    assert "Santa's sandbox could not be deleted" in text
    assert f"uv run elves cleanup --job {result.job_id}" in text


# ----------------------------------------------------------------------------- Ctrl+C


def test_ctrl_c_names_the_job_and_the_fallback_cleanup_command(monkeypatch):
    def interrupted(specs):
        raise KeyboardInterrupt

    wiring(monkeypatch, brains=interrupted)
    client = ScriptedClient({})
    console = recording_console()
    result = go(client, console)
    text = output(console)
    assert result.status == "cancelled"
    assert f"Deleting the sandboxes of job {result.job_id}" in text
    assert f"uv run elves cleanup --job {result.job_id}" in text
    assert "and Santa." in text
    assert all(box.deleted for box in client.created)


def test_cleanup_guard_is_installed_only_during_cleanup(monkeypatch):
    calls = []

    def fake_guard(job_id, warn):
        calls.append(job_id)
        return lambda: calls.append("restored")

    monkeypatch.setattr(orchestrator, "guard_cleanup_from_ctrl_c", fake_guard)
    wiring(monkeypatch)
    result = go(ScriptedClient({}), recording_console())
    assert calls == [result.job_id, "restored"]


def test_mock_run_prints_warning_that_task_is_ignored(monkeypatch):
    monkeypatch.setattr(
        orchestrator,
        "_call_run_brains_parallel",
        lambda specs, disk, job_id, cancel_event, max_concurrent: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )
    console = recording_console()
    result = run_job(
        Settings(),
        "Build a custom Rust compiler",
        elves=2,
        client=ScriptedClient({}),
        disk=MemDisk(),
        console=console,
        verify_url=False,
        keep_alive_minutes=0,
        mock=True,
    )
    assert result.status == "done", result.error
    assert "--mock ignores your task text and builds the fixed demo wish-list app" in output(console)


def test_plan_heartbeat_and_rejected_plan_chat_updates(monkeypatch):
    import json
    import time

    monkeypatch.setattr(orchestrator, "PLAN_HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )

    seen_board_summaries: list[str] = []
    disk = MemDisk()

    def slow_plan(task, tree, n, model, **kw):
        on_attempt = kw.get("on_attempt")
        if callable(on_attempt):
            on_attempt({"attempt": 1, "seconds": 12.0, "output_tokens": 500, "problems": ["overlapping owns"]})
        time.sleep(0.08)
        for key, val in disk.store.items():
            if key.endswith("/board/santa.json"):
                seen_board_summaries.append(json.loads(val)["summary"])
        return build_mock_plan(task, n)

    monkeypatch.setattr(orchestrator, "plan_with_santa", slow_plan)
    result = run_job(
        Settings(),
        TASK,
        elves=2,
        client=ScriptedClient({}),
        disk=disk,
        console=recording_console(),
        verify_url=False,
        keep_alive_minutes=0,
        mock=False,
    )
    assert result.status == "done", result.error
    assert any("planning..." in summary for summary in seen_board_summaries)
    assert any(
        b"Plan attempt 1 rejected (12s): overlapping owns" in val
        for key, val in disk.store.items()
        if f"jobs/{result.job_id}/chat/" in key
    )
