"""Devin CLI brain adapter."""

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
    mcp_server_config,
    result_exit_code,
    result_output,
    strip_elves_prefix,
)


class DevinAdapter(BrainAdapter):
    """Contained Devin integration using a per-invocation project directory."""

    name = "devin"
    default_model = ""
    binary_name = "devin"
    isolation = "contained"
    requires_allow_contained = True
    containment_note = (
        "Devin uses a per-invocation project directory; --sandbox covers exec-tool processes only, "
        "so file and agent tools are not disabled."
    )
    supports_json_schema = False
    enabled = False
    disabled_reason = "not enabled: contained only with commercial Max plan billing risk"

    def check_auth(self, runner: Any = None) -> AuthStatus:
        run = runner or default_auth_runner
        try:
            result = run(["devin", "auth", "status"], env=self.env_allowlist(), timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            return AuthStatus(False, detail=f"devin auth status failed: {exc}")
        output = result_output(result)
        lower = output.lower()
        logged_in = False
        plan = ""
        try:
            info = json.loads(getattr(result, "stdout", "") or output)
        except ValueError:
            info = None
        if isinstance(info, dict):
            logged_in = bool(info.get("logged_in", info.get("loggedIn", info.get("authenticated", False))))
            plan = str(info.get("plan", info.get("subscription", ""))).lower()
        else:
            logged_in = (
                ("logged in" in lower or "authenticated" in lower or "max plan" in lower)
                and "not logged in" not in lower
                and "unauthenticated" not in lower
            )
            plan = "max" if "max plan" in lower else ""
        if not logged_in and result_exit_code(result) not in (0, None):
            return AuthStatus(False, detail=output or "Devin is not logged in")
        if not logged_in:
            return AuthStatus(False, detail=output or "Devin is not logged in")
        detail = "commercial max plan; usage is metered by the Devin account" if "max" in plan else (
            "commercial Devin account usage; verify acceptable cost before inference"
        )
        return AuthStatus(True, auth_method="devin", billing_risk=True, detail=detail)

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
        del effort  # Devin has no documented reasoning-effort flag.
        workdir.mkdir(parents=True, exist_ok=True)
        project_dir = Path(tempfile.mkdtemp(prefix=f"devin-project-{agent}-", dir=workdir))
        config_dir = project_dir / ".devin"
        config_dir.mkdir()
        args = bridge_args(job_id, agent, sandbox_id, sandbox_cwd, env_file, team=team, read_only=read_only)
        (config_dir / "mcp_config.local.json").write_text(
            json.dumps(mcp_server_config(elves_bin, args)), encoding="utf-8"
        )
        command = [
            "devin",
            "-p",
            "--permission-mode",
            "dangerous",
            "--process-model",
            "in-process",
            "--sandbox",
        ]
        chosen_model = model or self.default_model
        if chosen_model:
            command += ["--model", chosen_model]
        command += ["--", prompt]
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
        if kind in {"tool_use", "tool_call", "mcp_tool_call"}:
            args = event.get("args", event.get("arguments", event.get("input", {})))
            return [
                BrainEvent(
                    kind="tool_use",
                    tool=strip_elves_prefix(str(event.get("tool", event.get("name", "")))),
                    args=args if isinstance(args, dict) else {},
                    ok=not bool(event.get("error")),
                    text=str(event.get("error", "")),
                )
            ]
        if kind in {"error", "turn_failed"}:
            return [BrainEvent(kind="error", ok=False, text=str(event.get("message", event.get("error", ""))))]
        if kind in {"result", "completed", "turn.completed"}:
            return [
                BrainEvent(
                    kind="result",
                    ok=not bool(event.get("is_error", event.get("error", False))),
                    text=str(event.get("result", event.get("text", ""))),
                )
            ]
        return []
