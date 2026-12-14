"""Regression tests: one failed chat download no longer loses an @mention for good.

``_chat_rows`` marked every listed chat key as seen before downloading it. When that GET failed (a 503 burst or a read
timeout outlasting the SDK's own quick retries), the row became "(unreadable message)" with no mention, the wait cursor
moved past it, and every later ``chat_read(wait_seconds=..., mentions_only=True)``, the way elves wait for a teammate,
skipped the key although the message was on the disk. A key whose download failed is now read again on the next
polls, whatever the cursor says by then; only a key that keeps failing is given up and reported once, as before.
"""

from __future__ import annotations

import json

import pytest
from archil.errors import ArchilS3Error

import elves.bridge as bridge_mod
from elves.bridge import BridgeCore

from fakes import FakeSandbox, MemDisk


class FlakyChatDisk(MemDisk):
    """MemDisk whose chat GETs first raise the queued errors (what the Archil SDK raises once its retries are spent)."""

    def __init__(self) -> None:
        super().__init__()
        self.failures: list[BaseException] = []
        self.gets: list[str] = []

    def get_object(self, key):
        if "/chat/" in key:
            self.gets.append(key)
            if self.failures:
                raise self.failures.pop(0)
        return super().get_object(key)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A monotonic clock that only sleeping advances, so 60 s waits run instantly."""
    now = [1000.0]
    monkeypatch.setattr(bridge_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(bridge_mod.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


def s3_503() -> ArchilS3Error:
    return ArchilS3Error(operation="GetObject", status_code=503, status_text="Service Unavailable")


def elves(disk):
    return [BridgeCore(FakeSandbox(), disk, job_id="j", agent=agent) for agent in ("elf-1", "elf-2")]


def post(disk, ts: int, message: str) -> None:
    payload = {"ts_ms": ts, "agent": "elf-1", "message": message, "mentions": ["elf-2"]}
    disk.put_object(f"jobs/j/chat/{ts}-elf-1.json", json.dumps(payload))


def test_a_wait_for_mentions_delivers_a_message_whose_first_download_failed():
    disk = FlakyChatDisk()
    elf1, elf2 = elves(disk)
    elf1.chat_say("@elf-2 lib/store.js pushed, createStore() ready")
    disk.failures = [s3_503()]  # the GET right after the listing fails once; the disk is fine afterwards

    got = elf2.chat_read(wait_seconds=60, mentions_only=True)

    assert "createStore() ready" in got  # was "No new messages after waiting 60s." on this and every later wait
    assert elf2.chat_read(wait_seconds=1, mentions_only=True) == "No new messages after waiting 1s."


def test_a_wait_delivers_the_content_instead_of_unreadable_message():
    disk = FlakyChatDisk()
    elf1, elf2 = elves(disk)
    elf1.chat_say("@elf-2 createStore() ready")
    disk.failures = [s3_503()]

    got = elf2.chat_read(wait_seconds=60)

    assert "createStore() ready" in got and "unreadable" not in got


def test_a_failed_message_older_than_the_cursor_is_delivered_by_the_next_wait():
    disk = FlakyChatDisk()
    _, elf2 = elves(disk)
    post(disk, 1_000, "@elf-2 first")
    post(disk, 60_000, "@elf-2 second")  # far past the late-arrival window of "first"
    disk.failures = [s3_503()]  # "first" fails; "second" moves the cursor past it

    got = elf2.chat_read(wait_seconds=60, mentions_only=True)
    assert "second" in got and "first" not in got

    assert "first" in elf2.chat_read(wait_seconds=60, mentions_only=True)
    assert elf2.chat_read(wait_seconds=1, mentions_only=True) == "No new messages after waiting 1s."


def test_a_message_that_never_downloads_is_given_up_and_reported_once():
    disk = FlakyChatDisk()
    elf1, elf2 = elves(disk)
    elf1.chat_say("@elf-2 ready")
    disk.failures = [s3_503() for _ in range(100)]

    assert "unreadable message" in elf2.chat_read(wait_seconds=60)
    assert elf2.chat_read(wait_seconds=60) == "No new messages after waiting 60s."
    assert len(disk.gets) == bridge_mod.MAX_CHAT_READ_TRIES  # a few polls, then no more downloads


def test_a_malformed_message_is_still_reported_once_without_retries():
    disk = FlakyChatDisk()
    _, elf2 = elves(disk)
    disk.put_object("jobs/j/chat/1-elf-3.json", "[1, 2, 3]")

    assert "unreadable message" in elf2.chat_read(wait_seconds=60)
    assert elf2.chat_read(wait_seconds=1) == "No new messages after waiting 1s."
    assert len(disk.gets) == 1


def test_a_plain_read_still_reports_a_message_it_read_before_that_now_fails():
    disk = FlakyChatDisk()
    elf1, elf2 = elves(disk)
    elf1.chat_say("@elf-2 ready")
    assert "ready" in elf2.chat_read()
    disk.failures = [s3_503()]

    assert "unreadable message" in elf2.chat_read()  # re-reading the history: shown, not silently skipped
    assert "ready" in elf2.chat_read()
