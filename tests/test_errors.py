import archil
import pytest

from elves.config import ConfigError
from elves.errors import MAX_ERROR_CHARS, format_friendly_error
from elves.orchestrator import OrchestratorError
from elves.santa import PlanningError


def _both(message: str, hint: str | None) -> str:
    return message + " " + (hint or "")


def _with_cause(exc: BaseException, cause: BaseException) -> BaseException:
    exc.__cause__ = cause
    return exc


def test_config_error_for_missing_archil_key_keeps_message_and_has_hint():
    text = "ARCHIL_API_KEY is not set. Add it to your .env file (see .env.example)."
    message, hint = format_friendly_error(ConfigError(text))
    assert message == text
    assert hint is not None and "ARCHIL_API_KEY" in hint


def test_config_error_for_missing_disk_points_to_init():
    message, hint = format_friendly_error(ConfigError("ELVES_DISK_ID is not set"))
    assert "ELVES_DISK_ID" in message
    assert hint is not None and "elves init" in hint


def test_generic_config_error_has_configuration_hint():
    message, hint = format_friendly_error(ConfigError("unexpected setting problem"))
    assert message == "unexpected setting problem"
    assert hint is not None and "configuration" in hint.lower()


@pytest.mark.parametrize("status", [401, 403])
def test_archil_auth_errors_point_to_archil_api_key_and_redact_secrets(status):
    exc = archil.ArchilApiError("bad credentials for key-supersecret123", status, "forbidden")
    message, hint = format_friendly_error(exc)
    assert f"HTTP {status}" in message
    assert hint is not None and "ARCHIL_API_KEY" in hint
    assert "key-supersecret123" not in _both(message, hint)
    assert "[REDACTED]" in message


def test_archil_404_is_explained_as_missing_disk_or_sandbox():
    exc = archil.ArchilError("no such disk or sandbox", 404, "not_found")
    message, hint = format_friendly_error(exc)
    assert "disk or sandbox" in message
    assert hint is not None and "ELVES_DISK_ID" in hint and "elves init" in hint


def test_archil_429_is_a_rate_limit():
    exc = archil.ArchilApiError("too many requests", 429, "rate_limited")
    message, hint = format_friendly_error(exc)
    assert "rate limit" in message.lower()
    assert "429" in message
    assert hint is not None and "retrying" in hint.lower()


@pytest.mark.parametrize(
    ("status", "code", "text"),
    [
        (400, "invalid_name", "sandbox name is invalid"),
        (409, "name_taken", "sandbox name is already taken"),
        (422, "validation_failed", "Name must use lowercase letters, digits and hyphens"),
    ],
)
def test_archil_rejected_names_get_naming_rules(status, code, text):
    message, hint = format_friendly_error(archil.ArchilApiError(text, status, code))
    assert "sandbox name" in message.lower()
    assert hint is not None
    assert "1-63" in hint and "lowercase" in hint and "hyphens" in hint


def test_archil_network_plan_403_is_a_plan_limit_not_an_auth_problem():
    exc = archil.ArchilApiError("bridge networking requires a different plan", 403, "network_plan_required")
    message, hint = format_friendly_error(exc)
    assert "plan limits" in message.lower()
    assert hint is not None and "plan" in hint.lower()
    assert "ARCHIL_API_KEY" not in hint


def test_archil_s3_error_uses_its_structured_status():
    exc = archil.ArchilS3Error(
        operation="get_object",
        status_code=404,
        status_text="Not Found",
        code="NoSuchKey",
        message="object is missing",
        request_id="req-1",
    )
    message, hint = format_friendly_error(exc)
    assert "disk or sandbox" in message
    assert "S3 get_object failed" in message
    assert hint is not None and "ELVES_DISK_ID" in hint


def test_generic_archil_error_includes_status_code_and_hint():
    exc = archil.ArchilApiError("backend exploded", 500, "internal_error")
    message, hint = format_friendly_error(exc)
    assert "Archil error" in message and "HTTP 500" in message and "internal_error" in message
    assert "backend exploded" in message
    assert hint is not None and "Archil" in hint


def test_archil_multiline_messages_become_one_line():
    exc = archil.ArchilError("first line\nsecond line\n\nthird line", 500)
    message, _ = format_friendly_error(exc)
    assert "\n" not in message
    assert "first line second line third line" in message


def test_planning_error_is_friendly_and_actionable():
    exc = PlanningError("Santa's answer is not valid JSON: {broken")
    message, hint = format_friendly_error(exc)
    assert message.startswith("Santa could not produce a valid plan")
    assert "not valid JSON" in message
    assert hint is not None and "simplify or clarify" in hint


def test_orchestrator_error_is_friendly_and_actionable():
    exc = OrchestratorError("integration tests failed:\nnot ok 1 - example")
    message, hint = format_friendly_error(exc)
    assert message.startswith("The job failed: integration tests failed:")
    assert "\n" not in message
    assert hint is not None and "integration test" in hint


def test_orchestrator_claude_login_error_has_login_hint():
    exc = OrchestratorError("Claude Code is not logged in with a claude.ai account")
    _, hint = format_friendly_error(exc)
    assert hint is not None and "claude.ai account" in hint


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError(2, "No such file or directory", "claude"),
        FileNotFoundError(2, "No such file or directory", "/usr/local/bin/claude"),
        FileNotFoundError("No such file or directory: 'claude'"),
        FileNotFoundError("claude"),
    ],
)
def test_missing_claude_binary_has_install_and_login_hint(exc):
    message, hint = format_friendly_error(exc)
    assert "Claude Code" in message and "PATH" in message
    assert hint is not None and "Install Claude Code" in hint and "claude.ai account" in hint


def test_other_missing_files_are_not_reported_as_missing_claude():
    exc = FileNotFoundError(2, "No such file or directory", "input.txt")
    message, hint = format_friendly_error(exc)
    assert "Claude Code" not in message
    assert message == "[Errno 2] No such file or directory: 'input.txt'"  # a missing file, not a network error
    assert hint is None


@pytest.mark.parametrize(
    ("exc", "prefix"),
    [
        (ConnectionError("process connection closed before exit"), "Network connection failed"),
        (TimeoutError("the server did not answer in time"), "Network operation timed out"),
        (OSError("socket reset by peer"), "Network or operating-system error"),
    ],
)
def test_connection_timeout_and_os_errors_are_network_errors(exc, prefix):
    message, hint = format_friendly_error(exc)
    assert message.startswith(prefix)
    assert hint is not None and "network connection" in hint


def test_unknown_exception_falls_back_to_type_and_message():
    assert format_friendly_error(ValueError("bad input")) == ("ValueError: bad input", None)


def test_keyboard_interrupt_has_no_friendly_mapping():
    message, hint = format_friendly_error(KeyboardInterrupt("stop requested"))
    assert message == "KeyboardInterrupt: stop requested"
    assert hint is None


def test_wrapped_config_error_uses_actionable_cause():
    detail = "ELVES_DISK_ID is not set. Run `elves init` to create the workshop disk."
    cause = ConfigError(detail)
    try:
        raise RuntimeError("could not open the workshop disk") from cause
    except RuntimeError as exc:
        message, hint = format_friendly_error(exc)
    assert message == detail
    assert hint is not None and "elves init" in hint


def test_wrapped_archil_error_uses_actionable_cause_and_redacts_it():
    secret = "key-wrappedsecret123"
    cause = archil.ArchilApiError(f"bad credentials for {secret}", 403, "forbidden")
    exc = _with_cause(RuntimeError("workspace setup failed"), cause)
    message, hint = format_friendly_error(exc)
    assert message.startswith("Archil refused the request (HTTP 403)")
    assert hint is not None and "ARCHIL_API_KEY" in hint
    assert secret not in _both(message, hint)
    assert "[REDACTED]" in message


def test_wrapped_missing_claude_error_uses_install_hint():
    cause = FileNotFoundError(2, "No such file or directory", "claude")
    exc = _with_cause(RuntimeError("could not start Santa"), cause)
    message, hint = format_friendly_error(exc)
    assert "Claude Code" in message and "PATH" in message
    assert hint is not None and "Install Claude Code" in hint and "claude.ai account" in hint


def test_generic_multi_hop_chain_finds_the_first_actionable_cause():
    root = PlanningError("answer ended mid-JSON")
    middle = _with_cause(ValueError("planner wrapper failed"), root)
    outer = _with_cause(RuntimeError("job setup failed"), middle)
    message, hint = format_friendly_error(outer)
    assert message.startswith("Santa could not produce a valid plan")
    assert "answer ended mid-JSON" in message
    assert hint is not None and "simplify or clarify" in hint


def test_cyclic_cause_chain_falls_back_without_recursing_forever():
    first = RuntimeError("outer failure")
    second = ValueError("inner failure")
    first.__cause__ = second
    second.__cause__ = first
    assert format_friendly_error(first) == ("RuntimeError: outer failure", None)


def test_direct_keyboard_interrupt_does_not_use_an_actionable_cause():
    exc = KeyboardInterrupt("stop requested")
    exc.__cause__ = ConfigError("ELVES_DISK_ID is not set")
    assert format_friendly_error(exc) == ("KeyboardInterrupt: stop requested", None)


def test_chain_uses_the_nearest_actionable_cause():
    root = archil.ArchilApiError("disk is missing", 404, "not_found")
    nearest = ConfigError("ELVES_DISK_ID is not set")
    nearest.__cause__ = root
    middle = _with_cause(ValueError("configuration wrapper failed"), nearest)
    outer = _with_cause(RuntimeError("job setup failed"), middle)
    message, hint = format_friendly_error(outer)
    assert message == "ELVES_DISK_ID is not set"
    assert hint is not None and "elves init" in hint


def test_unknown_exception_is_secret_redacted():
    secret_a = "sk-ant-secret_12345"
    secret_b = "Bearer abcdefghijkl"
    exc = RuntimeError(f"failed with {secret_a} and {secret_b}")
    message, hint = format_friendly_error(exc)
    assert secret_a not in _both(message, hint)
    assert "abcdefghijkl" not in _both(message, hint)
    assert message.count("[REDACTED]") == 2


def test_messages_are_truncated_to_400_characters_and_stay_one_line():
    exc = ValueError("x" * 500 + "\n" + "y" * 100)
    message, hint = format_friendly_error(exc)
    assert len(message) == MAX_ERROR_CHARS == 400
    assert "\n" not in message
    assert hint is None


def test_long_mapped_messages_are_also_truncated_after_redaction():
    secret = "key-" + "a" * 380
    exc = archil.ArchilApiError(f"token {secret} " + "z" * 500, 500, "internal_error")
    message, _ = format_friendly_error(exc)
    assert len(message) == 400
    assert secret not in message
    assert "[REDACTED]" in message
