from types import SimpleNamespace

import archil
import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.bridge as bridge_module
import elves.cli as cli
import elves.orchestrator as orchestrator_module
import elves.report as report_module
import elves.watch as watch_module
import elves.workshop as workshop_module
from elves.config import ConfigError, Settings
from elves.errors import MAX_ERROR_CHARS, format_friendly_error
from elves.orchestrator import OrchestratorError
from elves.santa import PlanningError


def _combined(message: str, hint: str | None) -> str:
    return message + " " + (hint or "")


def _assert_bounded_single_line(text: str) -> None:
    assert text
    assert len(text) <= MAX_ERROR_CHARS
    assert "\n" not in text and "\r" not in text
    assert text == text.strip()


# ----------------------------------------------------------------------------- friendly errors: configuration
@pytest.mark.parametrize(
    ("detail", "hint_needle"),
    [
        ("ARCHIL_API_KEY is not set", "ARCHIL_API_KEY"),
        ("elves_disk_id is missing", "elves init"),
        ("the model name is unsupported", "configuration"),
    ],
)
def test_config_error_branches_choose_specific_hints(detail, hint_needle):
    message, hint = format_friendly_error(ConfigError(detail))
    assert message == detail
    assert hint is not None and hint_needle in hint


def test_empty_config_error_still_has_a_message_and_hint():
    message, hint = format_friendly_error(ConfigError())
    assert message == "Configuration error."
    assert hint is not None and "configuration" in hint.lower()


# ----------------------------------------------------------------------------- friendly errors: Archil branches
@pytest.mark.parametrize(
    ("code", "detail"),
    [
        ("network_plan_required", "bridge networking requires a different plan"),
        ("plan_required", "networking is plan required for sandboxes"),
        ("plan_limit", "network plan limit reached"),
        ("insufficient_plan", "insufficient plan for outbound networking"),
        ("upgrade_required", "upgrade required for network access"),
        ("forbidden", "network access is not included in your plan"),
    ],
)
def test_archil_network_plan_branch_before_generic_auth(code, detail):
    exc = archil.ArchilApiError(detail, 403, code)
    message, hint = format_friendly_error(exc)
    assert "plan limits" in message.lower()
    assert hint is not None and "plan" in hint.lower()
    assert "ARCHIL_API_KEY" not in hint


def test_archil_network_plan_wording_without_403_is_not_a_plan_error():
    exc = archil.ArchilApiError("network access is not included in your plan", 400, "bad_request")
    message, hint = format_friendly_error(exc)
    assert "plan limits do not allow" not in message
    assert "Archil error" in message
    assert hint is not None and "service status" in hint


@pytest.mark.parametrize(
    "code",
    ["invalid_name", "name_invalid", "name_taken", "name_already_exists", "name_rejected", "duplicate_name", "name_conflict"],
)
def test_archil_name_rejection_can_be_detected_from_machine_code(code):
    exc = archil.ArchilApiError("request rejected", 422, code)
    message, hint = format_friendly_error(exc)
    assert "sandbox name" in message.lower()
    assert hint is not None and "1-63" in hint and "lowercase" in hint


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "sandbox name is invalid"),
        (409, "sandbox name is already taken"),
        (422, "Name must use lowercase letters, digits and hyphens"),
    ],
)
def test_archil_name_rejection_can_be_detected_from_realistic_detail(status, detail):
    message, hint = format_friendly_error(archil.ArchilApiError(detail, status, "validation_failed"))
    assert "sandbox name" in message.lower()
    assert hint is not None and "hyphens" in hint


def test_archil_name_like_detail_at_an_unexpected_status_falls_through_to_generic():
    exc = archil.ArchilApiError("name is invalid for this internal object", 500, "internal_error")
    message, hint = format_friendly_error(exc)
    assert message.startswith("Archil error (HTTP 500, internal_error)")
    assert not message.startswith("Archil rejected the sandbox name")
    assert hint is not None and "service status" in hint


@pytest.mark.parametrize("status", [401, 403])
def test_archil_auth_branch(status):
    message, hint = format_friendly_error(archil.ArchilApiError("authentication failed", status, "forbidden"))
    assert f"HTTP {status}" in message
    assert hint is not None and "ARCHIL_API_KEY" in hint


def test_archil_404_and_429_branches_are_distinct():
    missing = format_friendly_error(archil.ArchilApiError("disk is missing", 404, "not_found"))
    limited = format_friendly_error(archil.ArchilApiError("slow down", 429, "rate_limited"))
    assert "disk or sandbox" in missing[0] and missing[1] is not None and "ELVES_DISK_ID" in missing[1]
    assert "rate limit" in limited[0].lower() and limited[1] is not None and "fewer elves" in limited[1]


def test_archil_generic_branch_with_empty_detail_omits_redundant_colon():
    message, hint = format_friendly_error(archil.ArchilError("", 500))
    assert message == "Archil error (HTTP 500)"
    assert hint is not None and "elves cleanup" in hint


def test_archil_s3_403_uses_auth_branch_without_losing_structured_detail():
    exc = archil.ArchilS3Error(
        operation="put_object",
        status_code=403,
        status_text="Forbidden",
        code="AccessDenied",
        message="access denied by object gateway",
        request_id="req-offline",
    )
    message, hint = format_friendly_error(exc)
    assert "HTTP 403" in message and "S3 put_object failed" in message
    assert hint is not None and "ARCHIL_API_KEY" in hint


# ----------------------------------------------------------------------------- friendly errors: planning and orchestration
def test_planning_error_does_not_duplicate_an_existing_prefix():
    detail = "Santa could not produce a valid plan: answer ended mid-JSON"
    message, hint = format_friendly_error(PlanningError(detail))
    assert message == detail
    assert message.count("Santa could not produce a valid plan") == 1
    assert hint is not None and "simplify or clarify" in hint


def test_empty_planning_error_is_still_actionable():
    message, hint = format_friendly_error(PlanningError())
    assert message == "Santa could not produce a valid plan"
    assert hint is not None and "simplify or clarify" in hint


@pytest.mark.parametrize(
    ("detail", "hint_needle"),
    [
        ("Claude Code is not logged in with a claude.ai account", "claude.ai account"),
        ("integration tests failed: not ok 1 api", "integration test"),
        ("merge conflict in server.js", "smaller task"),
        ("merge failed while integrating elf-2", "smaller task"),
        ("could not set up elves: sandbox create failed", "elves cleanup"),
        ("an elf exited unexpectedly", "Try running the job again"),
    ],
)
def test_orchestrator_error_hint_branches(detail, hint_needle):
    message, hint = format_friendly_error(OrchestratorError(detail))
    assert message.startswith("The job failed")
    assert detail.split(":", 1)[0] in message
    assert hint is not None and hint_needle in hint


def test_empty_orchestrator_error_has_no_empty_detail_suffix():
    message, hint = format_friendly_error(OrchestratorError())
    assert message == "The job failed"
    assert hint is not None and "elves cleanup" in hint


# ----------------------------------------------------------------------------- friendly errors: local/network/fallback dispatch
@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError(2, "No such file or directory", "claude"),
        FileNotFoundError(2, "No such file or directory", "/usr/local/bin/claude"),
        FileNotFoundError(2, "No such file or directory", r"C:\tools\claude.exe"),
        FileNotFoundError("No such file or directory: 'claude'"),
    ],
)
def test_missing_claude_dispatch_covers_posix_windows_and_message_only_forms(exc):
    message, hint = format_friendly_error(exc)
    assert "Claude Code" in message and "PATH" in message
    assert hint is not None and "Install Claude Code" in hint


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError(2, "No such file or directory", "claude-wrapper"),
        FileNotFoundError(2, "No such file or directory", "input.txt"),
    ],
)
def test_other_missing_files_do_not_match_the_claude_binary_branch(exc):
    message, hint = format_friendly_error(exc)
    assert "Claude Code" not in message
    assert "No such file or directory" in message and "operating-system" not in message
    assert hint is None  # a missing file is not a network problem


@pytest.mark.parametrize(
    ("exc", "prefix"),
    [
        (ConnectionError("process connection closed before exit"), "Network connection failed"),
        (TimeoutError("server did not answer"), "Network operation timed out"),
        (OSError("socket reset by peer"), "Network or operating-system error"),
    ],
)
def test_os_error_dispatch_branches(exc, prefix):
    message, hint = format_friendly_error(exc)
    assert message.startswith(prefix)
    assert hint is not None and "network connection" in hint


@pytest.mark.parametrize(
    ("exc", "needle"),
    [
        (ValueError(), "ValueError"),
        (RuntimeError(), "RuntimeError"),
        (ConfigError(), "Configuration error"),
        (PlanningError(), "valid plan"),
        (OrchestratorError(), "The job failed"),
        (OSError(), "operating-system"),
        (archil.ArchilError("", 500), "Archil error"),
    ],
)
def test_exceptions_with_empty_messages_never_produce_empty_output(exc, needle):
    message, hint = format_friendly_error(exc)
    _assert_bounded_single_line(message)
    if hint is not None:
        _assert_bounded_single_line(hint)
    assert needle in message


def test_unknown_exception_falls_back_to_type_and_non_ascii_message_unchanged():
    message, hint = format_friendly_error(ValueError("café 🎄 ñandú — mauvaise entrée"))
    assert message == "ValueError: café 🎄 ñandú — mauvaise entrée"
    assert hint is None


def test_exception_chain_uses_actionable_root_cause_for_hint():
    cause = ConfigError("ELVES_DISK_ID is not set. Run `elves init` to create the workshop disk.")
    try:
        raise RuntimeError("could not open the workshop disk") from cause
    except RuntimeError as exc:
        message, hint = format_friendly_error(exc)
    combined = _combined(message, hint)
    assert "ELVES_DISK_ID" in combined
    assert "elves init" in combined


def test_exception_chain_without_a_known_cause_keeps_the_generic_message():
    try:
        raise RuntimeError("outer") from ValueError("inner")
    except RuntimeError as exc:
        assert format_friendly_error(exc) == ("RuntimeError: outer", None)


def test_cyclic_exception_chain_terminates():
    first, second = RuntimeError("first"), ValueError("second")
    first.__cause__, second.__cause__ = second, first
    assert format_friendly_error(first) == ("RuntimeError: first", None)


def test_exception_chain_message_is_redacted_and_bounded():
    cause = ConfigError("bad token key-supersecret123 " + "x" * 1000)
    try:
        raise RuntimeError("wrapper with ghp_abcdefghijkl") from cause
    except RuntimeError as exc:
        message, _hint = format_friendly_error(exc)
    assert "key-supersecret123" not in message and "ghp_abcdefghijkl" not in message
    assert len(message) <= MAX_ERROR_CHARS


# ----------------------------------------------------------------------------- friendly errors: redaction, length, unicode
KEY_SECRET = "key-supersecret123"
BEARER_SECRET = "Bearer abcdefghijkl"
GITHUB_SECRET = "ghp_abcdefghijkl"


@pytest.mark.parametrize(
    ("text", "secrets"),
    [
        ("GET https://archil.invalid/v1/disks?api_key=" + KEY_SECRET + " failed", [KEY_SECRET]),
        (
            '{"headers":{"Authorization":"' + BEARER_SECRET + '"},"archil_key":"' + KEY_SECRET + '"}',
            [KEY_SECRET, "abcdefghijkl"],
        ),
        (
            "Traceback (most recent call last):\n  File \"worker.py\", line 7\nRuntimeError: "
            + KEY_SECRET
            + " and "
            + GITHUB_SECRET,
            [KEY_SECRET, GITHUB_SECRET],
        ),
    ],
)
def test_secrets_are_redacted_in_urls_json_and_tracebacks(text, secrets):
    message, hint = format_friendly_error(RuntimeError(text))
    combined = _combined(message, hint)
    for secret in secrets:
        assert secret not in combined
    assert "[REDACTED]" in message
    _assert_bounded_single_line(message)


def test_redaction_happens_before_truncation_so_no_partial_secret_is_left():
    secret = "key-" + "z" * 40
    text = "x" * 350 + " " + secret + " " + "y" * 200
    message, _ = format_friendly_error(RuntimeError(text))
    assert len(message) == MAX_ERROR_CHARS
    assert secret not in message
    assert "zzzzzzzz" not in message
    assert "[REDACTED]" in message


def test_very_long_non_ascii_messages_are_bounded_and_single_line():
    message, hint = format_friendly_error(ValueError("é🎄" * 260 + "\n" + "fin"))
    assert len(message) == MAX_ERROR_CHARS
    _assert_bounded_single_line(message)
    assert "é🎄" in message
    assert hint is None


# ----------------------------------------------------------------------------- CLI helpers
def _valid_settings() -> Settings:
    return Settings(archil_api_key="key-fakeoffline123", elves_disk_id="dsk-offline")


def _patch_valid_settings(monkeypatch) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda *args, **kwargs: _valid_settings())


def _raise_archil(*args, **kwargs):
    raise archil.ArchilApiError("simulated Archil backend failure", 500, "internal_error")


def _assert_clean_cli_failure(result) -> None:
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit), f"uncaught {type(result.exception).__name__}"
    assert result.output.strip()
    assert "Traceback" not in result.output


@pytest.fixture
def runner():
    return CliRunner()


def _cli_args(command_name: str) -> list[str]:
    return {
        "init": ["init"],
        "bridge": ["bridge", "--job", "job-1", "--agent", "elf-1", "--sandbox", "sbx-1"],
        "cleanup": ["cleanup"],
        "run": ["run", "build a tiny app", "--mock"],
        "doctor": ["doctor", "--offline"],
        "watch": ["watch", "job-1", "--once"],
        "jobs": ["jobs"],
        "report": ["report", "job-1"],
    }[command_name]


# ----------------------------------------------------------------------------- CLI configuration failures
@pytest.mark.parametrize("command_name", ["init", "bridge", "cleanup", "run", "doctor", "watch", "jobs", "report"])
def test_disk_commands_handle_config_error_without_traceback(runner, monkeypatch, command_name):
    def broken_settings(*args, **kwargs):
        raise ConfigError("simulated configuration failure")

    monkeypatch.setattr(cli, "load_settings", broken_settings)
    result = runner.invoke(cli.app, _cli_args(command_name))
    _assert_clean_cli_failure(result)
    assert "simulated configuration failure" in result.output


# ----------------------------------------------------------------------------- CLI Archil failures that already exit cleanly
def test_init_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "open_workshop_disk", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("init"))
    _assert_clean_cli_failure(result)
    assert "Archil error" in result.output


def test_cleanup_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "create_client", lambda settings: object())
    monkeypatch.setattr(archil_client, "cleanup_sandboxes", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("cleanup"))
    _assert_clean_cli_failure(result)
    assert "Archil error" in result.output


def test_report_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: object())
    monkeypatch.setattr(report_module, "publish_report", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("report"))
    _assert_clean_cli_failure(result)
    assert "Could not build the report" in result.output


# ----------------------------------------------------------------------------- CLI Archil failures that currently escape
def _patch_bridge_ready(monkeypatch) -> None:
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: object())


def test_bridge_handles_archil_error_during_setup_without_traceback(runner, monkeypatch):
    _patch_bridge_ready(monkeypatch)
    client = SimpleNamespace(sandboxes=SimpleNamespace(get=_raise_archil))
    monkeypatch.setattr(archil_client, "create_client", lambda settings: client)
    result = runner.invoke(cli.app, _cli_args("bridge"))
    _assert_clean_cli_failure(result)
    assert "Archil" in result.output


def test_bridge_handles_archil_error_while_serving_without_traceback(runner, monkeypatch):
    _patch_bridge_ready(monkeypatch)
    client = SimpleNamespace(sandboxes=SimpleNamespace(get=lambda sandbox_id: object()))
    monkeypatch.setattr(archil_client, "create_client", lambda settings: client)
    monkeypatch.setattr(bridge_module, "run_bridge_stdio", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("bridge"))
    _assert_clean_cli_failure(result)
    assert "Archil" in result.output


def test_run_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(orchestrator_module, "run_job", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("run"))
    _assert_clean_cli_failure(result)
    assert "Archil" in result.output


def test_watch_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: object())
    monkeypatch.setattr(watch_module, "watch_job", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("watch"))
    _assert_clean_cli_failure(result)
    assert "Archil" in result.output


def test_jobs_handles_archil_error_without_traceback(runner, monkeypatch):
    _patch_valid_settings(monkeypatch)
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: object())
    monkeypatch.setattr(workshop_module, "list_jobs", _raise_archil)
    result = runner.invoke(cli.app, _cli_args("jobs"))
    _assert_clean_cli_failure(result)
    assert "Archil" in result.output


@pytest.mark.parametrize("command_name", ["init", "cleanup", "report"])
def test_caught_cli_archil_errors_do_not_leak_secrets(runner, monkeypatch, command_name):
    secret = "key-supersecret123"

    def raise_secret_archil(*args, **kwargs):
        raise archil.ArchilApiError(f"backend rejected {secret}", 500, "internal_error")

    _patch_valid_settings(monkeypatch)
    if command_name == "init":
        monkeypatch.setattr(archil_client, "open_workshop_disk", raise_secret_archil)
    elif command_name == "cleanup":
        monkeypatch.setattr(archil_client, "create_client", lambda settings: object())
        monkeypatch.setattr(archil_client, "cleanup_sandboxes", raise_secret_archil)
    else:
        monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: object())
        monkeypatch.setattr(report_module, "publish_report", raise_secret_archil)

    result = runner.invoke(cli.app, _cli_args(command_name))
    _assert_clean_cli_failure(result)
    assert secret not in result.output


# ----------------------------------------------------------------------------- beginner error paths end-to-end


def _isolate_env(monkeypatch, tmp_path) -> None:
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "err", cli.Console(stderr=True, no_color=True, width=220))
    monkeypatch.setattr(archil, "Archil", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no live Archil")))


def test_beginner_missing_env_file_errors_across_commands(runner, monkeypatch, tmp_path):
    _isolate_env(monkeypatch, tmp_path)
    for args in (["init"], ["doctor"], ["run", "Build app", "--mock"]):
        result = runner.invoke(cli.app, args)
        _assert_clean_cli_failure(result)
        one_line = " ".join(result.output.split())
        assert "ARCHIL_API_KEY is not set" in one_line
        assert "cp .env.example .env" in one_line


@pytest.mark.parametrize(
    ("bad_key", "expected_fragment"),
    [
        ("key-...", "placeholder"),
        ("YOUR-ARCHIL-API-KEY", "placeholder"),
        ("sk-ant-secret-key-1234", "Anthropic API key"),
        ("sk-proj-secret-key-1234", "OpenAI API key"),
        ("key-with spaces", "whitespace"),
        ("\"'key-quoted'\"", "surrounding quotes"),
    ],
)
def test_beginner_malformed_archil_key_prints_fix_without_secret(runner, monkeypatch, tmp_path, bad_key, expected_fragment):
    _isolate_env(monkeypatch, tmp_path)
    env = tmp_path / ".env"
    env.write_text(f"ARCHIL_API_KEY={bad_key}\nELVES_DISK_ID=dsk-1\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["init", "--env-file", str(env)])
    _assert_clean_cli_failure(result)
    one_line = " ".join(result.output.split())
    assert expected_fragment.lower() in one_line.lower()
    if bad_key.startswith("sk-"):
        assert bad_key not in result.output


def test_beginner_claude_not_logged_in_has_login_and_mock_hint(runner, monkeypatch, tmp_path):
    _isolate_env(monkeypatch, tmp_path)
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-valid-1234\nELVES_DISK_ID=dsk-1\n", encoding="utf-8")
    monkeypatch.setattr(orchestrator_module, "create_client", lambda _s: object())
    monkeypatch.setattr(orchestrator_module, "open_workshop_disk", lambda _s: object())
    monkeypatch.setattr(orchestrator_module, "claude_login_method", lambda: None)
    # Claude Code is installed but logged out; CI runners have no `claude` on PATH at all.
    monkeypatch.setattr("elves.preflight.shutil.which", lambda name, *a, **k: f"/fake/bin/{name}")
    monkeypatch.setattr("elves.preflight.bridge_command", lambda: "/fake/bin/elves")

    result = runner.invoke(cli.app, ["run", "Build app", "--env-file", str(env)])
    _assert_clean_cli_failure(result)
    one_line = " ".join(result.output.split())
    assert "claude.ai" in one_line
    assert "/login" in one_line
    assert "--mock" in one_line


@pytest.mark.parametrize(
    ("detail", "exc_mode", "hint_needle"),
    [
        ("", True, "npm install -g @openai/codex"),
        ("Codex is not logged in", False, "codex login"),
    ],
)
def test_beginner_codex_missing_or_unauth_prints_actionable_hint(
    runner, monkeypatch, tmp_path, detail, exc_mode, hint_needle
):
    from elves.brains import ADAPTERS
    from elves.brains.base import AuthStatus

    _isolate_env(monkeypatch, tmp_path)
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-valid-1234\nELVES_DISK_ID=dsk-1\n", encoding="utf-8")
    monkeypatch.setattr(orchestrator_module, "create_client", lambda _s: object())
    monkeypatch.setattr(orchestrator_module, "open_workshop_disk", lambda _s: object())
    monkeypatch.setattr(orchestrator_module, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr("elves.preflight.bridge_command", lambda: "/fake/bin/elves")
    if exc_mode:
        monkeypatch.setattr(
            ADAPTERS["codex"],
            "check_auth",
            lambda runner=None: AuthStatus(False, detail="Codex CLI (`codex`) is not installed or not on PATH"),
        )
    else:
        monkeypatch.setattr(
            ADAPTERS["codex"],
            "check_auth",
            lambda runner=None: AuthStatus(False, detail=detail),
        )

    result = runner.invoke(cli.app, ["run", "Build app", "--team", "claude:1,codex:1", "--env-file", str(env)])
    _assert_clean_cli_failure(result)
    one_line = " ".join(result.output.split())
    assert hint_needle in one_line


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["run"], "Hint:"),
        (["run", "   "], "empty"),
        (["run", "Build app", "--elves", "0"], "between 1 and 19"),
        (["run", "Build app", "--repo", "not-a-url", "--mock"], "https://github.com/owner/repo.git"),
        (["run", "Build app", "--repo", "ftp://example.com/repo.git", "--mock"], "https://github.com/owner/repo.git"),
        (["run", "Build app", "--repo", "--upload-pack=evil", "--mock"], "must not start with '-'"),
    ],
)
def test_beginner_invalid_run_arguments_fail_before_network_with_hints(runner, monkeypatch, tmp_path, args, needle):
    _isolate_env(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, args)
    _assert_clean_cli_failure(result)
    one_line = " ".join(result.output.split())
    assert needle in one_line
