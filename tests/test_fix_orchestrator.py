"""Regression tests for orchestrator shell quoting, URL redaction, merging, and cleanup."""

from __future__ import annotations

import io
import shlex

import pytest
from rich.console import Console

from elves import orchestrator
from elves.archil_client import cleanup_job_sandboxes, redact_url_userinfo, safe_delete_sandbox
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import OrchestratorError, run_job

from fakes import FakeResult, FakeSandbox, MemDisk, ScriptedClient, ScriptedSandbox

TASK = "Build a tiny test app"


def quiet() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


def success_wiring(monkeypatch, plan=None):
    state: dict = {"heals": 0}

    def fake_plan(task, tree, n, model, **kw):
        return plan if plan is not None else build_mock_plan(task, n)

    def fake_brains(specs, disk, job_id, cancel=None):
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    def fake_heal(**kw):
        state["heals"] += 1
        state["healed"] = True
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return state


def run_with_client(client, **kwargs):
    options = dict(
        elves=2,
        client=client,
        disk=MemDisk(),
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
        mock=False,
    )
    options.update(kwargs)
    return run_job(Settings(), TASK, **options)


def test_merge_command_quotes_the_complete_message_and_branch(monkeypatch):
    evil_task_id = "api';$(touch /tmp/pwned);`touch /tmp/pwned-again`\n;echo injected"
    plan = build_mock_plan(TASK, 1)
    plan.tasks[0].id = evil_task_id
    state = success_wiring(monkeypatch, plan=plan)

    client = ScriptedClient(state)
    result = run_with_client(client, elves=1)

    assert result.status == "done", result.error
    santa = client.created[0]
    merge_commands = [c for c in santa.commands if c.startswith("git merge --no-ff")]
    assert len(merge_commands) == 1
    parts = shlex.split(merge_commands[0])
    assert parts[:5] == ["git", "merge", "--no-ff", "-q", "-m"]
    assert parts[5] == f"Merge elf-1 ({evil_task_id})"
    assert parts[6] == "origin/elf-1"
    assert len(parts) == 7
    assert any("git merge-base --is-ancestor origin/elf-1 HEAD" in c for c in santa.commands)


def test_url_userinfo_is_redacted_from_execution_errors():
    token = "ghp_abcdefghijklmnopqrstuvwxyz"
    url = f"https://user:{token}@example.invalid/private/repo.git"
    box = FakeSandbox()

    def failing_exec(command, **kwargs):
        return FakeResult(exit_code=128, stderr=f"fatal: authentication failed for {url}")

    box.exec = failing_exec
    with pytest.raises(OrchestratorError) as raised:
        orchestrator._sh(box, "git clone", what="clone --repo")

    message = str(raised.value)
    assert token not in message
    assert "https://user:[REDACTED]@example.invalid" not in message  # the password is gone entirely
    assert "https://[REDACTED]@example.invalid" in message
    assert redact_url_userinfo(url) == "https://[REDACTED]@example.invalid/private/repo.git"


def test_external_repo_clone_is_followed_by_a_scrubbed_remote_url(monkeypatch):
    state = success_wiring(monkeypatch)
    token = "ghp_abcdefghijklmnopqrstuvwxyz"
    repo_url = f"https://user:{token}@example.invalid/private/repo.git"
    client = ScriptedClient(state)

    result = run_with_client(client, repo_url=repo_url)

    assert result.status == "done", result.error
    commands = client.created[0].commands
    assert any("git clone -q --bare" in c and token in c for c in commands)
    scrub_commands = [c for c in commands if "remote set-url origin" in c]
    assert len(scrub_commands) == 1
    assert token not in scrub_commands[0]
    assert "https://[REDACTED]@example.invalid/private/repo.git" in scrub_commands[0]


def test_missing_elf_branch_fails_instead_of_counting_as_merged(monkeypatch):
    state = success_wiring(monkeypatch)

    class MissingBranchSandbox(ScriptedSandbox):
        def exec(self, command, **kwargs):
            if command.startswith("git rev-parse --verify"):  # the per-branch check, not the fetch-wait loop
                self.commands.append(command)
                return FakeResult(exit_code=1, stderr="unknown revision")
            return super().exec(command, **kwargs)

    client = ScriptedClient(state)

    def create_missing_branch_sandbox(**kwargs):
        box = MissingBranchSandbox(state, **kwargs)
        client.created.append(box)
        return box

    client.sandboxes.create = create_missing_branch_sandbox
    result = run_with_client(client)

    assert result.status == "failed"
    assert "did not push origin/elf-1" in result.error
    assert result.merged_branches == []
    assert result.merge_conflicts == []
    assert all(box.deleted for box in client.created)


def test_final_cleanup_reconciles_orphaned_labeled_sandboxes(monkeypatch):
    state = success_wiring(monkeypatch)
    client = ScriptedClient(state)
    orphan = ScriptedSandbox(state)
    orphan.kwargs = {"labels": {"app": "elves", "job": "unused", "agent": "elf-orphan"}}

    def list_by_labels(labels):
        orphan.kwargs["labels"]["job"] = labels.get("job")
        return client.created + [orphan]

    client.sandboxes.list = list_by_labels
    result = run_with_client(client)

    assert result.status == "done", result.error
    assert orphan.deleted is True
    assert all(box.deleted for box in client.created)


def test_cleanup_job_sandboxes_respects_keep_ids_and_delete_retries():
    class FlakyDelete(FakeSandbox):
        def __init__(self):
            super().__init__()
            self.delete_calls = 0

        def delete(self):
            self.delete_calls += 1
            if self.delete_calls < 3:
                raise RuntimeError("409 conflict: sandbox is stopping")
            self.deleted = True

    flaky = FlakyDelete()
    assert safe_delete_sandbox(flaky, retries=3, backoff_seconds=0) is True
    assert flaky.delete_calls == 3

    client = ScriptedClient({})
    job = "job-cleanup"
    worker = client.sandboxes.create(labels={"app": "elves", "job": job, "agent": "elf-1"})
    keeper = client.sandboxes.create(labels={"app": "elves", "job": job, "agent": "santa"})
    orphan = FakeSandbox()
    orphan.kwargs = {"labels": {"app": "elves", "job": job, "agent": "elf-orphan"}}
    client.sandboxes.list = lambda labels: [worker, keeper, orphan]

    deleted, remaining = cleanup_job_sandboxes(client, job, keep_ids={keeper.id}, backoff_seconds=0)

    assert worker.deleted and orphan.deleted and not keeper.deleted
    assert set(deleted) == {worker.id, orphan.id}
    assert remaining == []
