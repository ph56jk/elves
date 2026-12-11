"""Best-of-N implementation runs in forked sandboxes.

The Archil SDK fork API is ``sandbox.fork(*, name=None, labels=None, wait=True)``. The defaults are
exactly what this module needs: wait for the child to start and keep the source sandbox's labels.
"""

from __future__ import annotations

import math
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .archil_client import redact_secrets, safe_delete_sandbox
from .brain_runner import run_cancel_safe

OUTPUT_TAIL_CHARS = 4000


@dataclass
class Candidate:
    """One implementation attempt.

    ``score`` is higher-is-better. It may be a number or a tuple of comparable values. ``output_tail``
    is the redacted tail of the task and test output combined; the per-command tails are also kept.
    """

    sandbox: Any
    index: int = 0
    forked: bool = False
    task_exit_code: int | None = None
    test_exit_code: int | None = None
    task_output_tail: str = ""
    test_output_tail: str = ""
    output_tail: str = ""
    duration_seconds: float = math.inf
    failed_tests: int | None = None
    error: str | None = None
    score: Any = None

    @property
    def exit_codes(self) -> tuple[int | None, int | None]:
        """``(task, test)`` exit codes; ``None`` means the command never returned."""
        return self.task_exit_code, self.test_exit_code

    @property
    def tests_passed(self) -> bool:
        """A candidate counts as passing only when it neither crashed nor failed the test command."""
        return self.error is None and self.test_exit_code == 0


def _tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    return redact_secrets(text[-limit:])


def _result_output(result: Any) -> str:
    return (getattr(result, "stdout", None) or "") + (getattr(result, "stderr", None) or "")


def count_failed_tests(output: str, exit_code: int | None) -> int:
    """Count failed tests in common test-output formats, with a conservative fallback."""
    if exit_code == 0:
        return 0
    node_summary = re.findall(r"^#\s*fail\s+(\d+)\s*$", output, re.MULTILINE)
    if node_summary:
        return int(node_summary[-1])
    pytest_summary = re.findall(r"(?m)(\d+)\s+failed\b", output)
    if pytest_summary:
        return int(pytest_summary[-1])
    unittest_summary = re.search(r"failures=(\d+)", output)
    if unittest_summary:
        errors = re.search(r"errors=(\d+)", output)
        return int(unittest_summary.group(1)) + (int(errors.group(1)) if errors else 0)
    tap_failures = [line for line in output.splitlines() if line.startswith("not ok")]
    if tap_failures:
        return len(tap_failures)
    explicit = [line for line in output.splitlines() if line.startswith(("FAILED", "FAIL:"))]
    if explicit:
        return len(explicit)
    return sys.maxsize if exit_code is None else 1


def _candidate_failed_tests(candidate: Candidate) -> int:
    if candidate.test_exit_code == 0:
        return 0
    if candidate.failed_tests is not None:
        return candidate.failed_tests
    return sys.maxsize if candidate.test_exit_code is None else 1


def default_score(candidate: Candidate) -> tuple[int, int, int, float]:
    """Default higher-is-better score for a finished candidate.

    Crashing candidates rank below all non-crashing candidates. Among the rest, passing tests beat
    failing tests, then fewer failed tests are better, then a shorter task run time is better. The
    task exit code is recorded for diagnosis but the test result is the source of truth.
    """
    duration = candidate.duration_seconds if candidate.duration_seconds is not None else math.inf
    return (
        1 if candidate.error is None else 0,
        1 if candidate.tests_passed else 0,
        -_candidate_failed_tests(candidate),
        -duration,
    )


def _score_key(value: Any) -> tuple[Any, ...]:
    if isinstance(value, tuple):
        return value
    if isinstance(value, list):
        return tuple(value)
    return (value,)


def pick_best(candidates: Iterable[Candidate]) -> Candidate:
    """Return the highest-scoring candidate, preferring the first candidate on an exact tie.

    This helper is pure: it does not mutate candidates or touch their sandboxes. Candidates with no
    score yet are ranked with :func:`default_score`.
    """
    ordered = list(candidates)
    if not ordered:
        raise ValueError("pick_best needs at least one candidate")
    best = ordered[0]
    best_key = _score_key(best.score if best.score is not None else default_score(best))
    for candidate in ordered[1:]:
        key = _score_key(candidate.score if candidate.score is not None else default_score(candidate))
        if key > best_key:
            best = candidate
            best_key = key
    return best


def _record_error(candidate: Candidate, phase: str, exc: BaseException) -> None:
    message = redact_secrets(f"{phase} crashed: {type(exc).__name__}: {exc}")
    candidate.error = message if candidate.error is None else f"{candidate.error}; {message}"


def _exec(sandbox: Any, command: str, cwd: str | None) -> Any:
    kwargs = {"cwd": cwd} if cwd is not None else {}
    return sandbox.exec(command, **kwargs)


def _resolve_task_commands(
    candidates: list[Candidate], command_for_candidate: str | Callable[[int], str]
) -> list[str | None]:
    """Build all task commands in candidate order before the concurrent sandbox work starts."""
    commands: list[str | None] = []
    for candidate in candidates:
        try:
            command = (
                command_for_candidate if isinstance(command_for_candidate, str) else command_for_candidate(candidate.index)
            )
            if not isinstance(command, str):
                raise TypeError(f"command_for_candidate returned {type(command).__name__}, not str")
        except Exception as exc:
            _record_error(candidate, "task command construction", exc)
            command = None
        commands.append(command)
    return commands


def _run_candidate(
    candidate: Candidate,
    task_command: str | None,
    test_command: str,
    cwd: str | None,
    *,
    cancel_event: threading.Event | None = None,
) -> None:
    """Run one candidate, recording failures on the candidate instead of raising them."""
    try:
        if cancel_event is not None and cancel_event.is_set():
            return
        if task_command is not None:
            started = time.monotonic()
            try:
                result = _exec(candidate.sandbox, task_command, cwd)
                candidate.task_exit_code = getattr(result, "exit_code", None)
                candidate.task_output_tail = _tail(_result_output(result))
            except Exception as exc:
                _record_error(candidate, "task command", exc)
            finally:
                candidate.duration_seconds = time.monotonic() - started

        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            result = _exec(candidate.sandbox, test_command, cwd)
            candidate.test_exit_code = getattr(result, "exit_code", None)
            output = _result_output(result)
            candidate.test_output_tail = _tail(output)
            candidate.failed_tests = count_failed_tests(output, candidate.test_exit_code)
        except Exception as exc:
            candidate.failed_tests = sys.maxsize
            _record_error(candidate, "test command", exc)

        parts = []
        if candidate.task_output_tail:
            parts.append(candidate.task_output_tail)
        if candidate.test_output_tail:
            parts.append(candidate.test_output_tail)
        candidate.output_tail = _tail("\n".join(parts))
    except Exception as exc:  # defensive: one bad candidate must never cancel the others
        _record_error(candidate, "candidate", exc)


def _run_candidates(
    candidates: list[Candidate], task_commands: list[str | None], test_command: str, cwd: str | None
) -> None:
    if len(candidates) == 1:
        _run_candidate(candidates[0], task_commands[0], test_command, cwd)
        return
    cancel_event = threading.Event()
    pairs = list(zip(candidates, task_commands, strict=True))
    run_cancel_safe(
        pairs,
        lambda pair: _run_candidate(pair[0], pair[1], test_command, cwd, cancel_event=cancel_event),
        cancel_event,
        name_fn=lambda pair: f"elves-bestof-{pair[0].index}",
    )


def run_best_of(
    sandbox: Any,
    command_for_candidate: str | Callable[[int], str],
    test_command: str,
    count: int = 2,
    cwd: str = "/work",
    score: Callable[[Candidate], Any] | None = None,
) -> Candidate:
    """Run ``count`` independent candidates and return the best one.

    The original sandbox is candidate 0; ``count - 1`` forks are candidates 1..N. ``command_for_candidate``
    may be a string (the same task command everywhere) or a callable receiving the candidate index. The task
    commands run concurrently, each followed by ``test_command`` in the same sandbox.

    Scores are higher-is-better. Without ``score`` the ordering is implemented by :func:`default_score`. A
    custom scorer receives each finished candidate and replaces the default score; returning ``None`` keeps
    the default for that candidate.

    Every losing fork is stopped and deleted in ``finally``. The original sandbox is never stopped or deleted;
    the winning fork is deliberately left running for its caller to use or clean up. If no winner is returned
    (for example because scoring raises), every fork is treated as a loser.
    """
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer")

    candidates = [Candidate(sandbox=sandbox, index=0, forked=False)]
    forked: list[Any] = []
    winner: Candidate | None = None
    try:
        for index in range(1, count):
            child = sandbox.fork()
            forked.append(child)
            candidates.append(Candidate(sandbox=child, index=index, forked=True))

        task_commands = _resolve_task_commands(candidates, command_for_candidate)
        _run_candidates(candidates, task_commands, test_command, cwd)
        for candidate in candidates:
            if score is None:
                candidate.score = default_score(candidate)
            else:
                custom = score(candidate)
                candidate.score = default_score(candidate) if custom is None else custom
        winner = pick_best(candidates)
        return winner
    finally:
        for child in forked:
            if child is sandbox:
                continue
            if winner is not None and winner.sandbox is child:
                continue
            safe_delete_sandbox(child)


def fork_cost_note(count: int) -> str:
    """A short human note about the extra sandbox cost of best-of-N."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer")
    if count == 1:
        return "best-of 1 uses no extra forks."
    extra = count - 1
    noun = "fork" if extra == 1 else "forks"
    return f"best-of {count} uses {extra} extra {noun}, about {count}x sandbox cost while they run."
