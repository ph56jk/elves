"""Regression tests: `elves disk` and `elves jobs` print on a Windows cp1252 pipe or redirect.

On Windows, Python 3.12/3.13 writes stdout in the ANSI code page (usually cp1252) whenever it is not a console:
``> file``, ``| findstr``, Git Bash's mintty, CI, or an agent calling the CLI. `elves disk` always drew its tree with
box glyphs (``├──``) that cp1252 cannot encode, and `elves jobs` printed agent-written task text as it was, so both
died with UnicodeEncodeError after a partial output.
"""

from __future__ import annotations

import io

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves import term
from elves.config import Settings
from elves.models import JobMetadata
from elves.workshop import render_disk_tree, write_job_meta, write_task
from fakes import MemDisk

runner = CliRunner()

TASK = "Tạo trang web bán hàng 🎄"  # Vietnamese 'ạ' and the emoji are not in cp1252; 'á' and 'à' are
JOB = "20261214-1000Z-shop"


@pytest.fixture
def offline_disk(monkeypatch):
    disk = MemDisk()
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    return disk


def _stdout(monkeypatch, encoding: str):
    """Point ``cli.console`` at a stream like Windows' sys.stdout on a pipe; return a reader of what it received."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors="strict")
    monkeypatch.setattr(cli, "console", Console(file=stream, width=120, force_terminal=False, legacy_windows=False))

    def written() -> str:
        stream.flush()
        return raw.getvalue().decode(encoding)

    return written


def _job_with_agent_named_files(disk) -> None:
    write_task(disk, "j1", "build a tiny app")
    disk.put_object("jobs/j1/chat/100-santa.json", "{}")
    disk.put_object("jobs/j1/result/ghi-chú-ạ.md", "x")  # object keys are file names agents chose


def _job_with_a_vietnamese_task(disk) -> None:
    write_job_meta(disk, JobMetadata(job_id=JOB, task=TASK, created_at="2026-12-14T10:00:00+00:00"))


def test_disk_tree_falls_back_to_ascii_on_a_cp1252_pipe(monkeypatch, offline_disk):
    _job_with_agent_named_files(offline_disk)
    written = _stdout(monkeypatch, "cp1252")

    result = runner.invoke(cli.app, ["disk", "j1"])

    assert result.exit_code == 0, repr(result.exception)
    assert written().splitlines() == [
        "Archil ledger: 0 sandboxes · 0 recorded execs · 0 uploads · 3 disk objects (28 B) · 0 exposed ports · 0 share links",
        "jobs/j1/ (3 object(s), 28 B)",
        "|-- task.md (25 B)",
        "|-- chat/ (1 object(s), 2 B)",
        "|   `-- 100-santa.json (2 B)",
        "`-- result/ (1 object(s), 1 B)",
        "    `-- ghi-chú-?.md (1 B)",
    ]


def test_disk_tree_keeps_box_drawing_where_the_console_can_print_it(monkeypatch, offline_disk):
    _job_with_agent_named_files(offline_disk)
    written = _stdout(monkeypatch, "utf-8")

    result = runner.invoke(cli.app, ["disk", "j1"])

    assert result.exit_code == 0, repr(result.exception)
    lines = written().splitlines()
    assert lines[2] == "├── task.md (25 B)" and lines[-1].endswith("└── ghi-chú-ạ.md (1 B)")
    assert render_disk_tree(offline_disk, "j1").splitlines()[1] == "├── task.md (25 B)"  # the default is unchanged


def test_jobs_table_prints_a_non_latin_task_on_a_cp1252_pipe(monkeypatch, offline_disk):
    _job_with_a_vietnamese_task(offline_disk)
    written = _stdout(monkeypatch, "cp1252")

    result = runner.invoke(cli.app, ["jobs"])

    assert result.exit_code == 0, repr(result.exception)
    out = written()
    assert JOB in out and "T?o trang web bán hàng ?" in out


def test_jobs_table_keeps_a_non_latin_task_on_a_utf8_console(monkeypatch, offline_disk):
    _job_with_a_vietnamese_task(offline_disk)
    written = _stdout(monkeypatch, "utf-8")

    result = runner.invoke(cli.app, ["jobs"])

    assert result.exit_code == 0, repr(result.exception)
    assert TASK in written()


def test_encodable_replaces_only_what_the_encoding_cannot_write():
    assert term.encodable(TASK, "cp1252") == "T?o trang web bán hàng ?"
    assert term.encodable(TASK, "utf-8") == TASK
    assert term.encodable(TASK, "no-such-codec") == TASK
