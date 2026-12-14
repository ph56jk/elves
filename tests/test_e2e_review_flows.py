"""``elves run --review`` end to end and offline, with the reviewer and revision brains as fake SUBPROCESSES.

No ``review_runner`` / ``revision_runner`` hooks: every reviewer is started by the real ``run_brain`` ->
``_run_once`` (``subprocess.Popen``) and talks to the real read-only MCP bridge, its stdout is captured into
``BrainRunResult.output`` and the verdict is parsed out of it; every revision is the author's own brain, which edits,
commits and pushes through the bridge. The fakes are in ``tests/fakes_review.py``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from fakes import FakeArchil
from fakes_review import CodexSession, ReviewSession, parse_bridge_args

from elves.brains.base import bridge_args

# ----------------------------------------------------------------------------------------------- the harness itself


def test_bridge_arguments_are_parsed_like_the_cli_keeps_the_read_only_flag():
    args = bridge_args("job-1", "elf-2", "sbx-001", "/work", "/tmp/child.env", team=["elf-1", "santa"], read_only=True)
    assert parse_bridge_args(args) == {"job": "job-1", "agent": "elf-2", "sandbox": "sbx-001", "cwd": "/work",
                                       "env-file": "/tmp/child.env", "team": "elf-1,santa", "read-only": True}
    writable = bridge_args("job-1", "elf-2", "sbx-001", "/work", None, read_only=False)
    assert parse_bridge_args(writable) == {"job": "job-1", "agent": "elf-2", "sandbox": "sbx-001", "cwd": "/work"}


def test_a_read_only_session_is_refused_writes_by_the_real_read_only_mcp_server():
    from elves.bridge import READ_ONLY_TOOL_NAMES

    world = FakeArchil()
    box = world._register(name="elves-j-elf-1", labels={"app": "elves", "job": "j", "agent": "elf-1", "run": "r"},
                          mounts=[], kwargs={})
    session = ReviewSession(SimpleNamespace(world=world), kind="reviewer", prompt="", attempt=1,
                            bridge={"job": "j", "agent": "elf-2", "sandbox": box.id, "cwd": "/", "read-only": True})
    assert session.registered == frozenset(READ_ONLY_TOOL_NAMES)
    for name, args in (("bash", {"command": "touch /pwned"}), ("write_file", {"path": "pwned", "content": "x"}),
                       ("edit_file", {"path": "a", "old_string": "a", "new_string": "b"})):
        assert session.tool(name, **args) == f"Unknown tool: {name}" and session.last_error
    assert [name for name, _ in session.refused] == ["bash", "write_file", "edit_file"]
    assert box.commands == [] and "/pwned" not in box.fs  # nothing reached the sandbox
    listed = session.tool("list_files", path="/")
    assert not session.last_error and not listed.startswith("ERROR"), listed
    assert box.commands, "an allowed tool runs in the sandbox through the real BridgeCore"


def test_the_fake_codex_jsonl_is_read_by_the_real_codex_adapter_runner_and_review_parser():
    from elves.brain_runner import _ended_successfully, _tool_flight
    from elves.brains.codex import CodexAdapter
    from elves.review import parse_review_output

    session = CodexSession.__new__(CodexSession)
    session._items, session._pending, session.codex_lines, session.lines, session.proc = 0, {}, [], [], None
    session.agent, session.attempt = "elf-3", 1
    session.emit({"type": "system", "subtype": "init"})
    session.emit({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__elves__read_file", "input": {"path": "src/api.js"}}]}})
    session.emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1\tx"}]}})
    session.emit({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t2", "name": "mcp__elves__bash", "input": {"command": "ls"}}]}})
    session.emit({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t2", "content": "Unknown tool: bash", "is_error": True}]}})
    session.emit({"type": "result", "is_error": False, "result": json.dumps({"verdict": "approve", "findings": []})})
    events = [e for line in session.codex_lines for e in CodexAdapter().parse_event(line)]
    assert [(e.kind, e.tool, e.ok) for e in events] == [
        ("tool_use", "read_file", True), ("tool_use", "bash", False), ("text", "", True), ("result", "", True)]
    flights = [_tool_flight(json.loads(line)) for line in session.codex_lines]
    assert sum(started for started, _ in flights) == sum(finished for _, finished in flights) == 2
    assert _ended_successfully(session.codex_lines)
    assert parse_review_output("\n".join(session.codex_lines)).verdict == "approve"
