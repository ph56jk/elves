"""Edge coverage for the Claude brain adapter: auth-status failures and malformed stream lines.

These are the paths a user hits when the Claude CLI is broken or a version-skewed stream emits noise:
the adapter must report a clean unauthenticated status or pass noise through as text, never crash.
"""

from __future__ import annotations

import json
import subprocess

from elves.brains.claude import ClaudeAdapter
from test_brains import AuthResult, AuthRunner


class RaisingAuthRunner:
    def __call__(self, command, *, env, timeout):
        raise subprocess.TimeoutExpired(command, timeout)


def test_auth_status_subprocess_failure_reports_not_logged_in() -> None:
    status = ClaudeAdapter().check_auth(RaisingAuthRunner())
    assert status.logged_in is False
    assert "claude auth status failed" in status.detail


def test_auth_status_non_json_output_keeps_the_cli_words() -> None:
    runner = AuthRunner(AuthResult(stdout="claude is not authenticated"))
    status = ClaudeAdapter().check_auth(runner)
    assert status.logged_in is False
    assert status.detail == "claude is not authenticated"


def test_auth_status_empty_output_falls_back_to_a_generic_detail() -> None:
    runner = AuthRunner(AuthResult(stdout=""))
    status = ClaudeAdapter().check_auth(runner)
    assert status.logged_in is False
    assert status.detail == "claude auth status did not return JSON"


def test_auth_status_non_object_json_reports_not_logged_in() -> None:
    runner = AuthRunner(AuthResult(stdout=json.dumps(["loggedIn"])))
    status = ClaudeAdapter().check_auth(runner)
    assert status.logged_in is False
    assert "non-object JSON" in status.detail


def test_parse_event_passes_non_json_lines_through_as_text() -> None:
    events = ClaudeAdapter().parse_event("WARNING: a newer claude version is available\n")
    assert len(events) == 1
    assert events[0].kind == "text"
    assert "newer claude version" in events[0].text


def test_parse_event_drops_blank_noise_lines() -> None:
    assert ClaudeAdapter().parse_event("   \n") == []


def test_parse_event_ignores_non_dict_payloads() -> None:
    assert ClaudeAdapter().parse_event(json.dumps(["not", "a", "dict"])) == []


def test_parse_event_skips_misshaped_content_blocks() -> None:
    line = json.dumps(
        {
            "type": "assistant",
            "message": {"content": ["a bare string", {"type": "text", "text": "kept"}]},
        }
    )
    events = ClaudeAdapter().parse_event(line)
    assert len(events) == 1
    assert events[0].kind == "text" and events[0].text == "kept"


def test_parse_event_assistant_without_a_content_list_yields_nothing() -> None:
    line = json.dumps({"type": "assistant", "message": {"content": "not-a-list"}})
    assert ClaudeAdapter().parse_event(line) == []


def test_parse_event_error_kind_becomes_an_error_event() -> None:
    events = ClaudeAdapter().parse_event(json.dumps({"type": "error", "error": "rate limited"}))
    assert len(events) == 1
    assert events[0].kind == "error" and events[0].ok is False
    assert events[0].text == "rate limited"


def test_parse_event_result_is_error_flag_flips_ok() -> None:
    events = ClaudeAdapter().parse_event(json.dumps({"type": "result", "result": "half done", "is_error": True}))
    assert events[0].kind == "result" and events[0].ok is False
