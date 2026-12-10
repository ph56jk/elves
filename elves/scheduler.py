"""Dependency-aware task scheduling for plans with more tasks than elves.

The scheduler is deliberately small and deterministic: it keeps the plan order for ready tasks,
records every execution attempt, and cascades permanent failures through the dependency graph.
It performs no sandbox, network, or subprocess work itself.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from .models import TaskSpec

TASK_STATES = ("pending", "running", "completed", "failed", "blocked")


def validate_task_graph(tasks: list[TaskSpec]) -> list[str]:
    """Return clear validation errors for a task dependency graph.

    A valid graph has at least one task, unique task ids, no unknown or self dependencies, and no
    dependency cycles. Tasks may share agents: the number of tasks is intentionally independent of
    the number of elves.
    """
    if not tasks:
        return ["task graph must contain at least one task"]

    errors: list[str] = []
    ids_in_order = [task.id for task in tasks]
    known_ids = set(ids_in_order)

    duplicates: list[str] = []
    seen: set[str] = set()
    for task_id in ids_in_order:
        if task_id in seen and task_id not in duplicates:
            duplicates.append(task_id)
        seen.add(task_id)
    if duplicates:
        errors.append("duplicate task id(s): " + ", ".join(duplicates))

    unknown: list[str] = []
    self_dependent: list[str] = []
    for task in tasks:
        for dependency in task.depends_on:
            if dependency == task.id:
                if task.id not in self_dependent:
                    self_dependent.append(task.id)
            elif dependency not in known_ids:
                pair = f"{task.id!r} depends on unknown task {dependency!r}"
                if pair not in unknown:
                    unknown.append(pair)
    if unknown:
        errors.append("unknown depends_on reference(s): " + "; ".join(unknown))
    for task_id in self_dependent:
        errors.append(f"task {task_id!r} depends on itself")

    # Duplicate ids make the graph ambiguous, so cycle detection would be meaningless. Unknown
    # dependencies are ignored here; they already have their own explicit error above.
    if duplicates:
        return errors

    dependencies = {
        task.id: {dep for dep in task.depends_on if dep in known_ids and dep != task.id}
        for task in tasks
    }
    dependents: dict[str, list[str]] = {task.id: [] for task in tasks}
    indegree: dict[str, int] = {}
    for task in tasks:
        deps = dependencies[task.id]
        indegree[task.id] = len(deps)
        for dependency in deps:
            dependents[dependency].append(task.id)

    ready = deque(task.id for task in tasks if indegree[task.id] == 0)
    processed = 0
    while ready:
        node = ready.popleft()
        processed += 1
        for child in dependents[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)

    if processed == len(tasks):
        return errors

    unresolved = [task.id for task in tasks if indegree[task.id] > 0]
    unresolved_set = set(unresolved)
    cyclic: list[str] = []
    for start in unresolved:
        stack = [start]
        visited: set[str] = set()
        found = False
        while stack and not found:
            node = stack.pop()
            for dependency in dependencies[node]:
                if dependency == start:
                    found = True
                    break
                if dependency in unresolved_set and dependency not in visited:
                    visited.add(dependency)
                    stack.append(dependency)
        if found:
            cyclic.append(start)

    involved = cyclic or unresolved
    errors.append("dependency cycle detected involving task(s): " + ", ".join(involved))
    return errors


@dataclass
class TaskAssignment:
    """The execution assignment for the current (or most recent) attempt at one task."""

    agent: str
    brain_kind: str
    branch: str
    excluded_brains: set[str] = field(default_factory=set)


class TaskQueue:
    """State machine for one validated task DAG.

    ``pending`` preserves task ids as a mutable queue (ordering for scheduling decisions is always
    derived from the original plan order). ``running`` maps task ids to their current assignment.
    ``completed`` is a set, while ``failed`` and ``blocked`` map task ids to human-readable reasons.
    """

    def __init__(self, tasks: list[TaskSpec]) -> None:
        problems = validate_task_graph(tasks)
        if problems:
            raise ValueError("invalid task graph: " + "; ".join(problems))
        self._tasks = {task.id: task for task in tasks}
        self._order = [task.id for task in tasks]
        self._dependents: dict[str, list[str]] = {task.id: [] for task in tasks}
        for task in tasks:
            for dependency in task.depends_on:
                self._dependents[dependency].append(task.id)

        self.pending: list[str] = list(self._order)
        self.running: dict[str, TaskAssignment] = {}
        self.completed: set[str] = set()
        self.failed: dict[str, str] = {}
        self.blocked: dict[str, str] = {}
        self._position = {task_id: index for index, task_id in enumerate(self._order)}
        self.attempts: dict[str, int] = {task.id: 0 for task in tasks}
        self.assigned: dict[str, TaskAssignment] = {}
        self.failure_reasons: dict[str, list[str]] = {task.id: [] for task in tasks}

    def _require_task(self, task_id: str) -> TaskSpec:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise KeyError(f"unknown task id {task_id!r}") from exc

    def _state(self, task_id: str) -> str:
        if task_id in self.running:
            return "running"
        if task_id in self.completed:
            return "completed"
        if task_id in self.failed:
            return "failed"
        if task_id in self.blocked:
            return "blocked"
        return "pending"

    def next_ready(self, limit: int) -> list[TaskSpec]:
        """Return up to ``limit`` pending tasks whose dependencies are all completed.

        The scan uses the original plan order and does not mutate the queue, so repeated calls
        return the same wave until callers mark tasks as running.
        """
        if limit <= 0:
            return []
        ready: list[TaskSpec] = []
        for task_id in self._order:
            if task_id not in self.pending:
                continue
            task = self._tasks[task_id]
            if all(dependency in self.completed for dependency in task.depends_on):
                ready.append(task)
                if len(ready) >= limit:
                    break
        return ready

    def mark_running(
        self, task_id: str, *, agent: str, brain_kind: str = "claude", branch: str | None = None
    ) -> None:
        """Move a pending, dependency-ready task to ``running`` and record its assignment."""
        task = self._require_task(task_id)
        if task_id not in self.pending:
            raise ValueError(f"task {task_id!r} is {self._state(task_id)}, not pending")
        incomplete = [dep for dep in task.depends_on if dep not in self.completed]
        if incomplete:
            raise ValueError(f"task {task_id!r} is waiting on incomplete dependencies: {', '.join(incomplete)}")

        self.pending.remove(task_id)
        attempt = self.attempts[task_id] + 1
        self.attempts[task_id] = attempt
        branch = branch or next_branch_name(agent, task_id, attempt)
        assignment = self.assigned.get(task_id)
        if assignment is None:
            assignment = TaskAssignment(agent=agent, brain_kind=brain_kind, branch=branch)
            self.assigned[task_id] = assignment
        else:
            assignment.agent = agent
            assignment.brain_kind = brain_kind
            assignment.branch = branch
        self.running[task_id] = assignment

    def mark_done(self, task_id: str) -> None:
        """Mark a running task as successfully completed."""
        self._require_task(task_id)
        if task_id not in self.running:
            raise ValueError(f"task {task_id!r} is {self._state(task_id)}, not running")
        del self.running[task_id]
        self.completed.add(task_id)

    def mark_failed(self, task_id: str, reason: str, *, retryable: bool = False, max_attempts: int = 2) -> bool:
        """Record a running task failure.

        A retryable failure is re-queued while another attempt is allowed. The brain kind that just
        failed is added to the task's excluded set, so failover can select a different kind. A final
        failure blocks every transitive downstream dependent and returns ``False``.
        """
        self._require_task(task_id)
        if task_id not in self.running:
            raise ValueError(f"task {task_id!r} is {self._state(task_id)}, not running")
        assignment = self.running.pop(task_id)
        reason = str(reason)
        self.failure_reasons[task_id].append(reason)

        if retryable and self.attempts[task_id] < max_attempts:
            assignment.excluded_brains.add(assignment.brain_kind)
            insert_at = sum(1 for pending_id in self.pending if self._position[pending_id] < self._position[task_id])
            self.pending.insert(insert_at, task_id)
            return True

        self.failed[task_id] = reason
        self._block_downstream(task_id)
        return False

    def _block_downstream(self, failed_task_id: str) -> None:
        """Move every transitive downstream dependent of a failed task to ``blocked``."""
        reason = f"blocked by failed dependency {failed_task_id!r}"
        stack = list(self._dependents[failed_task_id])
        seen: set[str] = set()
        while stack:
            task_id = stack.pop()
            if task_id in seen:
                continue
            seen.add(task_id)
            if task_id in self.pending:
                self.pending.remove(task_id)
                self.blocked[task_id] = reason
            elif task_id in self.running:
                # A well-behaved scheduler cannot reach this state, but blocking is still safer
                # than pretending that a task downstream of a permanent failure can finish the DAG.
                del self.running[task_id]
                self.blocked[task_id] = reason
            stack.extend(self._dependents[task_id])

    def pick_failover_brain(self, task_id: str, available_brains: list[str]) -> str | None:
        """Return the first available brain kind not excluded for ``task_id`` (or ``None``)."""
        self._require_task(task_id)
        assignment = self.assigned.get(task_id)
        excluded = assignment.excluded_brains if assignment else set()
        for brain in available_brains:
            if brain not in excluded:
                return brain
        return None

    def blocked_tasks(self) -> list[str]:
        """Blocked task ids in original plan order."""
        return [task_id for task_id in self._order if task_id in self.blocked]

    def is_finished(self) -> bool:
        """True when nothing is pending or running (success, failure, or blocked are terminal)."""
        return not self.pending and not self.running

    def summary(self) -> dict[str, int | list[str]]:
        """Counts and task-id lists for every queue state, in deterministic plan order."""

        def ordered(state: str) -> list[str]:
            return [task_id for task_id in self._order if self._state(task_id) == state]

        return {
            "total": len(self._order),
            "pending": len(self.pending),
            "running": len(self.running),
            "completed": len(self.completed),
            "failed": len(self.failed),
            "blocked": len(self.blocked),
            "pending_tasks": ordered("pending"),
            "running_tasks": ordered("running"),
            "completed_tasks": ordered("completed"),
            "failed_tasks": ordered("failed"),
            "blocked_tasks": ordered("blocked"),
        }


def _branch_component(text: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", text.strip().lower())
    slug = re.sub(r"-+", "-", slug).strip("-._")
    return slug or fallback


def next_branch_name(agent: str, task_id: str, attempt: int = 1) -> str:
    """Return a conservative ASCII git branch slug for one task attempt.

    The first attempt is ``<agent>/<safe-task-id>``. Retries append ``-rN`` so a reused sandbox can
    keep task branches distinct without invalid git ref characters.
    """
    agent_slug = _branch_component(agent, "agent")
    task_slug = _branch_component(task_id, "task")
    suffix = f"-r{attempt}" if attempt > 1 else ""
    return f"{agent_slug}/{task_slug}{suffix}"
