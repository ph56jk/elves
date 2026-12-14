"""Turn exceptions into short, user-facing error messages."""

from __future__ import annotations

import re

import archil
import httpx  # archil's HTTP client: its transport errors are not OSError subclasses

from .archil_client import redact_secrets
from .config import ConfigError
from .orchestrator import OrchestratorError
from .preflight import DISK_NOT_FOUND_HINT, PreflightError, claude_install_command
from .santa import PlanningError

MAX_ERROR_CHARS = 400

_NETWORK_HINT = "Check your network connection, then try again; the Archil or Claude service may be temporarily unreachable."
_SANDBOX_NAMING_RULES = (
    "Use 1-63 lowercase letters, digits and hyphens, starting and ending with a letter or digit."
)


def _one_line(text: object) -> str:
    return " ".join(str(text).split()).strip()


def _final(text: str) -> str:
    return redact_secrets(_one_line(text))[:MAX_ERROR_CHARS]


def _finish(message: str, hint: str | None = None) -> tuple[str, str | None]:
    return _final(message), _final(hint) if hint else None


def _detail(exc: BaseException) -> str:
    return _one_line(str(exc))


def _with_detail(prefix: str, detail: str) -> str:
    return f"{prefix}: {detail}" if detail else prefix


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _network_plan_limited(status: object, code: str, detail: str) -> bool:
    if status != 403:
        return False
    compact = _compact(f"{code} {detail}")
    return (
        "networkplanrequired" in compact
        or "planrequired" in compact
        or "planlimit" in compact
        or "insufficientplan" in compact
        or "upgraderequired" in compact
        or ("network" in compact and "plan" in compact)
    )


def _name_rejected(status: object, code: str, detail: str) -> bool:
    compact_code = _compact(code)
    if any(
        marker in compact_code
        for marker in (
            "invalidname",
            "nameinvalid",
            "nametaken",
            "namealreadyexists",
            "namerejected",
            "duplicatename",
            "nameconflict",
        )
    ):
        return True
    text = detail.lower()
    has_problem = "name" in text and any(
        marker in text
        for marker in (
            "invalid",
            "not valid",
            "taken",
            "already exists",
            "rejected",
            "must use",
            "must be",
            "must start",
            "must end",
            "may only",
            "lowercase",
            "alphanumeric",
        )
    )
    if "sandbox name" in text and has_problem:
        return True
    return status in (400, 409, 422) and has_problem


def _format_archil_error(exc: archil.ArchilError) -> tuple[str, str | None]:
    status = getattr(exc, "status", None)
    code = str(getattr(exc, "code", None) or "")
    detail = _detail(exc)

    if _network_plan_limited(status, code, detail):
        return _finish(
            _with_detail("Archil plan limits do not allow this request", detail),
            "Check your Archil plan limits or choose a network configuration included in your plan.",
        )
    if _name_rejected(status, code, detail):
        if "disk" in detail.lower():
            return _finish(
                _with_detail("Archil rejected the disk name", detail),
                "A disk called elves-workshop probably exists already: put its id on the ELVES_DISK_ID= line "
                "in .env and run `uv run elves init` again.",
            )
        return _finish(_with_detail("Archil rejected the sandbox name", detail), _SANDBOX_NAMING_RULES)
    if status in (401, 403):
        return _finish(
            _with_detail(f"Archil refused the request (HTTP {status})", detail),
            "Check ARCHIL_API_KEY in your .env file or environment, then try again.",
        )
    if status == 404:
        return _finish(_with_detail("Archil could not find the requested disk or sandbox", detail), DISK_NOT_FOUND_HINT)
    if status == 429:
        return _finish(
            _with_detail("Archil rate limit reached (HTTP 429)", detail),
            "Wait a moment before retrying, or run fewer elves in parallel.",
        )

    parts = []
    if status is not None:
        parts.append(f"HTTP {status}")
    if code:
        parts.append(code)
    prefix = "Archil error" + (" (" + ", ".join(parts) + ")" if parts else "")
    return _finish(
        _with_detail(prefix, detail),
        "Check the Archil service status and try again; run `elves cleanup` if sandboxes may have been left behind.",
    )


def _format_config_error(exc: ConfigError) -> tuple[str, str | None]:
    detail = _detail(exc)
    lower = detail.lower()
    if "archil_api_key" in lower:
        hint = "Add ARCHIL_API_KEY to your .env file or environment, then try again."
    elif "elves_disk_id" in lower:
        hint = "Run `elves init` to create the workshop disk, or set ELVES_DISK_ID."
    else:
        hint = "Check your .env file and Elves configuration."
    return _finish(detail or "Configuration error.", hint)


def _format_planning_error(exc: PlanningError) -> tuple[str, str | None]:
    detail = _detail(exc)
    prefix = "Santa could not produce a valid plan"
    message = detail if detail.lower().startswith(prefix.lower()) else _with_detail(prefix, detail)
    return _finish(message, "Try again; if planning keeps failing, simplify or clarify the task.")


def _format_orchestrator_error(exc: OrchestratorError) -> tuple[str, str | None]:
    detail = _detail(exc)
    lower = detail.lower()
    if "claude" in lower and "not installed" in lower:
        hint = (
            f"Install Claude Code (`{claude_install_command()}`), run `claude` and log in with your claude.ai account, "
            "then retry; or try the pipeline without Claude using --mock."
        )
    elif "claude" in lower and "not logged in" in lower:
        hint = (
            "Run `claude` and type /login to log in with your claude.ai account (check with `claude auth status`), "
            "then retry; or use --mock."
        )
    # Before the merge branch: install and test output may name packages such as merge-descriptors.
    elif lower.startswith("integration install"):
        hint = "Open the job report to see the install output (a misspelled or unpublished package fails the install)."
    elif lower.startswith("integration tests timed out"):
        hint = "The test command never exited: make the tests close every server, timer or watcher they start."
    elif "codex" in lower and "not installed" in lower:
        hint = (
            "Install Codex CLI (`npm install -g @openai/codex`), run `codex login` with your ChatGPT account, "
            "or omit `codex` from `--team`."
        )
    elif "codex" in lower and "not logged in" in lower:
        hint = (
            "Run `codex login` with your ChatGPT subscription (check with `codex login status`), "
            "or omit `codex` from `--team`."
        )
    elif "integration tests failed" in lower or "tests failed" in lower:
        hint = "Open the job report or run the integration test command locally to inspect the failure."
    elif "merge" in lower and ("conflict" in lower or "failed" in lower):
        hint = "Try again with a smaller task or clearer file ownership so the elves do not edit the same files."
    elif "could not set up elves" in lower:
        hint = "Try again; if the problem persists, run `elves cleanup` and check the Archil service."
    else:
        hint = "Try running the job again; use `elves cleanup` if sandboxes may have been left behind."
    return _finish(_with_detail("The job failed", detail), hint)


def _is_missing_claude(exc: FileNotFoundError) -> bool:
    filename = getattr(exc, "filename", None)
    if filename:
        basename = str(filename).replace("\\", "/").rsplit("/", 1)[-1].lower()
        if basename in ("claude", "claude.exe"):
            return True
    text = str(exc).lower()
    if "claude" not in text:
        return False
    return re.search(r"(?:^|[\s'\"/\\])claude(?:\.exe)?(?:$|[\s'\".\\])", text) is not None


def _format_os_error(exc: OSError) -> tuple[str, str | None]:
    detail = _detail(exc)
    if isinstance(exc, (PermissionError, IsADirectoryError)):
        return _finish(
            _with_detail("Could not access a local file", detail),
            "Check that the file named above exists and that you can write to it (for example `ls -l .env`).",
        )
    if isinstance(exc, (FileNotFoundError, FileExistsError)):
        # Something is missing or already there (a mistyped job id, a job without a git bundle, a non-empty pull
        # destination, a local file): the message names it, and the network hint below would point elsewhere
        return _finish(detail or ("Not found." if isinstance(exc, FileNotFoundError) else "Already exists."))
    if isinstance(exc, TimeoutError):
        prefix = "Network operation timed out"
    elif isinstance(exc, ConnectionError):
        prefix = "Network connection failed"
    else:
        prefix = "Network or operating-system error"
    return _finish(_with_detail(prefix, detail), _NETWORK_HINT)


def format_friendly_error(exc: BaseException) -> tuple[str, str | None]:
    """Return ``(message, hint)`` for ``exc``; the hint is ``None`` when no fix is known.

    Messages are single-line, secret-redacted, and at most 400 characters. ``KeyboardInterrupt``
    deliberately has no friendly mapping so interrupt handling remains the caller's job. A generic
    exception raised ``from`` a known one (for example a ``ConfigError``) borrows that cause's message
    and hint, so the actionable root cause is not lost.
    """
    known = _format_known(exc)
    if known is not None:
        return known
    if not isinstance(exc, KeyboardInterrupt):
        cause, seen = exc.__cause__, {id(exc)}
        while cause is not None and id(cause) not in seen and len(seen) < 8:
            seen.add(id(cause))
            known = _format_known(cause)
            if known is not None:
                return known
            cause = cause.__cause__
    return _finish(f"{type(exc).__name__}: {_detail(exc)}")


def _format_known(exc: BaseException) -> tuple[str, str | None] | None:
    if isinstance(exc, FileNotFoundError) and _is_missing_claude(exc):
        return _finish(
            "Claude Code (`claude`) was not found on PATH.",
            f"Install Claude Code (`{claude_install_command()}`) and log in with a claude.ai account, then try again; "
            "or use --mock, which needs no Claude.",
        )
    if isinstance(exc, PreflightError):
        return _finish(_detail(exc) or "Configuration error.", exc.hint)
    if isinstance(exc, ConfigError):
        return _format_config_error(exc)
    if isinstance(exc, archil.ArchilError):
        return _format_archil_error(exc)
    if isinstance(exc, PlanningError):
        return _format_planning_error(exc)
    if isinstance(exc, OrchestratorError):
        return _format_orchestrator_error(exc)
    if isinstance(exc, httpx.TransportError):  # DNS failure, refused connection, TLS error, timeout
        prefix = "Timed out talking to Archil" if isinstance(exc, httpx.TimeoutException) else "Could not reach Archil"
        return _finish(_with_detail(prefix, _detail(exc)), _NETWORK_HINT)
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return _format_os_error(exc)
    return None
