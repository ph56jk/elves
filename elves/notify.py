"""Opt-in completion notifications via ntfy or Telegram Bot API."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from dotenv import dotenv_values

from .archil_client import redact_secrets
from .config import ConfigError
from .models import RunResult
from .report_visuals import format_test_counts
from .term import terminal_safe
from .watch_format import format_elapsed

DEFAULT_NTFY_BASE_URL = "https://ntfy.sh"
DEFAULT_TELEGRAM_BASE_URL = "https://api.telegram.org"
NOTIFY_TIMEOUT_SECONDS = 10.0

TELEGRAM_TOKEN_ENV = "ELVES_TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ID_ENV = "ELVES_TELEGRAM_CHAT_ID"

_NTFY_TOPIC_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_MAX_TITLE_CHARS = 120
_MAX_BODY_CHARS = 1500
_MAX_ERROR_CHARS = 200


@dataclass(frozen=True)
class NotifyTarget:
    """Validated notification destination requested via ``--notify``."""

    kind: Literal["ntfy", "telegram"]
    display: str
    topic: str | None = None


@dataclass(frozen=True, repr=False)
class TelegramCredentials:
    """Credentials resolved for Telegram Bot API delivery (never echoed in ``repr``)."""

    bot_token: str
    chat_id: str

    def __repr__(self) -> str:
        return f"TelegramCredentials(bot_token='[REDACTED]', chat_id={self.chat_id!r})"


def parse_notify_target(spec: str) -> NotifyTarget:
    """Parse and strictly validate a ``--notify`` specification (``ntfy:<topic>`` or ``telegram``)."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("Invalid --notify target '': expected 'ntfy:<topic>' or 'telegram'.")
    lower = raw.lower()
    if lower == "telegram":
        return NotifyTarget(kind="telegram", display="telegram")
    if lower.startswith("telegram:"):
        raise ValueError(
            "Do not pass Telegram tokens or chat IDs on the command line; use '--notify telegram' and set "
            f"{TELEGRAM_TOKEN_ENV} and {TELEGRAM_CHAT_ID_ENV} in .env or the environment."
        )
    if lower.startswith("ntfy:"):
        topic = raw[5:].strip()
        if not topic or ".." in topic or not _NTFY_TOPIC_RE.fullmatch(topic):
            raise ValueError(
                f"Invalid ntfy topic {topic!r}: use 1-64 ASCII letters, digits, '.', '_' or '-' "
                "(no slashes, spaces, or '..')."
            )
        return NotifyTarget(kind="ntfy", topic=topic, display=f"ntfy:{topic}")
    raise ValueError(f"Invalid --notify target {raw!r}: expected 'ntfy:<topic>' or 'telegram'.")


def resolve_telegram_credentials(
    env_file: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> TelegramCredentials:
    """Load Telegram credentials from ``.env`` plus environment overrides without mutating ``os.environ``."""
    values: dict[str, str] = {}
    if env_file is not None:
        path = Path(env_file)
        if path.is_file():
            for key, value in dotenv_values(path).items():
                if key in (TELEGRAM_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV) and value is not None:
                    cleaned = str(value).strip()
                    if cleaned:
                        values[key] = cleaned
    source = os.environ if environ is None else environ
    for key in (TELEGRAM_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV):
        env_val = source.get(key)
        if env_val is not None:
            cleaned = str(env_val).strip()
            if cleaned:
                values[key] = cleaned

    missing = [key for key in (TELEGRAM_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV) if not values.get(key)]
    if missing:
        joined = " and ".join(missing)
        raise ConfigError(
            f"Telegram notification requires {joined} in .env or the environment."
        )
    return TelegramCredentials(
        bot_token=values[TELEGRAM_TOKEN_ENV],
        chat_id=values[TELEGRAM_CHAT_ID_ENV],
    )


def _valid_http_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = terminal_safe(url).strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return cleaned
    return None


def _ascii_header(value: str) -> str:
    collapsed = " ".join(terminal_safe(redact_secrets(value)).splitlines()).strip()
    return "".join(ch if 0x20 <= ord(ch) <= 0x7E else "?" for ch in collapsed)


def _sanitize_single_line(value: str, limit: int) -> str:
    collapsed = " ".join(terminal_safe(redact_secrets(value)).split())
    return collapsed[:limit]


def format_notification(result: RunResult) -> tuple[str, str]:
    """Build sanitized ``(title, body)`` strings summarizing a finished ``RunResult``."""
    status = str(getattr(result, "status", "unknown") or "unknown").strip()
    job_id = str(getattr(result, "job_id", "") or "").strip()
    title = _sanitize_single_line(f"Elves {status}: {job_id}" if job_id else f"Elves {status}", _MAX_TITLE_CHARS)

    lines: list[str] = []
    status_line = f"Status: {status}"
    counts = format_test_counts(getattr(result, "test_counts", None))
    if counts:
        status_line += f" ({counts.replace(' · ', ', ')})"
    else:
        tests_passed = getattr(result, "tests_passed", None)
        if tests_passed is True:
            status_line += " (tests passed)"
        elif tests_passed is False:
            status_line += " (tests failed)"
    lines.append(status_line)

    duration = float(getattr(result, "duration_seconds", 0.0) or 0.0)
    if duration > 0:
        lines.append(f"Duration: {format_elapsed(duration)}")

    app_url = _valid_http_url(getattr(result, "app_url", None))
    if app_url:
        lines.append(f"App: {app_url}")

    report_url = _valid_http_url(getattr(result, "report_url", None))
    if report_url:
        lines.append(f"Report: {report_url}")

    if getattr(result, "bundle_key", None) and job_id:
        lines.append(f"Pull: uv run elves pull {job_id}")

    error = getattr(result, "error", None)
    if status != "done" and error:
        err_line = _sanitize_single_line(str(error), _MAX_ERROR_CHARS)
        if err_line:
            lines.append(f"Error: {err_line}")

    body = redact_secrets(terminal_safe("\n".join(lines))).strip()[:_MAX_BODY_CHARS]
    return title, body


def _scrub_error(message: str, *secrets: str) -> str:
    cleaned = str(message)
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return _sanitize_single_line(cleaned, 300)


def send_notification(
    target: NotifyTarget,
    result: RunResult,
    *,
    env_file: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    ntfy_base_url: str = DEFAULT_NTFY_BASE_URL,
    telegram_base_url: str = DEFAULT_TELEGRAM_BASE_URL,
    timeout: float = NOTIFY_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Deliver a best-effort completion alert to ``target`` without following HTTP redirects."""
    title, body = format_notification(result)
    status = str(getattr(result, "status", "unknown") or "unknown").strip()

    with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport) as client:
        if target.kind == "ntfy":
            assert target.topic is not None
            url = f"{ntfy_base_url.rstrip('/')}/{target.topic}"
            headers: dict[str, str] = {
                "Title": _ascii_header(title) or "Elves notification",
                "Priority": "default" if status == "done" else "high",
                "Tags": "white_check_mark" if status == "done" else "x",
            }
            click_url = _valid_http_url(getattr(result, "report_url", None)) or _valid_http_url(
                getattr(result, "app_url", None)
            )
            if click_url:
                headers["Click"] = _ascii_header(click_url)
            try:
                response = client.post(url, content=body.encode("utf-8"), headers=headers)
            except httpx.HTTPError as exc:
                raise RuntimeError(f"ntfy request failed: {_scrub_error(str(exc))}") from exc
            if response.status_code >= 300:
                snippet = _scrub_error(response.text)
                detail = f": {snippet}" if snippet else ""
                raise RuntimeError(f"ntfy returned HTTP {response.status_code}{detail}")
            return

        creds = resolve_telegram_credentials(env_file=env_file, environ=environ)
        url = f"{telegram_base_url.rstrip('/')}/bot{creds.bot_token}/sendMessage"
        payload = {
            "chat_id": creds.chat_id,
            "text": f"{title}\n\n{body}",
            "disable_web_page_preview": True,
        }
        try:
            response = client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Telegram request failed: {_scrub_error(str(exc), creds.bot_token)}") from exc
        if response.status_code >= 300:
            snippet = _scrub_error(response.text, creds.bot_token)
            detail = f": {snippet}" if snippet else ""
            raise RuntimeError(f"Telegram returned HTTP {response.status_code}{detail}")
