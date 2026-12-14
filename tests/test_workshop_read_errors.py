"""Workshop readers must not turn a disk read failure into silently missing claims or state."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from elves.workshop import read_board, read_chat, read_job_meta, read_plan, read_result, update_board
from elves.workshop import post_chat, write_job_meta
from elves.models import JobMetadata

from fakes import MemDisk

JOB = "job-read-errors"


class UnreliableDisk(MemDisk):
    """A disk whose object download fails with the configured exception."""

    def __init__(self, failing: dict[str, BaseException]) -> None:
        super().__init__()
        self.failing = failing

    def get_object(self, key):
        if key in self.failing:
            raise self.failing[key]
        return super().get_object(key)


def test_read_chat_propagates_a_download_failure_instead_of_dropping_the_message():
    key = f"jobs/{JOB}/chat/1-elf-1.json"
    disk = UnreliableDisk({key: ConnectionError("temporary object-store failure")})
    disk.put_object(key, json.dumps({"ts_ms": 1, "agent": "elf-1", "message": "false claim", "mentions": []}))

    with pytest.raises(ConnectionError, match="temporary object-store failure"):
        read_chat(disk, JOB)


def test_read_board_propagates_a_download_failure_instead_of_dropping_the_entry():
    disk = MemDisk()
    update_board(disk, JOB, "elf-1", "done", "api ready")
    key = f"jobs/{JOB}/board/elf-1.json"
    failing = UnreliableDisk({key: ConnectionError("temporary object-store failure")})
    failing.store = disk.store

    with pytest.raises(ConnectionError, match="temporary object-store failure"):
        read_board(failing, JOB)


@pytest.mark.parametrize(
    ("reader", "key"),
    [
        (read_job_meta, f"jobs/{JOB}/meta.json"),
        (read_plan, f"jobs/{JOB}/plan.json"),
        (read_result, f"jobs/{JOB}/result/summary.json"),
    ],
)
def test_fixed_json_reads_propagate_download_failures(reader, key):
    disk = UnreliableDisk({key: ConnectionError("temporary object-store failure")})
    disk.put_object(key, "{}")

    with pytest.raises(ConnectionError, match="temporary object-store failure"):
        reader(disk, JOB)


def test_missing_and_malformed_objects_are_still_skipped_not_fatal():
    class PhantomListingDisk(MemDisk):
        def list_objects(self, prefix=None, *, recursive=False, **kwargs):
            listing = super().list_objects(prefix, recursive=recursive, **kwargs)
            if prefix == f"jobs/{JOB}/chat/":
                objects = [
                    *listing.objects,
                    SimpleNamespace(key=f"jobs/{JOB}/chat/2-elf-2.json", size=20),  # listed, then gone
                ]
                listing = SimpleNamespace(objects=objects, common_prefixes=listing.common_prefixes)
            return listing

    disk = PhantomListingDisk()
    post_chat(disk, JOB, "elf-1", "real claim")
    disk.put_object(f"jobs/{JOB}/chat/3-elf-3.json", b"not json")
    update_board(disk, JOB, "elf-1", "done", "real work")
    disk.put_object(f"jobs/{JOB}/board/elf-2.json", b"not json")

    assert [m.message for m in read_chat(disk, JOB)] == ["real claim"]
    assert [b.agent for b in read_board(disk, JOB)] == ["elf-1"]


def test_schema_invalid_metadata_remains_unreadable_not_a_crash():
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id=JOB, task="good", created_at="now"))
    disk.put_object(f"jobs/{JOB}/meta.json", b"not json")

    assert read_job_meta(disk, JOB) is None


@pytest.mark.parametrize(
    "payload",
    [
        b"1" * 5000,  # Python's integer digit limit raises ValueError, not JSONDecodeError
        ("[" * 10000 + "0" + "]" * 10000).encode(),  # nesting depth raises RecursionError
    ],
)
def test_parser_limits_in_planted_json_remain_unreadable_not_a_crash(payload):
    disk = MemDisk()
    disk.put_object(f"jobs/{JOB}/meta.json", payload)

    assert read_job_meta(disk, JOB) is None
