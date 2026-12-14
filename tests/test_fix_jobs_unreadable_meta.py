"""Regression tests: one schema-invalid meta.json no longer makes `elves jobs` fail for every job.

Every sandbox of a job can write its meta.json (it is the sandbox's /workshop/meta.json). JSON that parses but is no
JobMetadata, such as ``{"status": 1}`` or ``[1]``, made ``read_job_meta`` raise pydantic's ValidationError, and
``list_jobs`` did not catch it per job: `elves jobs` printed the pydantic dump, listed no job at all and exited 1.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.models import JobMetadata
from elves.workshop import list_jobs, write_job_meta, write_task
from fakes import MemDisk

runner = CliRunner()

GOOD = "20261201-1000Z-good"
BAD = "20261202-1000Z-bad"


def _disk_with_a_garbled_meta(payload) -> MemDisk:
    disk = MemDisk()
    good = JobMetadata(job_id=GOOD, task="good job", created_at="2026-12-01T10:00:00+00:00", status="done")
    write_job_meta(disk, good)
    write_task(disk, BAD, "bad job")
    disk.put_object(f"jobs/{BAD}/meta.json", json.dumps(payload), "application/json")  # written from inside a sandbox
    return disk


@pytest.mark.parametrize(
    "payload",
    [{"status": 1}, [1], "x", {"job_id": BAD, "task": "t", "created_at": "", "team": []}],
    ids=["wrong-field-type", "list", "string", "team-not-a-dict"],
)
def test_a_schema_invalid_meta_json_is_listed_as_unreadable_next_to_the_other_jobs(payload):
    jobs = list_jobs(_disk_with_a_garbled_meta(payload))

    assert [j.job_id for j in jobs] == [GOOD, BAD]
    assert (jobs[1].status, jobs[1].task, jobs[1].mode) == ("unreadable", "bad job", "-")


def test_elves_jobs_still_lists_every_job_when_one_meta_json_is_schema_invalid(monkeypatch):
    disk = _disk_with_a_garbled_meta({"status": 1})
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    result = runner.invoke(cli.app, ["jobs"])

    assert result.exit_code == 0, result.output
    assert GOOD in result.output and BAD in result.output and "unreadable" in result.output
    assert "ValidationError" not in result.output
