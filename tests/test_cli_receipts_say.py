"""Offline CLI tests for ``elves receipts`` on unknown or invalid job ids."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.models import JobMetadata
from elves.receipts import ReceiptsReport
from elves.workshop import post_chat, update_board, write_job_meta, write_task
from tests.fakes import MemDisk


@pytest.fixture
def disk(monkeypatch) -> MemDisk:
    """An in-memory workshop disk behind valid offline settings: no .env file, no network."""
    mem = MemDisk()
    monkeypatch.setattr(
        cli, "load_settings", lambda *_a, **_k: Settings(archil_api_key="key-fakeoffline123", elves_disk_id="dsk-offline")
    )
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _settings: mem)
    return mem


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_receipts_for_a_job_that_is_not_on_the_disk_fails_with_exit_1(disk, extra):
    write_job_meta(disk, JobMetadata(job_id="20261214-0900Z-other", task="t", created_at="now", status="done"))

    res = CliRunner().invoke(cli.app, ["receipts", "20261214-0900Z-missing", *extra])

    assert res.exit_code == 1, res.output
    assert "Job 20261214-0900Z-missing was not found on the workshop disk" in res.output
    assert "elves jobs" in res.output
    assert res.stdout == ""  # no empty table and no all-zero JSON report
    assert "Traceback" not in res.output


@pytest.mark.parametrize("bad_id", ["../20261214-0900Z-escape", "jobs/20261214-0900Z-x", "20261214..x"])
def test_receipts_rejects_an_invalid_job_id_before_opening_the_disk(disk, monkeypatch, bad_id):
    opened: list[object] = []
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: opened.append(settings) or disk)

    res = CliRunner().invoke(cli.app, ["receipts", bad_id])

    assert res.exit_code == 1, res.output
    assert f"Invalid job id {bad_id!r}" in res.output
    assert res.stdout == ""
    assert opened == []


def test_receipts_still_reports_existing_jobs_without_claims_or_without_meta(disk):
    runner = CliRunner()
    quiet = "20261214-0900Z-quiet"
    write_job_meta(disk, JobMetadata(job_id=quiet, task="t", created_at="now", status="done"))

    res = runner.invoke(cli.app, ["receipts", quiet])
    assert res.exit_code == 0, res.output
    assert f"No verifiable claims recorded for job {quiet}." in res.output

    res_json = runner.invoke(cli.app, ["receipts", quiet, "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.stdout) == ReceiptsReport(job_id=quiet, bundle_inspected=False).to_dict()

    legacy = "20261214-0900Z-legacy"  # jobs from older versions have no meta.json
    write_task(disk, legacy, "Build demo")
    update_board(disk, legacy, "elf-1", "done", "done")
    post_chat(disk, legacy, "elf-1", "pushed elf-1/work at abc1234")
    res_legacy = runner.invoke(cli.app, ["receipts", legacy, "--json"])
    assert res_legacy.exit_code == 0, res_legacy.output
    parsed = json.loads(res_legacy.stdout)
    assert parsed["job_id"] == legacy and parsed["counts"]["total"] >= 1
