"""Regression tests for orchestrator shell quoting, URL redaction, merging, and cleanup."""

from __future__ import annotations

import io
import json
import shlex
import signal
import time
from types import SimpleNamespace

import pytest
from rich.console import Console

from elves import archil_client, orchestrator
from elves.archil_client import cleanup_job_sandboxes, redact_url_userinfo, safe_delete_sandbox
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import OrchestratorError, run_job
from elves.santa import PlanningError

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


# ----------------------------------------------------------------------------- cleanup on every failure path


class StageFailingSandbox(ScriptedSandbox):
    """Fails every command containing ``state["fail_cmd"]`` inside the sandbox of ``state["fail_agent"]``."""

    def exec(self, command, **kwargs):
        st = self.state
        agent = self.kwargs.get("labels", {}).get("agent")
        if st.get("fail_cmd") and st["fail_cmd"] in command and agent == st.get("fail_agent"):
            self.commands.append(command)
            return FakeResult(exit_code=1, stderr=f"simulated failure in {agent}")
        return super().exec(command, **kwargs)


def blind_client(state):
    """A client whose label listing sees nothing: only the orchestrator's own bookkeeping can delete sandboxes."""
    client = ScriptedClient(state)

    def create(**kwargs):
        if kwargs["labels"]["agent"] == state.get("create_fails_for"):
            raise RuntimeError("archil: sandbox capacity exhausted")
        box = StageFailingSandbox(state, **kwargs)
        client.created.append(box)
        return box

    client.sandboxes.create = create
    client.sandboxes.list = lambda labels: []  # eventual consistency or a broken list call: no safety net
    return client


FAILURE_STAGES = {
    "santa-setup": ({"fail_agent": "santa", "fail_cmd": "git config --global"}, "santa: git config failed"),
    "planning": ({"plan_error": True}, "PlanningError"),
    "elf-create": ({"create_fails_for": "elf-2"}, "could not set up elves"),
    "elf-clone": ({"fail_agent": "elf-2", "fail_cmd": "git clone -q"}, "elf-2: clone failed"),
    "elf-brain": ({"brain_fails": True}, "elves failed: elf-1"),
    "merge": ({"fail_agent": "santa", "fail_cmd": "git rev-parse --verify"}, "did not push origin/elf-1"),
    "tests": ({"test_fail_until_heals": 99}, "integration tests failed"),
    "app-start": ({"fail_agent": "santa", "fail_cmd": "urllib.request"}, "did not start listening"),
    "public-url": ({"url_down": True}, "not reachable"),
}


@pytest.mark.parametrize("stage", list(FAILURE_STAGES))
def test_every_failure_stage_deletes_every_sandbox_without_the_label_safety_net(monkeypatch, stage):
    knobs, expected_error = FAILURE_STAGES[stage]
    state = success_wiring(monkeypatch)
    state.update(knobs)
    monkeypatch.setattr(
        orchestrator, "time", SimpleNamespace(monotonic=time.monotonic, time=time.time, sleep=lambda _s: None)
    )
    if knobs.get("plan_error"):

        def no_plan(*args, **kwargs):
            raise PlanningError("Santa could not produce a valid plan: tasks must be assigned to exactly 2 elves")

        monkeypatch.setattr(orchestrator, "plan_with_santa", no_plan)
    if knobs.get("brain_fails"):
        monkeypatch.setattr(
            orchestrator,
            "run_brains_parallel",
            lambda specs, disk, job_id, cancel=None: {
                s.agent: BrainRunResult(agent=s.agent, exit_code=1 if s.agent == "elf-1" else 0, error="exit code 1")
                for s in specs
            },
        )
    if knobs.get("url_down"):
        monkeypatch.setattr(orchestrator, "http_check", lambda url, **kw: (None, "connection refused"))
    client, disk = blind_client(state), MemDisk()

    # keep-alive is requested on purpose: a failed run must still delete Santa's sandbox
    result = run_with_client(client, disk=disk, keep_alive_minutes=30, verify_url=bool(knobs.get("url_down")))

    assert result.status == "failed"
    assert expected_error in result.error  # the run really failed at the intended stage, not earlier
    assert client.created, "at least Santa's sandbox must exist"
    leaked = [box.kwargs["labels"]["agent"] for box in client.created if not box.deleted]
    assert leaked == [], f"{stage}: sandboxes left running: {leaked}"
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["status"] == "failed" and summary["remaining_sandboxes"] == []
    assert f"jobs/{result.job_id}/result/report.html" in disk.store  # every failure still gets a report


def test_cleanup_survives_a_failing_report_and_an_undeletable_sandbox(monkeypatch):
    state = success_wiring(monkeypatch)
    monkeypatch.setattr(archil_client, "time", SimpleNamespace(sleep=lambda _s: None))  # cleanup retry backoff

    def broken_publish(disk, job_id):
        raise RuntimeError("share service unavailable")

    monkeypatch.setattr(orchestrator, "publish_report", broken_publish)
    client, disk = ScriptedClient(state), MemDisk()
    stuck = []

    def create(**kwargs):
        box = ScriptedSandbox(state, **kwargs)
        if kwargs["labels"]["agent"] == "elf-1":

            def refuse_delete():
                raise RuntimeError("permission denied")

            box.delete = refuse_delete
            stuck.append(box)
        client.created.append(box)
        return box

    client.sandboxes.create = create
    printed = io.StringIO()

    result = run_with_client(client, disk=disk, console=Console(file=printed, width=300, force_terminal=False))

    assert result.status == "done", result.error  # a report failure never turns a good run into a failed one
    assert result.report_url is None
    others = [box for box in client.created if box not in stuck]
    assert len(others) == 2 and all(box.deleted for box in others)  # one stuck elf does not stop the rest
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["remaining_sandboxes"] == [stuck[0].id]  # the leak is recorded, not silently dropped
    assert "could not publish the report" in printed.getvalue()
    assert stuck[0].id in printed.getvalue()


def test_sigterm_during_work_is_a_cancellation_that_cleans_up_and_restores_the_handler(monkeypatch):
    success_wiring(monkeypatch)
    seen = {}

    def terminated_mid_work(specs, disk, job_id, cancel=None):
        seen["cancel"] = cancel
        signal.raise_signal(signal.SIGTERM)  # what `docker stop`, systemd or a cancelled CI job delivers
        raise AssertionError("SIGTERM should have interrupted the work phase")

    monkeypatch.setattr(orchestrator, "run_brains_parallel", terminated_mid_work)

    def caller_handler(signum, frame):  # if run_job forgot its own handler, this harmlessly swallows the signal
        seen["caller_handler_ran"] = True

    original = signal.signal(signal.SIGTERM, caller_handler)
    try:
        client = ScriptedClient({})
        result = run_with_client(client)
        handler_after = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, original)

    assert result.status == "cancelled" and result.error == "cancelled by user"
    assert "caller_handler_ran" not in seen
    assert seen["cancel"].is_set()  # brain subprocesses are told to stop
    assert client.created and all(box.deleted for box in client.created)
    assert handler_after is caller_handler  # the caller's SIGTERM handler is put back


def test_run_parallel_setup_returns_errors_in_slot_order():
    import threading

    elf2_failed = threading.Event()

    def setup(slot: str) -> None:
        if slot == "elf-1":
            assert elf2_failed.wait(timeout=2.0), "elf-2 did not fail first"
            raise RuntimeError("elf-1 boom")
        try:
            raise RuntimeError("elf-2 boom")
        finally:
            elf2_failed.set()

    errors = orchestrator._run_parallel_setup(
        ["elf-1", "elf-2"],
        setup,
        threading.Event(),
        name_prefix="elves-test",
        on_cancel=lambda: None,
    )
    assert errors == ["RuntimeError: elf-1 boom", "RuntimeError: elf-2 boom"]
