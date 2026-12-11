"""Offline tests for opt-in phone notifications (`elves.notify`) and Telegram token isolation."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

import elves.keep_awake as keep_awake_mod
import elves.notify as notify_mod
import elves.orchestrator as orchestrator_mod
import elves.preflight as preflight_mod
from elves.archil_client import redact_secrets
from elves.brain_runner import clean_claude_env
from elves.brains.base import filter_env
from elves.cli import app
from elves.config import ConfigError
from elves.models import RunResult
from elves.notify import (
    TELEGRAM_CHAT_ID_ENV,
    TELEGRAM_TOKEN_ENV,
    NotifyTarget,
    TelegramCredentials,
    format_notification,
    parse_notify_target,
    resolve_telegram_credentials,
    send_notification,
)


def test_parse_notify_target_valid_and_invalid():
    ntfy_target = parse_notify_target("ntfy:elves-abc123")
    assert ntfy_target == NotifyTarget(kind="ntfy", topic="elves-abc123", display="ntfy:elves-abc123")

    ntfy_mixed = parse_notify_target("NTFY:my_Topic-1.2")
    assert ntfy_mixed == NotifyTarget(kind="ntfy", topic="my_Topic-1.2", display="ntfy:my_Topic-1.2")

    assert parse_notify_target("telegram") == NotifyTarget(kind="telegram", display="telegram")
    assert parse_notify_target("TELEGRAM") == NotifyTarget(kind="telegram", display="telegram")

    for bad in ("", "   ", "ntfy:", "ntfy:bad/topic", "ntfy:bad..topic", "ntfy:has space", "ntfy:-leading", "slack:chan"):
        with pytest.raises(ValueError):
            parse_notify_target(bad)

    with pytest.raises(ValueError, match="Do not pass Telegram tokens"):
        parse_notify_target("telegram:123456:secret")


def test_resolve_telegram_credentials_reads_env_file_and_overrides_without_mutating_environ(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"{TELEGRAM_TOKEN_ENV}=1234567:AAFakeTokenValue000000000000000\n{TELEGRAM_CHAT_ID_ENV}=998877\n",
        encoding="utf-8",
    )
    before = dict(os.environ)
    creds = resolve_telegram_credentials(env_file=env_file, environ={})
    assert creds == TelegramCredentials(
        bot_token="1234567:AAFakeTokenValue000000000000000",
        chat_id="998877",
    )
    assert "AAFakeTokenValue" not in repr(creds)
    assert "[REDACTED]" in repr(creds)
    assert dict(os.environ) == before

    overridden = resolve_telegram_credentials(
        env_file=env_file,
        environ={TELEGRAM_TOKEN_ENV: "7654321:AAEnvOverrideToken00000000000000"},
    )
    assert overridden.bot_token == "7654321:AAEnvOverrideToken00000000000000"
    assert overridden.chat_id == "998877"

    with pytest.raises(ConfigError) as exc_info:
        resolve_telegram_credentials(env_file=tmp_path / "missing.env", environ={TELEGRAM_CHAT_ID_ENV: "998877"})
    assert TELEGRAM_TOKEN_ENV in str(exc_info.value)
    assert "998877" not in str(exc_info.value)


def test_notification_secrets_stripped_from_brain_env_and_redacted_in_text():
    raw_token = "123456789:AAFakeTelegramBotToken_1234567890abcd"
    base = {
        "PATH": "/usr/bin",
        "ELVES_MODEL": "sonnet",
        TELEGRAM_TOKEN_ENV: raw_token,
        TELEGRAM_CHAT_ID_ENV: "987654321",
        "TELEGRAM_TOKEN": raw_token,
        "ELVES_NTFY_SECRET": "ntfy-top-secret",
        "CUSTOM_BOT_TOKEN": raw_token,
    }
    filtered = filter_env(base)
    cleaned = clean_claude_env(base)
    for mapping in (filtered, cleaned):
        assert mapping["PATH"] == "/usr/bin"
        assert mapping["ELVES_MODEL"] == "sonnet"
        assert TELEGRAM_TOKEN_ENV not in mapping
        assert TELEGRAM_CHAT_ID_ENV not in mapping
        assert "TELEGRAM_TOKEN" not in mapping
        assert "ELVES_NTFY_SECRET" not in mapping
        assert "CUSTOM_BOT_TOKEN" not in mapping

    redacted_raw = redact_secrets(f"token={raw_token}")
    redacted_url = redact_secrets(f"POST https://api.telegram.org/bot{raw_token}/sendMessage failed")
    assert raw_token not in redacted_raw and "[REDACTED]" in redacted_raw
    assert raw_token not in redacted_url and "[REDACTED]" in redacted_url
    assert redact_secrets("Started at 12:34 on port 8080") == "Started at 12:34 on port 8080"


def test_format_notification_sanitizes_redacts_and_validates_urls():
    raw_token = "123456789:AAFakeTelegramBotToken_1234567890abcd"
    result = RunResult(
        job_id="job-1\x1b]52;c;ZWFzdA==\x07",
        status="failed",
        tests_passed=False,
        test_counts={"passed": 2, "failed": 1, "skipped": 0},
        duration_seconds=65.0,
        app_url="javascript:alert(1)",
        report_url="https://share.archil.invalid/report?t=1",
        error=f"call https://api.telegram.org/bot{raw_token}/sendMessage exploded\nnext line",
    )
    title, body = format_notification(result)
    assert "\x1b" not in title and "\x07" not in title
    assert raw_token not in body and "[REDACTED]" in body
    assert "javascript:" not in body
    assert "Report: https://share.archil.invalid/report?t=1" in body
    assert "Duration: 1m 05s" in body
    assert "2 passed, 1 failed, 0 skipped" in body


def test_send_notification_ntfy_mock_transport_and_errors():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "ok"})

    result = RunResult(
        job_id="job-ntfy",
        status="done",
        tests_passed=True,
        test_counts={"passed": 10, "failed": 0, "skipped": 0},
        duration_seconds=45.0,
        app_url="https://app.example.invalid",
        report_url="https://report.example.invalid",
        bundle_key="jobs/job-ntfy/export/repo.bundle",
    )
    send_notification(
        parse_notify_target("ntfy:elves-room-1"),
        result,
        transport=httpx.MockTransport(handler),
    )
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == "https://ntfy.sh/elves-room-1"
    assert req.headers["Title"] == "Elves done: job-ntfy"
    assert req.headers["Priority"] == "default"
    assert req.headers["Tags"] == "white_check_mark"
    assert req.headers["Click"] == "https://report.example.invalid"
    text = req.content.decode("utf-8")
    assert "Pull: uv run elves pull job-ntfy" in text
    text = req.content.decode("utf-8")
    assert "App: https://app.example.invalid" in text
    assert "10 passed, 0 failed, 0 skipped" in text

    with pytest.raises(RuntimeError, match="HTTP 503"):
        send_notification(
            parse_notify_target("ntfy:elves-room-1"),
            result,
            transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="busy")),
        )

    with pytest.raises(RuntimeError, match="HTTP 302"):
        send_notification(
            parse_notify_target("ntfy:elves-room-1"),
            result,
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(302, headers={"Location": "https://evil.invalid"})
            ),
        )


def test_send_notification_telegram_mock_transport_never_leaks_token():
    token = "987654321:AAFakeTelegramBotToken_SecretPart0000"
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    result = RunResult(
        job_id="job-tg",
        status="done",
        tests_passed=True,
        duration_seconds=12.0,
        app_url="https://app.example.invalid",
    )
    send_notification(
        parse_notify_target("telegram"),
        result,
        environ={TELEGRAM_TOKEN_ENV: token, TELEGRAM_CHAT_ID_ENV: "-10012345"},
        transport=httpx.MockTransport(ok_handler),
    )
    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.loads(req.content.decode("utf-8"))
    assert payload["chat_id"] == "-10012345"
    assert payload["disable_web_page_preview"] is True
    assert "Elves done: job-tg" in payload["text"]

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream failed on {request.url}")

    with pytest.raises(RuntimeError) as exc_info:
        send_notification(
            parse_notify_target("telegram"),
            result,
            environ={TELEGRAM_TOKEN_ENV: token, TELEGRAM_CHAT_ID_ENV: "-10012345"},
            transport=httpx.MockTransport(failing_handler),
        )
    assert token not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    def raising_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    with pytest.raises(RuntimeError) as net_exc:
        send_notification(
            parse_notify_target("telegram"),
            result,
            environ={TELEGRAM_TOKEN_ENV: token, TELEGRAM_CHAT_ID_ENV: "-10012345"},
            transport=httpx.MockTransport(raising_handler),
        )
    assert token not in str(net_exc.value)
    assert "[REDACTED]" in str(net_exc.value)


def test_cli_run_notify_early_validation_and_best_effort_delivery(monkeypatch, tmp_path):
    runner = CliRunner()
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-notify-00000000\nELVES_DISK_ID=disk-n\n", encoding="utf-8")

    preflight_calls: list[str] = []
    run_calls: list[str] = []
    sent: list[tuple[NotifyTarget, str]] = []

    monkeypatch.setattr(preflight_mod, "check_run", lambda *a, **k: preflight_calls.append("checked"))
    monkeypatch.setattr(
        orchestrator_mod,
        "run_job",
        lambda *a, **k: (
            run_calls.append("ran"),
            RunResult(job_id="job-cli-n", status=state["status"], tests_passed=(state["status"] == "done")),
        )[1],
    )

    @contextmanager
    def noop_keep_awake(*_a, **_k):
        yield SimpleNamespace(active=False, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", noop_keep_awake)

    state = {"status": "done", "raise_send": False}

    def fake_send(target, result, **_k):
        if state["raise_send"]:
            raise RuntimeError("boom 123456789:AAFakeTelegramBotToken_1234567890abcd")
        sent.append((target, result.status))

    monkeypatch.setattr(notify_mod, "send_notification", fake_send)

    bad_syntax = runner.invoke(app, ["run", "Build", "--notify", "bad target", "--env-file", str(env)])
    assert bad_syntax.exit_code == 1
    assert not preflight_calls and not run_calls

    missing_tg = runner.invoke(app, ["run", "Build", "--notify", "telegram", "--env-file", str(env)])
    assert missing_tg.exit_code == 1
    assert TELEGRAM_TOKEN_ENV in missing_tg.output
    assert not preflight_calls and not run_calls

    done_ok = runner.invoke(app, ["run", "Build", "--mock", "--notify", "ntfy:test-topic", "--env-file", str(env)])
    assert done_ok.exit_code == 0, done_ok.output
    assert sent[-1] == (NotifyTarget(kind="ntfy", topic="test-topic", display="ntfy:test-topic"), "done")

    state["status"] = "failed"
    failed_ok = runner.invoke(app, ["run", "Build", "--mock", "--notify", "ntfy:test-topic", "--env-file", str(env)])
    assert failed_ok.exit_code == 1
    assert sent[-1] == (NotifyTarget(kind="ntfy", topic="test-topic", display="ntfy:test-topic"), "failed")

    state["status"] = "done"
    state["raise_send"] = True
    warn_done = runner.invoke(app, ["run", "Build", "--mock", "--notify", "ntfy:test-topic", "--env-file", str(env)])
    assert warn_done.exit_code == 0
    assert "Warning:" in warn_done.output
    assert "AAFakeTelegramBotToken" not in warn_done.output
    assert "[REDACTED]" in warn_done.output
