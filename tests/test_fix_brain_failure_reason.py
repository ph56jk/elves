"""A crashed brain's failure reason names the brain's own error, and its log keeps the result text.

``_run_once`` explained a non-zero exit with the start of its last three output lines, cut to 400 characters. Those
lines are whole stream-json frames, so a long tool result used up the budget and the newest frame, where Claude or
Codex says what went wrong, never reached the chat, the summary or the final job error. ``_log_custom_event`` read an
adapter's result text from ``result``/``error`` while ``BrainEvent`` keeps it in ``text``, so the log said ``''``.
"""

from __future__ import annotations

import json
import sys

import pytest

from elves.brain_runner import BrainSpec, run_brain
from elves.brains import get_adapter

from fakes import E2EHarness, MemDisk

ERR = "API Error: 500 Internal server error"
SESSION = {"session_id": "0b8c1a52-6f4e-4f7e-9d1c-3c1a2b3c4d5e"}
NPM_TEST = "exit_code: 0\n--- stdout ---\n" + "PASS tests/store.test.js\n" * 40  # ~1 KB, like a real test run


def _frame(kind: str, content: list[dict]) -> str:
    return json.dumps({"type": kind, "message": {"role": kind, "content": content}, **SESSION})


TOOL_USE = _frame("assistant", [{"type": "tool_use", "id": "t1", "name": "mcp__elves__bash", "input": {"command": "npm test"}}])
TOOL_RESULT = _frame("user", [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": NPM_TEST}]}])
API_ERROR = [
    TOOL_USE,
    TOOL_RESULT,
    _frame("assistant", [{"type": "text", "text": ERR}]),
    json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": ERR, **SESSION}),
]


def _crash(tmp_path, lines, *, brain="claude", exit_code=1, disk=None):
    """A brain that prints ``lines`` and exits ``exit_code``, parsed by the real adapter (no stall window)."""
    script = "import sys\n" + "".join(f"print({line!r}, flush=True)\n" for line in lines) + f"sys.exit({exit_code})\n"
    adapter = get_adapter(brain)
    spec = BrainSpec(
        agent="elf-2",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=30,
        env={},
        brain_kind=brain,
        parse_event=adapter.parse_event,
        detect_rate_limit=adapter.detect_rate_limit,
    )
    return run_brain(spec, disk if disk is not None else MemDisk(), "job-err")


@pytest.mark.parametrize("trailer", [[], ["(node:4242) Warning: something on stderr"]], ids=["last-frame", "stderr-after"])
def test_failure_reason_is_the_brains_own_error(tmp_path, trailer):
    res = _crash(tmp_path, API_ERROR + trailer)
    assert res.exit_code == 1 and not res.ok
    # Before: 'exit code 1: {"type": "user", ... PASS tests/store.test.js\nPASS ...' and no API error at all.
    assert res.error.startswith(f"exit code 1: {ERR}")


def test_logged_result_keeps_the_brains_text(tmp_path):
    disk = MemDisk()
    _crash(tmp_path, API_ERROR, disk=disk)
    events = [json.loads(line) for line in disk.store["jobs/job-err/logs/elf-2.jsonl"].decode().splitlines()]
    results = [e for e in events if e["tool"] == "result"]
    assert results and results[-1]["ok"] is False
    assert ERR in results[-1]["args"]["result"]  # before: ''


def test_a_plain_text_crash_keeps_the_newest_line(tmp_path):
    oom = "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory"
    res = _crash(tmp_path, [TOOL_USE, TOOL_RESULT, oom], exit_code=134)
    assert res.error.startswith("exit code 134: ") and res.error.endswith(oom)


def test_a_failed_codex_turn_names_its_error(tmp_path):
    why = "stream disconnected before completion: Internal server error"
    tool_done = {"id": "item_1", "type": "mcp_tool_call", "server": "elves", "tool": "bash", "status": "completed",
                 "result": {"content": [{"type": "text", "text": NPM_TEST}]}}
    lines = [
        json.dumps({"type": "item.completed", "item": tool_done}),
        json.dumps({"type": "error", "message": why}),
        json.dumps({"type": "turn.failed", "error": {"message": why}}),
    ]
    res = _crash(tmp_path, lines, brain="codex")
    assert res.error.startswith("exit code 1: ") and why in res.error


def test_the_job_error_and_chat_carry_a_crashed_elfs_last_words(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-2", 1): "crash", ("elf-2", 2): "crash"})
    h.run()
    summary = h.assert_clean_exit("failed")
    assert "elves failed: elf-2 (api): exit code 139: " in summary["error"]
    assert "Segmentation fault (core dumped)" in summary["error"]
    retrying = [m["message"] for m in h.chat() if "@elf-2 failed api on claude: exit code 139" in m["message"]]
    assert retrying and "Segmentation fault (core dumped)" in retrying[0]
