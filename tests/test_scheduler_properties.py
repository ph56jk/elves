"""Property-style tests for the task scheduler: random DAGs, random graphs and injected failures.

Every case is generated from a fixed seed (no extra dependency, fully reproducible): rerun one with
``pytest tests/test_scheduler_properties.py -k "seed-17"``. The simulation drives ``TaskQueue`` the way
``orchestrator._execute_task_waves`` does (``assign_wave`` -> prepare slot -> brains -> mark done/failed)
against a small model of git ref rules, and checks invariants after every step:

- no deadlock: while work is left, a wave can always be assigned, and the run ends within
  ``tasks * max_attempts`` waves;
- no starvation: a wave fills every free slot it can, in plan order;
- dependencies: a task starts only after all of its dependencies completed;
- no lost tasks: at the end every task is completed, failed, or blocked by a failed dependency;
- failover: a retry never runs on a brain kind that already failed it while another kind is enabled;
- branches: every attempt gets a fresh branch that git can create, and preparing a reused sandbox never
  deletes the branch of a completed task (so no completed work is lost or merged twice);
- accounting: attempts and failure reasons add up to exactly what was run.
"""

from __future__ import annotations

import random
from collections import Counter

import pytest

from elves.models import TaskSpec
from elves.scheduler import TaskQueue, brain_batches, validate_task_graph

SEEDS = range(60)
# Slugs chosen to collide with retry and copy suffixes ("api" retry 2 is "api-r2", copies get "-2").
TRICKY_IDS = ["api", "api-r2", "api-2", "api-r2-2", "ui", "ui-r2", "core", "core-r3", "db", "db-2", "x", "x-r2-2"]


def _task(task_id: str, agent: str, depends_on: list[str]) -> TaskSpec:
    return TaskSpec(
        id=task_id,
        agent=agent,
        title=f"title {task_id}",
        instructions=f"do {task_id}",
        owns=[f"{task_id}.js"],
        depends_on=depends_on,
    )


def random_dag(
    rng: random.Random, *, max_tasks: int = 12, max_slots: int = 4, flat: bool = False
) -> tuple[list[TaskSpec], int]:
    """A random DAG in shuffled plan order (not topologically sorted) and its slot count.

    ``flat`` makes the plan the scheduler treats specially: one task per slot and no dependencies, which
    uses the legacy bare ``elf-N`` branches in the first wave (agents may still repeat).
    """
    n_slots = rng.randint(1, max_slots)
    n_tasks = n_slots if flat else rng.randint(1, max_tasks)
    if flat:
        ids = rng.sample(TRICKY_IDS, n_tasks)
        return [_task(task_id, f"elf-{rng.randint(1, n_slots)}", []) for task_id in ids], n_slots
    pool = TRICKY_IDS + [f"t{i}" for i in range(max_tasks)]
    ids = rng.sample(pool, n_tasks)
    tasks = []
    for index, task_id in enumerate(ids):  # ids[:index] are the only allowed dependencies: acyclic
        deps = rng.sample(ids[:index], rng.randint(0, min(3, index)))
        tasks.append(_task(task_id, f"elf-{rng.randint(1, n_slots)}", deps))
    rng.shuffle(tasks)
    return tasks, n_slots


class GitRefs:
    """The git rule that matters for branch names: ``a`` and ``a/b`` cannot exist at the same time."""

    def __init__(self) -> None:
        self.refs: set[str] = set()

    def create(self, name: str) -> None:
        for ref in self.refs:
            assert not (ref == name or ref.startswith(name + "/") or name.startswith(ref + "/")), (
                f"git cannot create {name!r} next to existing {ref!r}"
            )
        self.refs.add(name)

    def delete(self, name: str) -> None:
        self.refs.discard(name)


def check_partition(queue: TaskQueue, all_ids: set[str]) -> None:
    pending, running = set(queue.pending), set(queue.running)
    completed, failed, blocked = set(queue.completed), set(queue.failed), set(queue.blocked)
    states = [pending, running, completed, failed, blocked]
    assert sum(len(state) for state in states) == len(all_ids), "a task is in two states"
    assert set().union(*states) == all_ids, "a task was lost"
    assert len(queue.pending) == len(pending), "a task is queued twice"


def simulate(
    seed: int,
    *,
    team: list[str] | None = None,
    fail_rate: float | None = None,
    max_attempts: int = 2,
    flat: bool = False,
):
    rng = random.Random(seed)
    tasks, n_slots = random_dag(rng, flat=flat)
    by_id = {task.id: task for task in tasks}
    all_ids = set(by_id)
    plan_order = [task.id for task in tasks]
    slots = [f"elf-{i}" for i in range(1, n_slots + 1)]
    kinds = team or rng.choice([["claude"], ["claude", "codex"], ["codex", "claude"]])
    slot_brains = {slot: kinds[index % len(kinds)] for index, slot in enumerate(slots)}
    available = list(dict.fromkeys(slot_brains.values()))
    legacy = len(tasks) == n_slots and not any(task.depends_on for task in tasks)
    fail_rate = rng.choice([0.0, 0.2, 0.5, 0.9]) if fail_rate is None else fail_rate

    queue = TaskQueue(tasks)
    git = GitRefs()
    used_slots: set[str] = set()
    attempts_run: Counter[str] = Counter()
    failures_seen: Counter[str] = Counter()
    brains_tried: dict[str, list[str]] = {task_id: [] for task_id in all_ids}
    last_failure_retryable: dict[str, bool] = {}
    waves = 0

    while not queue.is_finished():
        waves += 1
        assert waves <= len(tasks) * max_attempts, "scheduler did not terminate in the worst-case number of waves"
        # Reference readiness, computed from the queue state rather than with next_ready().
        ready_before = [
            task_id
            for task_id in plan_order
            if task_id in queue.pending and all(dep in queue.completed for dep in by_id[task_id].depends_on)
        ]
        wave = queue.assign_wave(slots, slot_brains, available, legacy_branches=legacy)
        assert wave, "deadlock: work is left but no task could be assigned"

        # No starvation: the wave is exactly the first ready tasks in plan order, one per free slot.
        assert [item.task.id for item in wave] == ready_before[: len(slots)]
        assert len({item.slot for item in wave}) == len(wave) <= len(slots)
        for item in wave:
            task_id = item.task.id
            assert all(dep in queue.completed for dep in by_id[task_id].depends_on), "started before its deps"
            assert queue.running[task_id].branch == item.branch
            assert item.attempt == queue.attempts[task_id] <= max_attempts
            # Failover: never the brain that already failed this task while another kind is enabled.
            failed_kinds = set(brains_tried[task_id])
            if set(available) - failed_kinds:
                assert item.brain_kind not in failed_kinds, (task_id, item.brain_kind, failed_kinds)
            if item.failover_from is not None:
                assert item.failover_from == slot_brains[item.slot] != item.brain_kind
                slot_brains[item.slot] = item.brain_kind  # what the orchestrator does
            # Preparing the sandbox (orchestrator._prepare_slot_for_branch) may delete the bare slot branch.
            if item.branch.startswith(item.slot + "/"):
                assert item.slot not in queue.completed_branches.values(), "would delete a completed branch"
                git.delete(item.slot)
            used_slots.add(item.slot)
            git.create(item.branch)  # the elf pushes its branch
            attempts_run[task_id] += 1
            brains_tried[task_id].append(item.brain_kind)

        for item in wave:
            task_id = item.task.id
            if rng.random() < fail_rate:
                retryable = rng.random() < 0.85
                last_failure_retryable[task_id] = retryable
                failures_seen[task_id] += 1
                queue.mark_failed(task_id, f"boom {task_id} #{item.attempt}", retryable=retryable, max_attempts=max_attempts)
            else:
                queue.mark_done(task_id)
        check_partition(queue, all_ids)

    # Finished: nothing lost, failures cascade exactly to their transitive dependents.
    check_partition(queue, all_ids)
    assert not queue.pending and not queue.running

    def ancestors(task_id: str) -> set[str]:
        seen: set[str] = set()
        stack = list(by_id[task_id].depends_on)
        while stack:
            dep = stack.pop()
            if dep not in seen:
                seen.add(dep)
                stack.extend(by_id[dep].depends_on)
        return seen

    for task_id in all_ids:
        upstream_failed = ancestors(task_id) & set(queue.failed)
        if task_id in queue.completed:
            assert ancestors(task_id) <= queue.completed
        if task_id in queue.blocked:
            assert upstream_failed, f"{task_id} blocked without a failed dependency"
            assert attempts_run[task_id] == 0
        if task_id in queue.failed:
            assert attempts_run[task_id] == max_attempts or not last_failure_retryable[task_id]
        if upstream_failed:
            assert task_id in queue.blocked, f"{task_id} depends on a failed task but is not blocked"

    # Accounting: every attempt and every failure is recorded once, and branches never repeat.
    assert dict(attempts_run) == {task_id: n for task_id, n in queue.attempts.items() if n}
    assert {task_id: len(reasons) for task_id, reasons in queue.failure_reasons.items() if reasons} == dict(failures_seen)
    assert len(queue.branch_owners) == sum(attempts_run.values())
    completed_branches = list(queue.completed_branches.values())
    assert len(set(completed_branches)) == len(completed_branches) == len(queue.completed)
    assert set(completed_branches) <= git.refs, "a completed branch was deleted before integration"
    assert queue.summary()["completed_tasks"] == [task_id for task_id in plan_order if task_id in queue.completed]
    return queue, waves


@pytest.mark.parametrize("seed", SEEDS, ids=lambda seed: f"seed-{seed}")
def test_random_dags_with_injected_failures_keep_every_invariant(seed):
    simulate(seed)


@pytest.mark.parametrize("seed", range(20), ids=lambda seed: f"seed-{seed}")
def test_random_dags_without_failures_complete_everything_in_dependency_depth_waves(seed):
    queue, waves = simulate(seed, fail_rate=0.0)
    assert queue.completed == set(queue._tasks) and not queue.failed and not queue.blocked
    assert all(n == 1 for n in queue.attempts.values())


@pytest.mark.parametrize("seed", range(20), ids=lambda seed: f"seed-{seed}")
def test_random_dags_where_everything_fails_terminate_with_nothing_lost(seed):
    queue, waves = simulate(seed, fail_rate=1.0, team=["claude", "codex"])
    assert not queue.completed
    assert set(queue.failed) | set(queue.blocked) == set(queue._tasks)


@pytest.mark.parametrize("seed", range(40), ids=lambda seed: f"seed-{seed}")
def test_flat_plans_with_shared_agents_never_lose_a_finished_legacy_branch(seed):
    simulate(seed, flat=True, team=["claude", "codex"], fail_rate=0.5)


@pytest.mark.parametrize("seed", range(20), ids=lambda seed: f"seed-{seed}")
def test_more_attempts_still_fail_over_and_terminate(seed):
    simulate(seed, max_attempts=4, team=["claude", "codex"], fail_rate=0.6)


# ----------------------------------------------------------------------------- cycles in depends_on


def _reference_cycle_nodes(graph: dict[str, list[str]]) -> set[str]:
    """Nodes on a dependency cycle (self-dependencies are reported separately, unknown ids ignored)."""
    edges = {node: {dep for dep in deps if dep in graph and dep != node} for node, deps in graph.items()}
    on_cycle: set[str] = set()
    for start in graph:
        stack, seen = list(edges[start]), set()
        while stack:
            node = stack.pop()
            if node == start:
                on_cycle.add(start)
                break
            if node not in seen:
                seen.add(node)
                stack.extend(edges[node])
    return on_cycle


@pytest.mark.parametrize("seed", range(80), ids=lambda seed: f"seed-{seed}")
def test_random_graphs_report_exactly_the_tasks_on_cycles(seed):
    rng = random.Random(1000 + seed)
    ids = [f"t{i}" for i in range(rng.randint(1, 9))]
    graph = {
        task_id: rng.sample(ids + ["ghost"], rng.randint(0, min(3, len(ids))))
        for task_id in ids
    }
    tasks = [_task(task_id, "elf-1", deps) for task_id, deps in graph.items()]
    errors = validate_task_graph(tasks)
    expected = _reference_cycle_nodes(graph)
    cycle_errors = [error for error in errors if error.startswith("dependency cycle")]
    if expected:
        assert len(cycle_errors) == 1
        reported = cycle_errors[0].split(": ", 1)[1].split(", ")
        assert set(reported) == expected
        assert reported == [task_id for task_id in ids if task_id in expected]  # plan order
    else:
        assert cycle_errors == []
    assert any("unknown" in error for error in errors) == any("ghost" in deps for deps in graph.values())
    assert any("itself" in error for error in errors) == any(task_id in deps for task_id, deps in graph.items())
    if errors:
        with pytest.raises(ValueError, match="invalid task graph"):
            TaskQueue(tasks)
    else:
        TaskQueue(tasks)


# ----------------------------------------------------------------------------- focused regressions


def test_retry_on_the_planned_slot_fails_over_away_from_the_brain_that_failed():
    """claude:2,codex:1 - a task that failed on claude while on another slot must not retry on claude."""
    tasks = [_task("t1", "elf-1", []), _task("a", "elf-1", []), _task("t3", "elf-2", [])]
    queue = TaskQueue(tasks)
    brains = {"elf-1": "claude", "elf-2": "claude", "elf-3": "codex"}
    first = queue.assign_wave(["elf-1", "elf-2", "elf-3"], brains, legacy_branches=True)
    assert [(i.task.id, i.slot, i.brain_kind, i.branch) for i in first] == [
        ("t1", "elf-1", "claude", "elf-1"),
        ("a", "elf-2", "claude", "elf-2"),
        ("t3", "elf-3", "codex", "elf-3"),
    ]
    queue.mark_done("t1")
    queue.mark_done("t3")
    assert queue.mark_failed("a", "rate limited", retryable=True) is True

    (retry,) = queue.assign_wave(["elf-1", "elf-2", "elf-3"], brains, legacy_branches=True)
    assert (retry.slot, retry.brain_kind, retry.failover_from, retry.attempt) == ("elf-1", "codex", "claude", 2)
    # elf-1 (t1's finished work) must survive: no elf-1/... branch, which would require deleting it.
    assert retry.branch == "elf-1-a-r2"


def test_a_single_brain_team_still_retries_on_that_brain():
    queue = TaskQueue([_task("api", "elf-1", [])])
    queue.assign_wave(["elf-1"], {"elf-1": "claude"})
    queue.mark_failed("api", "stalled", retryable=True)
    (retry,) = queue.assign_wave(["elf-1"], {"elf-1": "claude"})
    assert (retry.brain_kind, retry.failover_from, retry.branch) == ("claude", None, "elf-1/api-r2")


def test_branch_names_never_repeat_even_when_task_ids_look_like_retry_names():
    queue = TaskQueue([_task("api", "elf-1", []), _task("api-r2", "elf-1", ["api"])])
    queue.assign_wave(["elf-1"], {"elf-1": "claude"})
    queue.mark_failed("api", "crash", retryable=True)
    queue.assign_wave(["elf-1"], {"elf-1": "claude"})  # api attempt 2 -> elf-1/api-r2
    queue.mark_done("api")
    (item,) = queue.assign_wave(["elf-1"], {"elf-1": "claude"})
    assert queue.completed_branches["api"] == "elf-1/api-r2"
    assert item.task.id == "api-r2" and item.branch == "elf-1/api-r2-2"


def test_explicit_branch_reuse_is_refused():
    queue = TaskQueue([_task("a", "elf-1", []), _task("b", "elf-1", [])])
    queue.mark_running("a", agent="elf-1", branch="shared")
    with pytest.raises(ValueError, match="already used"):
        queue.mark_running("b", agent="elf-1", branch="shared")
    assert queue.pending == ["b"] and queue.attempts["b"] == 0


def test_bare_slot_branch_of_a_failed_attempt_may_be_replaced():
    queue = TaskQueue([_task("a", "elf-1", [])])
    queue.assign_wave(["elf-1"], {"elf-1": "claude"}, legacy_branches=True)
    assert queue.running["a"].branch == "elf-1"
    queue.mark_failed("a", "crash", retryable=True)
    (retry,) = queue.assign_wave(["elf-1"], {"elf-1": "claude"}, legacy_branches=True)
    assert retry.branch == "elf-1/a-r2"  # the failed elf-1 is deleted when the slot is prepared


@pytest.mark.parametrize(
    ("wave", "max_brains", "batches"),
    [(0, 8, 0), (1, 8, 1), (8, 8, 1), (9, 8, 2), (19, 8, 3), (19, 1, 19), (3, 0, 3)],
)
def test_brain_batches_counts_back_to_back_rounds(wave, max_brains, batches):
    assert brain_batches(wave, max_brains) == batches
