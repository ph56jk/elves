"""Offline tests for the dependency-aware task scheduler."""

from __future__ import annotations

import re

import pytest

from elves.models import TaskSpec
from elves.scheduler import TaskQueue, next_branch_name, sort_topologically, topological_order, validate_task_graph


def task(task_id: str, depends_on: list[str] | None = None, agent: str = "elf-1") -> TaskSpec:
    return TaskSpec(
        id=task_id,
        agent=agent,
        title=f"title {task_id}",
        instructions=f"instructions {task_id}",
        owns=[f"{task_id}.js"],
        depends_on=list(depends_on or []),
    )


def ids(tasks: list[TaskSpec]) -> list[str]:
    return [item.id for item in tasks]


def succeed(queue: TaskQueue, task_id: str, agent: str = "elf-1") -> None:
    queue.mark_running(task_id, agent=agent)
    queue.mark_done(task_id)


# ---------------------------------------------------------------------------
# validate_task_graph
# ---------------------------------------------------------------------------


def test_validate_task_graph_accepts_linear_chain_and_repeated_agents():
    tasks = [
        task("api", agent="elf-1"),
        task("ui", ["api"], agent="elf-1"),
        task("docs", ["ui"], agent="elf-2"),
    ]
    assert validate_task_graph(tasks) == []


def test_validate_task_graph_rejects_empty_graph():
    assert validate_task_graph([]) == ["task graph must contain at least one task"]


def test_validate_task_graph_detects_duplicate_ids():
    errors = validate_task_graph([task("api"), task("api"), task("ui")])
    assert any("duplicate task id" in error and "api" in error for error in errors)


def test_validate_task_graph_detects_unknown_dependencies():
    errors = validate_task_graph([task("api"), task("ui", ["missing"])])
    assert any("unknown" in error and "missing" in error and "ui" in error for error in errors)


def test_validate_task_graph_detects_self_dependency():
    errors = validate_task_graph([task("api", ["api"])])
    assert any("itself" in error and "api" in error for error in errors)


@pytest.mark.parametrize(
    "tasks",
    [
        [task("a", ["b"]), task("b", ["a"])],
        [task("a", ["c"]), task("b", ["a"]), task("c", ["b"]), task("ok")],
    ],
)
def test_validate_task_graph_detects_cycles(tasks):
    errors = validate_task_graph(tasks)
    assert any("cycle" in error for error in errors)


def test_validate_task_graph_reports_multiple_problem_kinds():
    errors = validate_task_graph([task("a", ["missing"]), task("b", ["b"]), task("b")])
    text = "\n".join(errors)
    assert "duplicate" in text and "unknown" in text and "itself" in text


# ---------------------------------------------------------------------------
# Readiness and DAG waves
# ---------------------------------------------------------------------------


def test_linear_chain_unlocks_one_task_at_a_time():
    queue = TaskQueue([task("one"), task("two", ["one"]), task("three", ["two"])])

    assert ids(queue.next_ready(3)) == ["one"]
    assert ids(queue.next_ready(3)) == ["one"]  # read-only: readiness does not mutate state
    with pytest.raises(ValueError, match="incomplete dependencies"):
        queue.mark_running("two", agent="elf-1")

    succeed(queue, "one")
    assert ids(queue.next_ready(3)) == ["two"]
    succeed(queue, "two")
    assert ids(queue.next_ready(3)) == ["three"]
    succeed(queue, "three")

    assert queue.next_ready(3) == []
    assert queue.is_finished() is True
    assert queue.summary()["completed"] == 3


def test_diamond_dag_waits_for_every_parent_before_joining():
    queue = TaskQueue(
        [
            task("root"),
            task("left", ["root"]),
            task("right", ["root"]),
            task("join", ["left", "right"]),
        ]
    )

    assert ids(queue.next_ready(4)) == ["root"]
    succeed(queue, "root")
    assert ids(queue.next_ready(4)) == ["left", "right"]

    queue.mark_running("left", agent="elf-1")
    queue.mark_done("left")
    assert ids(queue.next_ready(4)) == ["right"]

    succeed(queue, "right", agent="elf-2")
    assert ids(queue.next_ready(4)) == ["join"]
    succeed(queue, "join", agent="elf-2")
    assert queue.is_finished() is True
    assert queue.summary()["completed_tasks"] == ["root", "left", "right", "join"]


def test_parallel_waves_preserve_plan_order_and_do_not_mutate_on_read():
    queue = TaskQueue([task("a"), task("b"), task("c"), task("d", ["a"])])

    assert ids(queue.next_ready(2)) == ["a", "b"]
    assert ids(queue.next_ready(2)) == ["a", "b"]
    queue.mark_running("a", agent="elf-1")
    queue.mark_running("b", agent="elf-2")
    assert ids(queue.next_ready(2)) == ["c"]
    queue.mark_done("a")
    assert ids(queue.next_ready(2)) == ["c", "d"]


def test_next_ready_limit_zero_and_negative_return_no_tasks():
    queue = TaskQueue([task("a")])
    assert queue.next_ready(0) == []
    assert queue.next_ready(-1) == []


def test_more_tasks_than_elves_six_task_dag_with_two_slots():
    tasks = [
        task("root-a", agent="elf-1"),
        task("root-b", agent="elf-2"),
        task("root-c", agent="elf-1"),
        task("child-a", ["root-a"], agent="elf-2"),
        task("child-b", ["root-b"], agent="elf-1"),
        task("join", ["child-a", "child-b", "root-c"], agent="elf-2"),
    ]
    assert validate_task_graph(tasks) == []
    queue = TaskQueue(tasks)

    assert ids(queue.next_ready(limit=2)) == ["root-a", "root-b"]
    queue.mark_running("root-a", agent="elf-1")
    queue.mark_running("root-b", agent="elf-2")
    assert ids(queue.next_ready(limit=2)) == ["root-c"]

    queue.mark_done("root-a")
    queue.mark_done("root-b")
    assert ids(queue.next_ready(limit=2)) == ["root-c", "child-a"]

    queue.mark_running("root-c", agent="elf-1")
    queue.mark_running("child-a", agent="elf-2")
    queue.mark_done("root-c")
    queue.mark_done("child-a")
    assert ids(queue.next_ready(limit=2)) == ["child-b"]

    succeed(queue, "child-b", agent="elf-1")
    assert ids(queue.next_ready(limit=2)) == ["join"]
    succeed(queue, "join", agent="elf-2")
    assert queue.is_finished() is True
    assert queue.summary()["completed"] == 6


# ---------------------------------------------------------------------------
# Running state, attempts, retries and failover
# ---------------------------------------------------------------------------


def test_mark_running_records_agent_branch_brain_and_attempt():
    queue = TaskQueue([task("api")])
    queue.mark_running("api", agent="elf-1", brain_kind="claude", branch="custom/branch")

    assignment = queue.assigned["api"]
    assert queue.attempts["api"] == 1
    assert assignment.agent == "elf-1"
    assert assignment.brain_kind == "claude"
    assert assignment.branch == "custom/branch"
    assert assignment.excluded_brains == set()
    assert queue.running["api"] is assignment


def test_mark_running_generates_retry_branch_names_when_branch_is_not_given():
    queue = TaskQueue([task("Build API!")])
    queue.mark_running("Build API!", agent="Elf One")
    assert queue.assigned["Build API!"].branch == "elf-one/build-api"

    assert queue.mark_failed("Build API!", "rate limited", retryable=True, max_attempts=2) is True
    queue.mark_running("Build API!", agent="Elf One", brain_kind="codex")
    assert queue.assigned["Build API!"].branch == "elf-one/build-api-r2"


def test_retryable_failure_requeues_and_failover_excludes_failed_brain_kind():
    queue = TaskQueue([task("api")])
    queue.mark_running("api", agent="elf-1", brain_kind="claude")

    assert queue.mark_failed("api", "rate limited", retryable=True, max_attempts=2) is True
    assert queue.pending == ["api"]
    assert queue.running == {}
    assert queue.failed == {}
    assert queue.assigned["api"].excluded_brains == {"claude"}
    assert queue.pick_failover_brain("api", ["claude", "codex", "mock"]) == "codex"
    assert queue.pick_failover_brain("api", ["claude"]) is None

    replacement = queue.pick_failover_brain("api", ["claude", "codex", "mock"])
    assert replacement == "codex"
    queue.mark_running("api", agent="elf-1", brain_kind=replacement)
    assert queue.attempts["api"] == 2
    assert queue.assigned["api"].brain_kind == "codex"

    assert queue.mark_failed("api", "rate limited again", retryable=True, max_attempts=2) is False
    assert queue.failed["api"] == "rate limited again"
    assert queue.is_finished() is True
    assert queue.summary()["failed_tasks"] == ["api"]


def test_failover_respects_brain_exclusions_across_multiple_retries():
    queue = TaskQueue([task("api")])
    queue.mark_running("api", agent="elf-1", brain_kind="claude")
    assert queue.mark_failed("api", "first", retryable=True, max_attempts=3) is True

    queue.mark_running("api", agent="elf-1", brain_kind="codex")
    assert queue.mark_failed("api", "second", retryable=True, max_attempts=3) is True

    assert queue.assigned["api"].excluded_brains == {"claude", "codex"}
    assert queue.pick_failover_brain("api", ["claude", "codex", "mock"]) == "mock"
    assert queue.pick_failover_brain("api", ["claude", "codex"]) is None


# ---------------------------------------------------------------------------
# Final failure, cascading blocked tasks, and summaries
# ---------------------------------------------------------------------------


def test_non_retryable_failure_cascades_transitive_dependents_to_blocked_and_finishes():
    queue = TaskQueue(
        [
            task("root"),
            task("middle", ["root"]),
            task("leaf", ["middle"]),
            task("side", ["leaf"]),
        ]
    )
    queue.mark_running("root", agent="elf-1")

    assert queue.mark_failed("root", "syntax error", retryable=False) is False
    assert queue.failed == {"root": "syntax error"}
    assert queue.blocked_tasks() == ["middle", "leaf", "side"]
    assert set(queue.blocked_tasks()) == set(queue.blocked)
    assert queue.pending == []
    assert queue.running == {}
    assert queue.is_finished() is True

    summary = queue.summary()
    assert summary["total"] == 4
    assert summary["failed"] == 1
    assert summary["blocked"] == 3
    assert summary["blocked_tasks"] == ["middle", "leaf", "side"]


def test_failed_retry_that_reaches_max_attempts_also_cascades():
    queue = TaskQueue([task("root"), task("child", ["root"]), task("grandchild", ["child"])])
    queue.mark_running("root", agent="elf-1")
    assert queue.mark_failed("root", "first", retryable=True, max_attempts=2) is True
    queue.mark_running("root", agent="elf-1", brain_kind="codex")
    assert queue.mark_failed("root", "second", retryable=True, max_attempts=2) is False
    assert queue.blocked_tasks() == ["child", "grandchild"]
    assert queue.failure_reasons["root"] == ["first", "second"]
    assert queue.is_finished() is True


def test_independent_task_keeps_queue_unfinished_after_failure_cascade():
    queue = TaskQueue([task("root"), task("child", ["root"]), task("independent")])
    queue.mark_running("root", agent="elf-1")
    assert queue.mark_failed("root", "bad", retryable=False) is False
    assert queue.blocked_tasks() == ["child"]
    assert queue.pending == ["independent"]
    assert queue.is_finished() is False


def test_invalid_state_transitions_and_unknown_tasks_raise_clear_errors():
    queue = TaskQueue([task("api")])
    with pytest.raises(KeyError, match="unknown task"):
        queue.mark_running("missing", agent="elf-1")
    with pytest.raises(ValueError, match="not running"):
        queue.mark_done("api")
    with pytest.raises(ValueError, match="not running"):
        queue.mark_failed("api", "not started")

    queue.mark_running("api", agent="elf-1")
    with pytest.raises(ValueError, match="not pending"):
        queue.mark_running("api", agent="elf-1")


def test_constructor_rejects_invalid_graph():
    with pytest.raises(ValueError, match="cycle"):
        TaskQueue([task("a", ["b"]), task("b", ["a"])])


# ---------------------------------------------------------------------------
# Branch names
# ---------------------------------------------------------------------------


def test_next_branch_name_basic_and_attempt_suffixes():
    assert next_branch_name("elf-1", "api") == "elf-1/api"
    assert next_branch_name("elf-1", "api", attempt=1) == "elf-1/api"
    assert next_branch_name("elf-1", "api", attempt=2) == "elf-1/api-r2"
    assert next_branch_name("elf-1", "api", attempt=10) == "elf-1/api-r10"


def test_next_branch_name_sanitizes_spaces_symbols_case_and_dots():
    assert next_branch_name("Elf One!", "Build API v1.2 / UI") == "elf-one/build-api-v1-2-ui"
    assert next_branch_name("elf 1", "task__id--v2") == "elf-1/task__id-v2"


def test_next_branch_name_has_safe_fallback_components():
    assert next_branch_name("!!!", "???") == "agent/task"
    for agent, task_id in [("Elf One", "make: release?"), ("santa", "..")]:
        agent_part, task_part = next_branch_name(agent, task_id).split("/", 1)
        assert re.fullmatch(r"[a-z0-9_-]+", agent_part)
        assert re.fullmatch(r"[a-z0-9_-]+(?:-r\d+)?", task_part)


# ---------------------------------------------------------------------------
# Cross-elf soft handoffs & topological ordering
# ---------------------------------------------------------------------------


def test_soft_cross_elf_assigns_distinct_elf_chain_into_one_wave():
    tasks = [
        task("store", agent="elf-1"),
        task("api", ["store"], agent="elf-2"),
        task("ui", ["store", "api"], agent="elf-3"),
    ]
    queue = TaskQueue(tasks, soft_cross_elf=True)
    wave = queue.assign_wave(["elf-1", "elf-2", "elf-3"], {"elf-1": "claude", "elf-2": "claude", "elf-3": "claude"})
    assert [item.task.id for item in wave] == ["store", "api", "ui"]
    assert [item.slot for item in wave] == ["elf-1", "elf-2", "elf-3"]


def test_soft_cross_elf_keeps_same_elf_and_slot_overflow_as_hard_waves():
    tasks = [
        task("store", agent="elf-1"),
        task("sleigh", ["store"], agent="elf-2"),
        task("stats", ["sleigh"], agent="elf-1"),
        task("ui", ["stats"], agent="elf-2"),
    ]
    queue = TaskQueue(tasks, soft_cross_elf=True)
    wave1 = queue.assign_wave(["elf-1", "elf-2"], {"elf-1": "claude", "elf-2": "claude"})
    assert [item.task.id for item in wave1] == ["store", "sleigh"]
    for item in wave1:
        queue.mark_done(item.task.id)
    wave2 = queue.assign_wave(["elf-1", "elf-2"], {"elf-1": "claude", "elf-2": "claude"})
    assert [item.task.id for item in wave2] == ["stats", "ui"]


def test_soft_cross_elf_out_of_order_tasks_still_schedule_in_topological_order():
    tasks = [
        task("ui", ["api"], agent="elf-3"),
        task("api", ["store"], agent="elf-2"),
        task("store", agent="elf-1"),
    ]
    assert topological_order(tasks) == ["store", "api", "ui"]
    queue = TaskQueue(tasks, soft_cross_elf=True)
    wave = queue.assign_wave(["elf-1", "elf-2", "elf-3"], {"elf-1": "claude", "elf-2": "claude", "elf-3": "claude"})
    assert [item.task.id for item in wave] == ["store", "api", "ui"]


def test_sort_topologically_moves_retried_upstream_before_downstream_while_keeping_unrelated_order():
    tasks = [
        task("store", agent="elf-1"),
        task("api", ["store"], agent="elf-2"),
        task("ui", ["store"], agent="elf-3"),
    ]
    assert sort_topologically(tasks, ["api", "ui", "store"], lambda t: t) == ["store", "api", "ui"]
    assert sort_topologically(tasks, ["store", "ui", "api"], lambda t: t) == ["store", "ui", "api"]


def test_requeue_puts_a_running_task_back_without_charging_its_retry_or_its_brain():
    """Soft handoffs: a dependent that finished beside its upstream's failed attempt runs again (see the wave loop)."""
    tasks = [
        TaskSpec(id="store", agent="elf-1", title="store", instructions="s"),
        TaskSpec(id="api", agent="elf-2", title="api", instructions="a", depends_on=["store"]),
        TaskSpec(id="ui", agent="elf-3", title="ui", instructions="u"),
    ]
    queue = TaskQueue(tasks, soft_cross_elf=True)
    queue.mark_running("store", agent="elf-1")
    queue.mark_running("api", agent="elf-2", brain_kind="codex")
    with pytest.raises(ValueError, match="'ui' is pending, not running"):
        queue.requeue("ui", "no")
    queue.requeue("api", "store's attempt in the same wave failed")
    assert queue.pending == ["api", "ui"] and "api" not in queue.running  # back at its plan position
    assert queue.failure_reasons["api"] == ["store's attempt in the same wave failed"]
    assert queue.excluded_brains("api") == set() and queue.attempts["api"] == 1 and queue.reruns["api"] == 1
    assert queue.mark_failed("store", "rate limited", retryable=True) is True
    queue.mark_running("store", agent="elf-1")
    queue.mark_running("api", agent="elf-2", brain_kind="codex")
    assert queue.running["api"].branch == "elf-2/api-r2" and "elf-2/api" in queue.branch_owners
    # The re-run is attempt 2, but only one attempt counted: a failure now is retried, the next one is final.
    assert queue.mark_failed("api", "exit code 1", retryable=True, max_attempts=2) is True
    queue.mark_running("api", agent="elf-2")
    assert queue.mark_failed("api", "exit code 1", retryable=True, max_attempts=2) is False
    assert queue.failed["api"] == "exit code 1"
