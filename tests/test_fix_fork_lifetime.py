"""Regression tests: a forked elf never keeps Santa's long TTL or a timeout action other than delete.

``Sandbox.fork()`` accepts no TTL or ``on_timeout``, so a fork starts from Santa's settings: a TTL that covers the
whole pipeline plus ``--keep-alive`` (``santa_ttl_seconds``, hours). The orchestrator shortened it with a
best-effort ``set_timeout`` whose failure was swallowed, and it never checked the fork's ``on_timeout`` (the SDK's
default is ``"pause"``). The TTL is the backstop when the CLI dies, so such a fork could outlive the job by hours or
be paused instead of deleted. Now either problem rejects the fork spawn and run_job falls back to fresh sandboxes.
"""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import elf_ttl_seconds, run_job, santa_ttl_seconds
from fakes import MemDisk, ScriptedSandbox


class ForkBox(ScriptedSandbox):
    def __init__(self, state: dict, **kwargs) -> None:
        super().__init__(state, **kwargs)
        self.labels = dict(kwargs.get("labels") or {})
        self.status = "running"
        self.timeouts: list[int] = []
        self.forked = "parent" in kwargs
        self.on_timeout = state.get("fork_on_timeout", "delete") if self.forked else kwargs.get("on_timeout")

    def stop(self, **_):
        self.status = "stopped"
        return self

    def start(self, **_):
        self.status = "running"
        return self

    def set_timeout(self, timeout, **_):
        if self.forked and self.state.get("fail_set_timeout"):
            raise RuntimeError("simulated set_timeout failure")
        self.timeouts.append(timeout)
        return self

    def fork(self, *, name=None, labels=None, wait=True):
        child = ForkBox(self.state, name=name, labels=dict(labels or {}), parent=self)
        self.state["client"].created.append(child)
        return child


class ForkClient:
    def __init__(self, state: dict) -> None:
        self.state = {**state, "client": self}
        self.created: list[ForkBox] = []
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ForkBox(outer.state, **kwargs)
                outer.created.append(box)
                return box

            def list(self, labels=None):
                labels = labels or {}
                return [
                    b for b in outer.created if all(b.labels.get(k) == v for k, v in labels.items()) and not b.deleted
                ]

        self.sandboxes = _Boxes()


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs},
    )


def _elves(client: ForkClient) -> list[ForkBox]:
    """Every elf sandbox, forked or created (Santa stays up for the keep-alive window on purpose)."""
    return [b for b in client.created if b.labels.get("agent", "").startswith("elf-")]


def _run(client: ForkClient):
    console = Console(file=io.StringIO(), force_terminal=False, width=300)
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=MemDisk(),
        console=console,
        verify_url=False,
        keep_alive_minutes=60,
        mock=False,
        live_interval=0.05,
    )
    return result, console.file.getvalue()


def test_forks_get_an_elf_ttl_that_is_much_shorter_than_santas():
    client = ForkClient({})
    result, _ = _run(client)
    assert result.status == "done", result.error
    assert result.spawn_mode == "fork"
    forks = [b for b in client.created if b.forked]
    assert len(forks) == 2
    assert all(fork.timeouts == [elf_ttl_seconds(1200)] for fork in forks)
    assert elf_ttl_seconds(1200) < santa_ttl_seconds(1200, 60)


def test_a_fork_whose_set_timeout_fails_is_deleted_and_fresh_elves_are_created():
    client = ForkClient({"fail_set_timeout": True})
    result, out = _run(client)
    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    assert "simulated set_timeout failure" in out
    assert [b for b in client.created if b.forked] and all(b.deleted for b in _elves(client))
    created_elves = [b for b in client.created if not b.forked and b.labels.get("agent", "").startswith("elf-")]
    assert len(created_elves) == 2 and all(b.on_timeout == "delete" for b in created_elves)


def test_a_fork_that_would_be_paused_at_its_ttl_is_deleted_and_fresh_elves_are_created():
    client = ForkClient({"fork_on_timeout": "pause"})
    result, out = _run(client)
    assert result.status == "done", result.error
    assert result.spawn_mode == "create"
    assert "on_timeout='pause'" in out
    assert [b for b in client.created if b.forked] and all(b.deleted for b in _elves(client))
