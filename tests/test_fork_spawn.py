"""Offline tests for fork-based elf spawning (#3), fallback to create, and fork-safe cleanup."""

from __future__ import annotations

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.archil_client import cleanup_job_sandboxes, cleanup_sandboxes
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import elf_ttl_seconds, run_job
from fakes import MemDisk, ScriptedSandbox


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
        self.stopped = False
        self.status = "running"
        return self

    def set_timeout(self, timeout, **kwargs):
        self.timeouts.append(timeout)
        return self

    def fork(self, *, name=None, labels=None, wait=True):
        if self.status != "stopped":
            raise RuntimeError("sandbox has mounted disks: stop the sandbox before forking it")
        self.fork_calls.append({"name": name, "labels": dict(labels or {}), "wait": wait})
        self.events.append(f"fork:{(labels or {}).get('agent')}")
        if self.state.get("fail_fork_on") == (labels or {}).get("agent"):
            raise RuntimeError("simulated fork failure")
        child = ForkableSandbox(self.state, name=name, labels=dict(labels or {}))
        self.state["client"].created.append(child)
        self.children.append(child)
        return child


class ForkableClient:
    def __init__(self, state: dict) -> None:
        self.state = {**state, "client": self}
        self.created: list[ForkableSandbox] = []
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ForkableSandbox(outer.state, **kwargs)
                outer.created.append(box)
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
