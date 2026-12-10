"""Tests of the real wave loop (``run_job`` -> ``_execute_task_waves``) on fake sandboxes and brains."""

from __future__ import annotations

import io
import re
import shlex

from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.brains import ADAPTERS
from elves.brains.base import AuthStatus
from elves.config import Settings
from elves.models import TaskSpec, WorkshopPlan
from elves.orchestrator import run_job

from fakes import MemDisk, ScriptedClient

TITLE_RE = re.compile(r"# Your task: title (\S+)")
BRANCH_RE = re.compile(r"branch `([^`]+)`")
CONTRACT = "# Contract\n\n" + "Routes, data shapes and file interfaces for the random test plan. " * 3


def _prompt_of(spec) -> str:
    """The elf prompt inside a brain command line (``claude -p <prompt> ...`` or ``codex exec ... <prompt>``)."""
    return next(arg for arg in spec.command if "# Your task:" in arg)


def _plan(tasks: list[TaskSpec]) -> WorkshopPlan:
    return WorkshopPlan(summary="random", contract=CONTRACT, tasks=tasks)


def run_plan(monkeypatch, tasks, n_slots, kinds, decide):
    """Run ``tasks`` on ``n_slots`` elves; ``decide(task_id, attempt, brain) -> bool`` says if a brain succeeds."""
    attempts: list[dict] = []  # one entry per brain run, in order
    batches: list[list[dict]] = []
    client = ScriptedClient({})

    def fake_brains(specs, disk, job_id, cancel=None, **kwargs):
        santa = client.created[0]
        batch = []
        for spec in specs:
            prompt = _prompt_of(spec)
            task_id = TITLE_RE.search(prompt).group(1)
            run = {
                "task": task_id,
                "slot": spec.agent,
                "brain": spec.brain_kind,
                "branch": BRANCH_RE.search(prompt).group(1),
                "attempt": 1 + sum(1 for a in attempts if a["task"] == task_id),
                "santa_commands": len(santa.commands),
                "batch": len(batches),
            }
            run["ok"] = decide(task_id, run["attempt"], spec.brain_kind)
            attempts.append(run)
            batch.append(run)
        batches.append(batch)
        return {
            run["slot"]: BrainRunResult(
                agent=run["slot"],
                exit_code=0 if run["ok"] else 1,
                error=None if run["ok"] else "rate limited: 429",
                rate_limited=not run["ok"],
                tool_calls=3,
                brain_kind=run["brain"],
            )
            for run in batch
        }

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda *a, **kw: _plan(tasks))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(ADAPTERS["codex"], "check_auth", lambda *a, **kw: AuthStatus(True, auth_method="chatgpt"))
    team = ",".join(kinds[index % len(kinds)] for index in range(n_slots))
    result = run_job(
        Settings(),
        "random plan",
        elves=n_slots,
        team=team,
        allow_contained="codex" in kinds,
        mock=False,
        client=client,
        disk=MemDisk(),
        console=Console(file=io.StringIO(), width=200),
        verify_url=False,
        keep_alive_minutes=0,
    )
    return result, client, attempts, batches


def merge_count(santa_commands: list[str], branch: str, upto: int | None = None) -> int:
    ref = shlex.quote(f"origin/{branch}")
    return sum(
        1 for command in santa_commands[:upto] if command.startswith("git merge --no-ff") and command.endswith(" " + ref)
    )


def test_a_final_failure_stops_the_run_before_merging_that_wave(monkeypatch):
    """b fails for good in the wave where c completes: merging c (for d) would only waste time or mask b."""
    tasks = [
        TaskSpec(id="a", agent="elf-1", title="title a", instructions="a", owns=["a.js"]),
        TaskSpec(id="b", agent="elf-2", title="title b", instructions="b", owns=["b.js"]),
        TaskSpec(id="c", agent="elf-1", title="title c", instructions="c", owns=["c.js"], depends_on=["a"]),
        TaskSpec(id="d", agent="elf-2", title="title d", instructions="d", owns=["d.js"], depends_on=["c"]),
    ]
    result, client, attempts, batches = run_plan(
        monkeypatch, tasks, 2, ["claude"], lambda task_id, attempt, brain: task_id != "b"
    )
    assert result.status == "failed"
    assert "elf-2 (b)" in result.error and "elves failed" in result.error
    assert [[run["task"] for run in batch] for batch in batches] == [["a", "b"], ["b", "c"]]  # plan order
    c_branch = next(run["branch"] for run in attempts if run["task"] == "c")
    santa = client.created[0]
    assert merge_count(santa.commands, c_branch) == 0
    assert merge_count(santa.commands, "elf-1/a") == 1  # a fed c in the first wave
