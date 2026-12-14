"""Regression test: a failed disk write of the QA elf's chat message keeps a finished, live job done.

_run_qa_loop guards the QA run and the Santa repair, but not the post_chat between them. When that disk write failed
(after the SDK's own retries), the error reached run_job's ``except Exception``: the job became "failed" (exit 1)
with the app already live, and Santa, with the --keep-alive app and dashboard, was deleted.

Offline: the real ``run_job`` on ``FakeArchil`` (``E2EHarness``).
"""

from __future__ import annotations

import httpx

from fakes import E2EHarness


def _qa_chat_message(e) -> bool:
    return "/chat/" in e.key and e.key.endswith("-qa-elf.json")


def test_a_failed_qa_chat_post_keeps_the_finished_job_and_its_app(monkeypatch):
    h = E2EHarness(monkeypatch)
    # What Disk.put_object raises once its own retries are used up: the first QA report never reaches the chat.
    h.world.on("put", httpx.ConnectError("[Errno 11001] getaddrinfo failed"), when=_qa_chat_message)
    h.run(keep_alive_minutes=5)
    assert h.world.fired, "the QA chat message was never written"
    summary = h.assert_clean_exit("done", keep_alive_minutes=5)  # before the fix: failed, Santa and the app deleted
    assert [q["status"] for q in summary["qa_rounds"]] == ["failed", "passed"]  # the round is still recorded
    assert summary["qa_rounds"][0]["findings"][0]["repaired"] is True  # and the repair still ran
    assert h.world.urlopen(h.result.app_url + "/health").status == 200
