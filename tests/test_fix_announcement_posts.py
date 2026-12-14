"""Regression tests: a failed announcement never fails a job (the same class as tests/test_fix_showtime_posts.py).

run_job posted "Plan ready ...", its board entries and "Merged ... Tests PASSED." with no guard. When one of those
disk writes failed (a transient connection reset), the job became "failed" (exit 1) and every sandbox was deleted:
after Santa's planning call, or after the merges were pushed and the tests passed, so the app never started and QA
never ran. The orchestrator never reads these back; the elves get their task in their prompt.

Offline: the real ``run_job`` on ``FakeArchil`` (``E2EHarness``).
"""

from __future__ import annotations

import pytest

from elves import orchestrator
from fakes import E2EHarness

RESET = ConnectionError("archil: disk put failed (connection reset)")


def _fail_chat_starting(prefix: str):
    def install(monkeypatch):
        real = orchestrator.post_chat

        def flaky(disk, job_id, agent, message):
            if agent == "santa" and message.startswith(prefix):
                raise RESET
            return real(disk, job_id, agent, message)

        monkeypatch.setattr(orchestrator, "post_chat", flaky)

    return install


def _fail_plan_board(monkeypatch):
    for name in ("update_board", "_update_board"):
        real = getattr(orchestrator, name)

        def flaky(disk, job_id, agent, status, *args, _real=real, **kwargs):
            if status in ("queued", "working") or (agent == "santa" and status == "planning" and args[:1] == ("plan written",)):
                raise RESET
            return _real(disk, job_id, agent, status, *args, **kwargs)

        monkeypatch.setattr(orchestrator, name, flaky)


@pytest.mark.parametrize(
    "fail",
    [_fail_chat_starting("Merged "), _fail_chat_starting("Plan ready: "), _fail_plan_board],
    ids=["merged-chat", "plan-chat", "plan-board"],
)
def test_a_failed_announcement_keeps_the_job_running_to_the_end(monkeypatch, fail):
    h = E2EHarness(monkeypatch)
    fail(monkeypatch)
    h.run()
    summary = h.assert_clean_exit("done", report=False)  # before the fix: failed with the ConnectionError
    assert summary["tests_passed"] is True and summary["merged_branches"]
    assert summary["qa_rounds"]  # the app started and QA ran
