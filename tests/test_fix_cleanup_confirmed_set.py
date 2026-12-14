"""Regression test: ``elves cleanup`` (every job) must delete only the sandboxes its question listed.

The confirmation question was built from one listing, and after the answer ``cleanup_sandboxes`` listed again and
deleted everything labelled ``app=elves`` at that moment. A run started while the question waited (in another
terminal, or by a teammate on the same account) lost its fresh sandboxes mid-run without ever being shown.
"""

from __future__ import annotations

import pytest
import typer
from typer.testing import CliRunner

from fakes import FakeArchil
import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda _s: None)


def _santa(world: FakeArchil, job: str, run: str):
    return world._register(
        name=f"elves-{job}-santa", labels={"app": "elves", "job": job, "agent": "santa", "run": run}, mounts=[], kwargs={}
    )


def test_cleanup_of_every_job_deletes_only_what_the_question_listed(monkeypatch):
    world = FakeArchil(fork=False)
    old = _santa(world, "job-a", "r1")
    late = []
    real_confirm = typer.confirm

    def confirm_while_another_run_starts(question, **kwargs):
        late.append(_santa(world, "job-b", "r2"))  # `elves run` in another terminal, while the question waits
        return real_confirm(question, **kwargs)

    monkeypatch.setattr(cli.typer, "confirm", confirm_while_another_run_starts)
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(
        cli, "_checked_settings", lambda env_file: Settings(archil_api_key="key-fakeoffline123", elves_disk_id="d")
    )
    monkeypatch.setattr(archil_client, "create_client", lambda settings: world)

    result = CliRunner().invoke(cli.app, ["cleanup"], input="y\n")
    out = " ".join(result.output.split())

    assert result.exit_code == 0, out
    assert "1 sandbox(es) from 1 job(s): job-a (1)" in out
    assert old.deleted
    assert not late[0].deleted, "a sandbox the question never listed was deleted"
    assert "Deleted 1 sandbox(es)." in out
