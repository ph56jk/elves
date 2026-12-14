"""Regression test: an elf sandbox that sits a wave out still gets its TTL raised, so it is alive for its next task.

Before each wave, _execute_task_waves raised the TTL of that wave's slots only. A slot that sat one or more waves out
kept its old deadline, Archil (``on_timeout="delete"``) deleted it, and its next task failed the whole job with
"archil: 404 sandbox ... not found".

Offline: the real ``run_job`` with scripted brains on sandboxes that record ``set_timeout`` calls and expire like
Archil's (a fake clock; each wave's brains take 1100 s, under the 1200 s brain timeout).
"""

from __future__ import annotations

import io

from rich.console import Console

from elves import brain_runner, orchestrator
from elves.config import Settings
from elves.models import TaskSpec, WorkshopPlan
from fakes import MemDisk, ScriptedClient, ScriptedSandbox

CONTRACT = "# Contract\n\n" + "Routes, data shapes and file interfaces for the test plan. " * 3


class Clock:
    ms = 1_800_000_000_000


class ExpiringSandbox(ScriptedSandbox):
    """Lives ``max_ttl_seconds`` from creation; ``set_timeout(n)`` makes it live at least ``n`` more seconds."""

    def __init__(self, state, **kwargs):
        super().__init__(state, **kwargs)
        self.deadline_ms = Clock.ms + int(kwargs.get("max_ttl_seconds") or 1800) * 1000
        self.ttl_calls: list[int] = []

    def _alive(self):
        if Clock.ms > self.deadline_ms:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")

    def exec(self, command, **kwargs):
        self._alive()
        return super().exec(command, **kwargs)

    def set_timeout(self, seconds, *args, **kwargs):
        self._alive()
        self.ttl_calls.append(seconds)
        self.deadline_ms = max(self.deadline_ms, Clock.ms + int(seconds) * 1000)


class ExpiringClient(ScriptedClient):
    def __init__(self, state):
        super().__init__(state)
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ExpiringSandbox(outer.state, **kwargs)
                box.kwargs = kwargs
                outer.created.append(box)
                return box

        self.sandboxes = _Boxes()


def _task(task_id, agent, deps=()):
    return TaskSpec(id=task_id, agent=agent, title=task_id, instructions=task_id, owns=[f"{task_id}.js"],
                    depends_on=list(deps), provides=task_id)


def test_a_slot_that_sits_waves_out_is_still_alive_for_its_next_task(monkeypatch):
    # elf-1 runs the chain a1..a4 (one wave each); elf-2 works in waves 1 and 4 only.
    tasks = [_task("a1", "elf-1"), _task("b1", "elf-2"), _task("a2", "elf-1", ["a1"]), _task("a3", "elf-1", ["a2"]),
             _task("a4", "elf-1", ["a3"]), _task("b2", "elf-2", ["a4", "b1"])]
    waves = []

    def brains(specs, *args, **kwargs):
        waves.append([s.agent for s in specs])
        Clock.ms += 1100 * 1000
        return {s.agent: brain_runner.BrainRunResult(agent=s.agent, exit_code=0, tool_calls=3) for s in specs}

    monkeypatch.setattr(Clock, "ms", Clock.ms)
    monkeypatch.setattr(orchestrator, "_now_ms", lambda: Clock.ms)
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa",
                        lambda *a, **kw: WorkshopPlan(summary="s", contract=CONTRACT, tasks=tasks))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", brains)
    client = ExpiringClient({})
    result = orchestrator.run_job(Settings(), "app", elves=2, mock=False, client=client, disk=MemDisk(),
                                  console=Console(file=io.StringIO(), width=200), verify_url=False,
                                  keep_alive_minutes=0, brain_timeout=1200)
    boxes = {b.kwargs["labels"]["agent"]: b for b in client.created}
    assert result.status == "done", result.error  # before the fix: RuntimeError: archil: 404 sandbox ... not found
    assert waves[-1] == ["elf-1", "elf-2"]
    assert boxes["elf-2"].ttl_calls, "the idle slot's TTL was never raised while it sat waves out"
