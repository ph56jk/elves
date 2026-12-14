"""Shared types and safety helpers for headless coding-agent brain adapters."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass
class AuthStatus:
    """Normalized authentication state for one brain CLI."""

    logged_in: bool
    auth_method: str | None = None
    billing_risk: bool = False
    detail: str = ""


@dataclass
class BrainEvent:
    """Normalized machine-readable event emitted by a brain CLI."""

    kind: Literal["tool_use", "result", "error", "text"]
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    text: str = ""


@dataclass
class BrainInvocation:
    """Everything needed to start one isolated or contained brain process."""

    command: list[str]
    env: dict[str, str]
    cwd: str
    cleanup_paths: list[Path] = field(default_factory=list)


# Network plumbing, not credentials: behind a proxy or TLS inspection a brain cannot connect without it. The same
# names brain_runner.clean_claude_env() keeps for Santa (tests/test_env_isolation.py checks that the lists agree).
NETWORK_ENV_NAMES = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
_ENV_EXACT = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "SHELL", "TMPDIR", *NETWORK_ENV_NAMES}
_WINDOWS_ENV_EXACT = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
    }
)
_ENV_PREFIXES = ("LC_", "XDG_", "ELVES_")
_SECRET_PREFIXES = (
    "ANTHROPIC_",
    "OPENAI_",
    "OPENROUTER_",
    "GEMINI_",
    "GOOGLE_",
    "AWS_",
    "AZURE_",
    "ARCHIL_",
    "AI_GATEWAY_",
    "DEEPSEEK_",
    "NVIDIA_",
    "GROQ_",
    "CEREBRAS_",
    "XAI_",
    "FIREWORKS_",
    "TOGETHER_",
    "BASETEN_",
    "ZAI_",
    "MISTRAL_",
    "MINIMAX_",
    "MOONSHOT_",
    "KIMI_",
    "META_",
    "OPENCODE_",
    "QWEN_",
    "XIAOMI_",
    "CLOUDFLARE_",
    "ELVES_TELEGRAM_",
    "TELEGRAM_",
    "ELVES_NTFY_",
)
_SECRET_FRAGMENTS = ("API_KEY", "AUTH_TOKEN", "ACCESS_TOKEN", "BOT_TOKEN", "SECRET", "PASSWORD")


def which_absolute(name: str, path: str | None = None) -> str | None:
    """``shutil.which(name)``, searching only the absolute ``PATH`` entries: never the current folder.

    ``shutil.which`` and Windows' own program search resolve an empty or relative entry ('.', '', 'tools', an
    unexpanded '%LOCALAPPDATA%\\bin') against the current folder, and ``elves pull JOB .`` checks agent-written
    files out there: a committed ``claude.exe`` or ``node.exe`` would run on the laptop. The CLI's
    ``NoDefaultCurrentDirectoryInExePath`` guard only keeps the current folder itself out of the search.
    """
    if path is None:
        path = os.environ.get("PATH")
        if path is None:  # unset: the default search path, as exec and shutil.which use
            try:
                path = os.confstr("CS_PATH")
            except (AttributeError, ValueError):
                path = os.defpath
    entries = (entry.strip().strip('"') for entry in (path or "").split(os.pathsep))
    absolute = os.pathsep.join(entry for entry in entries if entry and os.path.isabs(entry))
    found = shutil.which(name, path=absolute) if absolute else None
    if found is None or os.path.dirname(found) == os.curdir:  # without the guard Windows tries '.' first
        return None
    return found


def resolve_cli_binary(name: str) -> str:
    """Resolve ``.cmd`` / ``.exe`` CLI shims on Windows while keeping bare command names on POSIX.

    Only absolute ``PATH`` entries count (:func:`which_absolute`). A ``.cmd`` shim must still go through
    :func:`spawn_argv` before it is started.
    """
    if os.name == "nt":
        return which_absolute(name) or name
    return name


_BATCH_SUFFIXES = (".bat", ".cmd")
# npm's, pnpm's and yarn's cmd-shims end by running their target as  "%dp0%\to\target" %*  or  "%~dp0\to\target" %*
_SHIM_TARGET_RE = re.compile(r'"%~?dp0%?\\*([^"%]+)"\s*%\*', re.IGNORECASE)
# What cmd.exe mangles in the arguments it forwards with %*: a line break ends the command, %NAME% is expanded even
# inside quotes, and & | < > ^ act as operators wherever its own (backslash-unaware) quote tracking ends up outside
# a quoted section. An unknown wrapper may also enable delayed expansion (!NAME!) or run its target inside a
# parenthesized IF/FOR block, so bang and parentheses are unsafe there too.
_CMD_UNSAFE_CHARS = frozenset('\r\n"%&|<>^!()')


class UnsafeBatchArgumentError(OSError):
    """A Windows batch file would receive an argument that cmd.exe cannot pass on intact."""


def _shim_target(shim: Path, depth: int = 0) -> list[str] | None:
    """The command an npm/pnpm/yarn ``.cmd`` shim runs (``[exe]`` or ``[node, script]``); None if unrecognised."""
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = _SHIM_TARGET_RE.findall(text)
    if not matches:
        return None
    target = Path(os.path.normpath(os.path.join(shim.parent, matches[-1].replace("\\", "/"))))
    if not target.is_file():
        return None
    suffix = target.suffix.lower()
    if suffix in (".exe", ".com"):
        return [str(target)]
    if suffix in _BATCH_SUFFIXES:
        return _shim_target(target, depth + 1) if depth < 3 else None
    node = shim.parent / "node.exe"  # the shim prefers a node.exe next to itself, then node on PATH
    interpreter = str(node) if node.is_file() else which_absolute("node")
    return [interpreter, str(target)] if interpreter else None


def spawn_argv(argv: Iterable[str]) -> list[str]:
    """``argv`` as ``subprocess`` should start it: on Windows, never through cmd.exe when that can be avoided.

    Windows starts a ``.cmd`` file (npm installs ``claude.cmd`` and ``codex.cmd``) through cmd.exe, which ends the
    command at the first line break and drops every later argument: a multi-line ``-p`` prompt reached Claude as its
    first line, without ``--tools ""`` or ``--strict-mcp-config``. A bare name is not found there either, since
    CreateProcess only tries ``.exe``. So on Windows the program is looked up the way a shell would, an npm/pnpm/yarn
    shim is replaced by the command it wraps, and any other batch file is refused arguments cmd.exe would mangle.
    Elsewhere ``argv`` is returned unchanged.
    """
    args = [os.fspath(arg) for arg in argv]
    if os.name != "nt" or not args:
        return args
    program = args[0]
    found = program if os.path.dirname(program) else which_absolute(program)
    if found is None:
        stray = shutil.which(program)
        if stray is not None:  # reachable only through the current folder or a relative PATH entry
            raise FileNotFoundError(
                errno.ENOENT,
                f"{program} is on PATH only through the current folder or a relative PATH entry ({stray}), "
                f"and Elves does not start programs from there. Put the folder that holds {program} on PATH "
                "as an absolute path.",
                stray,
            )
        found = program  # not installed: Popen reports it
    if not found.lower().endswith(_BATCH_SUFFIXES):
        return [found, *args[1:]]
    target = _shim_target(Path(found))
    if target is not None:
        return [*target, *args[1:]]
    if any(_CMD_UNSAFE_CHARS.intersection(arg) for arg in args[1:]):
        raise UnsafeBatchArgumentError(
            f"{found} is a Windows batch file, and cmd.exe would cut or rewrite these arguments. "
            "Install the program's native Windows build (an .exe) or put that first on PATH."
        )
    return [found, *args[1:]]


def _is_secret_env_name(name: str) -> bool:
    upper = name.upper()
    compact = upper.replace("_", "").replace("-", "")
    compact_fragments = tuple(fragment.replace("_", "") for fragment in _SECRET_FRAGMENTS)
    return upper.startswith(_SECRET_PREFIXES) or any(fragment in compact for fragment in compact_fragments)


def filter_env(
    base: dict[str, str] | None = None,
    *,
    extra_exact: Iterable[str] = (),
    extra_prefixes: Iterable[str] = (),
) -> dict[str, str]:
    """Build a minimal child environment, with secret denial taking precedence over every allow rule."""
    src = os.environ if base is None else base
    exact = set(_ENV_EXACT) | set(extra_exact)
    prefixes = tuple(_ENV_PREFIXES) + tuple(extra_prefixes)
    on_windows = os.name == "nt"
    win_exact = {item.upper() for item in (exact | _WINDOWS_ENV_EXACT)} if on_windows else set()
    win_prefixes = tuple(prefix.upper() for prefix in prefixes) if on_windows else ()
    out: dict[str, str] = {}
    for key, value in src.items():
        if on_windows:
            upper = key.upper()
            allowed = upper in win_exact or upper.startswith(win_prefixes)
        else:
            allowed = key in exact or key.startswith(prefixes)
        if allowed and not _is_secret_env_name(key):
            out[key] = value
    return out


_RATE_LIMIT_PHRASES = (
    "rate limit",
    "usage limit",
    "quota exhausted",
    "hit your limit",
    "too many requests",
    "credit balance",
    "insufficient credits",
)
_HTTP_429_RE = re.compile(r"(?:http|status|code|error)[^\n]{0,16}\b429\b|\b429\s+(?:too many|rate|error)", re.IGNORECASE)
_HEALTHY_FRAME_TYPES = frozenset({"assistant", "user", "system", "thread.started", "turn.started", "turn.completed"})


def _extract_error_text(line: str) -> str | None:
    """Return error text to scan for rate limits, skipping healthy JSONL telemetry frames."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
    except ValueError:
        return stripped
    if not isinstance(obj, dict):
        return stripped
    frame_type = str(obj.get("type", ""))
    if frame_type == "result":
        if obj.get("is_error") is True:
            return str(obj.get("result") or obj.get("error") or obj.get("message") or "")
        return None
    if frame_type == "rate_limit_event":
        info = obj.get("rate_limit_info") if isinstance(obj.get("rate_limit_info"), dict) else {}
        if str(info.get("status", "")).lower() == "rejected":
            return f"rate limit rejected: {json.dumps(info)}"
        return None
    if frame_type in _HEALTHY_FRAME_TYPES:
        return None
    if frame_type in {"item.started", "item.completed"}:
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        if item.get("type") == "error" or item.get("item_type") == "error" or item.get("error"):
            return str(item.get("message") or item.get("error") or "")
        return None
    if frame_type == "error" or obj.get("error"):
        return str(obj.get("message") or obj.get("error") or stripped)
    return stripped


def detect_rate_limit(output: str, exit_code: int | None = None) -> str | None:
    """Return a concise reason when CLI output clearly indicates a rate, quota, or credit limit."""
    del exit_code
    for line in output.splitlines():
        text = _extract_error_text(line)
        if not text:
            continue
        lower = text.lower()
        for phrase in _RATE_LIMIT_PHRASES:
            if phrase in lower:
                return phrase
        if _HTTP_429_RE.search(text):
            return "http 429"
    return None


def default_auth_runner(command: list[str], *, env: dict[str, str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Run an auth-status command without inheriting stdin or secret environment variables."""
    return subprocess.run(
        spawn_argv(command),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        # The CLIs print UTF-8 whatever the locale (cp1252 on Windows would choke on bytes such as 0x90 in U+0110).
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        check=False,
    )


def result_output(result: Any) -> str:
    """Combined textual output from a subprocess-like fake or real result."""
    return f"{getattr(result, 'stdout', '') or ''}\n{getattr(result, 'stderr', '') or ''}".strip()


def result_exit_code(result: Any) -> int | None:
    """Exit code from either subprocess or small test fakes."""
    code = getattr(result, "returncode", getattr(result, "exit_code", None))
    return code if isinstance(code, int) else None


def bridge_args(
    job_id: str,
    agent: str,
    sandbox_id: str,
    sandbox_cwd: str,
    env_file: str | None,
    *,
    team: list[str] | None = None,
    read_only: bool = False,
) -> list[str]:
    """Arguments for the stdio MCP bridge exposed to every brain adapter."""
    args = ["bridge", "--job", job_id, "--agent", agent, "--sandbox", sandbox_id, "--cwd", sandbox_cwd]
    if env_file:
        args += ["--env-file", env_file]
    if team:
        args += ["--team", ",".join(team)]
    if read_only:
        args.append("--read-only")
    return args


def mcp_server_config(elves_bin: str, args: list[str]) -> dict[str, Any]:
    """Standard MCP server configuration shared by the JSON-file based adapters."""
    return {"mcpServers": {"elves": {"command": elves_bin, "args": args}}}


def strip_elves_prefix(tool: str) -> str:
    """Remove the MCP namespace prefix Claude-style event streams add to Elves tools."""
    return tool.removeprefix("mcp__elves__")


class BrainAdapter(ABC):
    """Common interface implemented by every supported brain CLI."""

    name: str
    default_model: str
    binary_name: str
    isolation: Literal["isolated", "contained", "unsupported"]
    requires_allow_contained: bool
    containment_note: str | None = None  # one user-facing sentence about this adapter's containment boundary
    supports_json_schema: bool = False
    enabled: bool = True
    disabled_reason: str | None = None

    def env_allowlist(self, base: dict[str, str] | None = None) -> dict[str, str]:
        """Return the minimal environment needed by this CLI."""
        return filter_env(base)

    @abstractmethod
    def check_auth(self, runner: Any = None) -> AuthStatus:
        """Check local CLI authentication without running inference."""

    @abstractmethod
    def prepare_invocation(
        self,
        prompt: str,
        *,
        workdir: Path,
        elves_bin: str,
        job_id: str,
        agent: str,
        sandbox_id: str,
        sandbox_cwd: str,
        env_file: str | None,
        model: str | None = None,
        effort: str | None = None,
        team: list[str] | None = None,
        read_only: bool = False,
    ) -> BrainInvocation:
        """Create invocation-scoped configuration and return the exact command to run."""

    @abstractmethod
    def parse_event(self, line: str) -> list[BrainEvent]:
        """Parse one output line into normalized events."""

    def detect_rate_limit(self, output: str, exit_code: int | None = None) -> str | None:
        """Detect rate, quota, or credit-limit failures in this adapter's output."""
        return detect_rate_limit(output, exit_code)
