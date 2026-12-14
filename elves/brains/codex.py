"""OpenAI Codex CLI brain adapter."""

from __future__ import annotations

import json
import os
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
    resolve_cli_binary,
    result_output,
    spawn_argv,
    strip_elves_prefix,
)

_CACHED_STRIPPED_CATALOG: str | None = None


def strip_model_catalog(raw_json: str) -> str:
    """Return a Codex model catalog JSON string with local patch, shell, and search tools stripped."""
    data = json.loads(raw_json)
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        raise ValueError("Codex model catalog JSON has no models list")
    for model in models:
        if not isinstance(model, dict):
            continue
        model["apply_patch_tool_type"] = None
        model["shell_type"] = "disabled"
        model["supports_search_tool"] = False
        model["experimental_supported_tools"] = []
        if "node_repl_disabled" in model:
            model["node_repl_disabled"] = True
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def load_isolated_model_catalog(*, env: dict[str, str] | None = None, runner: Any = None) -> str | None:
    """Query `codex debug models` once and return the stripped catalog JSON, or None if unavailable."""
    global _CACHED_STRIPPED_CATALOG
    if runner is None and _CACHED_STRIPPED_CATALOG is not None:
        return _CACHED_STRIPPED_CATALOG

    run = runner or (
        lambda cmd, *, env, timeout: subprocess.run(
            spawn_argv(cmd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
        )
    )
    try:
        res = run([resolve_cli_binary("codex"), "debug", "models"], env=env, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(res, "returncode", 1) != 0:
        return None
    stdout = getattr(res, "stdout", "") or ""
    if not stdout.strip():
        return None
    try:
        stripped = strip_model_catalog(stdout)
    except (ValueError, TypeError):
        return None
    if runner is None:
        _CACHED_STRIPPED_CATALOG = stripped
    return stripped


class CodexAdapter(BrainAdapter):
    """Isolated Codex integration using model_catalog_json tool stripping, --disable flags, and MCP overrides."""

    name = "codex"
    default_model = ""
    binary_name = "codex"
    isolation = "isolated"
    requires_allow_contained = False
    supports_json_schema = True
    enabled = True
    disabled_reason = None

    DISABLED_FEATURES: tuple[str, ...] = (
        "shell_tool",
        "unified_exec",
        "unified_exec_tty",
        "shell_snapshot",
        "apps",
        "browser_use",
        "computer_use",
        "view_image",
        "plugins",
        "hooks",
    )

    def env_allowlist(self, base: dict[str, str] | None = None) -> dict[str, str]:
        return filter_env(base, extra_exact=("CODEX_HOME",))

    def check_auth(self, runner: Any = None) -> AuthStatus:
        run = runner or default_auth_runner
        try:
            result = run([resolve_cli_binary("codex"), "login", "status"], env=self.env_allowlist(), timeout=30)
        except FileNotFoundError:
            return AuthStatus(False, detail="Codex CLI (`codex`) is not installed or not on PATH")
        except (OSError, subprocess.SubprocessError) as exc:
            return AuthStatus(False, detail=f"codex login status failed: {exc}")
        output = result_output(result)
        lower = output.lower()
        if "api key" in lower or "api-key" in lower:
            return AuthStatus(
                logged_in="logged in" in lower and "not logged in" not in lower,
                auth_method="api key",
                billing_risk=True,
                detail="Codex API-key auth can incur pay-per-use billing",
            )
        if "chatgpt" in lower and "logged in" in lower and "not logged in" not in lower:
            if runner is None and load_isolated_model_catalog(env=self.env_allowlist()) is None:
                return AuthStatus(
                    False,
                    auth_method="chatgpt",
                    billing_risk=False,
                    detail="codex debug models failed; cannot strip built-in apply_patch tool",
                )
            return AuthStatus(True, auth_method="chatgpt", billing_risk=False, detail="ChatGPT subscription login")
        if "not logged in" in lower:
            return AuthStatus(False, detail="Codex is not logged in")
        return AuthStatus(False, detail=output or "Codex is not logged in")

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
        env = self.env_allowlist()
        empty_dir = Path(tempfile.mkdtemp(prefix=f"codex-empty-{agent}-", dir=workdir))
        cleanup_paths: list[Path] = [empty_dir]
        args = bridge_args(job_id, agent, sandbox_id, sandbox_cwd, env_file, team=team, read_only=read_only)
        command = [
            resolve_cli_binary("codex"),
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            *[arg for feature in self.DISABLED_FEATURES for arg in ("--disable", feature)],
            "-s",
            "read-only",
            "-C",
            str(empty_dir),
            "-c",
            f"mcp_servers.elves.command={json.dumps(elves_bin)}",
            "-c",
            f"mcp_servers.elves.args={json.dumps(args)}",
            "-c",
            "mcp_servers.elves.enabled=true",
            "-c",
            f"mcp_servers.elves.default_tools_approval_mode={json.dumps('approve')}",
        ]
        catalog_json = load_isolated_model_catalog(env=env)
        if catalog_json is not None:
            catalog_path = workdir / f"codex-isolated-catalog-{agent}.json"
            catalog_path.write_text(catalog_json, encoding="utf-8")
            if os.name != "nt":
                os.chmod(catalog_path, 0o600)
            cleanup_paths.append(catalog_path)
            command += ["-c", f"model_catalog_json={json.dumps(str(catalog_path))}"]
        chosen_model = model or self.default_model
        if chosen_model:
            command += ["-m", chosen_model]
        if effort:
            command += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
        command.append(prompt)
        return BrainInvocation(command=command, env=env, cwd=str(empty_dir), cleanup_paths=cleanup_paths)

    @staticmethod
    def _arguments(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    def parse_event(self, line: str) -> list[BrainEvent]:
        try:
            event = json.loads(line)
        except ValueError:
            text = line.rstrip("\n")
            return [BrainEvent(kind="text", text=text)] if text.strip() else []
        if not isinstance(event, dict):
            return []
        event_type = event.get("type")
        if event_type == "error":
            return [BrainEvent(kind="error", ok=False, text=str(event.get("message", event.get("error", ""))))]
        if event_type == "turn.completed":
            return [BrainEvent(kind="result", ok=True, text=str(event.get("result", event.get("text", ""))))]

        item = event.get("item") if isinstance(event.get("item"), dict) else event
        item_type = item.get("item_type", item.get("type"))
        if item_type == "mcp_tool_call" or event_type == "mcp_tool_call":
            if event_type == "item.started":
                return []
            error = item.get("error")
            status = str(item.get("status", "")).lower()
            ok = not error and status not in {"failed", "error"}
            return [
                BrainEvent(
                    kind="tool_use",
                    tool=strip_elves_prefix(str(item.get("tool", item.get("name", "")))),
                    args=self._arguments(item.get("arguments", item.get("input"))),
                    ok=ok,
                    text=str(error or ""),
                )
            ]
        if event_type != "item.started" and item_type in {
            "command_execution",
            "file_change",
            "web_search",
            "local_shell_call",
            "function_call",
            "custom_tool_call",
        }:
            return [
                BrainEvent(
                    kind="tool_use",
                    tool=str(item.get("name", item_type)),
                    args=self._arguments(item.get("arguments", item.get("input", item.get("command")))),
                    ok=not bool(item.get("error")),
                    text=str(item.get("error", "")),
                )
            ]
        if event_type == "item.completed" and item_type in {"agent_message", "message", "text"}:
            return [BrainEvent(kind="text", text=str(item.get("text", item.get("message", ""))))]
        if event_type == "item.completed" and item_type in {"error", "turn_failed"}:
            return [BrainEvent(kind="error", ok=False, text=str(item.get("error", item.get("message", ""))))]
        return []
