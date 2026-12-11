"""Offline tests for best-of-N forked implementation runs."""

import pytest

from elves.best_of import Candidate, count_failed_tests, fork_cost_note, pick_best, run_best_of

from fakes import FakeResult, FakeSandbox


class ForkingSandbox(FakeSandbox):
    """A fake sandbox with scriptable fork, task and test results."""

    def __init__(
        self,
        *,
        task_result=None,
        test_result=None,
        task_error=None,
        test_error=None,
        fork_children=(),
        fork_error_on=None,
    ) -> None:
        super().__init__()
        self.task_result = task_result if task_result is not None else FakeResult(stdout="task ok\n")
        self.test_result = test_result if test_result is not None else FakeResult(stdout="tests ok\n")
        self.task_error = task_error
        self.test_error = test_error
        self.fork_children = list(fork_children)
        self.fork_error_on = fork_error_on
        self.fork_calls = 0
        self.exec_kwargs = []

    def fork(self):
        self.fork_calls += 1
        if self.fork_error_on == self.fork_calls:
            raise RuntimeError(f"fork {self.fork_calls} failed")
        if not self.fork_children:
            raise AssertionError("unexpected fork")
        return self.fork_children.pop(0)

    def exec(self, command, **kwargs):
        self.commands.append(command)
        self.exec_kwargs.append(kwargs)
        if len(self.commands) == 1:
            if self.task_error:
                raise self.task_error
            return self.task_result
        if self.test_error:
            raise self.test_error
        return self.test_result


def candidate(index, *, test_exit_code=0, failed_tests=0, duration=1.0, error=None, score=None):
    return Candidate(
        sandbox=object(),
        index=index,
        test_exit_code=test_exit_code,
        failed_tests=failed_tests,
        duration_seconds=duration,
        error=error,
        score=score,
    )


def test_pick_best_passing_tests_beat_failing_even_when_slower():
    failing_fast = candidate(0, test_exit_code=1, failed_tests=0, duration=0.01)
    passing_slow = candidate(1, test_exit_code=0, failed_tests=0, duration=99.0)
    assert pick_best([failing_fast, passing_slow]) is passing_slow


def test_pick_best_fewer_failed_tests_beat_more_failed_tests():
    more_failures = candidate(0, test_exit_code=1, failed_tests=4, duration=0.01)
    fewer_failures = candidate(1, test_exit_code=1, failed_tests=1, duration=99.0)
    assert pick_best([more_failures, fewer_failures]) is fewer_failures


def test_pick_best_shorter_run_time_wins_after_test_results_are_equal():
    slow = candidate(0, test_exit_code=0, failed_tests=0, duration=10.0)
    fast = candidate(1, test_exit_code=0, failed_tests=0, duration=2.0)
    assert pick_best([slow, fast]) is fast


def test_pick_best_prefers_the_first_candidate_on_an_exact_tie():
    first = candidate(0, test_exit_code=0, failed_tests=0, duration=1.0)
    second = candidate(1, test_exit_code=0, failed_tests=0, duration=1.0)
    assert pick_best([first, second]) is first


def test_pick_best_uses_higher_is_better_custom_scores():
    low = candidate(0, score=2.0)
    high = candidate(1, score=10.0)
    assert pick_best([low, high]) is high
    with pytest.raises(ValueError, match="at least one"):
        pick_best([])


def test_count_failed_tests_understands_common_formats_and_fallbacks():
    assert count_failed_tests("ok 1 - fine", 0) == 0
    assert count_failed_tests("# tests 3\n# pass 1\n# fail 2\n", 1) == 2
    assert count_failed_tests("not ok 1 - a\nnot ok 2 - b\n", 1) == 2
    assert count_failed_tests("===== 3 failed, 1 passed in 0.2s =====", 1) == 3
    assert count_failed_tests("FAILED (failures=1, errors=1)", 1) == 2
    assert count_failed_tests("completely unfamiliar failure", 1) == 1


def test_run_best_of_forks_runs_scores_and_deletes_only_losing_forks():
    root = ForkingSandbox(
        task_result=FakeResult(stdout="root implemented\n"),
        test_result=FakeResult(exit_code=1, stdout="not ok 1 - root is broken\n"),
        fork_children=[],
    )
    middle = ForkingSandbox(
        task_result=FakeResult(stdout="middle implemented\n"),
        test_result=FakeResult(stdout="ok 1 - all good\n"),
    )
    last = ForkingSandbox(
        task_result=FakeResult(stdout="last implemented\n"),
        test_result=FakeResult(exit_code=1, stdout="not ok 1 - one\nnot ok 2 - two\n"),
    )
    root.fork_children = [middle, last]
    requested = []

    def command(index):
        requested.append(index)
        return f"python implement.py --seed {index}"

    winner = run_best_of(root, command, "node --test", count=3, cwd="/app")

    assert winner.sandbox is middle and winner.index == 1 and winner.forked is True
    assert winner.exit_codes == (0, 0) and winner.tests_passed is True and winner.failed_tests == 0
    assert "middle implemented" in winner.output_tail and "all good" in winner.output_tail
    assert root.fork_calls == 2 and sorted(requested) == [0, 1, 2]
    assert root.commands == ["python implement.py --seed 0", "node --test"]
    assert middle.commands == ["python implement.py --seed 1", "node --test"]
    assert last.commands == ["python implement.py --seed 2", "node --test"]
    assert all(kwargs == {"cwd": "/app"} for box in (root, middle, last) for kwargs in box.exec_kwargs)
    assert not middle.stopped and not middle.deleted  # the winning fork stays alive for its caller
    assert last.stopped and last.deleted  # losing forks always go away
    assert not root.stopped and not root.deleted  # the original is never cleaned up here
    assert isinstance(winner.score, tuple) and len(winner.score) == 4


def test_run_best_of_accepts_one_plain_command_and_count_one_never_forks():
    root = ForkingSandbox()
    winner = run_best_of(root, "python implement.py", "pytest", count=1)
    assert winner.sandbox is root and winner.index == 0 and winner.forked is False
    assert root.commands == ["python implement.py", "pytest"]
    assert root.fork_calls == 0 and not root.stopped and not root.deleted


def test_one_crashing_candidate_does_not_crash_the_whole_best_of_run():
    root = ForkingSandbox(task_error=RuntimeError("task exploded"))
    child = ForkingSandbox(test_result=FakeResult(stdout="ok 1 - child passed\n"))
    root.fork_children = [child]

    winner = run_best_of(root, "implement", "test", count=2)

    assert winner.sandbox is child
    assert root.commands == ["implement", "test"]  # the test command is still attempted
    assert not root.stopped and not root.deleted
    assert not child.stopped and not child.deleted


def test_crash_details_are_kept_on_the_candidate_when_scorer_inspects_them():
    root = ForkingSandbox(
        task_error=RuntimeError("task exploded"),
        test_result=FakeResult(exit_code=1, stdout="not ok 1 - root tests failed\n"),
    )
    child = ForkingSandbox()
    root.fork_children = [child]
    seen = {}

    def inspect_score(c):
        seen[c.index] = c
        return None  # keep the default score

    winner = run_best_of(root, "implement", "test", count=2, score=inspect_score)

    assert winner.sandbox is child
    assert "task command crashed: RuntimeError: task exploded" in seen[0].error
    assert seen[0].failed_tests == 1


def test_losing_forks_are_deleted_even_when_scoring_raises():
    child1, child2 = ForkingSandbox(), ForkingSandbox()
    root = ForkingSandbox(fork_children=[child1, child2])

    def broken_score(_):
        raise RuntimeError("scoring exploded")

    with pytest.raises(RuntimeError, match="scoring exploded"):
        run_best_of(root, "implement", "test", count=3, score=broken_score)

    assert child1.stopped and child1.deleted and child2.stopped and child2.deleted
    assert not root.stopped and not root.deleted


def test_forks_created_before_a_later_fork_failure_are_deleted():
    child1 = ForkingSandbox()
    root = ForkingSandbox(fork_children=[child1], fork_error_on=2)

    with pytest.raises(RuntimeError, match="fork 2 failed"):
        run_best_of(root, "implement", "test", count=3)

    assert child1.stopped and child1.deleted
    assert not root.stopped and not root.deleted


def test_when_the_original_wins_every_forked_sandbox_is_deleted():
    root = ForkingSandbox()
    child = ForkingSandbox()
    root.fork_children = [child]

    winner = run_best_of(root, "implement", "test", count=2, score=lambda c: 1.0 if c.index == 0 else 0.0)

    assert winner.sandbox is root
    assert child.stopped and child.deleted
    assert not root.stopped and not root.deleted


def test_custom_score_replaces_the_default_ordering():
    root = ForkingSandbox(test_result=FakeResult(exit_code=1, stdout="not ok 1 - root\n"))
    child = ForkingSandbox(test_result=FakeResult(exit_code=1, stdout="not ok 1 - child\n"))
    root.fork_children = [child]

    winner = run_best_of(root, "implement", "test", count=2, score=lambda c: float(c.index))

    assert winner.sandbox is child
    assert winner.score == 1.0
    assert not child.deleted and not root.deleted


def test_output_tail_is_the_redacted_end_of_long_output():
    secret = "key-ABCDEFGH12345"
    long_output = "START" + ("x" * 4100) + " " + secret
    root = ForkingSandbox(
        task_result=FakeResult(stdout=long_output),
        test_result=FakeResult(stdout=""),
    )
    winner = run_best_of(root, "implement", "test", count=1)
    assert len(winner.output_tail) <= 4000
    assert winner.output_tail.endswith("[REDACTED]")
    assert secret not in winner.output_tail
    assert not winner.output_tail.startswith("START")


def test_invalid_count_is_rejected_before_any_fork():
    root = ForkingSandbox()
    for count in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="positive integer"):
            run_best_of(root, "implement", "test", count=count)
        with pytest.raises(ValueError, match="positive integer"):
            fork_cost_note(count)
    assert root.fork_calls == 0 and not root.deleted


def test_fork_cost_note_is_short_and_human():
    assert fork_cost_note(1) == "best-of 1 uses no extra forks."
    assert fork_cost_note(2) == "best-of 2 uses 1 extra fork, about 2x sandbox cost while they run."
    assert fork_cost_note(4) == "best-of 4 uses 3 extra forks, about 4x sandbox cost while they run."


def test_record_error_redacts_secrets_from_exceptions():
    ant_secret = "sk-ant-api03-secret-token-value"
    archil_secret = "key-archil-secret-token-value"
    root = ForkingSandbox(task_error=RuntimeError(f"failed with {ant_secret} and {archil_secret}"))
    winner = run_best_of(root, "implement", "test", count=1)
    assert winner.error is not None
    assert ant_secret not in winner.error
    assert archil_secret not in winner.error
    assert winner.error.count("[REDACTED]") == 2


def test_run_best_of_ctrl_c_drains_all_candidates_before_deleting_forks():
    import _thread
    import threading
    import time

    child_entered = threading.Event()
    exec_after_delete: list[str] = []

    class SlowChild(FakeSandbox):
        def exec(self, command, **kwargs):
            if not child_entered.is_set():
                child_entered.set()
                _thread.interrupt_main()
                time.sleep(0.15)
            if self.deleted:
                exec_after_delete.append(command)
            return FakeResult(stdout="ok\n")

    class WaitRoot(ForkingSandbox):
        def exec(self, command, **kwargs):
            if not self.commands:
                self.commands.append(command)
                child_entered.wait(timeout=2.0)
                time.sleep(0.15)
            return FakeResult(stdout="root ok\n")

    child = SlowChild()
    root = WaitRoot(fork_children=[child])
    with pytest.raises(KeyboardInterrupt):
        run_best_of(root, "implement", "test", count=2)

    assert child_entered.is_set()
    assert exec_after_delete == []
    assert child.deleted and not root.deleted
    assert not any(t.name.startswith("elves-bestof-") and t.is_alive() for t in threading.enumerate())
