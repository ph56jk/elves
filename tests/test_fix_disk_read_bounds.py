"""Regression tests: the laptop never downloads an oversized object that a sandbox planted on the workshop disk.

Every sandbox of a job can write any file under ``jobs/<job_id>/`` (its ``/workshop`` mount), and
``Disk.get_object`` buffers the whole object in memory. Before the fix the orchestrator's live dashboard thread
re-read every chat, board and log object every 3 s, so one ``truncate -s 20G /workshop/chat/9999999999999-x.json``
could exhaust the orchestrator's memory (an OOM kill skips the ``finally`` that deletes the sandboxes).

The fakes below report a 20 GiB object in listings and ``head_object`` and fail the test if it is ever fetched.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from elves import workshop
from elves.bridge import BridgeCore
from elves.live import LiveDashboard
from elves.models import JobMetadata, LogEvent
from elves.pull import MAX_BUNDLE_BYTES, bundle_key, pull_job
from elves.report import collect_report_data
from elves.workshop import (
    ObjectTooLarge,
    append_log_event,
    post_chat,
    read_all_tool_logs,
    read_board,
    read_chat,
    read_job_meta,
    read_latest_logs,
    read_object,
    read_task,
    update_board,
    write_job_meta,
    write_task,
)
from fakes import MemDisk

HUGE = 20 * 1024**3
JOB = "job-1"


class PlantedDisk(MemDisk):
    """A disk where some keys claim to be huge; fetching one of them fails the test."""

    def __init__(self, *, with_head: bool = True) -> None:
        super().__init__()
        self.huge: dict[str, int] = {}
        self.fetched: list[str] = []
        if with_head:
            self.head_object = self._head

    def plant(self, key: str, size: int = HUGE) -> None:
        self.huge[key] = size

    def get_object(self, key):
        self.fetched.append(key)
        if key in self.huge:
            raise AssertionError(f"the laptop downloaded the planted {self.huge[key]}-byte object {key}")
        return super().get_object(key)

    def _head(self, key):
        if key in self.huge:
            return SimpleNamespace(size=self.huge[key])
        if key in self.store:
            return SimpleNamespace(size=len(self.store[key]))
        return None

    def list_objects(self, prefix=None, *, recursive=False, **kwargs):
        listing = super().list_objects(prefix, recursive=recursive, **kwargs)
        planted = [
            SimpleNamespace(key=key, size=size)
            for key, size in self.huge.items()
            if key.startswith(prefix or "") and (recursive or "/" not in key[len(prefix or "") :])
        ]
        objects = sorted([*listing.objects, *planted], key=lambda obj: obj.key)
        return SimpleNamespace(objects=objects, common_prefixes=listing.common_prefixes, is_truncated=False)


def _job(disk: MemDisk) -> None:
    write_task(disk, JOB, "Build a tiny app")
    write_job_meta(disk, JobMetadata(job_id=JOB, task="Build a tiny app", created_at="2026-12-10T00:00:00+00:00"))
    post_chat(disk, JOB, "elf-1", "hello @elf-2")
    update_board(disk, JOB, "elf-1", "working", "server")
    append_log_event(disk, JOB, LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test"}))


def test_chat_board_and_logs_skip_a_planted_huge_object_without_downloading_it():
    disk = PlantedDisk()
    _job(disk)
    disk.plant(f"jobs/{JOB}/chat/9999999999999-elf-2.json")
    disk.plant(f"jobs/{JOB}/board/elf-2.json")
    disk.plant(f"jobs/{JOB}/logs/elf-2.jsonl")

    assert [m.message for m in read_chat(disk, JOB)] == ["hello @elf-2"]
    assert [b.agent for b in read_board(disk, JOB)] == ["elf-1"]
    assert list(read_all_tool_logs(disk, JOB)) == ["elf-1"]
    assert list(read_latest_logs(disk, JOB)) == ["elf-1"]
    assert not any(key in disk.huge for key in disk.fetched)


def test_fixed_keys_are_size_checked_with_head_object_before_the_download():
    disk = PlantedDisk()
    disk.plant(f"jobs/{JOB}/task.md")
    disk.plant(f"jobs/{JOB}/meta.json")
    assert read_task(disk, JOB) == ""
    assert read_job_meta(disk, JOB) is None
    assert disk.fetched == []


def test_live_dashboard_and_report_data_survive_planted_huge_objects():
    disk = PlantedDisk()
    _job(disk)
    for key in ("chat/9999999999999-elf-2.json", "board/elf-2.json", "logs/elf-2.jsonl", "plan.json"):
        disk.plant(f"jobs/{JOB}/{key}")

    data = collect_report_data(disk, JOB)
    assert data.task == "Build a tiny app" and data.plan is None
    live = LiveDashboard(disk, JOB)
    assert live.write_now() is True, live.last_error
    assert "Build a tiny app" in disk.store[f"jobs/{JOB}/result/live.html"].decode("utf-8")
    assert not any(key in disk.huge for key in disk.fetched)


def test_bridge_chat_read_reports_a_planted_huge_message_as_unreadable_without_downloading_it():
    disk = PlantedDisk()
    post_chat(disk, JOB, "elf-1", "real message")
    disk.plant(f"jobs/{JOB}/chat/9999999999999-elf-2.json")
    core = BridgeCore(SimpleNamespace(id="sbx"), disk, job_id=JOB, agent="elf-3")

    out = core.chat_read()
    assert "elf-1: real message" in out
    assert "unreadable message" in out and "limit" in out
    assert not any(key in disk.huge for key in disk.fetched)


def test_bridge_chat_read_tolerates_a_message_that_is_not_an_object():
    disk = MemDisk()
    disk.put_object(f"jobs/{JOB}/chat/1-elf-2.json", "[1, 2, 3]")
    core = BridgeCore(SimpleNamespace(id="sbx"), disk, job_id=JOB, agent="elf-3")
    assert "unreadable message" in core.chat_read()


def test_length_is_checked_after_the_read_when_no_size_is_known(monkeypatch):
    disk = MemDisk()  # no head_object, and the caller passes no listing size
    disk.put_object("k", b"x" * 11)
    with pytest.raises(ObjectTooLarge):
        read_object(disk, "k", 10)
    assert read_object(disk, "k", 11) == b"x" * 11


def test_head_object_none_means_missing_and_skips_the_download():
    disk = PlantedDisk()
    with pytest.raises(FileNotFoundError):
        read_object(disk, "jobs/job-1/nothing.json", 10)
    assert disk.fetched == []


def test_read_chat_keeps_only_the_newest_messages(monkeypatch):
    monkeypatch.setattr(workshop, "MAX_CHAT_MESSAGES", 3)
    disk = MemDisk()
    for i in range(1, 6):
        disk.put_object(
            f"jobs/{JOB}/chat/{i}-elf-1.json",
            json.dumps({"ts_ms": i, "agent": "elf-1", "message": f"m{i}", "mentions": []}),
        )
    assert [m.message for m in read_chat(disk, JOB)] == ["m3", "m4", "m5"]


def test_pull_refuses_an_oversized_bundle_before_downloading_it(tmp_path):
    disk = PlantedDisk()
    disk.plant(bundle_key(JOB), MAX_BUNDLE_BYTES + 1)
    with pytest.raises(ValueError, match="too large"):
        pull_job(disk, JOB, dest=tmp_path / "out")
    assert disk.fetched == []
    assert not (tmp_path / "out").exists()
