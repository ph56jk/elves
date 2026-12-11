"""Pi coding-agent CLI brain adapter."""

from __future__ import annotations

import json
import subprocess
import tempfile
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


class PiAdapter(BrainAdapter):
    """Pi integration using a trusted per-invocation project directory."""

    name = "pi"
    default_model = ""
    binary_name = "pi"
    isolation = "isolated"
    requires_allow_contained = False
    supports_json_schema = False
    enabled = False
    disabled_reason = "not enabled: uses Anthropic API-key billing or unsupported local quota policy"

    def env_allowlist(self, base: dict[str, str] | None = None) -> dict[str, str]:
        return filter_env(base, extra_exact=("PI_CODING_AGENT_DIR",))

    def check_auth(self, runner: Any = None) -> AuthStatus:
        run = runner or default_auth_runner
        command = ["pi", "auth", "check", "--json", "--no-refresh", "--model", "claude-sonnet-4-20250514"]
        try:
            result = run(command, env=self.env_allowlist(), timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            return AuthStatus(False, detail=f"pi auth check failed: {exc}")
        output = result_output(result)
        try:
            info = json.loads(getattr(result, "stdout", "") or output)
        except ValueError:
            info = None
        candidates: list[dict[str, Any]] = []
        if isinstance(info, dict):
            if isinstance(info.get("providers"), list):
                candidates = [item for item in info["providers"] if isinstance(item, dict)]
            elif isinstance(info.get("providers"), dict):
                candidates = [item for item in info["providers"].values() if isinstance(item, dict)]
            elif any(isinstance(value, dict) for value in info.values()):
                candidates = [item for item in info.values() if isinstance(item, dict)]
            else:
                candidates = [info]
        elif isinstance(info, list):
            candidates = [item for item in info if isinstance(item, dict)]
        if candidates:
            chosen = next(
                (
                    item
                    for item in candidates
                    if str(item.get("status", item.get("state", ""))).lower() == "ready" or item.get("ready") is True
                ),
                candidates[0],
            )
            status = str(chosen.get("status", chosen.get("state", ""))).lower()
            ready = chosen.get("ready") is True or status == "ready"
            auth_type = str(chosen.get("authType", chosen.get("auth_type", ""))) or None
            return AuthStatus(
                ready,
                auth_method=auth_type,
                billing_risk=(auth_type or "").lower() == "api_key",
                detail=str(chosen.get("detail", chosen.get("message", ""))),
            )
        lower = output.lower()
        ready = "ready" in lower and "not_ready" not in lower and "not ready" not in lower
        auth_type = "api_key" if "api_key" in lower or "api key" in lower else None
        return AuthStatus(
            ready,
            auth_method=auth_type,
            billing_risk=(auth_type or "").lower() == "api_key",
            detail=output,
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
        workdir.mkdir(parents=True, exist_ok=True)
        project_dir = Path(tempfile.mkdtemp(prefix=f"pi-project-{agent}-", dir=workdir))
        config_dir = project_dir / ".pi"
        config_dir.mkdir()
        args = bridge_args(job_id, agent, sandbox_id, sandbox_cwd, env_file, team=team, read_only=read_only)
        (config_dir / "mcp.json").write_text(json.dumps(mcp_server_config(elves_bin, args)), encoding="utf-8")
        command = [
            "pi",
            "-p",
            "--mode",
            "json",
            "--no-session",
            "--no-extensions",
            "--no-builtin-tools",
            "--no-skills",
            "--no-context-files",
            "--approve",
            "--tools",
            "mcp__elves__*",
        ]
        chosen_model = model or self.default_model
        if chosen_model:
            command += ["--model", chosen_model]
        if effort:
            command += ["--thinking", effort]
        command.append(prompt)
        return BrainInvocation(command=command, env=self.env_allowlist(), cwd=str(project_dir), cleanup_paths=[project_dir])

    def parse_event(self, line: str) -> list[BrainEvent]:
        try:
            event = json.loads(line)
        except ValueError:
            text = line.rstrip("\n")
            return [BrainEvent(kind="text", text=text)] if text.strip() else []
        if not isinstance(event, dict):
            return []
        kind = str(event.get("type", event.get("kind", "")))
        item = event.get("item") if isinstance(event.get("item"), dict) else event
        item_kind = str(item.get("item_type", item.get("type", kind)))
        if item_kind in {"tool_use", "tool_call", "mcp_tool_call"}:
            args = item.get("args", item.get("arguments", item.get("input", {})))
            error = item.get("error")
            return [
                BrainEvent(
                    kind="tool_use",
                    tool=strip_elves_prefix(str(item.get("tool", item.get("name", "")))),
                    args=args if isinstance(args, dict) else {},
                    ok=not error,
                    text=str(error or ""),
                )
            ]
        if kind in {"error", "turn_failed"} or item_kind in {"error", "turn_failed"}:
            return [BrainEvent(kind="error", ok=False, text=str(item.get("message", item.get("error", ""))))]
        if kind in {"result", "completed", "turn.completed"}:
            return [
                BrainEvent(
                    kind="result",
                    ok=not bool(event.get("is_error", event.get("error", False))),
                    text=str(event.get("result", event.get("text", ""))),
                )
            ]
        if kind in {"text", "message", "assistant"}:
            return [BrainEvent(kind="text", text=str(event.get("text", event.get("message", ""))))]
        return []
