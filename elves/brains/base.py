"""Shared types and safety helpers for headless coding-agent brain adapters."""

from __future__ import annotations

import os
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


_ENV_EXACT = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "SHELL", "TMPDIR"}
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
)
_SECRET_FRAGMENTS = ("API_KEY", "AUTH_TOKEN", "ACCESS_TOKEN", "SECRET", "PASSWORD")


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
    out: dict[str, str] = {}
    for key, value in src.items():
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
    "429",
    "credit balance",
    "insufficient credits",
)


def detect_rate_limit(output: str, exit_code: int | None = None) -> str | None:
    """Return a concise reason when CLI output clearly indicates a rate, quota, or credit limit."""
    del exit_code  # the same phrases are significant at any exit code
    lower = output.lower()
    for phrase in _RATE_LIMIT_PHRASES:
        if phrase in lower:
            return phrase
    return None


def default_auth_runner(command: list[str], *, env: dict[str, str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Run an auth-status command without inheriting stdin or secret environment variables."""
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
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


def bridge_args(job_id: str, agent: str, sandbox_id: str, sandbox_cwd: str, env_file: str | None) -> list[str]:
    """Arguments for the stdio MCP bridge exposed to every brain adapter."""
    args = ["bridge", "--job", job_id, "--agent", agent, "--sandbox", sandbox_id, "--cwd", sandbox_cwd]
    if env_file:
        args += ["--env-file", env_file]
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
    ) -> BrainInvocation:
        """Create invocation-scoped configuration and return the exact command to run."""

    @abstractmethod
    def parse_event(self, line: str) -> list[BrainEvent]:
        """Parse one output line into normalized events."""

    def detect_rate_limit(self, output: str, exit_code: int | None = None) -> str | None:
        """Detect rate, quota, or credit-limit failures in this adapter's output."""
        return detect_rate_limit(output, exit_code)
