"""Regression tests: a bridge helper that hits its time limit is reported as a timeout.

The Archil SDK returns, rather than raises, a process killed at ``timeout_seconds``: status ``timed_out``, often with
no exit code. ``grep``, ``list_files``, the read helper behind ``read_file``/``edit_file`` and the symlink scan looked
only at the exit code, so the agent got "exit None" ("cannot read ...: exit None" reads like a missing file), or
grep's partial matches as the error text, and nothing told it to narrow the search instead of retrying it.
"""

from __future__ import annotations

import archil
import pytest

from elves.bridge import BridgeCore

from fakes import FakeResult, MemDisk


def timed_out(stdout: str = "", exit_code: int | None = None) -> archil.SandboxProcessResult:
    """What the SDK returns for a TIMED_OUT exit frame, with the output that arrived before the kill."""
    return archil.SandboxProcessResult(status="timed_out", stdout=stdout, stderr="", exit_code=exit_code)


class SlowSandbox:
    """Every helper exec returns ``result``; with ``scan_ok`` the symlink scan answers, so the read helper runs."""

    def __init__(self, result, *, scan_ok: bool = True) -> None:
        self.result = result
        self.scan_ok = scan_ok

    def exec(self, command, **kwargs):
        if self.scan_ok and "ELVES_DEPTH" in (kwargs.get("env") or {}):
            return FakeResult(stdout="[]\n")
        return self.result


def make_core(result, *, scan_ok: bool = True) -> BridgeCore:
    return BridgeCore(SlowSandbox(result, scan_ok=scan_ok), MemDisk(), job_id="j", agent="elf-1", cwd="/work")


@pytest.mark.parametrize("exit_code", [None, 137])
@pytest.mark.parametrize("partial", ["", "src/a.js:1:foo\nsrc/b.js:7:foo\n"])
def test_helpers_that_hit_their_time_limit_say_they_timed_out(partial, exit_code):
    core = make_core(timed_out(partial, exit_code))

    outs = {
        "grep": core.grep("foo"),
        "list_files": core.list_files("."),
        "read_file": core.read_file("big.log"),
        "edit_file": core.edit_file("big.log", "a", "b"),
    }

    for tool, out in outs.items():
        assert out.startswith("ERROR: ") and "timed out after 60s" in out, (tool, out)  # was "exit None"
        assert "src/a.js" not in out and "exit " not in out, (tool, out)  # partial output is not the reason
    assert "narrow the path or simplify the pattern" in outs["grep"]


def test_a_symlink_scan_that_hits_its_time_limit_says_it_timed_out():
    out = make_core(timed_out(), scan_ok=False).read_file("big.log")

    assert out.startswith("ERROR: ") and "cannot inspect /work/big.log: timed out after 30s" in out, out


def test_other_helper_failures_keep_their_reason():
    missing = FakeResult(exit_code=2, stderr="missing path: /work/lib\n")
    assert make_core(missing).grep("foo", "lib") == "ERROR: RuntimeError: missing path: /work/lib"
    assert make_core(missing).list_files("lib") == "ERROR: RuntimeError: missing path: /work/lib"
    too_large = FakeResult(exit_code=3, stderr="file is too large (9 bytes; the limit is 1)\n")
    assert make_core(too_large).edit_file("big.log", "a", "b") == "ERROR: ValueError: file is too large (9 bytes; the limit is 1)"
    nothing_said = archil.SandboxProcessResult(status="failed", stdout="src/a.js:1:fo", stderr="", exit_code=None)
    assert make_core(nothing_said).grep("foo") == "ERROR: RuntimeError: failed (exit None)"
