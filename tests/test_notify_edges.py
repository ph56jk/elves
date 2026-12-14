"""Hostile-edge tests for notification delivery: timeouts, HTTP failures, malformed env and secret containment."""

from __future__ import annotations

import json
import re
import traceback
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from typer.testing import CliRunner

import elves.keep_awake as keep_awake_mod
import elves.orchestrator as orchestrator_mod
import elves.preflight as preflight_mod
from elves.cli import app
from elves.config import ConfigError
from elves.models import RunResult
from elves.notify import (
    TELEGRAM_CHAT_ID_ENV,
    TELEGRAM_TOKEN_ENV,
    format_notification,
    parse_notify_target,
    resolve_telegram_credentials,
    send_notification,
)
from fakes import E2EHarness

TOKEN = "123456789:AAFakeTelegramBotToken_SecretPart0000"
CHAT_ID = "-1001234567890"
OPAQUE_TOKEN = "opaque-token-for-edge-tests"


def _result(**overrides) -> RunResult:
    values = {
        "job_id": "job-notify-edge",
        "status": "done",
        "tests_passed": True,
        "duration_seconds": 12.0,
    }
    values.update(overrides)
    return RunResult(**values)


def _telegram_env(token: str = TOKEN) -> dict[str, str]:
    return {TELEGRAM_TOKEN_ENV: token, TELEGRAM_CHAT_ID_ENV: CHAT_ID}


def _percent_encoded(value: str) -> str:
    return quote(value, safe="")


def _lowercase_percent_hex(value: str) -> str:
    return re.sub(
        r"%[0-9A-Fa-f]{2}",
        lambda match: "%" + match.group(0)[1:].lower(),
        value,
    )


def _assert_secret_absent(text: str, secret: str) -> None:
    encoded = _percent_encoded(secret)
    assert secret not in text
    assert encoded not in text
    assert _lowercase_percent_hex(encoded) not in text


def _exception_material(exc: BaseException) -> str:
    """All text a user or logger can trivially extract from an exception and its chain."""
    parts = ["".join(traceback.format_exception(type(exc), exc, exc.__traceback__))]
    queue = [exc]
    seen: set[int] = set()
    while queue:
        current = queue.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        parts.extend((str(current), repr(current)))
        for attr in ("request", "response"):
            value = getattr(current, attr, None)
            if value is not None:
                parts.extend((str(value), repr(value)))
                url = getattr(value, "url", None)
                if url is not None:
                    parts.append(str(url))
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                queue.append(linked)
    return "\n".join(parts)


def _assert_exception_has_no_secret(exc: BaseException, secret: str) -> None:
    _assert_secret_absent(_exception_material(exc), secret)


def _telegram_exception(handler, token: str = TOKEN) -> BaseException:
    with pytest.raises(RuntimeError) as exc_info:
        send_notification(
            parse_notify_target("telegram"),
            _result(),
            environ=_telegram_env(token),
            transport=httpx.MockTransport(handler),
        )
    return exc_info.value


@pytest.mark.parametrize("spec", [TOKEN, f"ntfy:{TOKEN}"])
def test_invalid_notify_target_never_echoes_token_like_input(spec: str):
    with pytest.raises(ValueError) as exc_info:
        parse_notify_target(spec)

    assert "intentionally not shown" in str(exc_info.value)
    _assert_exception_has_no_secret(exc_info.value, TOKEN)


@pytest.mark.parametrize("timeout_type", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout])
def test_telegram_timeouts_are_wrapped_without_secret_in_message_repr_or_chain(timeout_type):
    def handler(request: httpx.Request) -> httpx.Response:
        raise timeout_type(f"timed out while posting to {request.url}", request=request)

    exc = _telegram_exception(handler)

    assert "Telegram request failed" in str(exc)
    assert exc.__cause__ is None
    assert exc.__context__ is None
    _assert_exception_has_no_secret(exc, TOKEN)


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
def test_telegram_4xx_and_5xx_bodies_cannot_echo_token(status: int):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=f"upstream echoed url={request.url} raw={TOKEN}")

    exc = _telegram_exception(handler)

    assert f"HTTP {status}" in str(exc)
    _assert_exception_has_no_secret(exc, TOKEN)


@pytest.mark.parametrize("failure", ["timeout", "http500", "redirect"])
def test_ntfy_failure_paths_are_unchained_and_scrub_env_token(failure: str):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if failure == "timeout":
            raise httpx.ReadTimeout(f"timed out while posting to {request.url}", request=request)
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": f"https://evil.invalid/{TOKEN}"}, text=TOKEN)
        return httpx.Response(500, text=f"upstream echoed {TOKEN}")

    with pytest.raises(RuntimeError) as exc_info:
        send_notification(
            parse_notify_target("ntfy:failure-edge"),
            _result(),
            environ={TELEGRAM_TOKEN_ENV: TOKEN},
            transport=httpx.MockTransport(handler),
        )

    assert calls == 1
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    _assert_exception_has_no_secret(exc_info.value, TOKEN)


@pytest.mark.parametrize("status", [300, 301, 302, 303, 307, 308])
def test_telegram_redirects_are_errors_not_followed_and_do_not_leak(status: int):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            headers={"Location": f"https://evil.invalid/collect/{TOKEN}"},
            text=f"redirect with token {TOKEN}",
        )

    exc = _telegram_exception(handler)

    assert calls == 1, "a redirect response must never be followed"
    assert f"HTTP {status}" in str(exc)
    _assert_exception_has_no_secret(exc, TOKEN)


def test_http_error_scrubs_double_percent_encoded_token():
    once_encoded = _percent_encoded(TOKEN)
    double_encoded = quote(once_encoded, safe="")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text=f"upstream saw bot{double_encoded}/sendMessage")

    exc = _telegram_exception(handler)

    _assert_exception_has_no_secret(exc, TOKEN)
    assert double_encoded not in str(exc)
    assert "[REDACTED]" in str(exc)


def test_http_error_scrubs_even_fully_percent_encoded_token():
    fully_encoded = "".join(f"%{byte:02x}" for byte in TOKEN.encode("utf-8"))

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text=f"upstream saw bot{fully_encoded}/sendMessage")

    exc = _telegram_exception(handler)

    _assert_exception_has_no_secret(exc, TOKEN)
    assert fully_encoded not in str(exc)
    assert "[REDACTED]" in str(exc)


@pytest.mark.parametrize("uppercase", [True, False])
def test_http_error_scrubs_percent_encoded_token_hex_in_either_case(uppercase: bool):
    encoded = _percent_encoded(TOKEN)
    if not uppercase:
        encoded = _lowercase_percent_hex(encoded)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream saw bot{encoded}/sendMessage")

    exc = _telegram_exception(handler)

    _assert_exception_has_no_secret(exc, TOKEN)
    assert encoded not in str(exc)


@pytest.mark.parametrize(
    "bad_token",
    [
        "bad token with spaces",
        "tökén⚡secret",
        "line\nbreak",
        "token/with/slashes",
        "x%zzsecret",
        "bad\x00token",
    ],
)
def test_malformed_telegram_token_is_rejected_without_echoing_it(bad_token: str):
    with pytest.raises(ConfigError) as exc_info:
        resolve_telegram_credentials(environ=_telegram_env(bad_token))

    assert TELEGRAM_TOKEN_ENV in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    _assert_exception_has_no_secret(exc_info.value, bad_token)


@pytest.mark.parametrize(
    "env",
    [
        {TELEGRAM_CHAT_ID_ENV: CHAT_ID},
        {TELEGRAM_TOKEN_ENV: "   ", TELEGRAM_CHAT_ID_ENV: CHAT_ID},
        {TELEGRAM_TOKEN_ENV: TOKEN},
        {TELEGRAM_TOKEN_ENV: TOKEN, TELEGRAM_CHAT_ID_ENV: "\t"},
    ],
)
def test_missing_or_blank_telegram_env_is_a_clean_config_error(env: dict[str, str]):
    with pytest.raises(ConfigError) as exc_info:
        resolve_telegram_credentials(environ=env)

    assert "Telegram notification requires" in str(exc_info.value)
    _assert_exception_has_no_secret(exc_info.value, TOKEN)


def test_malformed_env_encoding_becomes_config_error_without_file_bytes(tmp_path):
    secret_before_bad_byte = b"abc123456secret"
    env_file = tmp_path / "broken.env"
    env_file.write_bytes(
        b"ELVES_TELEGRAM_BOT_TOKEN=" + secret_before_bad_byte + b"\xffmore\n"
        b"ELVES_TELEGRAM_CHAT_ID=123\n"
    )

    with pytest.raises(ConfigError) as exc_info:
        resolve_telegram_credentials(env_file=env_file, environ={})

    material = _exception_material(exc_info.value)
    assert "Could not parse" in str(exc_info.value)
    assert secret_before_bad_byte.decode() not in material
    assert "\\xff" not in material
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_unclosed_env_quote_is_missing_configuration_not_a_traceback(tmp_path):
    env_file = tmp_path / "unclosed.env"
    env_file.write_text(
        f'{TELEGRAM_TOKEN_ENV}="{TOKEN}\n{TELEGRAM_CHAT_ID_ENV}={CHAT_ID}\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError) as exc_info:
        resolve_telegram_credentials(env_file=env_file, environ={})

    assert TELEGRAM_TOKEN_ENV in str(exc_info.value)
    _assert_exception_has_no_secret(exc_info.value, TOKEN)


def test_unicode_long_title_is_safe_for_ntfy_headers_and_telegram_json():
    job_id = "job-⚡-é-🎁-" + "ümläut-🎄" * 30
    result = _result(job_id=job_id)
    title, _body = format_notification(result)
    assert len(title) <= 120
    assert "⚡" in title

    ntfy_requests: list[httpx.Request] = []

    def ntfy_handler(request: httpx.Request) -> httpx.Response:
        ntfy_requests.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:unicode-edge"),
        result,
        transport=httpx.MockTransport(ntfy_handler),
    )
    header = ntfy_requests[0].headers["Title"]
    header.encode("ascii")
    assert len(header) <= 120

    telegram_requests: list[httpx.Request] = []

    def telegram_handler(request: httpx.Request) -> httpx.Response:
        telegram_requests.append(request)
        return httpx.Response(200, json={"ok": True})

    send_notification(
        parse_notify_target("telegram"),
        result,
        environ=_telegram_env(),
        transport=httpx.MockTransport(telegram_handler),
    )
    payload = json.loads(telegram_requests[0].content.decode("utf-8"))
    assert "⚡" in payload["text"]


def test_unencodable_surrogate_in_title_is_replaced_not_raised():
    result = _result(job_id="job-⚡-\udcff-unencodable")

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:surrogate-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    send_notification(
        parse_notify_target("telegram"),
        result,
        environ=_telegram_env(),
        transport=httpx.MockTransport(ok_handler),
    )


def test_deleted_santa_app_is_marked_offline_and_not_used_as_ntfy_click():
    app_url = "https://3000-offline.example.app"
    result = _result(app_url=app_url, report_url=None, keep_alive_minutes=0)

    _title, body = format_notification(result)

    assert f"App: {app_url} (offline now: Santa's sandbox was deleted)" in body

    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:offline-app-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    assert "Click" not in seen[0].headers


def test_kept_santa_app_remains_the_ntfy_click_fallback():
    app_url = "https://3000-live.example.app"
    result = _result(app_url=app_url, report_url=None, keep_alive_minutes=5)

    _title, body = format_notification(result)

    assert f"App: {app_url}" in body
    assert "offline now" not in body

    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:live-app-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    assert seen[0].headers["Click"] == app_url


def test_report_link_is_preferred_over_an_offline_app_for_ntfy_click():
    app_url = "https://3000-offline.example.app"
    report_url = "https://share.invalid/report-offline"
    result = _result(app_url=app_url, report_url=report_url, keep_alive_minutes=0)
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:offline-report-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    assert seen[0].headers["Click"] == report_url


def test_malformed_bracketed_urls_are_ignored_instead_of_aborting_notification():
    result = _result(
        app_url="https://[broken-ipv6/app",
        report_url="https://[broken-ipv6/report",
    )

    _title, body = format_notification(result)
    assert "broken-ipv6" not in body

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:bad-url-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    send_notification(
        parse_notify_target("telegram"),
        result,
        environ=_telegram_env(),
        transport=httpx.MockTransport(ok_handler),
    )


def test_very_long_unicode_body_is_bounded_in_chars_and_utf8_bytes():
    long_url = "https://share.invalid/report/" + "⚡" * 3000
    result = _result(app_url=long_url, report_url=long_url)

    _title, body = format_notification(result)

    assert len(body) <= 1500
    assert len(body.encode("utf-8")) <= 4096

    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:long-body-edge"),
        result,
        transport=httpx.MockTransport(ok_handler),
    )
    assert len(seen[0].content) <= 4096
    seen[0].content.decode("utf-8")  # strict decode: byte truncation must not split a multibyte character


@pytest.mark.parametrize("duration", [float("nan"), float("inf")])
def test_nonfinite_duration_does_not_abort_notification(duration: float):
    title, body = format_notification(_result(duration_seconds=duration))

    assert title.startswith("Elves done:")
    assert "Duration:" not in body


def test_exact_env_token_is_scrubbed_from_notification_payload_even_without_regex_shape():
    result = _result(
        job_id=f"job-{OPAQUE_TOKEN}",
        status="failed",
        tests_passed=False,
        error=f"runner printed {OPAQUE_TOKEN} before exiting",
    )
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    send_notification(
        parse_notify_target("telegram"),
        result,
        environ=_telegram_env(OPAQUE_TOKEN),
        transport=httpx.MockTransport(ok_handler),
    )

    payload_text = json.loads(seen[0].content.decode("utf-8"))["text"]
    _assert_secret_absent(payload_text, OPAQUE_TOKEN)
    assert "[REDACTED]" in payload_text


def test_secret_redaction_happens_before_title_and_error_truncation():
    result = _result(
        job_id=f"job-{'x' * 100}{OPAQUE_TOKEN}",
        status="failed",
        tests_passed=False,
        error=f"{'e' * 180}{OPAQUE_TOKEN}",
    )
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    send_notification(
        parse_notify_target("telegram"),
        result,
        environ=_telegram_env(OPAQUE_TOKEN),
        transport=httpx.MockTransport(ok_handler),
    )

    payload_text = json.loads(seen[0].content.decode("utf-8"))["text"]
    _assert_secret_absent(payload_text, OPAQUE_TOKEN)
    assert OPAQUE_TOKEN[:8] not in payload_text, "a truncation boundary must not leak a secret prefix"


def test_ntfy_delivery_tolerates_and_redacts_malformed_surrogate_env_token():
    bad_token = "bad\udcff token"
    result = _result(status="failed", tests_passed=False, error=f"runner printed {bad_token}")
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:malformed-env-edge"),
        result,
        environ={TELEGRAM_TOKEN_ENV: bad_token},
        transport=httpx.MockTransport(ok_handler),
    )

    request_text = seen[0].content.decode("utf-8")
    assert bad_token not in request_text
    assert "[REDACTED]" in request_text


def test_ntfy_redacts_token_loaded_only_from_env_file(tmp_path):
    env_file = tmp_path / "telegram.env"
    env_file.write_text(f"{TELEGRAM_TOKEN_ENV}={OPAQUE_TOKEN}\n", encoding="utf-8")
    result = _result(status="failed", tests_passed=False, error=f"runner printed {OPAQUE_TOKEN}")
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    send_notification(
        parse_notify_target("ntfy:env-file-redaction"),
        result,
        env_file=env_file,
        environ={},
        transport=httpx.MockTransport(ok_handler),
    )

    request_text = seen[0].content.decode("utf-8")
    _assert_secret_absent(request_text, OPAQUE_TOKEN)
    assert "[REDACTED]" in request_text


def _install_notification_transport(monkeypatch, handler) -> None:
    real_client = httpx.Client

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client_factory)


def _patch_quick_cli_run(monkeypatch, run_result: RunResult | None = None) -> list[str]:
    calls: list[str] = []
    result = _result() if run_result is None else run_result
    monkeypatch.setattr(preflight_mod, "check_run", lambda *args, **kwargs: calls.append("preflight"))
    monkeypatch.setattr(
        orchestrator_mod,
        "run_job",
        lambda *args, **kwargs: (calls.append("run"), result)[1],
    )

    @contextmanager
    def noop_keep_awake(*_args, **_kwargs):
        yield SimpleNamespace(active=False, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", noop_keep_awake)
    return calls


def _cli_env_file(tmp_path: Path) -> Path:
    env_file = tmp_path / "notify-edge.env"
    env_file.write_text("ARCHIL_API_KEY=key-notify-edge-offline\nELVES_DISK_ID=disk-notify-edge\n", encoding="utf-8")
    return env_file


@pytest.mark.parametrize("failure", ["timeout", "http400", "http500", "redirect"])
def test_cli_notification_failure_is_warning_only_and_never_leaks(monkeypatch, tmp_path, failure: str):
    calls = _patch_quick_cli_run(monkeypatch)
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout(f"timed out while posting to {request.url}", request=request)
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": f"https://evil.invalid/{TOKEN}"}, text=TOKEN)
        status = 400 if failure == "http400" else 500
        return httpx.Response(status, text=f"upstream echoed {request.url} and {TOKEN}")

    _install_notification_transport(monkeypatch, handler)
    result = CliRunner().invoke(
        app,
        ["run", "Build", "--mock", "--notify", "telegram", "--env-file", str(_cli_env_file(tmp_path)), "--no-keep-awake"],
    )

    assert result.exit_code == 0, result.output
    assert calls == ["preflight", "run"]
    assert "Warning: could not send telegram notification" in result.output
    assert "Traceback" not in result.output
    _assert_secret_absent(result.output, TOKEN)


@pytest.mark.parametrize("bad_token", ["bad token with spaces", "tökén⚡secret", "line\nbreak"])
def test_cli_malformed_telegram_env_fails_cleanly_before_run(monkeypatch, tmp_path, bad_token: str):
    calls = _patch_quick_cli_run(monkeypatch)
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, bad_token)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)

    result = CliRunner().invoke(
        app,
        ["run", "Build", "--mock", "--notify", "telegram", "--env-file", str(_cli_env_file(tmp_path)), "--no-keep-awake"],
    )

    assert result.exit_code == 1
    assert calls == []
    assert "Traceback" not in result.output
    assert TELEGRAM_TOKEN_ENV in result.output
    _assert_secret_absent(result.output, bad_token)


def test_cli_notification_failure_does_not_change_failed_job_exit(monkeypatch, tmp_path):
    _patch_quick_cli_run(monkeypatch, _result(status="failed", tests_passed=False, error="integration failed"))
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream echoed {request.url}")

    _install_notification_transport(monkeypatch, handler)
    result = CliRunner().invoke(
        app,
        ["run", "Build", "--mock", "--notify", "telegram", "--env-file", str(_cli_env_file(tmp_path)), "--no-keep-awake"],
    )

    assert result.exit_code == 1
    assert "Warning: could not send telegram notification" in result.output
    assert "Traceback" not in result.output
    _assert_secret_absent(result.output, TOKEN)


def test_cli_env_file_corrupted_during_run_is_warning_only(monkeypatch, tmp_path):
    env_file = _cli_env_file(tmp_path)
    secret_fragment = b"corrupted-token-fragment"
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)
    monkeypatch.setattr(preflight_mod, "check_run", lambda *args, **kwargs: None)

    def run_then_corrupt_env(*args, **kwargs):
        env_file.write_bytes(
            b"ELVES_TELEGRAM_BOT_TOKEN=" + secret_fragment + b"\xffmore\nELVES_TELEGRAM_CHAT_ID=1\n"
        )
        return _result()

    monkeypatch.setattr(orchestrator_mod, "run_job", run_then_corrupt_env)

    @contextmanager
    def noop_keep_awake(*_args, **_kwargs):
        yield SimpleNamespace(active=False, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", noop_keep_awake)

    result = CliRunner().invoke(
        app,
        ["run", "Build", "--mock", "--notify", "telegram", "--env-file", str(env_file), "--no-keep-awake"],
    )

    assert result.exit_code == 0, result.output
    assert "Warning: could not send telegram notification" in result.output
    assert "Traceback" not in result.output
    assert secret_fragment.decode() not in result.output
    _assert_secret_absent(result.output, TOKEN)


def test_cli_unicode_title_and_very_long_unicode_body_deliver_without_raising(monkeypatch, tmp_path):
    long_url = "https://share.invalid/report/" + "⚡" * 3000
    run_result = _result(job_id="job-⚡-é-🎁-" + "ümläut-🎄" * 30, app_url=long_url, report_url=long_url)
    calls = _patch_quick_cli_run(monkeypatch, run_result)
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    _install_notification_transport(monkeypatch, ok_handler)
    result = CliRunner().invoke(
        app,
        [
            "run",
            "Build",
            "--mock",
            "--notify",
            "ntfy:unicode-long-edge",
            "--env-file",
            str(_cli_env_file(tmp_path)),
            "--no-keep-awake",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == ["preflight", "run"]
    assert "Sent completion alert" in result.output
    assert "Traceback" not in result.output
    assert len(seen) == 1
    assert len(seen[0].content) <= 4096
    seen[0].headers["Title"].encode("ascii")
    _assert_secret_absent(result.output, TOKEN)


def test_cli_real_offline_run_does_not_offer_a_deleted_app_as_ntfy_click(monkeypatch, tmp_path):
    """`--keep-alive 0` deletes Santa before the alert, so the notification must not present the app as live."""
    harness = E2EHarness(monkeypatch)
    real_run_job = orchestrator_mod.run_job

    def offline_run_job(settings, task, **kwargs):
        kwargs.update(client=harness.world, disk=harness.world.disk, live_interval=0.05, verify_url=True)
        return real_run_job(settings, task, **kwargs)

    monkeypatch.setattr(orchestrator_mod, "run_job", offline_run_job)
    monkeypatch.setattr(preflight_mod, "check_run", lambda *args, **kwargs: None)

    @contextmanager
    def noop_keep_awake(*_args, **_kwargs):
        yield SimpleNamespace(active=False, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", noop_keep_awake)
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    _install_notification_transport(monkeypatch, ok_handler)
    result = CliRunner().invoke(
        app,
        [
            "run",
            harness.TASK,
            "--notify",
            "ntfy:offline-app-e2e",
            "--keep-alive",
            "0",
            "--env-file",
            str(_cli_env_file(tmp_path)),
            "--no-keep-awake",
        ],
    )

    assert result.exit_code == 0, result.output[-4000:]
    assert len(seen) == 1
    body = seen[0].content.decode("utf-8")
    app_line = next(line for line in body.splitlines() if line.startswith("App: "))
    assert "offline now: Santa's sandbox was deleted" in app_line
    app_url = app_line.removeprefix("App: ").split(" ", 1)[0]
    assert seen[0].headers["Click"] != app_url
    assert "shared-reports" in seen[0].headers["Click"]


def test_cli_real_offline_run_survives_telegram_timeout(monkeypatch, tmp_path):
    """The whole CLI + real orchestrator path stays warning-only on the fake Archil end-to-end world."""
    harness = E2EHarness(monkeypatch)
    real_run_job = orchestrator_mod.run_job

    def offline_run_job(settings, task, **kwargs):
        kwargs.update(client=harness.world, disk=harness.world.disk, live_interval=0.05, verify_url=True)
        return real_run_job(settings, task, **kwargs)

    monkeypatch.setattr(orchestrator_mod, "run_job", offline_run_job)
    monkeypatch.setattr(preflight_mod, "check_run", lambda *args, **kwargs: None)

    @contextmanager
    def noop_keep_awake(*_args, **_kwargs):
        yield SimpleNamespace(active=False, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", noop_keep_awake)
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, CHAT_ID)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out while posting to {request.url}", request=request)

    _install_notification_transport(monkeypatch, timeout_handler)
    result = CliRunner().invoke(
        app,
        [
            "run",
            harness.TASK,
            "--notify",
            "telegram",
            "--env-file",
            str(_cli_env_file(tmp_path)),
            "--no-keep-awake",
        ],
    )

    assert result.exit_code == 0, result.output[-4000:]
    assert "Warning: could not send telegram notification" in result.output
    assert "Traceback" not in result.output
    _assert_secret_absent(result.output, TOKEN)
