"""Opt-in completion notifications via ntfy or Telegram Bot API."""

from __future__ import annotations

import math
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
_TELEGRAM_TOKEN_SAFE_RE = re.compile(r"[A-Za-z0-9:_-]+")
_MAX_TITLE_CHARS = 120
_MAX_BODY_CHARS = 1500
_MAX_BODY_BYTES = 4096  # ntfy's message-size limit; Telegram's higher character limit is already below this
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
                "Invalid ntfy topic: use 1-64 ASCII letters, digits, '.', '_' or '-' "
                "(no slashes, spaces, or '..'). The value is intentionally not shown."
            )
        return NotifyTarget(kind="ntfy", topic=topic, display=f"ntfy:{topic}")
    raise ValueError(
        "Invalid --notify target: expected 'ntfy:<topic>' or 'telegram'. The value is intentionally not shown."
    )


def _telegram_config_values(
    env_file: Path | str | None,
    environ: Mapping[str, str] | None,
) -> dict[str, str]:
    values: dict[str, str] = {}
    if env_file is not None:
        path = Path(env_file)
        if path.is_file():
            parse_error: str | None = None
            parsed_values = None
            try:
                parsed_values = dotenv_values(path)
            except Exception as exc:  # dotenv decoding/parser errors must not carry file bytes into repr(exc)
                parse_error = type(exc).__name__
            if parse_error is not None:
                raise ConfigError(
                    f"Could not parse {path} for Telegram notifications ({parse_error}); "
                    "fix the malformed .env without printing its secret values."
                )
            assert parsed_values is not None
            for key, value in parsed_values.items():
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
    return values


def resolve_telegram_credentials(
    env_file: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> TelegramCredentials:
    """Load Telegram credentials from ``.env`` plus environment overrides without mutating ``os.environ``."""
    values = _telegram_config_values(env_file, environ)
    missing = [key for key in (TELEGRAM_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV) if not values.get(key)]
    if missing:
        joined = " and ".join(missing)
        raise ConfigError(
            f"Telegram notification requires {joined} in .env or the environment."
        )
    token = values[TELEGRAM_TOKEN_ENV]
    if not _TELEGRAM_TOKEN_SAFE_RE.fullmatch(token):
        raise ConfigError(
            f"{TELEGRAM_TOKEN_ENV} is malformed; use the token exactly as Telegram issued it "
            "(ASCII letters, digits, ':', '_' and '-'). The value is intentionally not shown."
        )
    return TelegramCredentials(
        bot_token=token,
        chat_id=values[TELEGRAM_CHAT_ID_ENV],
    )


def _valid_http_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = terminal_safe(url).strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return None
    try:
        parsed = urlparse(cleaned)
    except ValueError:  # malformed bracketed hosts raise instead of returning a false parse
        return None
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return cleaned
    return None


def _utf8_safe(value: str) -> str:
    """Replace lone surrogates and other unencodable code points so delivery cannot raise while encoding."""
    return value.encode("utf-8", "replace").decode("utf-8")


def _truncate_utf8(value: str, max_chars: int, max_bytes: int) -> str:
    """Truncate by characters and UTF-8 bytes without splitting a multibyte character at the byte limit."""
    text = _utf8_safe(value[:max_chars])
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", "ignore")


def _ascii_header(value: str) -> str:
    collapsed = " ".join(terminal_safe(redact_secrets(value)).splitlines()).strip()
    return "".join(ch if 0x20 <= ord(ch) <= 0x7E else "?" for ch in collapsed)


def _sanitize_single_line(value: str, limit: int, secrets: tuple[str, ...] = ()) -> str:
    cleaned = _redact_secret_variants(value, *secrets)
    collapsed = " ".join(_utf8_safe(terminal_safe(redact_secrets(cleaned))).split())
    return collapsed[:limit]


def _santa_stays_up(result: RunResult) -> bool:
    """Whether Santa's sandbox (and therefore its exposed app/dashboard URLs) intentionally remains up."""
    try:
        return int(getattr(result, "keep_alive_minutes", 0) or 0) > 0
    except (TypeError, ValueError, OverflowError):
        return False


def format_notification(result: RunResult, *, secrets: tuple[str, ...] = ()) -> tuple[str, str]:
    """Build sanitized ``(title, body)`` strings summarizing a finished ``RunResult``."""
    status = str(getattr(result, "status", "unknown") or "unknown").strip()
    job_id = str(getattr(result, "job_id", "") or "").strip()
    title = _sanitize_single_line(
        f"Elves {status}: {job_id}" if job_id else f"Elves {status}",
        _MAX_TITLE_CHARS,
        secrets,
    )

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
    if math.isfinite(duration) and duration > 0:
        lines.append(f"Duration: {format_elapsed(duration)}")

    app_url = _valid_http_url(getattr(result, "app_url", None))
    if app_url:
        availability = "" if _santa_stays_up(result) else " (offline now: Santa's sandbox was deleted)"
        lines.append(f"App: {app_url}{availability}")

    report_url = _valid_http_url(getattr(result, "report_url", None))
    if report_url:
        lines.append(f"Report: {report_url}")

    if getattr(result, "bundle_key", None) and job_id:
        lines.append(f"Pull: uv run elves pull {job_id}")

    error = getattr(result, "error", None)
    if status != "done" and error:
        err_line = _sanitize_single_line(str(error), _MAX_ERROR_CHARS, secrets)
        if err_line:
            lines.append(f"Error: {err_line}")

    body_text = _redact_secret_variants("\n".join(lines), *secrets)
    body = redact_secrets(terminal_safe(body_text)).strip()
    return title, _truncate_utf8(body, _MAX_BODY_CHARS, _MAX_BODY_BYTES)


def _percent_hex_pair(byte: int) -> str:
    return "".join(
        f"[{ch.lower()}{ch.upper()}]" if ch.isalpha() else ch for ch in f"{byte:02X}"
    )


def _secret_pattern(secret: str) -> re.Pattern[str]:
    """Match a secret verbatim, percent-encoded, or double-percent-encoded (hex in either case)."""
    parts: list[str] = []
    for char in secret:
        literal = re.escape(char)
        try:
            raw_bytes = char.encode("utf-8")
            encoded = "".join("%" + _percent_hex_pair(byte) for byte in raw_bytes)
            double_encoded = "".join("%25" + _percent_hex_pair(byte) for byte in raw_bytes)
        except UnicodeEncodeError:  # lone surrogate: only the verbatim Python string form can occur
            parts.append(literal)
        else:
            parts.append(f"(?:{literal}|{encoded}|{double_encoded})")
    return re.compile("".join(parts))


def _redact_secret_variants(text: str, *secrets: str) -> str:
    """Redact a secret verbatim and in the percent-encoded forms in which servers and httpx may echo it."""
    cleaned = str(text)
    for secret in secrets:
        if secret:
            cleaned = _secret_pattern(secret).sub("[REDACTED]", cleaned)
    return cleaned


def _scrub_error(message: str, *secrets: str) -> str:
    cleaned = _redact_secret_variants(str(message), *secrets)
    return _sanitize_single_line(cleaned, 300)


def _response_text(response: httpx.Response) -> str:
    try:
        return response.text
    except Exception:  # an unreadable error body must not mask the HTTP status or interrupt the run
        return ""


def _post_notification(
    client: httpx.Client,
    url: str,
    label: str,
    secrets: tuple[str, ...],
    **kwargs,
) -> httpx.Response:
    """POST through httpx, converting transport failures to unchained, secret-scrubbed ``RuntimeError``s."""
    failed = False
    detail = ""
    try:
        response = client.post(url, **kwargs)
    except Exception as exc:  # notification is best-effort; InvalidURL is deliberately outside httpx.HTTPError
        failed = True
        detail = _scrub_error(str(exc), *secrets)
    if failed:
        message = f"{label} request failed"
        if detail:
            message += f": {detail}"
        raise RuntimeError(message)
    return response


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
    secrets: list[str] = []
    creds: TelegramCredentials | None = None
    if target.kind == "telegram":
        creds = resolve_telegram_credentials(env_file=env_file, environ=environ)
        secrets.append(creds.bot_token)
    else:
        configured_token = _telegram_config_values(env_file, environ).get(TELEGRAM_TOKEN_ENV)
        if configured_token:
            secrets.append(configured_token)
    secret_tuple = tuple(secrets)
    title, body = format_notification(result, secrets=secret_tuple)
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
            app_click_url = _valid_http_url(getattr(result, "app_url", None)) if _santa_stays_up(result) else None
            click_url = _valid_http_url(getattr(result, "report_url", None)) or app_click_url
            if click_url:
                headers["Click"] = _ascii_header(_redact_secret_variants(click_url, *secret_tuple))
            response = _post_notification(
                client,
                url,
                "ntfy",
                secret_tuple,
                content=body.encode("utf-8", "replace"),
                headers=headers,
            )
            if response.status_code >= 300:
                snippet = _scrub_error(_response_text(response), *secret_tuple)
                detail = f": {snippet}" if snippet else ""
                raise RuntimeError(f"ntfy returned HTTP {response.status_code}{detail}")
            return

        assert creds is not None
        url = f"{telegram_base_url.rstrip('/')}/bot{creds.bot_token}/sendMessage"
        payload = {
            "chat_id": creds.chat_id,
            "text": f"{title}\n\n{body}",
            "disable_web_page_preview": True,
        }
        response = _post_notification(client, url, "Telegram", secret_tuple, json=payload)
        if response.status_code >= 300:
            snippet = _scrub_error(_response_text(response), *secret_tuple)
            detail = f": {snippet}" if snippet else ""
            raise RuntimeError(f"Telegram returned HTTP {response.status_code}{detail}")
