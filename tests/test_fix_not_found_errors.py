"""Regression tests: a job, git bundle or destination that is missing or already there is not a network error.

`elves disk <mistyped id>` raises FileNotFoundError("No objects found on the workshop disk for job ..."), and
errors.format_friendly_error sent every OSError except PermissionError and IsADirectoryError to the network
branch, so the user read "Network or operating-system error: ... Hint: Check your network connection". `elves pull`
(no bundle, or a non-empty destination) and `elves watch --replay <unknown id>` were mislabelled the same way.
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.errors import format_friendly_error
from elves.workshop import write_task
from fakes import MemDisk

runner = CliRunner()

JOB = "20261214-1000Z-build-a-tiny-app"
TYPO = "20261214-1000Z-build-a-tiny-ap"  # one letter missing
NETWORK_WORDING = ("Network or operating-system error", "Check your network connection")


@pytest.fixture
def offline_disk(monkeypatch):
    disk = MemDisk()
    write_task(disk, JOB, "build a tiny app")  # the job exists, but never reached the merge step (no bundle)
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    return disk


def _failed_output(result) -> str:
    assert result.exit_code == 1, result.output
    out = " ".join(result.output.split())  # one line, however the console wrapped it
    for phrase in NETWORK_WORDING:
        assert phrase not in out
    return out


def test_disk_with_a_mistyped_job_id_says_so_and_points_to_elves_jobs(offline_disk):
    out = _failed_output(runner.invoke(cli.app, ["disk", TYPO]))

    assert f"Could not inspect workshop disk: No objects found on the workshop disk for job {TYPO}" in out
    assert "`elves jobs`" in out


def test_pull_of_a_job_without_a_git_bundle_says_so(offline_disk, tmp_path):
    out = _failed_output(runner.invoke(cli.app, ["pull", JOB, str(tmp_path / "dest")]))

    assert f"Could not pull the job repository: No git bundle found for job {JOB}" in out


def test_pull_into_a_non_empty_destination_says_so(offline_disk, tmp_path):
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("keep me", encoding="utf-8")

    out = _failed_output(runner.invoke(cli.app, ["pull", JOB, str(occupied)]))

    assert "already exists and is not an empty directory." in out


def test_watch_replay_of_an_unknown_job_says_so(offline_disk):
    out = _failed_output(runner.invoke(cli.app, ["watch", TYPO, "--replay"]))

    assert f"Job '{TYPO}' not found on the workshop disk." in out


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError("No objects found on the workshop disk for job x (jobs/x/)."),
        FileExistsError("Destination /tmp/x already exists and is not an empty directory."),
        FileNotFoundError(2, "No such file or directory", "input.txt"),
    ],
    ids=["elves-not-found", "elves-already-exists", "os-not-found"],
)
def test_not_found_and_already_exists_errors_keep_their_message_without_a_network_hint(exc):
    assert format_friendly_error(exc) == (str(exc), None)
