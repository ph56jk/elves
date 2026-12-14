"""Property-style tests for ``soft_cross_elf=True`` scheduling: random DAGs, random same-wave
failures and dependency invalidations.

Separated from ``test_scheduler_properties.py`` (whose case count is pinned in SUBMISSION.md);
this file shares its git-ref model and partition checks. Every case is generated from a fixed seed
(no extra dependency, fully reproducible): rerun one with ``pytest tests/test_scheduler_soft_properties.py -k seed-17``.
"""
from __future__ import annotations

import random
from collections import Counter

import pytest

from elves.models import TaskSpec
from elves.scheduler import TaskQueue

from test_scheduler_properties import TRICKY_IDS, GitRefs, _task, check_partition


def random_soft_dag(rng: random.Random, *, max_tasks: int = 12, max_slots: int = 4) -> tuple[list[TaskSpec], int]:
    """A random DAG biased toward cross-elf edges, so soft handoffs really overlap in one wave."""
    n_slots = rng.randint(2, max_slots)
    n_tasks = rng.randint(2, max_tasks)
    pool = TRICKY_IDS + [f"t{i}" for i in range(max_tasks)]
    ids = rng.sample(pool, n_tasks)
    agents: dict[str, str] = {}
    tasks: list[TaskSpec] = []
    for index, task_id in enumerate(ids):  # ids[:index] are the only allowed dependencies: acyclic
        deps = rng.sample(ids[:index], rng.randint(0, min(3, index)))
        if index == 1:
            deps = [ids[0]]  # every generated graph has at least one potential same-wave handoff
        if deps and rng.random() < 0.8:
            upstream_agent = agents[deps[0]]
            other_slots = [n for n in range(1, n_slots + 1) if f"elf-{n}" != upstream_agent]
            agent = f"elf-{rng.choice(other_slots)}" if other_slots else upstream_agent
        else:
            agent = f"elf-{rng.randint(1, n_slots)}"
        agents[task_id] = agent
        tasks.append(_task(task_id, agent, deps))
    rng.shuffle(tasks)
    return tasks, n_slots


def simulate_soft(seed: int, *, fail_rate: float | None = None, max_attempts: int = 2):
    """Drive ``soft_cross_elf=True`` with random same-wave failures and dependency invalidations.

    The reference outcome loop mirrors the orchestrator contract being pinned here: a successful
    downstream attempt is accepted only when none of its same-wave dependencies was requeued;
    otherwise it is requeued as invalidated, without blaming the downstream brain kind.
    """
    rng = random.Random(20_000 + seed)
    tasks, n_slots = random_soft_dag(rng)
    by_id = {task.id: task for task in tasks}
    all_ids = set(by_id)
    plan_order = [task.id for task in tasks]
    slots = [f"elf-{i}" for i in range(1, n_slots + 1)]
    kinds = rng.choice([["claude"], ["claude", "codex"], ["codex", "claude"]])
    slot_brains = {slot: kinds[index % len(kinds)] for index, slot in enumerate(slots)}
    available = list(dict.fromkeys(slot_brains.values()))
    fail_rate = rng.choice([0.15, 0.35, 0.6]) if fail_rate is None else fail_rate

    queue = TaskQueue(tasks, soft_cross_elf=True)
    git = GitRefs()
    attempts_run: Counter[str] = Counter()
    failures_seen: Counter[str] = Counter()
    invalidations_seen: Counter[str] = Counter()
    failed_brains: dict[str, list[str]] = {task_id: [] for task_id in all_ids}
    accepted_branches: dict[str, str] = {}
    invalidated_branches: dict[str, list[str]] = {task_id: [] for task_id in all_ids}
    waves = 0
    # A task can fail at most max_attempts times. Each ancestor can cause at most
    # max_attempts - 1 invalidations of it, so every wave still makes bounded progress.
    wave_bound = len(tasks) * (max_attempts + (len(tasks) - 1) * (max_attempts - 1)) + 1

    while not queue.is_finished():
        waves += 1
        assert waves <= wave_bound, "soft scheduler did not terminate within the invalidation bound"
        wave = queue.assign_wave(slots, slot_brains, available)
        assert wave, "deadlock: work is left but no soft wave could be assigned"
        assert len({item.slot for item in wave}) == len(wave) <= len(slots)

        positions = {item.task.id: index for index, item in enumerate(wave)}
        for item in wave:
            task_id = item.task.id
            for dep in by_id[task_id].depends_on:
                if dep in positions:
                    upstream = wave[positions[dep]]
                    assert positions[dep] < positions[task_id], "same-wave dependency runs after its dependent"
                    assert upstream.slot != item.slot, "same-wave dependency shares the dependent's slot"
                    assert by_id[dep].agent != item.task.agent, "same-wave dependency shares the dependent's planned elf"
                else:
                    assert dep in queue.completed, "soft task started with a dependency neither complete nor in-wave"
            if item.branch.startswith(item.slot + "/"):
                assert item.slot not in queue.completed_branches.values(), "would delete a completed branch"
                git.delete(item.slot)
            git.create(item.branch)
            attempts_run[task_id] += 1

        outcomes = {item.task.id: rng.random() >= fail_rate for item in wave}
        retryable = {item.task.id: rng.random() < 0.85 for item in wave}
        requeued: set[str] = set()
        for item in wave:
            task_id = item.task.id
            if task_id not in queue.running:
                assert task_id in queue.blocked, "a running soft task vanished without being blocked"
                continue
            invalidators = [dep for dep in by_id[task_id].depends_on if dep in requeued]
            if outcomes[task_id] and invalidators:
                reason = f"dependency {invalidators[0]} was requeued"
                queue.requeue(task_id, reason)
                invalidations_seen[task_id] += 1
                invalidated_branches[task_id].append(item.branch)
                requeued.add(task_id)
            elif outcomes[task_id]:
                queue.mark_done(task_id)
                accepted_branches[task_id] = item.branch
            else:
                failures_seen[task_id] += 1
                failed_brains[task_id].append(item.brain_kind)
                if queue.mark_failed(task_id, f"boom {task_id} #{item.attempt}", retryable=retryable[task_id], max_attempts=max_attempts):
                    requeued.add(task_id)
        check_partition(queue, all_ids)

    check_partition(queue, all_ids)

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
            assert ancestors(task_id) <= queue.completed, "completed work still has an incomplete or failed ancestor"
        if task_id in queue.blocked:
            assert upstream_failed, f"{task_id} blocked without a failed dependency"
        if upstream_failed:
            # A soft-handoff dependent may already have reached its own terminal failure when an
            # upstream task fails permanently; otherwise the failure must cascade into blocked.
            assert task_id in queue.failed or task_id in queue.blocked, (
                f"{task_id} depends on a failed task but is neither failed nor blocked"
            )
        max_task_attempts = max_attempts + len(ancestors(task_id)) * (max_attempts - 1)
        assert attempts_run[task_id] <= max_task_attempts, f"{task_id} exceeded the invalidation attempt bound"
        if not failures_seen[task_id]:
            assert queue.excluded_brains(task_id) == set(), "an invalidated-only task wrongly failed over its brain"
        assert set(queue.excluded_brains(task_id)) <= set(failed_brains[task_id]), "brain excluded without failing"

    assert dict(attempts_run) == {task_id: n for task_id, n in queue.attempts.items() if n}
    assert all(queue.reruns[task_id] == invalidations_seen[task_id] for task_id in all_ids), (
        "a requeue that is not a recorded invalidation, or a missed one"
    )
    assert {task_id: len(reasons) for task_id, reasons in queue.failure_reasons.items() if reasons} == dict(
        failures_seen + invalidations_seen
    )
    assert queue.completed_branches == accepted_branches, "an invalidated or failed branch was accepted as complete"
    for task_id, branches in invalidated_branches.items():
        assert not set(branches) & set(queue.completed_branches.values()), "an invalidated branch was completed"
    assert len(queue.branch_owners) == sum(attempts_run.values())
    assert set(queue.completed_branches.values()) <= git.refs, "a completed branch was deleted before integration"
    assert queue.summary()["completed_tasks"] == [task_id for task_id in plan_order if task_id in queue.completed]
    return queue, waves


@pytest.mark.parametrize("seed", range(60), ids=lambda seed: f"seed-{seed}")
def test_soft_cross_elf_random_dags_requeue_invalidated_dependents_without_losing_work(seed):
    simulate_soft(seed)


@pytest.mark.parametrize("seed", range(20), ids=lambda seed: f"seed-{seed}")
def test_soft_cross_elf_without_failures_completes_everything_once(seed):
    queue, _waves = simulate_soft(seed, fail_rate=0.0)
    assert queue.completed == set(queue._tasks) and not queue.failed and not queue.blocked
    assert all(n == 1 for n in queue.attempts.values())


@pytest.mark.parametrize("seed", range(20), ids=lambda seed: f"seed-{seed}")
def test_soft_cross_elf_more_attempts_and_invalidations_still_terminate(seed):
    simulate_soft(seed, max_attempts=4, fail_rate=0.65)


def test_two_invalidation_waves_do_not_eat_the_dependents_own_retry_budget():
    """Depth-3 chain, production ``max_attempts=2``: c is invalidated in two waves (a's retry, then b's).
    Its own first failure must still be retried: only failures consume the budget, never invalidations."""
    tasks = [
        _task("a", "elf-1", []),
        _task("b", "elf-2", ["a"]),
        _task("c", "elf-3", ["b"]),
    ]
    queue = TaskQueue(tasks, soft_cross_elf=True)
    slots = ["elf-1", "elf-2", "elf-3"]
    brains = {slot: "claude" for slot in slots}

    wave1 = queue.assign_wave(slots, brains)
    assert [item.task.id for item in wave1] == ["a", "b", "c"]
    assert queue.mark_failed("a", "rate limited", retryable=True, max_attempts=2) is True
    queue.requeue("b", "dependency a was requeued")
    queue.requeue("c", "dependency b was requeued")

    wave2 = queue.assign_wave(slots, brains)
    assert [(item.task.id, item.attempt) for item in wave2] == [("a", 2), ("b", 2), ("c", 2)]
    queue.mark_done("a")
    assert queue.mark_failed("b", "rate limited", retryable=True, max_attempts=2) is True
    queue.requeue("c", "dependency b was requeued")
    assert queue.reruns["c"] == 2 and queue.attempts["c"] == 2

    wave3 = queue.assign_wave(slots, brains)
    assert [(item.task.id, item.attempt) for item in wave3] == [("b", 3), ("c", 3)]
    queue.mark_done("b")
    # c now fails on its own for the first time, on its third execution: exactly one charged failure.
    assert queue.mark_failed("c", "exit code 1", retryable=True, max_attempts=2) is True

    wave4 = queue.assign_wave(slots, brains)
    assert [(item.task.id, item.attempt, item.branch) for item in wave4] == [("c", 4, "elf-3/c-r4")]
    queue.mark_done("c")
    assert queue.completed == {"a", "b", "c"}
