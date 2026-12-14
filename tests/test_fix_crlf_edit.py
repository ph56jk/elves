"""Regression tests: a multi-line ``edit_file`` copied from ``read_file`` matches a file with CRLF line endings.

``read_file`` shows lines without their ``\\r`` (``splitlines``), and the agent knows a file only through it, so an
``old_string`` that spans a line break has ``\\n`` where a CRLF file has ``\\r\\n``. ``edit_file`` matched exactly and
said only "old_string not found in file": the agent burned calls on variations or rewrote the whole file as LF with
``write_file``, a whole-file diff that conflicts with every teammate at merge time.
"""

from __future__ import annotations

import pytest

from elves.bridge import BridgeCore

from fakes import MemDisk, ScriptedSandbox


@pytest.fixture
def bridge():
    sandbox = ScriptedSandbox({})
    return BridgeCore(sandbox, MemDisk(), job_id="j", agent="elf-1", cwd="/work"), sandbox


def put(sandbox, name: str, data: bytes) -> None:
    sandbox.files.uploaded[f"/work/{name}"] = data


def stored(sandbox, name: str) -> bytes:
    return sandbox.files.uploaded[f"/work/{name}"]


def test_a_multi_line_edit_copied_from_read_file_matches_a_crlf_file(bridge):
    core, sandbox = bridge
    put(sandbox, "app.py", b"x = 1\r\ny = 2\r\nz = 3\r\n")
    assert core.read_file("app.py") == "1\tx = 1\n2\ty = 2\n3\tz = 3"  # what the agent sees: no "\r"

    out = core.edit_file("app.py", "x = 1\ny = 2", "x = 1\ny = 20\ny2 = 4")

    assert out.startswith("Edited /work/app.py (1 replacement(s)"), out  # was "old_string not found in file"
    assert stored(sandbox, "app.py") == b"x = 1\r\ny = 20\r\ny2 = 4\r\nz = 3\r\n"  # the new lines are CRLF too


def test_crlf_matches_are_counted_like_exact_ones(bridge):
    core, sandbox = bridge
    put(sandbox, "twice.txt", b"a\r\nb\r\na\r\nb\r\n")

    assert "matches 2 times" in core.edit_file("twice.txt", "a\nb", "c\nd")
    assert "2 replacement(s)" in core.edit_file("twice.txt", "a\nb", "c\nd", replace_all=True)
    assert stored(sandbox, "twice.txt") == b"c\r\nd\r\nc\r\nd\r\n"


def test_a_needle_that_matches_neither_way_says_the_file_uses_crlf(bridge):
    core, sandbox = bridge
    put(sandbox, "app.py", b"x = 1\r\ny = 2\r\n")

    out = core.edit_file("app.py", "x = 1\ny = 3", "x = 1\ny = 4")

    assert out.startswith("ERROR: ValueError: old_string not found in file") and "CRLF line endings" in out, out
    assert stored(sandbox, "app.py") == b"x = 1\r\ny = 2\r\n"


def test_exact_matches_lf_files_and_single_line_edits_are_unchanged(bridge):
    core, sandbox = bridge
    put(sandbox, "lf.py", b"x = 1\ny = 2\n")
    put(sandbox, "crlf.py", b"x = 1\r\ny = 2\r\n")

    assert "1 replacement" in core.edit_file("lf.py", "x = 1\ny = 2", "x = 1\ny = 3")
    assert stored(sandbox, "lf.py") == b"x = 1\ny = 3\n"
    assert core.edit_file("lf.py", "x = 1\ny = 9", "z") == "ERROR: ValueError: old_string not found in file"
    assert "1 replacement" in core.edit_file("crlf.py", "y = 2", "y = 3")
    assert "1 replacement" in core.edit_file("crlf.py", "x = 1\r\ny = 3", "x = 0\r\ny = 3")
    assert stored(sandbox, "crlf.py") == b"x = 0\r\ny = 3\r\n"
    assert core.edit_file("crlf.py", "nothing", "z") == "ERROR: ValueError: old_string not found in file"
