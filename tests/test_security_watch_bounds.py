"""The watch/report disk readers must keep hostile shared-disk objects bounded and non-fatal."""

from __future__ import annotations

import json

import elves.watch as watch
from elves.watch import WatchReader
from elves.workshop import read_chat

from fakes import MemDisk

JOB = "job-watch-bounds"


def test_watch_reader_enforces_the_chat_message_size_cap(monkeypatch):
    monkeypatch.setattr(watch, "MAX_MESSAGE_BYTES", 80, raising=False)
    disk = MemDisk()
    disk.put_object(
        f"jobs/{JOB}/chat/1-elf-1.json",
        json.dumps({"ts_ms": 1, "agent": "elf-1", "message": "x" * 200, "mentions": []}),
        "application/json",
    )

    snapshot = WatchReader(disk, JOB).fetch()

    assert snapshot["chat"] == []


def test_watch_reader_enforces_the_tool_log_size_cap(monkeypatch):
    monkeypatch.setattr(watch, "MAX_LOG_BYTES", 120, raising=False)
    disk = MemDisk()
    event = {"ts_ms": 1, "agent": "elf-1", "tool": "bash", "args": {"command": "x" * 200}}
    disk.put_object(f"jobs/{JOB}/logs/elf-1.jsonl", json.dumps(event) + "\n", "application/jsonl")

    snapshot = WatchReader(disk, JOB).fetch()

    assert snapshot["logs"] == {}
    assert snapshot["tool_counts"] == {}


def test_chat_readers_ignore_timestamp_keys_too_large_to_parse():
    disk = MemDisk()
    key = f"jobs/{JOB}/chat/{'9' * 5000}-elf-1.json"
    disk.put_object(
        key,
        json.dumps({"ts_ms": 1, "agent": "elf-1", "message": "hello", "mentions": []}),
        "application/json",
    )

    assert read_chat(disk, JOB) == []
    assert WatchReader(disk, JOB).fetch()["chat"] == []
