"""The watch task title strips only the ``# Task`` storage header, never the user's own text.

``write_task`` stores the task as ``# Task\n\n<task>\n``. Both watch readers used a blanket
``.replace("# Task", "")``, which also erased the literal ``# Task`` anywhere inside the user's own
task text: a task named ``# Tasks app`` showed as ``s app``.
"""

from __future__ import annotations

from elves.watch import WatchReader, load_replay_data
from elves.workshop import write_task
from fakes import MemDisk

JOB = "20261214-0000Z-title-test"


def _disk_with_task(task: str) -> MemDisk:
    disk = MemDisk()
    write_task(disk, JOB, task)
    return disk


def test_replay_title_strips_only_the_storage_header() -> None:
    data = load_replay_data(_disk_with_task("Build a gift-routing dashboard"), JOB)
    assert data["task"] == "Build a gift-routing dashboard"


def test_replay_title_preserves_a_task_named_hash_tasks_app() -> None:
    data = load_replay_data(_disk_with_task("# Tasks app"), JOB)
    assert data["task"] == "# Tasks app"


def test_replay_title_preserves_inner_hash_task_mentions() -> None:
    data = load_replay_data(_disk_with_task("Document the # Task header in the README"), JOB)
    assert data["task"] == "Document the # Task header in the README"


def test_live_watch_title_preserves_a_task_named_hash_tasks_app() -> None:
    reader = WatchReader(_disk_with_task("# Tasks app"), JOB)
    assert reader.fetch()["task"] == "# Tasks app"


def test_live_watch_title_preserves_inner_hash_task_mentions() -> None:
    reader = WatchReader(_disk_with_task("Document the # Task header in the README"), JOB)
    assert reader.fetch()["task"] == "Document the # Task header in the README"
