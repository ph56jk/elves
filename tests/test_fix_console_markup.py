"""Regression tests: untrusted text printed by the orchestrator must never be parsed as Rich markup.

Error messages can carry text an elf controls (for example a pydantic error quoting a tampered ``plan.json``).
A stray closing tag such as ``[/x]`` made ``console.print`` raise ``MarkupError`` inside the ``finally`` block,
which skipped every sandbox deletion after it.
"""

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import run_job

from fakes import MemDisk, ScriptedClient

TASK = "Build a tiny Secret Santa app"


@pytest.fixture
def wiring(monkeypatch):
    state: dict = {"tamper": None}
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))

    def fake_brains(specs, disk, job_id, cancel=None):
        if state["tamper"] is not None:  # an elf rewrites the shared plan.json through its /workshop mount
            disk.put_object(f"jobs/{job_id}/plan.json", json.dumps(state["tamper"]), "application/json")
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=7, duration_seconds=1.0) for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    return state


def go(state):
    out = io.StringIO()
    client, disk = ScriptedClient(state), MemDisk()
    result = run_job(
        Settings(), TASK, elves=2, client=client, disk=disk, console=Console(file=out, force_terminal=False, width=200),
        verify_url=False, keep_alive_minutes=0, mock=False,
    )
    return result, client, out.getvalue()


def test_a_tampered_plan_with_markup_does_not_skip_sandbox_cleanup(wiring):
    wiring["tamper"] = {"summary": "x", "contract": ["[/x]"], "tasks": []}

    result, client, out = go(wiring)

    assert client.created, "the run should have created sandboxes"
    assert all(box.deleted for box in client.created), "every sandbox must be deleted"
    assert "could not publish the report" in out
    assert "[/x]" in out  # printed literally, not parsed as markup
    assert "Cleaned up 2 elf sandbox(es) and Santa." in out


def test_a_job_error_containing_markup_is_printed_literally(wiring, monkeypatch):
    def failing_plan(task, tree, n, model, **kw):
        raise RuntimeError("tests failed: [/red] not ok 1 [bold]boom")

    monkeypatch.setattr(orchestrator, "plan_with_santa", failing_plan)

    result, client, out = go(wiring)

    assert result.status == "failed"
    assert "[/red] not ok 1 [bold]boom" in out
    assert all(box.deleted for box in client.created)
