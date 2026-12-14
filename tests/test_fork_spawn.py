"""Offline tests for fork-based elf spawning (#3), fallback to create, and fork-safe cleanup."""

from __future__ import annotations

import gc
import io
import json
import warnings
from types import SimpleNamespace

import pytest
from archil.errors import SandboxStartError
from rich.console import Console

from elves import orchestrator
from elves.archil_client import cleanup_job_sandboxes, cleanup_sandboxes
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import elf_ttl_seconds, run_job
from fakes import MemDisk, ScriptedSandbox


def _coroutine_method(name: str):
    def method(self, *args, **kwargs):
        self.calls.append(name)
        return self._pending()

    return method


class SdkStartErrorChild:
    """What archil 0.27's ``SandboxStartError.latest`` is: the SDK's internal async ``_Sandbox``. synchronicity
    translates return values into blocking wrappers, not exception attributes, so every method of ``latest`` only
    creates a coroutine (a call does nothing, and Python warns "coroutine ... was never awaited")."""

    def __init__(self, child) -> None:
        self.id, self.labels, self.status = child.id, dict(child.labels), child.status
        self.calls: list[str] = []

    async def _pending(self) -> None:
        return None

    stop = _coroutine_method("stop")
    start = _coroutine_method("start")
    delete = _coroutine_method("delete")
    set_timeout = _coroutine_method("set_timeout")
    exec = _coroutine_method("exec")


class ForkableSandbox(ScriptedSandbox):
    """Fake sandbox modeling Archil's stop -> fork -> start contract."""

    def __init__(self, state: dict, **kwargs) -> None:
        super().__init__(state, **kwargs)
        self.labels = dict(kwargs.get("labels") or {})
        self.status = "running"
        self.timeouts: list[int] = []
        self.fork_calls: list[dict] = []
        self.children: list[ForkableSandbox] = []
        self.events: list[str] = []

    def stop(self, **kwargs):
        self.events.append("stop")
        self.stopped = True
        self.status = "stopped"
        return self

    def start(self, **kwargs):
        self.events.append("start")
        if self.labels.get("agent") == "santa" and self.state.get("santa_start_fails"):
            raise RuntimeError("409 sandbox could not be scheduled")
        self.stopped = False
        self.status = "running"
        return self

    def set_timeout(self, timeout, **kwargs):
        if self.state.get("set_timeout_fails"):
            raise RuntimeError("500 internal error")
        self.timeouts.append(timeout)
        return self

    def delete(self):
        self.state["client"].log.append(("delete", self.labels.get("agent")))
        super().delete()

    def fork(self, *, name=None, labels=None, wait=True):
        if self.status != "stopped":
            raise RuntimeError("sandbox has mounted disks: stop the sandbox before forking it")
        self.fork_calls.append({"name": name, "labels": dict(labels or {}), "wait": wait})
        self.events.append(f"fork:{(labels or {}).get('agent')}")
        failure = self.state.get("fork_failure", "plain")
        if self.state.get("fail_fork_on") == (labels or {}).get("agent") and failure == "plain":
            raise RuntimeError("simulated fork failure")
        child = ForkableSandbox(self.state, name=name, labels=dict(labels or {}))
        self.state["client"].created.append(child)
        if self.state.get("fail_fork_on") == (labels or {}).get("agent"):
            if failure == "start_error":  # the child exists but never reached "running" (SDK: SandboxStartError)
                child.status = "failed"
                self.state["start_error"] = (child, SdkStartErrorChild(child))
                raise SandboxStartError(self.state["start_error"][1])
            raise TimeoutError("fork request timed out")  # accepted server-side, never returned to the client
        self.children.append(child)
        return child


class ForkableClient:
    def __init__(self, state: dict) -> None:
        self.state = {**state, "client": self}
        self.created: list[ForkableSandbox] = []
        self.log: list[tuple[str, str]] = []  # ("create" | "delete", agent) in call order
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ForkableSandbox(outer.state, **kwargs)
                outer.created.append(box)
                outer.log.append(("create", box.labels.get("agent")))
                return box

            def list(self, labels=None):
                labels = labels or {}
                return [
                    box
                    for box in outer.created
                    if all(box.labels.get(k) == v for k, v in labels.items()) and not box.deleted
                ]

        self.sandboxes = _Boxes()


@pytest.fixture
def wired_run(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs},
    )


def _quiet_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=300)


def test_fork_spawn_stops_santa_forks_elves_restarts_dashboard_and_skips_clone(wired_run):
    client = ForkableClient({})
    disk = MemDisk()
    console = _quiet_console()
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=disk,
        console=console,
        verify_url=False,
        keep_alive_minutes=0,
        mock=False,
        live_interval=0.05,
    )
    assert result.status == "done", result.error
    assert result.spawn_mode == "fork"
    santa = next(b for b in client.created if b.labels.get("agent") == "santa")
    elves = [b for b in client.created if b.labels.get("agent", "").startswith("elf-")]
    assert len(elves) == 2
    assert santa.events[0] == "stop"
    assert sorted(santa.events[1:3]) == ["fork:elf-1", "fork:elf-2"]
    assert santa.events[3] == "start"
    assert santa.events[-1] == "stop"  # final cleanup stop before delete
    assert len(santa.runs) == 3  # initial dashboard http.server, restarted after fork, and final npm start
    for elf in elves:
        assert elf.labels["run"] == santa.labels["run"]
        assert elf.timeouts == [elf_ttl_seconds(1200)]
        assert any("git checkout -q -B" in cmd for cmd in elf.commands)
        assert not any("git clone" in cmd for cmd in elf.commands)
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["spawn_mode"] == "fork"
    assert any(
        b"Forked myself into @elf-1 @elf-2" in val
        for key, val in disk.store.items()
        if f"jobs/{result.job_id}/chat/" in key
    )
    assert all(box.deleted for box in client.created)


def test_fork_spawn_failure_deletes_partial_forks_and_falls_back_to_create(wired_run):
    client = ForkableClient({"fail_fork_on": "elf-2"})
    disk = MemDisk()
    console = _quiet_console()
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=disk,
        console=console,
        verify_url=False,
        keep_alive_minutes=0,
        mock=False,
        live_interval=0.05,
    )
    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    assert "falling back to fresh sandboxes" in console.file.getvalue()
    elves = [b for b in client.created if b.labels.get("agent") in {"elf-1", "elf-2"}]
    assert len(elves) == 3  # 1 partial fork + 2 created fallback sandboxes
    assert any(any("git clone" in cmd for cmd in box.commands) for box in elves)
    assert all(box.deleted for box in client.created)


def test_fork_safe_cleanup_deletes_children_before_santa():
    class ParentChildBox:
        def __init__(self, box_id: str, agent: str, job_id: str, siblings: list) -> None:
            self.id = box_id
            self.labels = {"app": "elves", "job": job_id, "agent": agent}
            self.status = "running"
            self.deleted = False
            self._siblings = siblings

        def stop(self):
            return self

        def delete(self):
            if self.labels["agent"] == "santa" and any(
                not b.deleted and b.labels["agent"] != "santa" for b in self._siblings
            ):
                raise RuntimeError("sandbox has dependent forks: delete 2 child sandbox disks first")
            self.deleted = True
            self.status = "deleted"

    boxes: list[ParentChildBox] = []
    santa = ParentChildBox("sbx-santa", "santa", "job-fork", boxes)
    elf1 = ParentChildBox("sbx-elf-1", "elf-1", "job-fork", boxes)
    elf2 = ParentChildBox("sbx-elf-2", "elf-2", "job-fork", boxes)
    boxes.extend([santa, elf1, elf2])  # Santa listed first!

    class _Client:
        class _Sandboxes:
            def list(self, labels=None):
                return [b for b in boxes if not b.deleted]

        sandboxes = _Sandboxes()

    deleted, failed = cleanup_sandboxes(_Client(), job_id="job-fork")
    assert failed == []
    assert deleted == ["sbx-elf-1", "sbx-elf-2", "sbx-santa"]
    assert all(b.deleted for b in boxes)

    for b in boxes:
        b.deleted = False
        b.status = "running"
    j_deleted, j_remaining = cleanup_job_sandboxes(_Client(), "job-fork", backoff_seconds=0)
    assert j_remaining == []
    assert set(j_deleted) == {"sbx-santa", "sbx-elf-1", "sbx-elf-2"}


def _run_forking(state: dict, **kwargs):
    client = ForkableClient(state)
    disk = MemDisk()
    console = _quiet_console()
    options = dict(
        elves=2, client=client, disk=disk, console=console, verify_url=False, keep_alive_minutes=0, mock=False,
        live_interval=0.05,
    )
    options.update(kwargs)
    result = run_job(Settings(), "Build a tiny Secret Santa app", **options)
    return result, client, console.file.getvalue()


@pytest.mark.parametrize("failure", ["start_error", "unreported"])
def test_a_fork_left_behind_by_a_failed_fork_call_is_deleted_before_the_fallback(wired_run, failure):
    # start_error: the SDK raises SandboxStartError carrying the child; unreported: the request timed out after
    # Archil accepted it (fork is never resent), so only the run's labels can find the child.
    result, client, _out = _run_forking({"fail_fork_on": "elf-2", "fork_failure": failure})

    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    first_fresh_elf = next(
        i for i, (verb, agent) in enumerate(client.log) if verb == "create" and agent and agent.startswith("elf-")
    )
    deleted_before_fallback = [agent for verb, agent in client.log[:first_fresh_elf] if verb == "delete"]
    assert sorted(deleted_before_fallback) == ["elf-1", "elf-2"]  # the good fork and the orphan
    assert all(box.deleted for box in client.created)


def test_the_child_of_a_fork_that_never_started_is_left_to_the_run_token_sweep(wired_run):
    """The SDK's ``SandboxStartError.latest`` is its async object: Elves records the child's usage and calls nothing on
    it (a stop() or delete() there only makes an un-awaited coroutine, so the child stays and Python warns). The
    run-token sweep before the fallback deletes it through the blocking client."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result, client, _out = _run_forking({"fail_fork_on": "elf-2", "fork_failure": "start_error"})
        gc.collect()

    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    child, latest = client.state["start_error"]
    assert latest.calls == []
    assert [str(w.message) for w in caught if issubclass(w.category, RuntimeWarning)] == []
    first_fresh_elf = next(
        i for i, (verb, agent) in enumerate(client.log) if verb == "create" and agent and agent.startswith("elf-")
    )
    assert child.deleted and ("delete", "elf-2") in client.log[:first_fresh_elf]  # by the sweep, before the fallback


def test_a_fork_that_never_started_keeps_its_usage_row_when_no_fallback_follows(wired_run):
    """Santa does not restart after forking, so no fresh elf takes elf-2's slot: the usage row recorded from
    ``SandboxStartError.latest`` is the child's, in the cost estimate and the report, ended by the final cleanup."""
    result, client, _out = _run_forking(
        {"fail_fork_on": "elf-2", "fork_failure": "start_error", "santa_start_fails": True}
    )

    assert result.status == "failed" and "did not restart after forking" in result.error
    child, latest = client.state["start_error"]
    assert latest.calls == [] and child.deleted
    (row,) = [u for u in result.sandbox_usage if u.agent == "elf-2"]
    assert row.sandbox_id == child.id and row.ended_ms is not None


def test_the_sweep_before_the_fallback_ends_the_usage_rows_of_what_it_deletes(monkeypatch):
    ended: list[str] = []
    rows = [SimpleNamespace(agent="elf-1", sandbox_id="sbx-4"), SimpleNamespace(agent="elf-2", sandbox_id="sbx-7")]
    run = SimpleNamespace(client=object(), job_id="job", santa=SimpleNamespace(id="sbx-1"), token="tok",
                          console=Console(file=io.StringIO()), usage_list=lambda: rows, record_end=ended.append)
    monkeypatch.setattr(orchestrator, "cleanup_job_sandboxes", lambda *args, **kwargs: (["sbx-7"], []))
    orchestrator._sweep_unreported_forks(run)

    assert ended == ["elf-2"]


def test_santa_that_does_not_restart_after_forking_fails_the_job_without_a_fallback(wired_run, monkeypatch):
    brains_called = []
    monkeypatch.setattr(orchestrator, "run_brains_parallel", lambda specs, *a, **kw: brains_called.append(specs) or {})

    result, client, out = _run_forking({"santa_start_fails": True})

    assert result.status == "failed"
    assert "did not restart after forking" in result.error
    assert brains_called == []  # no elf burnt Claude time on a job that could never merge
    assert ("create", "elf-1") not in client.log and ("create", "elf-2") not in client.log
    assert "falling back" not in out
    assert all(box.deleted for box in client.created)


def test_a_fork_whose_ttl_cannot_be_shortened_falls_back_to_create(wired_run):
    result, client, out = _run_forking({"set_timeout_fails": True})

    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    assert "falling back" in out.lower()
    assert all(box.deleted for box in client.created)


def test_a_failed_santa_stop_falls_back_without_restarting_santa(wired_run, monkeypatch):
    def stop_fails(self, **kwargs):
        if self.labels.get("agent") == "santa" and not self.state.get("stop_failed"):
            self.state["stop_failed"] = True
            raise RuntimeError("503 service unavailable")
        self.events.append("stop")
        self.status = "stopped"
        return self

    monkeypatch.setattr(ForkableSandbox, "stop", stop_fails)
    result, client, out = _run_forking({})

    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    santa = next(b for b in client.created if b.labels.get("agent") == "santa")
    assert "start" not in santa.events and not any(e.startswith("fork:") for e in santa.events)
    assert all(box.deleted for box in client.created)
