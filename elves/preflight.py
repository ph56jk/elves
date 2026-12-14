"""First-run preflight checks: clear, fixable errors before any sandbox exists.

The checks here are local (the ``.env`` file, the shell environment, ``PATH``) or explain an answer Archil already
gave. None of them creates a disk or a sandbox, and none of them prints a secret value: only variable names.
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from dotenv import dotenv_values

from .config import ConfigError, Settings, require_disk_id, update_env_disk_id

WORKSHOP_DISK_NAME = "elves-workshop"
DEFAULT_REGION = Settings().archil_region
PLACEHOLDER_KEYS = frozenset(
    {
        "key-...",
        "...",
        "key-",
        "your-archil-api-key",
        "your_archil_api_key",
        "your-api-key",
        "your_api_key",
        "changeme",
        "replace-me",
    }
)
CLAUDE_INSTALL_COMMAND_POSIX = "curl -fsSL https://claude.ai/install.sh | bash"
# Anthropic's installer for Windows PowerShell (code.claude.com/docs/en/setup). The bash line fails there: `curl` is
# an alias of Invoke-WebRequest, which rejects -fsSL, and there is no `bash` to pipe into.
CLAUDE_INSTALL_COMMAND_WINDOWS = "irm https://claude.ai/install.ps1 | iex"


def claude_install_command(platform: str | None = None) -> str:
    """The official one-line Claude Code installer for ``platform`` (default: this machine's ``sys.platform``)."""
    return CLAUDE_INSTALL_COMMAND_WINDOWS if (platform or sys.platform) == "win32" else CLAUDE_INSTALL_COMMAND_POSIX


# What every "install Claude Code" hint shows (doctor, run errors, hands): the command for the OS Elves runs on.
CLAUDE_INSTALL_COMMAND = claude_install_command()


def elves_command(args: str = "", root: Path | None = None) -> str:
    """How to type ``elves ARGS`` in ``root`` (default: the current directory), for a hint to copy.

    In an Elves clone (the README's run-for-real path) `uv sync` does not activate the venv, so a bare `elves` is
    "not recognized" in PowerShell and "command not found" in bash: the command there is `uv run elves ARGS`, as the
    README says. Anywhere else the hint keeps `elves ARGS`, the command `uv tool install` or pip puts on PATH.
    """
    from .demo import in_source_checkout

    command = "uv run elves" if in_source_checkout(root) else "elves"
    return f"{command} {args}" if args else command


# Anthropic credentials and provider switches. clean_claude_env() strips all of them from every brain on purpose.
ANTHROPIC_AUTH_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)
DISK_NOT_FOUND_HINT = (
    "If it is the workshop disk, it was deleted or lives in another region: make ARCHIL_REGION match the region "
    "where you ran `elves init`, or empty the ELVES_DISK_ID= line in .env and run `uv run elves init` again."
)


class PreflightError(ConfigError):
    """A first-run problem with a concrete fix; ``hint`` says what to do next."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


def _clean(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def env_file_path(env_file: Path | str | None = None) -> Path:
    """The ``.env`` file a command reads: the given path, else ``./.env`` in the current directory."""
    return Path(env_file) if env_file is not None else Path.cwd() / ".env"


def _read_env_file(path: Path) -> dict[str, str | None]:
    try:
        return dict(dotenv_values(path)) if path.is_file() else {}
    except (OSError, UnicodeDecodeError):
        return {}


# ----------------------------------------------------------------------------- Archil settings


def check_archil_key(settings: Settings, env_file: Path | str | None = None) -> None:
    """Fail with the exact file to edit when the key is missing or still the ``.env.example`` placeholder."""
    path = env_file_path(env_file)
    key = settings.archil_api_key
    if not key:
        if not path.is_file():
            raise PreflightError(
                f"ARCHIL_API_KEY is not set and there is no {path} (looked for {path.resolve()}; "
                "see .env.example).",
                "In the repository root run `cp .env.example .env`, put your Archil API key on its "
                "ARCHIL_API_KEY= line, then retry.",
            )
        raise PreflightError(
            f"ARCHIL_API_KEY is not set in {path} or in your shell (see .env.example).",
            f"Put your Archil API key on the ARCHIL_API_KEY= line of {path}, then retry.",
        )
    lower_key = key.lower()
    if lower_key in PLACEHOLDER_KEYS:
        raise PreflightError(
            f"ARCHIL_API_KEY still has a placeholder value ({key!r}) from .env.example.",
            f"Replace it in {path} with your real Archil API key, then retry.",
        )
    if key.startswith("sk-ant-"):
        raise PreflightError(
            "ARCHIL_API_KEY looks like an Anthropic API key, not an Archil API key (Elves never prints secret values).",
            f"Put your Archil API key (starts with `key-`) on the ARCHIL_API_KEY= line of {path}; Claude uses your local claude.ai login.",
        )
    if key.startswith("sk-"):
        raise PreflightError(
            "ARCHIL_API_KEY looks like an OpenAI API key, not an Archil API key (Elves never prints secret values).",
            f"Put your Archil API key (starts with `key-`) on the ARCHIL_API_KEY= line of {path}, then retry.",
        )
    if (
        any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in key)
        or (len(key) >= 2 and key[0] == key[-1] and key[0] in {"'", '"'})
    ):
        raise PreflightError(
            f"ARCHIL_API_KEY in {path} contains whitespace, control characters, or surrounding quotes (value omitted).",
            f"Set ARCHIL_API_KEY=<key-without-spaces-or-quotes> on its line in {path}, then retry.",
        )


def known_regions() -> tuple[str, ...]:
    """Regions the installed archil SDK knows; empty (and nothing is checked) if it does not expose them."""
    try:
        from archil._regions import _REGION_URLS
    except Exception:
        return ()
    return tuple(_REGION_URLS)


def region_error(region: str, regions: Iterable[str] = ()) -> PreflightError:
    listed = ", ".join(regions)
    return PreflightError(
        f"ARCHIL_REGION={region!r} is not an Archil region" + (f" (valid: {listed})." if listed else "."),
        f"Set ARCHIL_REGION in .env to the region of your Archil account (default {DEFAULT_REGION}), "
        "and `unset ARCHIL_REGION` if your shell exports another value.",
    )


def check_region(settings: Settings) -> None:
    regions = known_regions()
    if regions and settings.archil_region not in regions:
        raise region_error(settings.archil_region, regions)


def shell_only_settings(env_file: Path | str | None = None, environ: Mapping[str, str] | None = None) -> list[str]:
    """Archil settings whose shell value differs from what bridge and mock-elf child processes will use.

    Those children get a scrubbed environment and read only ``env_file`` (``clean_claude_env`` drops ``ARCHIL_*``),
    so a value that lives only in the shell would make them talk to Archil differently from the orchestrator.
    """
    env = os.environ if environ is None else environ
    file_values = _read_env_file(env_file_path(env_file))
    names = []
    for var, default in (("ARCHIL_API_KEY", None), ("ARCHIL_REGION", DEFAULT_REGION)):
        shell = _clean(env.get(var))
        if shell and shell != (_clean(file_values.get(var)) or default):
            names.append(var)
    return names


def check_env_file_matches_shell(env_file: Path | str | None = None) -> None:
    names = shell_only_settings(env_file)
    if names:
        path = env_file_path(env_file)
        raise PreflightError(
            f"{' and '.join(names)} is exported in your shell but missing from (or different in) {path}; "
            "the per-elf bridges and mock elves read only that file, so the run would fail after creating sandboxes.",
            f"Put the same value in {path}, or run `unset {' '.join(names)}`, then retry.",
        )


# ----------------------------------------------------------------------------- local commands


def bridge_command() -> str | None:
    """The ``elves`` executable Claude starts as its MCP bridge: next to this Python, else on ``PATH``."""
    sibling = Path(sys.executable).parent / "elves"
    for candidate in (sibling, sibling.with_name("elves.exe")):
        if candidate.exists():
            return str(candidate)
    return shutil.which("elves")


def check_bridge_command() -> None:
    if bridge_command() is None:
        raise PreflightError(
            f"The `elves` command is not installed next to {sys.executable} or on PATH; "
            "Claude starts it as the MCP bridge for every elf.",
            "Install Elves into a virtualenv and run that copy: `uv sync && uv run elves ...`, or "
            "`python3.12 -m venv .venv && .venv/bin/pip install -e . && .venv/bin/elves ...`.",
        )


def _demo_hint() -> str:
    """Point a first-time user without a key at the offline demo, but only when a recording ships with Elves."""
    try:
        from .snapshot import bundled_snapshots

        bundled = bundled_snapshots()
    except Exception:
        return ""
    if not bundled:
        return ""
    return f" No key yet? `{elves_command('demo')}` replays a recorded real run offline (no sandbox, no LLM)."


def check_archil_key_or_point_at_demo(settings: Settings, env_file: Path | str | None = None) -> None:
    """``check_archil_key`` for the CLI: a missing or placeholder key also points at ``elves demo``."""
    try:
        check_archil_key(settings, env_file)
    except PreflightError as exc:
        exc.hint = (exc.hint or "") + _demo_hint()
        raise


def check_run(settings: Settings, env_file: Path | str | None, *, mock: bool) -> None:
    """Everything ``elves run`` can check locally before it talks to Archil or Claude."""
    check_archil_key_or_point_at_demo(settings, env_file)
    check_region(settings)
    require_disk_id(settings)
    if not mock:
        check_bridge_command()


# ----------------------------------------------------------------------------- Claude Code


def anthropic_vars_present(environ: Mapping[str, str] | None = None) -> list[str]:
    """Names (never values) of Anthropic credential or provider variables set in the shell."""
    env = os.environ if environ is None else environ
    return [name for name in ANTHROPIC_AUTH_VARS if _clean(env.get(name))]


def claude_auth_problem(
    method: str | None, *, installed: bool | None = None, environ: Mapping[str, str] | None = None
) -> str:
    """Why Claude Code cannot be used for a real run; always names the claude.ai login Elves needs."""
    if method is None and installed is None:
        installed = shutil.which("claude") is not None
    if method is None and installed is False:
        text = (
            "Claude Code (`claude`) is not installed or not on PATH; real runs need it logged in "
            "with a claude.ai account"
        )
    else:
        text = "Claude Code is not logged in with a claude.ai account" + (f" (auth method: {method})" if method else "")
    ignored = anthropic_vars_present(environ)
    if ignored:
        text += f"; {', '.join(ignored)} is set in your shell, but Elves ignores it on purpose"
    return text + ". Elves never uses API keys or tokens."


def claude_notices(environ: Mapping[str, str] | None = None) -> list[str]:
    """One-line notes for a run that is logged in correctly but has Anthropic variables in the shell."""
    ignored = anthropic_vars_present(environ)
    if not ignored:
        return []
    return [f"Note: {', '.join(ignored)} is set in your shell; Elves ignores it and uses your claude.ai login."]


# ----------------------------------------------------------------------------- the workshop disk


def open_disk_or_explain(settings: Settings, opener: Callable[[Settings], Any]) -> Any:
    """Open the configured workshop disk; turn a 404 into a message that says how to get out of it."""
    import archil

    try:
        return opener(settings)
    except archil.ArchilError as exc:
        if getattr(exc, "status", None) != 404:
            raise
        raise PreflightError(
            f"Workshop disk ELVES_DISK_ID={settings.elves_disk_id} was not found in region "
            f"{settings.archil_region}.",
            DISK_NOT_FOUND_HINT,
        ) from exc


def pick_workshop_disk(found: list[Any], region: str) -> Any | None:
    """The one existing ``elves-workshop`` disk to reuse, ``None`` to create one, or an error if it is ambiguous."""
    if len(found) > 1:
        raise PreflightError(
            f"{len(found)} disks named {WORKSHOP_DISK_NAME} exist in {region}: "
            + ", ".join(str(getattr(d, "id", "?")) for d in found)
            + ".",
            "Put the one you want on the ELVES_DISK_ID= line in .env and run `uv run elves init` again.",
        )
    return found[0] if found else None


def save_disk_id(env_file: Path | str, disk_id: str) -> None:
    """Write ``ELVES_DISK_ID``; if that fails, say which line to add by hand (the disk already exists)."""
    try:
        update_env_disk_id(Path(env_file), disk_id)
    except OSError as exc:
        raise PreflightError(
            f"Workshop disk {disk_id} is ready, but {env_file} could not be written ({exc.strerror or exc}).",
            f"Add this line to {env_file} yourself: ELVES_DISK_ID={disk_id}",
        ) from exc


# ----------------------------------------------------------------------------- sandboxes and Ctrl+C


def describe_sandboxes(boxes: Iterable[Any]) -> str:
    """``"5 sandbox(es) from 2 job(s): job-a (3), job-b (2)"`` for a cleanup confirmation."""
    jobs: Counter[str] = Counter()
    for box in boxes:
        labels = getattr(box, "labels", None)
        if not isinstance(labels, Mapping):
            labels = (getattr(box, "kwargs", None) or {}).get("labels") or {}
        jobs[str(labels.get("job") or "?")] += 1
    total = sum(jobs.values())
    if not total:
        return "no Elves sandboxes"
    return f"{total} sandbox(es) from {len(jobs)} job(s): " + ", ".join(f"{job} ({n})" for job, n in sorted(jobs.items()))


def guard_cleanup_from_ctrl_c(job_id: str, warn: Callable[[str], None]) -> Callable[[], None]:
    """While cleanup runs, swallow the first extra Ctrl+C (with a warning) and quit on the next one.

    Returns a function that restores the previous SIGINT handler. Call it from the main thread only.
    """
    presses = 0

    def handler(signum: int, frame: Any) -> None:
        nonlocal presses
        presses += 1
        if presses == 1:
            warn(
                f"Still cleaning up job {job_id}; press Ctrl+C again to quit and leave the rest to "
                f"`uv run elves cleanup --job {job_id}`."
            )
            return
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGINT, handler)

    def restore() -> None:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)

    return restore
