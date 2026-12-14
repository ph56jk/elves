"""Offline regression tests for bridge error paths that malicious or broken sandboxes can trigger."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import elves.bridge as bridge
from elves.bridge import BridgeCore
from fakes import FakeResult, MemDisk


@pytest.fixture
def core() -> BridgeCore:
    return BridgeCore(SimpleNamespace(id="sbx-test"), MemDisk(), job_id="job1", agent="elf-1", cwd="/work")


def test_read_file_rejects_non_base64_output_from_the_sandbox_helper(core, monkeypatch):
    def fake_exec(_sandbox, _command, **kwargs):
        env = kwargs.get("env") or {}
        if "ELVES_DEPTH" in env:  # the symlink scan says there are no links
            return FakeResult(stdout="[]\n")
        return FakeResult(stdout="this is not base64\n")

    monkeypatch.setattr(bridge, "exec_with_retry", fake_exec)
    out = core.read_file("src/app.js")
    assert out.startswith("ERROR: FileNotFoundError: cannot read /work/src/app.js")
    assert "unexpected output from the sandbox read helper" in out


@pytest.mark.parametrize("bad_output", ["not json\n", "{}\n"])
def test_symlink_scan_rejects_malformed_helper_output(core, monkeypatch, bad_output):
    monkeypatch.setattr(bridge, "exec_with_retry", lambda *a, **kw: FakeResult(stdout=bad_output))
    with pytest.raises(ValueError, match="unexpected symlink scan output"):
        core._remote_symlink_scan("/work/src/app.js")


@pytest.mark.parametrize(("index", "target"), [(-1, "other"), (99, "other"), (0, "")])
def test_remote_symlink_resolution_rejects_impossible_scan_entries(core, index, target):
    with pytest.raises(ValueError, match="cannot resolve symlink"):
        core._apply_remote_link("/work/src/app.js", index, target)


def test_remote_symlink_resolution_rejects_cycles(core, monkeypatch):
    monkeypatch.setattr(core, "_remote_symlink_scan", lambda _current: ([{"index": 0, "target": "work"}], None))
    with pytest.raises(ValueError, match="too many symlink levels"):
        core._resolve_remote_symlinks("/work/src/app.js")


def test_grep_helper_failure_is_returned_as_a_tool_error(core, monkeypatch):
    monkeypatch.setattr(
        bridge, "exec_with_retry", lambda *a, **kw: FakeResult(exit_code=2, stderr="bad regex or unreadable tree")
    )
    assert core.grep("(", "src").startswith("ERROR: RuntimeError: bad regex or unreadable tree")


def test_chat_read_ignores_non_message_objects_in_the_shared_chat_prefix(core):
    core.disk.put_object("jobs/job1/chat/not-a-timestamp.json", "not json", "application/json")
    payload = {"ts_ms": 123, "agent": "elf-2", "message": "real message", "mentions": []}
    core.disk.put_object("jobs/job1/chat/123-elf-2.json", json.dumps(payload), "application/json")

    assert core.chat_read() == "[123] elf-2: real message"
