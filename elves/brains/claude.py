"""Claude Code brain adapter."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .base import (
    AuthStatus,
    BrainAdapter,
    BrainEvent,
    BrainInvocation,
    bridge_args,
    default_auth_runner,
    filter_env,
    mcp_server_config,
    result_output,
    strip_elves_prefix,
)


class ClaudeAdapter(BrainAdapter):
    """Invocation-scoped Claude Code integration using stream-json output."""

    name = "claude"
    default_model = "sonnet"
    binary_name = "claude"
    isolation = "isolated"
    requires_allow_contained = False
    supports_json_schema = True
    enabled = True
    disabled_reason = None

    def env_allowlist(self, base: dict[str, str] | None = None) -> dict[str, str]:
        return filter_env(base, extra_exact=("CLAUDE_CONFIG_DIR",))

    def check_auth(self, runner: Any = None) -> AuthStatus:
        run = runner or default_auth_runner
        env = self.env_allowlist()
        try:
            result = run(["claude", "auth", "status"], env=env, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            return AuthStatus(False, detail=f"claude auth status failed: {exc}")
        output = result_output(result)
        try:
            info = json.loads(getattr(result, "stdout", "") or output)
        except ValueError:
            return AuthStatus(False, detail=output or "claude auth status did not return JSON")
        if not isinstance(info, dict):
            return AuthStatus(False, detail="claude auth status returned non-object JSON")
        method = str(info.get("authMethod")) if info.get("authMethod") is not None else None
        if info.get("loggedIn") and method == "claude.ai":
            return AuthStatus(True, auth_method=method, detail="Claude subscription login")
        detail = "Claude is not logged in" if not info.get("loggedIn") else f"unsupported auth method: {method}"
        return AuthStatus(
            False,
            auth_method=method,
            billing_risk=method in {"api_key", "apiKey", "api-key"},
            detail=detail,
        )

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
        args = bridge_args(job_id, agent, sandbox_id, sandbox_cwd, env_file, team=team, read_only=read_only)
        workdir.mkdir(parents=True, exist_ok=True)
        mcp_path = workdir / f"mcp-{agent}.json"
        mcp_path.write_text(json.dumps(mcp_server_config(elves_bin, args)), encoding="utf-8")
        command = [
            "claude",
            "-p",
            prompt,
            "--tools",
            "",
            "--mcp-config",
            str(mcp_path),
            "--strict-mcp-config",
            "--allowedTools",
            "mcp__elves__*",
            "--model",
            model or self.default_model,
            "--disable-slash-commands",
        ]
        if effort:
            command += ["--effort", effort]
        command += ["--output-format", "stream-json", "--verbose"]
        return BrainInvocation(command=command, env=self.env_allowlist(), cwd=str(workdir), cleanup_paths=[mcp_path])

    def parse_event(self, line: str) -> list[BrainEvent]:
        try:
            event = json.loads(line)
        except ValueError:
            text = line.rstrip("\n")
            return [BrainEvent(kind="text", text=text)] if text.strip() else []
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "assistant":
            out: list[BrainEvent] = []
            content = event.get("message", {}).get("content", [])
            if not isinstance(content, list):
                return out
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    args = block.get("input") if isinstance(block.get("input"), dict) else {}
                    out.append(
                        BrainEvent(
                            kind="tool_use",
                            tool=strip_elves_prefix(str(block.get("name", ""))),
                            args=args,
                        )
                    )
                elif block.get("type") == "text":
                    out.append(BrainEvent(kind="text", text=str(block.get("text", ""))))
            return out
        if kind == "result":
            return [
                BrainEvent(
                    kind="result",
                    ok=not bool(event.get("is_error", False)),
                    text=str(event.get("result", event.get("text", ""))),
                )
            ]
        if kind == "error":
            return [BrainEvent(kind="error", ok=False, text=str(event.get("error", event.get("message", ""))))]
        return []
