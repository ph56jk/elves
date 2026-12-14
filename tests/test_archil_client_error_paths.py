"""Error paths of the Archil client helpers: delete retries, label shape variance, list fallback.

The SDK and the test fakes expose sandbox labels in two shapes (``box.labels`` or ``box.kwargs["labels"]``);
a misread label means Santa gets deleted before its elves and Archil rejects the whole cleanup with a
dependent-fork conflict, so the fallback matrix is pinned directly.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import elves.archil_client as archil_client


class _Box:
    """A sandbox shaped like the test fakes: labels inside ``kwargs``, plus stop/delete recording."""

    def __init__(self, box_id: str, labels: dict, *, delete_excs: list[Exception] | None = None) -> None:
        self.id = box_id
        self.kwargs = {"labels": labels}
        self.deleted = False
        self.stop_calls = 0
        self.delete_calls = 0
        self._delete_excs = list(delete_excs or [])

    def stop(self) -> None:
        self.stop_calls += 1

    def delete(self) -> None:
        self.delete_calls += 1
        if self._delete_excs:
            raise self._delete_excs.pop(0)
        self.deleted = True


# ----------------------------------------------------------------------------- _agent_label shape variance


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        (SimpleNamespace(labels={"agent": "santa"}, kwargs=None), "santa"),
        (SimpleNamespace(labels=None, kwargs={"labels": {"agent": "santa"}}), "santa"),
        (SimpleNamespace(labels=None, kwargs={"labels": {"job": "j"}}), ""),  # kwargs labels without an agent key
        (SimpleNamespace(labels=None, kwargs={"labels": "not-a-dict"}), ""),
        (SimpleNamespace(labels=None, kwargs={"no-labels": True}), ""),
        (SimpleNamespace(labels=None, kwargs="not-a-dict"), ""),
        (SimpleNamespace(labels=None, kwargs=None), ""),
        (SimpleNamespace(), ""),
    ],
)
def test_agent_label_reads_every_shape_and_defaults_to_empty(box, expected):
    assert archil_client._agent_label(box) == expected


def test_deletion_order_recognises_a_kwargs_shaped_santa_and_keeps_unknowns_first():
    santa = SimpleNamespace(labels=None, kwargs={"labels": {"agent": "santa"}})
    elf = SimpleNamespace(labels={"agent": "elf-1"})
    unknown = SimpleNamespace()  # no labels at all: treated as a child, never as Santa
    ordered = archil_client._deletion_order([santa, unknown, elf])
    assert ordered[-1] is santa
    assert ordered[:2] == [unknown, elf]  # stable order: non-Santa boxes keep their input order


# ----------------------------------------------------------------------------- delete error handling


def test_safe_delete_does_not_retry_a_permanent_error(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(archil_client.time, "sleep", sleeps.append)
    box = _Box("sb-gone", {}, delete_excs=[RuntimeError("404 not found")])

    assert archil_client.safe_delete_sandbox(box, retries=3, backoff_seconds=0.5) is False

    assert box.delete_calls == 1  # permanent means permanent: no retries, no waiting
    assert sleeps == []


def test_safe_delete_ignores_a_failing_stop_and_still_deletes():
    class StopFails(_Box):
        def stop(self) -> None:
            raise RuntimeError("already stopped")

    box = StopFails("sb-1", {})
    assert archil_client.safe_delete_sandbox(box, retries=1) is True
    assert box.deleted


def test_safe_delete_retries_transient_errors_with_backoff(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(archil_client.time, "sleep", sleeps.append)
    box = _Box(
        "sb-flaky",
        {},
        delete_excs=[ConnectionError("reset by peer"), RuntimeError("409 dependent fork")],
    )

    assert archil_client.safe_delete_sandbox(box, retries=3, backoff_seconds=0.5) is True

    assert box.delete_calls == 3
    assert sleeps == [0.5, 1.0]  # exponential backoff between the attempts


# ----------------------------------------------------------------------------- the created-list fallback


def test_list_job_sandboxes_fallback_filters_the_created_list(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda s: None)
    wanted = _Box("sb-yes", {"app": "elves", "job": "job-1", "agent": "elf-1"})
    other_job = _Box("sb-no-job", {"app": "elves", "job": "job-2", "agent": "elf-1"})
    other_app = _Box("sb-no-app", {"app": "crystal", "job": "job-1", "agent": "elf-1"})
    no_labels = _Box("sb-no-labels", {})
    client = SimpleNamespace(created=[wanted, other_job, other_app, no_labels])  # no .sandboxes API at all

    deleted, remaining = archil_client.cleanup_job_sandboxes(client, "job-1", backoff_seconds=0.0)

    assert deleted == ["sb-yes"] and remaining == []
    assert wanted.deleted and not other_job.deleted and not other_app.deleted and not no_labels.deleted


def test_list_job_sandboxes_fallback_honours_the_run_token():
    mine = _Box("sb-mine", {"app": "elves", "job": "job-1", "run": "r1"})
    other_run = _Box("sb-other", {"app": "elves", "job": "job-1", "run": "r2"})
    client = SimpleNamespace(created=[mine, other_run])

    deleted, _ = archil_client.cleanup_job_sandboxes(client, "job-1", run_token="r1", backoff_seconds=0.0)

    # a second process reusing the same job id never loses its sandboxes to this one's cleanup
    assert deleted == ["sb-mine"] and not other_run.deleted
