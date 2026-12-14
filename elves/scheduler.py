"""Dependency-aware task scheduling for plans with more tasks than elves.

The scheduler is deliberately small and deterministic: it keeps the plan order for ready tasks,
records every execution attempt, and cascades permanent failures through the dependency graph.
It performs no sandbox, network, or subprocess work itself.

It also owns two decisions the orchestrator must never get wrong when sandboxes are reused:

- **branch names**: every attempt gets a git branch that no other attempt used, and that can never
  collide (same name, or a ``a`` vs ``a/b`` ref directory clash) with the branch of a completed
  task, so preparing a reused sandbox can never delete or overwrite finished work;
- **failover**: a retried task never runs again on a brain kind that already failed it while
  another enabled brain kind is available, whichever sandbox slot the retry lands on.
"""

from __future__ import annotations

import heapq
import math
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from .models import TaskSpec

TASK_STATES = ("pending", "running", "completed", "failed", "blocked")
DEFAULT_BRAIN = "claude"
_T = TypeVar("_T")


def topological_order(tasks: list[TaskSpec]) -> list[str]:
    """Return task ids in deterministic topological order, breaking ties by plan order."""
    if not tasks:
        return []
    known_ids = {task.id for task in tasks}
    position = {task.id: index for index, task in enumerate(tasks)}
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
    heap = [position[task.id] for task in tasks if indegree[task.id] == 0]
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        node = tasks[heapq.heappop(heap)].id
        order.append(node)
        for child in dependents[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(heap, position[child])
    return order


def sort_topologically(tasks: list[TaskSpec], items: list[_T], task_id_of: Callable[[_T], str]) -> list[_T]:
    """Order ``items`` so upstream dependencies precede dependents, preserving input order on ties."""
    if len(items) < 2:
        return list(items)
    deps_by_id = {task.id: set(task.depends_on) for task in tasks}
    indices_by_id: dict[str, list[int]] = {}
    for index, item in enumerate(items):
        indices_by_id.setdefault(task_id_of(item), []).append(index)
    dependents: dict[int, list[int]] = {index: [] for index in range(len(items))}
    indegree = [0] * len(items)
    for index, item in enumerate(items):
        for dep_id in deps_by_id.get(task_id_of(item), ()):
            for upstream_idx in indices_by_id.get(dep_id, ()):
                if upstream_idx != index:
                    dependents[upstream_idx].append(index)
                    indegree[index] += 1
    heap = [index for index, deg in enumerate(indegree) if deg == 0]
    heapq.heapify(heap)
    ordered: list[_T] = []
    visited = [False] * len(items)
    while heap:
        index = heapq.heappop(heap)
        visited[index] = True
        ordered.append(items[index])
        for child_idx in dependents[index]:
            indegree[child_idx] -= 1
            if indegree[child_idx] == 0:
                heapq.heappush(heap, child_idx)
    for index, seen in enumerate(visited):
        if not seen:
            ordered.append(items[index])
    return ordered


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


@dataclass(frozen=True)
class WaveItem:
    """One task of a wave: where it runs, on which brain and git branch, and which attempt it is.

    ``failover_from`` names the slot's configured brain kind when this attempt had to switch away from
    it (because that kind already failed this task); it is ``None`` when the slot's own brain runs.
    """

    task: TaskSpec
    slot: str
    branch: str
    brain_kind: str
    attempt: int
    failover_from: str | None = None


def _refs_clash(first: str, second: str) -> bool:
    """True when two git branch names cannot coexist: equal, or one is a ref "directory" of the other."""
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


class TaskQueue:
    """State machine for one validated task DAG.

    ``pending`` preserves task ids as a mutable queue (ordering for scheduling decisions is always
    derived from the original plan order). ``running`` maps task ids to their current assignment.
    ``completed`` is a set, while ``failed`` and ``blocked`` map task ids to human-readable reasons.
    """

    def upstream(self, task_id: str) -> set[str]:
        """Every task ``task_id`` depends on, directly or through other tasks."""
        seen: set[str] = set()
        stack = list(self._tasks[task_id].depends_on)
        while stack:
            dependency = stack.pop()
            if dependency not in seen:
                seen.add(dependency)
                stack.extend(self._tasks[dependency].depends_on)
        return seen

    def __init__(self, tasks: list[TaskSpec], *, soft_cross_elf: bool = False) -> None:
        problems = validate_task_graph(tasks)
        if problems:
            raise ValueError("invalid task graph: " + "; ".join(problems))
        self._tasks = {task.id: task for task in tasks}
        self._order = [task.id for task in tasks]
        self._soft_cross_elf = soft_cross_elf
        self._topo_order = topological_order(tasks)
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
        # Attempts that were put back by requeue (not failures): they do not count against max_attempts.
        self.reruns: dict[str, int] = {task.id: 0 for task in tasks}
        self.assigned: dict[str, TaskAssignment] = {}
        self.failure_reasons: dict[str, list[str]] = {task.id: [] for task in tasks}
        # Every branch name handed to an attempt (-> task id), and the branch of each completed task.
        self.branch_owners: dict[str, str] = {}
        self.completed_branches: dict[str, str] = {}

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

    def _branch_available(self, name: str, agent: str) -> bool:
        """Whether ``name`` can be given to a new attempt running on slot ``agent``.

        A name is never reused, and never clashes with a completed task's branch. The one clash that is
        allowed is ``<agent>/...`` next to the bare ``<agent>`` branch of a *failed* attempt: preparing the
        slot deletes that stale branch (see ``orchestrator._prepare_slot_for_branch``).
        """
        agent_slug = _branch_component(agent, "agent")
        protected = set(self.completed_branches.values())
        for used in self.branch_owners:
            if used == name:
                return False
            if not _refs_clash(used, name):
                continue
            if used in protected:
                return False
            if not (used == agent_slug and name.startswith(agent_slug + "/")):
                return False
        return True

    def allocate_branch(self, task_id: str, agent: str, attempt: int, *, preferred: str | None = None) -> str:
        """Return a git branch for one attempt that no earlier attempt used and no completed branch blocks.

        The usual name is ``<agent>/<task>`` (``-rN`` for retries, see :func:`next_branch_name`). When a
        completed task already owns the bare ``<agent>`` branch (the legacy one-branch-per-elf first wave),
        ``<agent>/...`` cannot exist next to it in git, so the flat ``<agent>-<task>`` shape is used instead.
        Reading only: :meth:`mark_running` records the name.
        """
        self._require_task(task_id)
        agent_slug = _branch_component(agent, "agent")
        task_slug = _branch_component(task_id, "task")
        suffix = f"-r{attempt}" if attempt > 1 else ""
        shapes = [preferred] if preferred else []
        shapes += [f"{agent_slug}/{task_slug}{suffix}", f"{agent_slug}-{task_slug}{suffix}"]
        for base in shapes:
            for copy in range(1, len(self.branch_owners) + 2):
                name = base if copy == 1 else f"{base}-{copy}"
                if self._branch_available(name, agent):
                    return name
        raise RuntimeError(f"no free branch name for task {task_id!r} on {agent!r}")  # pragma: no cover

    def excluded_brains(self, task_id: str) -> set[str]:
        """Brain kinds that already failed ``task_id`` (empty before its first failure)."""
        self._require_task(task_id)
        assignment = self.assigned.get(task_id)
        return set(assignment.excluded_brains) if assignment else set()

    def mark_running(
        self, task_id: str, *, agent: str, brain_kind: str = DEFAULT_BRAIN, branch: str | None = None
    ) -> None:
        """Move a pending, dependency-ready task to ``running`` and record its assignment.

        Without ``branch`` a fresh name comes from :meth:`allocate_branch`; an explicit branch must not
        have been used by any earlier attempt (reusing one would let a new attempt overwrite old work).
        """
        task = self._require_task(task_id)
        if task_id not in self.pending:
            raise ValueError(f"task {task_id!r} is {self._state(task_id)}, not pending")
        if self._soft_cross_elf:
            incomplete = [
                dep
                for dep in task.depends_on
                if dep not in self.completed
                and not (
                    dep in self.running
                    and self.running[dep].agent != agent
                    and self._tasks[dep].agent != task.agent
                )
            ]
        else:
            incomplete = [dep for dep in task.depends_on if dep not in self.completed]
        if incomplete:
            raise ValueError(f"task {task_id!r} is waiting on incomplete dependencies: {', '.join(incomplete)}")
        attempt = self.attempts[task_id] + 1
        if branch is None:
            branch = self.allocate_branch(task_id, agent, attempt)
        elif branch in self.branch_owners:
            raise ValueError(f"branch {branch!r} was already used by task {self.branch_owners[branch]!r}")

        self.pending.remove(task_id)
        self.attempts[task_id] = attempt
        self.branch_owners[branch] = task_id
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
        assignment = self.running.pop(task_id)
        self.completed.add(task_id)
        self.completed_branches[task_id] = assignment.branch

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

        if retryable and self.attempts[task_id] - self.reruns[task_id] < max_attempts:
            assignment.excluded_brains.add(assignment.brain_kind)
            insert_at = sum(1 for pending_id in self.pending if self._position[pending_id] < self._position[task_id])
            self.pending.insert(insert_at, task_id)
            return True

        self.failed[task_id] = reason
        self._block_downstream(task_id)
        return False

    def requeue(self, task_id: str, reason: str) -> None:
        """Put a running task back in ``pending`` without charging the attempt against its retries.

        Soft handoffs: a task that merged a teammate's branch after its READY, in the same wave as that attempt
        failed, holds commits that must not reach main, through no fault of its own. It runs again, on a fresh
        branch, after the upstream's retry. Its brain is not excluded; ``reason`` is what its next attempt is told.
        """
        self._require_task(task_id)
        if task_id not in self.running:
            raise ValueError(f"task {task_id!r} is {self._state(task_id)}, not running")
        del self.running[task_id]
        self.reruns[task_id] += 1
        self.failure_reasons[task_id].append(str(reason))
        insert_at = sum(1 for pending_id in self.pending if self._position[pending_id] < self._position[task_id])
        self.pending.insert(insert_at, task_id)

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
                # Soft mode reaches this: a same-wave dependent is still running when its upstream fails for good.
                # Blocking it is safer than pretending a task downstream of a permanent failure can finish the DAG.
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

    def assign_wave(
        self,
        slots: list[str],
        slot_brains: dict[str, str],
        available_brains: list[str] | None = None,
        *,
        legacy_branches: bool = False,
    ) -> list[WaveItem]:
        """Start the next wave: ready tasks in plan order, one per free slot, each marked ``running``.

        A task runs on its planned agent's slot when that slot is free, else on the first free slot. It runs
        on that slot's configured brain unless that kind already failed this task; then it fails over to the
        first ``available_brains`` kind that has not (keeping the slot's brain only if every kind failed).
        ``legacy_branches`` keeps the historical one-branch-per-elf name (``elf-N``) for first attempts.
        """
        brains = list(available_brains) if available_brains else list(dict.fromkeys(slot_brains.values()))
        free = list(dict.fromkeys(slots))
        wave: list[WaveItem] = []
        if self._soft_cross_elf:
            chosen_slots: dict[str, str] = {}
            pending_set = set(self.pending)
            candidates = [self._tasks[task_id] for task_id in self._topo_order if task_id in pending_set]
        else:
            chosen_slots = {}
            candidates = self.next_ready(len(free))

        for task in candidates:
            if not free:
                break
            if self._soft_cross_elf:
                if task.agent in free:
                    slot = task.agent
                elif any(dep not in self.completed for dep in task.depends_on):
                    # Needs a spill slot while a planned slot is busy: wait for unfinished dependencies first.
                    continue
                else:
                    slot = free[0]
                if not all(
                    dep in self.completed
                    or (
                        dep in chosen_slots
                        and chosen_slots[dep] != slot
                        and self._tasks[dep].agent != task.agent
                    )
                    for dep in task.depends_on
                ):
                    continue
                chosen_slots[task.id] = slot
            else:
                slot = task.agent if task.agent in free else free[0]
            configured = slot_brains.get(slot, DEFAULT_BRAIN)
            brain = configured
            if configured in self.excluded_brains(task.id):
                brain = self.pick_failover_brain(task.id, brains) or configured
            attempt = self.attempts[task.id] + 1
            preferred = slot if legacy_branches and attempt == 1 else None
            branch = self.allocate_branch(task.id, slot, attempt, preferred=preferred)
            self.mark_running(task.id, agent=slot, brain_kind=brain, branch=branch)
            free.remove(slot)
            wave.append(
                WaveItem(
                    task=task,
                    slot=slot,
                    branch=branch,
                    brain_kind=brain,
                    attempt=attempt,
                    failover_from=configured if brain != configured else None,
                )
            )
        return wave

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


def brain_batches(wave_size: int, max_brains: int) -> int:
    """How many back-to-back brain batches a wave needs when at most ``max_brains`` run at once."""
    if wave_size <= 0:
        return 0
    return math.ceil(wave_size / max(1, int(max_brains)))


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
