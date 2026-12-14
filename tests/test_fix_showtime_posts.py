"""Regression tests: a failed "app is live" chat post or board update keeps a finished, live job done.

In SHOWTIME, run_job announced the verified app with post_chat("The app is live ...") and update_board("done") with no
guard. When one of those disk writes failed, the job became "failed" (exit 1) with the app already live, QA never ran,
and Santa, with the --keep-alive app and dashboard, was deleted.

Offline: the real ``run_job`` on ``FakeArchil`` (``E2EHarness``).
"""

from __future__ import annotations

import pytest

from elves import orchestrator
from fakes import E2EHarness


def _fail_post_chat(monkeypatch):
    real = orchestrator.post_chat

    def flaky(disk, job_id, agent, message):
        if message.startswith("The app is live"):
            raise ConnectionError("archil: disk put failed (connection reset)")
        return real(disk, job_id, agent, message)

    monkeypatch.setattr(orchestrator, "post_chat", flaky)


def _fail_board_done(monkeypatch):
    real = orchestrator.update_board

    def flaky(disk, job_id, agent, status, *args, **kwargs):
        if agent == "santa" and status == "done":
            raise ConnectionError("archil: disk put failed (connection reset)")
        return real(disk, job_id, agent, status, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "update_board", flaky)


@pytest.mark.parametrize("fail", [_fail_post_chat, _fail_board_done], ids=["chat", "board"])
def test_a_failed_app_is_live_announcement_keeps_the_finished_job_and_its_app(monkeypatch, fail):
    h = E2EHarness(monkeypatch)
    fail(monkeypatch)
    h.run(keep_alive_minutes=5)
    summary = h.assert_clean_exit("done", keep_alive_minutes=5)  # before the fix: failed, Santa and the app deleted
    assert summary["qa_rounds"]  # QA still ran
    assert h.world.urlopen(h.result.app_url + "/health").status == 200
