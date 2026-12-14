"""Offline tests for brain stall and rate-limit detection (``brain_runner._run_once``).

Brains are tiny Python scripts printing Claude stream-json or Codex JSONL frames, so the real subprocess,
reader thread and timers are exercised.

The stall clock starts before the brain process exists, so its start-up counts against the window. On Windows a
venv's python.exe is a launcher that starts a second process, and on a loaded machine that alone can take a few
hundred milliseconds. So the stall windows here are 1 s (each tool call outlasts its window), and the rate-limit
tests run with no stall window at all.
"""

from __future__ import annotations

import json
import sys

import pytest

from elves import brain_runner, bridge
from elves.brain_runner import BrainSpec, run_brain
from elves.brains import get_adapter

from fakes import MemDisk

TOOL_USE = json.dumps(
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "mcp__elves__bash", "input": {"command": "npm test"}}]}}
)
TOOL_RESULT = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}})
RESULT_OK = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "done"})
RESULT_LIMIT = json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached"})
CODEX_STARTED = json.dumps({"type": "item.started", "item": {"id": "i1", "type": "mcp_tool_call", "tool": "bash"}})
CODEX_DONE = json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "mcp_tool_call", "tool": "bash", "status": "completed"}})


STALL = 1.0  # well above a cold Python start on a loaded Windows machine
LONG_CALL = 1.5  # a tool call that outlasts the stall window


def brain(tmp_path, lines_and_sleeps, *, stall=None, timeout=20, parse_event=None, detect=None, exit_code=0):
    """A brain that prints each line (str) or sleeps (float) in order, then exits."""
    steps = []
    for step in lines_and_sleeps:
        if isinstance(step, str):
            steps.append(f"print({step!r}, flush=True)")
        else:
            steps.append(f"time.sleep({step})")
    script = "import sys, time\n" + "\n".join(steps) + f"\nsys.exit({exit_code})\n"
    spec = BrainSpec(
        agent="elf-1",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=timeout,
        env={},
        brain_kind="claude",
        stall_timeout_seconds=stall,
        parse_event=parse_event,
        detect_rate_limit=detect,
    )
    return run_brain(spec, MemDisk(), "job-stall")


def test_grace_matches_the_bridges_longest_tool_call():
    assert brain_runner.TOOL_CALL_GRACE_SECONDS == bridge.MAX_BASH_TIMEOUT_SECONDS


def test_long_running_tool_call_is_not_a_stall(tmp_path, monkeypatch):
    """A 1.5 s `npm test` with a 1 s stall window: before the fix this brain was killed as stalled."""
    monkeypatch.setattr(brain_runner, "TOOL_CALL_GRACE_SECONDS", 5)
    result = brain(tmp_path, [TOOL_USE, LONG_CALL, TOOL_RESULT, RESULT_OK], stall=STALL)
    assert result.ok, result.error
    assert not result.stalled and result.tool_calls == 1


def test_tool_call_that_hangs_past_the_grace_is_a_stall(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_runner, "TOOL_CALL_GRACE_SECONDS", 0.5)
    result = brain(tmp_path, [TOOL_USE, 10.0], stall=STALL)
    assert result.stalled and not result.ok
    assert result.error == "stalled: a tool call made no progress for 1.5s"
    assert result.duration_seconds < 6


def test_silence_after_a_finished_tool_call_is_still_a_stall(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_runner, "TOOL_CALL_GRACE_SECONDS", 5)
    result = brain(tmp_path, [TOOL_USE, TOOL_RESULT, 10.0], stall=STALL)
    assert result.stalled
    assert result.error == "stalled: no tool calls for 1.0s"
    assert result.duration_seconds < 5  # the grace (5 s) only applies while a call is in flight


def test_codex_tool_in_flight_gets_the_grace_too(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_runner, "TOOL_CALL_GRACE_SECONDS", 5)
    adapter = get_adapter("codex")
    done = json.dumps({"type": "turn.completed"})
    result = brain(tmp_path, [CODEX_STARTED, LONG_CALL, CODEX_DONE, done], stall=STALL, parse_event=adapter.parse_event)
    assert result.ok, result.error
    assert result.tool_calls == 1


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (TOOL_USE, (1, 0)),
        (TOOL_RESULT, (0, 1)),
        (CODEX_STARTED, (1, 0)),
        (CODEX_DONE, (0, 1)),
        (json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}}), (0, 0)),
        (RESULT_OK, (0, 0)),
        ("not json", (0, 0)),
        (json.dumps({"type": "assistant", "message": "weird"}), (0, 0)),
    ],
)
def test_tool_flight_counts_starts_and_finishes(frame, expected):
    assert brain_runner._tool_flight(brain_runner._json_object(frame)) == expected


# ----------------------------------------------------------------------------- rate limits


def test_a_successful_run_is_not_rate_limited_by_a_retried_429_in_its_log(tmp_path):
    """The CLI hit a 429, retried by itself and finished: before the fix the task was failed and retried."""
    adapter = get_adapter("claude")
    lines = ["Error: 429 Too Many Requests, retrying in 2s", TOOL_USE, TOOL_RESULT, RESULT_OK]
    result = brain(tmp_path, lines, detect=adapter.detect_rate_limit)
    assert result.ok and not result.rate_limited, result.error


def test_error_result_with_a_usage_limit_is_rate_limited_even_with_exit_zero(tmp_path):
    adapter = get_adapter("claude")
    result = brain(tmp_path, [RESULT_LIMIT], detect=adapter.detect_rate_limit)
    assert result.rate_limited and not result.ok
    assert result.rate_limit_reason == "usage limit"


def test_failing_exit_after_a_success_frame_still_checks_rate_limits(tmp_path):
    adapter = get_adapter("claude")
    result = brain(tmp_path, [RESULT_OK, "Error: rate limit exceeded"], detect=adapter.detect_rate_limit, exit_code=1)
    assert result.rate_limited and not result.ok


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([RESULT_OK], True),
        ([RESULT_LIMIT], False),
        ([json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False})], False),
        ([json.dumps({"type": "turn.completed"})], True),
        ([json.dumps({"type": "turn.failed", "error": {"message": "429"}})], False),
        ([RESULT_OK, "trailing stderr noise"], True),
        (["plain text only"], False),
        ([], False),
    ],
)
def test_ended_successfully_reads_the_last_terminal_frame(lines, expected):
    assert brain_runner._ended_successfully(lines) is expected
