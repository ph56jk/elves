"""Regression tests: ``elves cleanup`` must not report a sandbox that someone else deleted as a failed delete.

``cleanup_sandboxes`` listed the sandboxes once and trusted each delete's answer. A sandbox deleted between that
listing and its own delete (by the Ctrl+C'd run's final cleanup, or its TTL) failed with 404 or 409, and the command
printed "Could not delete 1 sandbox(es)" and exited 1 although Archil listed nothing left. Failures are now checked
against a fresh listing.
"""

from __future__ import annotations

from types import SimpleNamespace

import archil
import pytest
from typer.testing import CliRunner

from fakes import FakeArchil
import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda _s: None)


def test_cleanup_does_not_report_a_sandbox_the_run_deleted_meanwhile(monkeypatch):
    world = FakeArchil(fork=False)
    for agent in ("elf-1", "elf-2", "santa"):
        world._register(
            name=f"elves-job-1-{agent}",
            labels={"app": "elves", "job": "job-1", "agent": agent, "run": "r1"},
            mounts=[("/workshop", "jobs/job-1")],
            kwargs={},
        )
    elf2 = world.by_agent("elf-2")[0]
    # the Ctrl+C'd run's own final cleanup deletes elf-2 right after `elves cleanup --job` listed it
    world.on("delete", lambda ev: elf2.delete(), when=lambda ev: ev.box.agent == "elf-1")
    monkeypatch.setattr(
        cli, "_checked_settings", lambda env_file: Settings(archil_api_key="key-fakeoffline123", elves_disk_id="d")
    )
    monkeypatch.setattr(archil_client, "create_client", lambda settings: world)

    result = CliRunner().invoke(cli.app, ["cleanup", "--job", "job-1"])

    assert world.sandboxes.list(labels={"app": "elves", "job": "job-1"}) == []
    assert "Could not delete" not in result.output, result.output
    assert result.exit_code == 0, result.output
    assert "Deleted 2 sandbox(es)." in result.output


class _SdkBox:
    """Shaped like ``archil.Sandbox``: ``labels`` and ``status``; its errors are ``ArchilApiError``."""

    def __init__(self, account, sid: str, agent: str) -> None:
        self.account, self.id, self.status = account, sid, "running"
        self.labels = {"app": "elves", "job": "job-1", "agent": agent}

    def stop(self):
        if self.id in self.account.gone:
            raise self.account.gone_error

    def delete(self):
        if self.id in self.account.gone:
            raise self.account.gone_error
        self.account.gone.add(self.id)
        if self.labels["agent"] == "elf-1":
            self.account.gone.add("sbx-2")  # someone else deletes elf-2 at this moment


class _SdkAccount:
    def __init__(self, gone_error: Exception, gone_listed_as: str | None) -> None:
        self.gone: set[str] = set()
        self.gone_error, self.gone_listed_as = gone_error, gone_listed_as
        self.boxes = [_SdkBox(self, "sbx-1", "elf-1"), _SdkBox(self, "sbx-2", "elf-2"), _SdkBox(self, "sbx-3", "santa")]
        self.sandboxes = SimpleNamespace(list=self._list)

    def _list(self, labels=None):
        listed = []
        for box in self.boxes:
            if box.id not in self.gone:
                listed.append(box)
            elif self.gone_listed_as:  # still listed for a while, with a status on its way out
                listed.append(SimpleNamespace(id=box.id, labels=box.labels, status=self.gone_listed_as))
        return listed


@pytest.mark.parametrize(
    ("gone_error", "gone_listed_as"),
    [
        (archil.ArchilApiError("Sandbox not found", 404, "not_found"), None),
        (archil.ArchilApiError("sandbox is being deleted", 409, "conflict"), "deleting"),
    ],
    ids=["404-not-listed", "409-listed-deleting"],
)
def test_a_failed_delete_of_a_sandbox_that_is_gone_by_now_is_not_reported(gone_error, gone_listed_as):
    account = _SdkAccount(gone_error, gone_listed_as)

    deleted, failed = archil_client.cleanup_sandboxes(account, job_id="job-1")

    assert sorted(deleted) == ["sbx-1", "sbx-3"]
    assert failed == [], "a sandbox that is gone (or being deleted) was reported as a failed delete"


def test_every_failed_delete_is_still_reported_when_archil_cannot_be_listed_again(monkeypatch):
    box = SimpleNamespace(id="sbx-1", labels={"app": "elves", "job": "job-1", "agent": "elf-1"}, status="running")
    listings = [[box]]

    def list_once(labels=None):
        if not listings:
            raise ConnectionError("network is unreachable")
        return listings.pop()

    monkeypatch.setattr(archil_client, "safe_delete_sandbox", lambda sandbox: False)
    client = SimpleNamespace(sandboxes=SimpleNamespace(list=list_once))

    assert archil_client.cleanup_sandboxes(client, job_id="job-1") == ([], ["sbx-1"])
