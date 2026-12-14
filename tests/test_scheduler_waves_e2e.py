"""Property-style tests of the real wave loop (``run_job`` -> ``_execute_task_waves`` -> ``_integrate``).

Random DAG plans run end to end on fake sandboxes with brains that fail at random (offline: no Archil, no
Claude). Each run is checked against what the fake brains actually did, read back from the prompts:

- dependencies (hard waves, ``soft_cross_elf=False``; the soft_cross_elf tests below cover same-wave handoffs):
  a task's brain starts only after every dependency succeeded *and was merged* into main;
- failover: a retry never reuses the brain kind that failed, when the team has another kind;
- no lost work: preparing a reused sandbox never deletes a completed branch, and a run is ``done`` exactly
  when every task succeeded (else it fails and names the task);
- no double merges: every completed branch is merged into main exactly once, failed attempts never;
- accounting: ``elf_results[slot]["tasks"]`` lists every attempt with its real outcome; sandboxes are reused.
"""

from __future__ import annotations

import io
import random
import re
import shlex

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.brains import ADAPTERS
from elves.brains.base import AuthStatus
from elves.config import Settings
from elves.models import TaskSpec, WorkshopPlan
from elves.orchestrator import run_job

from fakes import MemDisk, ScriptedClient, guard_candidates, guard_keep
from test_scheduler_properties import random_dag

TITLE_RE = re.compile(r"# Your task: title (\S+)")
BRANCH_RE = re.compile(r"branch `([^`]+)`")
CONTRACT = "# Contract\n\n" + "Routes, data shapes and file interfaces for the random test plan. " * 3


def _prompt_of(spec) -> str:
    """The elf prompt inside a brain command line (``claude -p <prompt> ...`` or ``codex exec ... <prompt>``)."""
    return next(arg for arg in spec.command if "# Your task:" in arg)


def _plan(tasks: list[TaskSpec]) -> WorkshopPlan:
    return WorkshopPlan(summary="random", contract=CONTRACT, tasks=tasks)


def run_plan(monkeypatch, tasks, n_slots, kinds, decide, *, soft_cross_elf: bool = False, holds=None):
    """Run ``tasks`` on ``n_slots`` elves; ``decide(task_id, attempt, brain) -> bool`` says if a brain succeeds.

    ``holds(branch, other)`` says if a pushed ``branch`` holds commits of another attempt's branch (a soft handoff
    merged it); by default no branch holds another's.
    """
    attempts: list[dict] = []  # one entry per brain run, in order
    batches: list[list[dict]] = []
    client = ScriptedClient({"holds": holds} if holds else {})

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
                "prompt": prompt,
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
        soft_cross_elf=soft_cross_elf,
    )
    return result, client, attempts, batches


def merge_count(santa_commands: list[str], branch: str, upto: int | None = None) -> int:
    ref = shlex.quote(f"origin/{branch}")
    return sum(
        1 for command in santa_commands[:upto] if command.startswith("git merge --no-ff") and command.endswith(" " + ref)
    )


def check_run(tasks, n_slots, kinds, result, client, attempts, batches):
    by_id = {task.id: task for task in tasks}
    team_kinds = {kinds[index % len(kinds)] for index in range(n_slots)}  # failover stays inside the team
    santa, elves = client.created[0], client.created[1:]
    ok_branch = {run["task"]: run["branch"] for run in attempts if run["ok"]}
    all_done = set(ok_branch) == set(by_id)

    assert len(elves) == n_slots, "sandboxes must be reused, never re-created"
    assert all(len({run["slot"] for run in batch}) == len(batch) <= n_slots for batch in batches)
    assert len({run["branch"] for run in attempts}) == len(attempts), "a branch was reused"
    for run in attempts:
        assert run["attempt"] <= 2
        for dep in by_id[run["task"]].depends_on:
            dep_run = next(a for a in attempts if a["task"] == dep and a["ok"])
            assert dep_run["batch"] < run["batch"], f"{run['task']} ran before {dep}"
            # The dependency's branch was merged into main before this brain started.
            assert merge_count(santa.commands, dep_run["branch"], run["santa_commands"]) == 1
        assert run["brain"] in team_kinds
        if run["attempt"] == 2 and len(team_kinds) > 1:
            first = next(a for a in attempts if a["task"] == run["task"] and a["attempt"] == 1)
            assert run["brain"] != first["brain"], f"{run['task']} retried on the brain that failed it"

    # Preparing a reused sandbox never deletes a completed branch.
    for box in elves:
        for command in box.commands:
            for deleted in re.findall(r"git push -q origin --delete (\S+)", command):
                assert deleted not in ok_branch.values(), f"deleted completed branch {deleted}"

    if all_done:
        assert result.status == "done", result.error
        assert sorted(result.merged_branches) == sorted(ok_branch.values())
        for task_id, branch in ok_branch.items():
            assert merge_count(santa.commands, branch) == 1, f"{branch} merged {merge_count(santa.commands, branch)}x"
    else:
        assert result.status == "failed"
        failed_twice = {run["task"] for run in attempts if run["attempt"] == 2 and not run["ok"]}
        assert failed_twice and "elves failed" in (result.error or "")
        assert any(task_id in result.error for task_id in failed_twice)
    for run in attempts:
        if not run["ok"]:
            assert merge_count(santa.commands, run["branch"]) == 0, "a failed attempt was merged"

    # Accounting: per-slot attempt history matches what really ran.
    recorded = [
        (slot, item["task"], item["attempt"], item["branch"], item["brain"], item["ok"])
        for slot, entry in result.elf_results.items()
        for item in entry["tasks"]
    ]
    expected = [(r["slot"], r["task"], r["attempt"], r["branch"], r["brain"], r["ok"]) for r in attempts]
    assert sorted(recorded) == sorted(expected)
    for slot, entry in result.elf_results.items():
        assert entry["attempts"] == len(entry["tasks"])


@pytest.mark.parametrize("seed", range(30), ids=lambda seed: f"seed-{seed}")
def test_random_plans_with_random_brain_failures(monkeypatch, seed):
    rng = random.Random(500 + seed)
    tasks, n_slots = random_dag(rng, max_tasks=8, flat=rng.random() < 0.3)
    kinds = rng.choice([["claude"], ["claude", "codex"], ["codex", "claude"]])
    fail_rate = rng.choice([0.0, 0.25, 0.5])
    decisions: dict[tuple[str, int], bool] = {}

    def decide(task_id, attempt, brain):
        return decisions.setdefault((task_id, attempt), rng.random() >= fail_rate)

    outcome = run_plan(monkeypatch, tasks, n_slots, kinds, decide)
    check_run(tasks, n_slots, kinds, *outcome)


def test_failover_lands_on_the_planned_slot_with_the_other_brain_and_keeps_finished_work(monkeypatch):
    """claude:2,codex:1 with two tasks planned on elf-1: the original code retried on claude and deleted elf-1."""
    tasks = [
        TaskSpec(id="t1", agent="elf-1", title="title t1", instructions="t1", owns=["t1.js"]),
        TaskSpec(id="a", agent="elf-1", title="title a", instructions="a", owns=["a.js"]),
        TaskSpec(id="t3", agent="elf-2", title="title t3", instructions="t3", owns=["t3.js"]),
    ]
    result, client, attempts, batches = run_plan(
        monkeypatch, tasks, 3, ["claude", "claude", "codex"], lambda task_id, attempt, brain: (task_id, attempt) != ("a", 1)
    )
    check_run(tasks, 3, ["claude", "claude", "codex"], result, client, attempts, batches)
    assert result.status == "done", result.error
    retry = [run for run in attempts if run["attempt"] == 2]
    assert [(r["task"], r["slot"], r["brain"], r["branch"]) for r in retry] == [("a", "elf-1", "codex", "elf-1-a-r2")]
    assert sorted(result.merged_branches) == ["elf-1", "elf-1-a-r2", "elf-3"]
    assert result.elf_results["elf-2"]["ok"] is False  # elf-2 really failed its one attempt
    assert result.elf_results["elf-1"]["tasks"][-1]["ok"] is True


def test_retry_prompt_explains_the_failure_and_the_fresh_checkout(monkeypatch):
    tasks = [TaskSpec(id="api", agent="elf-1", title="title api", instructions="api", owns=["api.js"])]
    prompts = []

    def decide(task_id, attempt, brain):
        return attempt == 2

    real_build = orchestrator._build_task_spec

    def spy(*args, **kwargs):
        spec, cleanup = real_build(*args, **kwargs)
        prompts.append(_prompt_of(spec))
        return spec, cleanup

    monkeypatch.setattr(orchestrator, "_build_task_spec", spy)
    result, *_ = run_plan(monkeypatch, tasks, 1, ["claude"], decide)
    assert result.status == "done", result.error
    assert "retry attempt" not in prompts[0]
    assert "retry attempt 2 for task api" in prompts[1]
    assert "previous attempt failed: rate limited: 429" in prompts[1]
    assert "fresh branch from the current main" in prompts[1]


def test_santa_keeps_the_merge_commits_of_earlier_waves(monkeypatch):
    """Wave merges are pushed before integration; integration used to overwrite them in commits_by_agent."""
    from fakes import FakeResult, ScriptedSandbox

    premerges = iter(["p1 Merge elf-1/api (api)", "p2 Merge elf-2/ui (ui)"])

    class SantaBox(ScriptedSandbox):
        def exec(self, command, **kwargs):
            if command == "git log --format='%h %s' --committer=santa HEAD~1..HEAD":
                self.commands.append(command)
                return FakeResult(stdout=next(premerges) + "\n")
            if command.startswith("git log --format='%h %s' --committer=santa"):
                self.commands.append(command)
                return FakeResult(stdout="f2 fix: repair\nf1 Merge elf-1/docs (docs)\n")
            return super().exec(command, **kwargs)

    class Client(ScriptedClient):
        def __init__(self):
            super().__init__({})
            outer, boxes = self, self.sandboxes

            class _Boxes:
                def create(self, **kwargs):
                    if outer.created:
                        return boxes.create(**kwargs)
                    box = SantaBox(outer.state, **kwargs)
                    outer.created.append(box)
                    return box

            self.sandboxes = _Boxes()

    tasks = [
        TaskSpec(id="api", agent="elf-1", title="title api", instructions="api", owns=["server.js"]),
        TaskSpec(id="ui", agent="elf-2", title="title ui", instructions="ui", owns=["app.js"], depends_on=["api"]),
        TaskSpec(id="docs", agent="elf-1", title="title docs", instructions="docs", owns=["README.md"], depends_on=["ui"]),
    ]
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda *a, **kw: _plan(tasks))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, *a, **kw: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=1) for s in specs},
    )
    result = run_job(
        Settings(), "waves", elves=2, mock=False, client=Client(), disk=MemDisk(),
        console=Console(file=io.StringIO(), width=200), verify_url=False, keep_alive_minutes=0,
        soft_cross_elf=False,
    )
    assert result.status == "done", result.error
    assert result.commits_by_agent["santa"] == [
        "p1 Merge elf-1/api (api)",
        "p2 Merge elf-2/ui (ui)",
        "f1 Merge elf-1/docs (docs)",
        "f2 fix: repair",
    ]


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


def test_soft_cross_elf_runs_three_elf_chain_in_one_wave_with_in_wave_branch_prompts(monkeypatch):
    tasks = [
        TaskSpec(id="store", agent="elf-1", title="title store", instructions="store", owns=["store.js"], provides="s"),
        TaskSpec(
            id="api",
            agent="elf-2",
            title="title api",
            instructions="api",
            owns=["api.js"],
            depends_on=["store"],
            provides="a",
        ),
        TaskSpec(id="ui", agent="elf-3", title="title ui", instructions="ui", owns=["ui.js"], depends_on=["api"]),
    ]
    prompts: dict[str, str] = {}
    real_build = orchestrator._build_task_spec

    def spy(*args, **kwargs):
        spec, cleanup = real_build(*args, **kwargs)
        prompts[kwargs["task_spec"].id if "task_spec" in kwargs else args[2].id] = _prompt_of(spec)
        return spec, cleanup

    monkeypatch.setattr(orchestrator, "_build_task_spec", spy)
    result, _client, _attempts, batches = run_plan(
        monkeypatch, tasks, 3, ["claude"], lambda *_: True, soft_cross_elf=True
    )
    assert result.status == "done", result.error
    assert len(batches) == 1
    assert [run["task"] for run in batches[0]] == ["store", "api", "ui"]
    assert "elf-2 (in this wave)" in prompts["store"]
    assert "elf-1 (in this wave, branch elf-1/store)" in prompts["api"]
    assert "elf-2 (in this wave, branch elf-2/api)" in prompts["ui"]


def test_soft_cross_elf_runs_six_elf_eight_task_dag_in_two_waves(monkeypatch):
    tasks = [
        TaskSpec(id="store", agent="elf-1", title="title store", instructions="store", owns=["store.js"], provides="s"),
        TaskSpec(
            id="sleigh",
            agent="elf-2",
            title="title sleigh",
            instructions="sleigh",
            owns=["sleigh.js"],
            depends_on=["store"],
            provides="sl",
        ),
        TaskSpec(
            id="presents",
            agent="elf-3",
            title="title presents",
            instructions="presents",
            owns=["presents.js"],
            depends_on=["store"],
            provides="p",
        ),
        TaskSpec(
            id="stats",
            agent="elf-4",
            title="title stats",
            instructions="stats",
            owns=["stats.js"],
            depends_on=["sleigh", "presents"],
            provides="st",
        ),
        TaskSpec(
            id="ui-list",
            agent="elf-5",
            title="title ui-list",
            instructions="ui-list",
            owns=["list.js"],
            depends_on=["sleigh"],
        ),
        TaskSpec(
            id="ui-map",
            agent="elf-6",
            title="title ui-map",
            instructions="ui-map",
            owns=["map.js"],
            depends_on=["stats"],
            provides="m",
        ),
        TaskSpec(
            id="polish",
            agent="elf-1",
            title="title polish",
            instructions="polish",
            owns=["polish.js"],
            depends_on=["store", "ui-map"],
        ),
        TaskSpec(
            id="qa",
            agent="elf-2",
            title="title qa",
            instructions="qa",
            owns=["qa.js"],
            depends_on=["stats", "ui-list", "ui-map"],
        ),
    ]
    result, _client, _attempts, batches = run_plan(
        monkeypatch, tasks, 6, ["claude"], lambda *_: True, soft_cross_elf=True
    )
    assert result.status == "done", result.error
    assert len(batches) == 2
    assert [run["task"] for run in batches[0]] == ["store", "sleigh", "presents", "stats", "ui-list", "ui-map"]
    assert [run["task"] for run in batches[1]] == ["polish", "qa"]


def test_soft_cross_elf_permanent_upstream_failure_blocks_running_dependent_cleanly(monkeypatch):
    tasks = [
        TaskSpec(id="store", agent="elf-1", title="title store", instructions="store", owns=["store.js"], provides="s"),
        TaskSpec(id="api", agent="elf-2", title="title api", instructions="api", owns=["api.js"], depends_on=["store"]),
    ]
    # Both fail wave 1; on wave 2 retry, store hits permanent failure while api is also running in the same wave.
    result, _client, _attempts, batches = run_plan(
        monkeypatch,
        tasks,
        2,
        ["claude"],
        lambda task_id, attempt, brain: task_id == "api" and attempt == 2,
        soft_cross_elf=True,
    )
    assert result.status == "failed"
    assert "elf-1 (store)" in (result.error or "")
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api"], ["store", "api"]]


STORE_API = [
    TaskSpec(id="store", agent="elf-1", title="title store", instructions="store", owns=["store.js"], provides="s"),
    TaskSpec(id="api", agent="elf-2", title="title api", instructions="api", owns=["api.js"], depends_on=["store"]),
]


def _merged(santa_commands: list[str], branch: str) -> bool:
    return merge_count(santa_commands, branch) > 0


def _prompt_of_attempt(attempts: list[dict], task_id: str, attempt: int) -> str:
    return next(run["prompt"] for run in attempts if run["task"] == task_id and run["attempt"] == attempt)


def test_soft_cross_elf_dependent_that_merged_a_failed_attempt_runs_again_on_top_of_the_retry(monkeypatch):
    """api merged origin/elf-1/store after its READY; that attempt then failed (depth judge, cycle 6: a real-git
    replay put its commit into main through elf-2/api). api is not merged: it runs again, uncharged, on a fresh
    branch, and its prompt says not to merge the failed branch."""
    result, client, attempts, batches = run_plan(
        monkeypatch,
        STORE_API,
        2,
        ["claude"],
        lambda task_id, attempt, brain: not (task_id == "store" and attempt == 1),
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) == ("elf-2/api", "elf-1/store"),
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api"], ["store", "api"]]
    assert [r["branch"] for r in attempts] == ["elf-1/store", "elf-2/api", "elf-1/store-r2", "elf-2/api-r2"]
    assert result.merged_branches == ["elf-1/store-r2", "elf-2/api-r2"]
    santa = client.created[0]
    assert not _merged(santa.commands, "elf-2/api") and not _merged(santa.commands, "elf-1/store")
    assert result.elf_results["elf-2"]["ok"] is True
    rerun = _prompt_of_attempt(attempts, "api", 2)
    assert "This is retry attempt 2 for task api" in rerun
    assert "its branch elf-2/api held commits of elf-1/store (store in the same wave, not merged)" in rerun
    assert "Never merge `elf-1/store`: those attempts of your upstream failed" in rerun


def test_soft_cross_elf_dependent_that_never_merged_the_failed_attempt_is_merged_as_it_is(monkeypatch):
    """store failed before api merged anything (a rate limit at the start, say): api's branch holds no commit of
    the failed attempt, so it is merged after store's retry instead of running a second time."""
    result, client, _attempts, batches = run_plan(
        monkeypatch,
        STORE_API,
        2,
        ["claude"],
        lambda task_id, attempt, brain: not (task_id == "store" and attempt == 1),
        soft_cross_elf=True,
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api"], ["store"]]
    assert result.merged_branches == ["elf-1/store-r2", "elf-2/api"]
    guard = [c for c in client.created[0].commands if "git merge-base --all" in c]
    assert len(guard) == 1 and guard_candidates(guard[0]) == ["elf-1/store"] and "refs/remotes/origin/elf-2/api)" in guard[0]


def test_soft_cross_elf_holding_a_branch_discarded_in_an_earlier_wave_fails_the_attempt(monkeypatch):
    """The re-run merged elf-1/store again (a stale READY in the chat): that branch was already discarded, so the
    attempt fails like any other and is retried; the failed commits still never reach main."""
    stale = {("elf-2/api", "elf-1/store"), ("elf-2/api-r2", "elf-1/store")}
    result, client, attempts, batches = run_plan(
        monkeypatch,
        STORE_API,
        2,
        ["claude"],
        lambda task_id, attempt, brain: not (task_id == "store" and attempt == 1),
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) in stale,
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api"], ["store", "api"], ["api"]]
    assert result.merged_branches == ["elf-1/store-r2", "elf-2/api-r3"]
    assert result.elf_results["elf-2"]["attempts"] == 3
    assert not any(_merged(client.created[0].commands, b) for b in ("elf-1/store", "elf-2/api", "elf-2/api-r2"))
    retry = _prompt_of_attempt(attempts, "api", 3)
    assert "elf-2/api-r2 holds commits of elf-1/store, which will not be merged (store): Santa never merges" in retry
    # Cycle-8 code judge: the attempts Santa turned down were recorded as ok, so the report said "passed".
    api = [(t["branch"], t["ok"], t["error"]) for t in result.elf_results["elf-2"]["tasks"]]
    assert api[0][:2] == ("elf-2/api", False) and api[0][2].startswith("not merged: elf-2/api holds commits of elf-1/store")
    assert api[1][:2] == ("elf-2/api-r2", False)
    assert api[1][2] == "elf-2/api-r2 holds commits of elf-1/store, which will not be merged (store): Santa never merges those"
    assert api[2] == ("elf-2/api-r3", True, None) and result.elf_results["elf-2"]["ok"] is True


def test_soft_cross_elf_rerun_of_a_stale_dependent_keeps_its_own_retry(monkeypatch):
    """A dependent put back because it merged a failed upstream attempt is not charged for that attempt: when its
    re-run then fails on its own, it still gets the retry every task has, and each attempt gets a fresh branch."""
    fails = {("store", 1), ("api", 2)}
    result, _client, attempts, batches = run_plan(
        monkeypatch,
        STORE_API,
        2,
        ["claude"],
        lambda task_id, attempt, brain: (task_id, attempt) not in fails,
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) == ("elf-2/api", "elf-1/store"),
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api"], ["store", "api"], ["api"]]
    assert [r["branch"] for r in attempts if r["task"] == "api"] == ["elf-2/api", "elf-2/api-r2", "elf-2/api-r3"]
    assert result.merged_branches == ["elf-1/store-r2", "elf-2/api-r3"]


def test_soft_cross_elf_reruns_the_whole_chain_built_on_a_failed_attempt(monkeypatch):
    """ui merged api, which merged store's failed attempt: both run again, not only the direct dependent."""
    tasks = [
        *STORE_API,
        TaskSpec(id="ui", agent="elf-3", title="title ui", instructions="ui", owns=["ui.js"], depends_on=["api"]),
    ]
    held = {("elf-2/api", "elf-1/store"), ("elf-3/ui", "elf-2/api"), ("elf-3/ui", "elf-1/store")}
    result, client, _attempts, batches = run_plan(
        monkeypatch,
        tasks,
        3,
        ["claude"],
        lambda task_id, attempt, brain: (task_id, attempt) != ("store", 1),
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) in held,
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["store", "api", "ui"], ["store", "api", "ui"]]
    assert result.merged_branches == ["elf-1/store-r2", "elf-2/api-r2", "elf-3/ui-r2"]
    # Each finished task is checked against every other task's settled attempt that is not merged (an elf may merge
    # any teammate's branch): never one still being judged (ui's, when api is checked in wave 1), always an old one
    # of a running teammate (elf-3/ui, when store-r2 and api-r2 are checked in wave 2).
    guards = [c for c in client.created[0].commands if "git merge-base --all" in c]
    assert [guard_candidates(c) for c in guards] == [
        ["elf-1/store"],  # api, wave 1
        ["elf-1/store", "elf-2/api"],  # ui, wave 1
        ["elf-2/api", "elf-3/ui"],  # store-r2, wave 2
        ["elf-1/store", "elf-3/ui"],  # api-r2
        ["elf-1/store", "elf-2/api"],  # ui-r2
    ]
    # A merge base on main, on a branch that will be merged or on the candidate's upstreams' branches is not the
    # candidate's own work (cycle-8 code judge: siblings of a done upstream were flagged). The checked branch itself
    # never counts, or a candidate downstream of it could never be held.
    assert [guard_keep(c) for c in guards] == [
        {"elf-1/store": ["main"]},
        {"elf-1/store": ["main"], "elf-2/api": ["main", "elf-1/store"]},
        {
            "elf-2/api": ["main", "elf-1/store", "elf-1/store-r2"],
            "elf-3/ui": ["main", "elf-1/store", "elf-2/api", "elf-1/store-r2", "elf-2/api-r2"],
        },
        {
            "elf-1/store": ["main", "elf-1/store-r2"],
            "elf-3/ui": ["main", "elf-1/store-r2", "elf-1/store", "elf-2/api", "elf-2/api-r2"],
        },
        {
            "elf-1/store": ["main", "elf-1/store-r2", "elf-2/api-r2"],
            "elf-2/api": ["main", "elf-1/store-r2", "elf-2/api-r2", "elf-1/store"],
        },
    ]


def test_soft_cross_elf_a_task_that_merged_an_unrelated_teammate_is_checked_after_that_teammate_failed(monkeypatch):
    """devin10-fuzz-say's harness (seed 9): a and b share no edge, so a was checked first, while b still counted as
    running and was left out; b then failed after a had merged it, and a's branch took b's commits into main.
    Failures now settle first."""
    tasks = [
        TaskSpec(id="a", agent="elf-1", title="title a", instructions="a", owns=["a.js"]),
        TaskSpec(id="b", agent="elf-2", title="title b", instructions="b", owns=["b.js"]),
    ]
    result, client, _attempts, batches = run_plan(
        monkeypatch,
        tasks,
        2,
        ["claude"],
        lambda task_id, attempt, brain: (task_id, attempt) != ("b", 1),
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) == ("elf-1", "elf-2"),
    )
    assert result.status == "done", result.error
    assert [[r["task"] for r in batch] for batch in batches] == [["a", "b"], ["a", "b"]]
    assert result.merged_branches == ["elf-1/a-r2", "elf-2/b-r2"]
    assert not _merged(client.created[0].commands, "elf-1")
    guards = [guard_candidates(c) for c in client.created[0].commands if "git merge-base --all" in c]
    assert guards[0] == ["elf-2"]
