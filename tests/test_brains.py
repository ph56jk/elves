import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from elves.brains import (
    ADAPTERS,
    assign_team_brains,
    get_adapter,
    list_adapters,
    list_enabled_adapters,
    parse_team_spec,
)
from elves.brains.base import BrainAdapter, detect_rate_limit, filter_env
from elves.brains.claude import ClaudeAdapter
from elves.brains.codex import CodexAdapter
from elves.brains.devin import DevinAdapter
from elves.brains.pi import PiAdapter


@dataclass
class AuthResult:
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0


class AuthRunner:
    def __init__(self, result: AuthResult) -> None:
        self.result = result
        self.calls = []

    def __call__(self, command, *, env, timeout):
        self.calls.append((command, env, timeout))
        return self.result


def invoke(adapter, tmp_path, **overrides):
    options = {
        "workdir": tmp_path,
        "elves_bin": "elves",
        "job_id": "job-1",
        "agent": "elf-1",
        "sandbox_id": "sb-1",
        "sandbox_cwd": "/work",
        "env_file": "job.env",
        "model": None,
        "effort": None,
    }
    options.update(overrides)
    return adapter.prepare_invocation("build the thing", **options)


def expected_bridge_args():
    return [
        "bridge",
        "--job",
        "job-1",
        "--agent",
        "elf-1",
        "--sandbox",
        "sb-1",
        "--cwd",
        "/work",
        "--env-file",
        "job.env",
    ]


def test_filter_env_allowlists_operational_variables_and_denies_secret_names():
    base = {
        "PATH": "/bin",
        "HOME": "/tmp/home",
        "USER": "elf",
        "LC_ALL": "C.UTF-8",
        "XDG_CONFIG_HOME": "/xdg",
        "ELVES_JOB": "job",
        "ANTHROPIC_API_KEY": "dummy",
        "OPENAI_AUTH_TOKEN": "dummy",
        "OPENROUTER_API_KEY": "dummy",
        "GEMINI_API_KEY": "dummy",
        "GOOGLE_APPLICATION_CREDENTIALS": "dummy",
        "AWS_ACCESS_KEY_ID": "dummy",
        "AZURE_CLIENT_SECRET": "dummy",
        "ARCHIL_TOKEN": "dummy",
        "ELVES_API_KEY": "dummy",
        "ORCHESTRATOR_PASSWORD": "dummy",
        "UNRELATED": "no",
    }

    out = filter_env(base)

    assert out == {
        "PATH": "/bin",
        "HOME": "/tmp/home",
        "USER": "elf",
        "LC_ALL": "C.UTF-8",
        "XDG_CONFIG_HOME": "/xdg",
        "ELVES_JOB": "job",
    }


def test_filter_env_secret_denial_wins_over_explicit_extras():
    out = filter_env(
        {"CUSTOM": "yes", "CUSTOM_PASSWORD": "dummy", "TOKENISH_ACCESS_TOKEN": "dummy"},
        extra_exact=("CUSTOM", "CUSTOM_PASSWORD", "TOKENISH_ACCESS_TOKEN"),
    )
    assert out == {"CUSTOM": "yes"}


def test_shared_rate_limit_detector_matches_clear_phrases():
    for text in [
        "HTTP 429 too many requests",
        "You hit your limit for this period",
        "credit balance is too low",
        "insufficient credits remain",
        "quota exhausted",
    ]:
        assert detect_rate_limit(text, 1) is not None
    assert detect_rate_limit("ordinary failure", 1) is None


def test_adapter_registry_metadata():
    assert set(ADAPTERS) == {"claude", "codex", "devin", "pi"}
    assert [adapter.name for adapter in list_adapters()] == ["claude", "codex", "devin", "pi"]
    assert [adapter.name for adapter in list_enabled_adapters()] == ["claude", "codex"]
    assert get_adapter("CLAUDE") is ADAPTERS["claude"]
    assert isinstance(get_adapter("pi"), BrainAdapter)
    with pytest.raises(ValueError, match="unknown brain"):
        get_adapter("hermes")

    claude = get_adapter("claude")
    assert claude.isolation == "isolated"
    assert claude.requires_allow_contained is False
    assert claude.supports_json_schema is True
    assert claude.default_model == "sonnet"
    assert claude.enabled is True
    assert claude.disabled_reason is None

    codex = get_adapter("codex")
    assert codex.isolation == "isolated"
    assert codex.requires_allow_contained is False
    assert codex.enabled is True
    assert codex.disabled_reason is None

    devin = get_adapter("devin")
    assert devin.isolation == "contained"
    assert devin.enabled is False
    assert devin.disabled_reason

    pi = get_adapter("pi")
    assert pi.isolation == "isolated"
    assert pi.enabled is False
    assert pi.disabled_reason


def test_parse_and_assign_team_specs():
    assert parse_team_spec("claude:2,codex:2") == ["claude", "claude", "codex", "codex"]
    assert parse_team_spec("claude,codex") == ["claude", "codex"]
    assert assign_team_brains(2) == {"elf-1": "claude", "elf-2": "claude"}
    assert assign_team_brains(2, "claude:1,codex:1") == {"elf-1": "claude", "elf-2": "codex"}

    for spec in ["", "unknown", "claude:0", "claude:-1", "claude:nope", "claude,,codex"]:
        with pytest.raises(ValueError):
            parse_team_spec(spec)
    for disabled in ("devin", "pi", "claude:1,devin:1", "claude:1,pi:1"):
        with pytest.raises(ValueError, match="not enabled"):
            parse_team_spec(disabled)
    with pytest.raises(ValueError, match="maximum"):
        parse_team_spec("claude:20")
    with pytest.raises(ValueError, match="implies 3 elves"):
        assign_team_brains(2, "claude:2,codex:1")
    with pytest.raises(ValueError):
        assign_team_brains(0)
    with pytest.raises(ValueError, match="unknown brain"):
        assign_team_brains(1, default_brain="unknown")
    with pytest.raises(ValueError, match="not enabled"):
        assign_team_brains(1, default_brain="pi")


def test_claude_invocation_writes_mcp_config_and_uses_strict_flags(tmp_path):
    adapter = ClaudeAdapter()
    invocation = invoke(adapter, tmp_path, model="opus", effort="high")
    mcp_path = tmp_path / "mcp-elf-1.json"

    assert mcp_path.exists()
    config = json.loads(mcp_path.read_text())
    assert config == {"mcpServers": {"elves": {"command": "elves", "args": expected_bridge_args()}}}
    assert invocation.command[:2] == ["claude", "-p"]
    assert "--bare" not in invocation.command
    assert invocation.command[invocation.command.index("--tools") + 1] == ""
    assert invocation.command[invocation.command.index("--mcp-config") + 1] == str(mcp_path)
    assert "--strict-mcp-config" in invocation.command
    assert invocation.command[invocation.command.index("--allowedTools") + 1] == "mcp__elves__*"
    assert invocation.command[invocation.command.index("--model") + 1] == "opus"
    assert invocation.command[invocation.command.index("--effort") + 1] == "high"
    assert invocation.command[-2:] == ["stream-json", "--verbose"] or "stream-json" in invocation.command
    assert invocation.cwd == str(tmp_path)
    assert invocation.cleanup_paths == [mcp_path]


def test_claude_auth_and_stream_event_parsing():
    adapter = ClaudeAdapter()
    good = AuthRunner(AuthResult(stdout=json.dumps({"loggedIn": True, "authMethod": "claude.ai"})))
    status = adapter.check_auth(good)
    assert status.logged_in is True
    assert status.auth_method == "claude.ai"
    assert status.billing_risk is False
    assert good.calls[0][0] == ["claude", "auth", "status"]

    wrong = AuthRunner(AuthResult(stdout=json.dumps({"loggedIn": True, "authMethod": "api_key"})))
    wrong_status = adapter.check_auth(wrong)
    assert wrong_status.logged_in is False
    assert wrong_status.billing_risk is True

    line = json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "mcp__elves__read_file", "input": {"path": "a.txt"}},
                    {"type": "text", "text": "reading"},
                ]
            },
        }
    )
    events = adapter.parse_event(line)
    assert events[0].kind == "tool_use"
    assert events[0].tool == "read_file"
    assert events[0].args == {"path": "a.txt"}
    assert events[1].kind == "text"

    result = adapter.parse_event(json.dumps({"type": "result", "result": "done", "is_error": False}))[0]
    assert result.kind == "result" and result.ok is True and result.text == "done"


def test_codex_invocation_uses_ephemeral_empty_dir_and_inline_toml(tmp_path, monkeypatch):
    import elves.brains.codex as codex_mod

    monkeypatch.setattr(codex_mod, "load_isolated_model_catalog", lambda **_kw: None)
    adapter = CodexAdapter()
    invocation = invoke(adapter, tmp_path, model="o3", effort="high")
    empty_dir = Path(invocation.cwd)

    assert empty_dir.parent == tmp_path
    assert empty_dir.exists()
    assert invocation.cleanup_paths == [empty_dir]
    command = invocation.command
    assert command[:7] == [
        "codex",
        "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--ignore-rules",
    ]
    disabled = [command[index + 1] for index, value in enumerate(command[:-1]) if value == "--disable"]
    assert disabled == list(CodexAdapter.DISABLED_FEATURES)
    assert "shell_tool" in disabled
    assert "unified_exec" in disabled
    assert "plugins" in disabled
    assert "hooks" in disabled
    assert command[command.index("-s") + 1] == "read-only"
    assert command[command.index("-C") + 1] == str(empty_dir)
    overrides = [command[index + 1] for index, value in enumerate(command[:-1]) if value == "-c"]
    assert f"mcp_servers.elves.command={json.dumps('elves')}" in overrides
    assert f"mcp_servers.elves.args={json.dumps(expected_bridge_args())}" in overrides
    assert "mcp_servers.elves.enabled=true" in overrides
    assert f"mcp_servers.elves.default_tools_approval_mode={json.dumps('approve')}" in overrides
    assert f"model_reasoning_effort={json.dumps('high')}" in overrides
    assert command[command.index("-m") + 1] == "o3"
    assert command[-1] == "build the thing"


def test_codex_omits_model_by_default_and_never_forwards_openai_env(tmp_path, monkeypatch):
    import elves.brains.codex as codex_mod

    monkeypatch.setattr(codex_mod, "load_isolated_model_catalog", lambda **_kw: None)
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setenv("CODEX_HOME", "/codex-home")
    invocation = invoke(CodexAdapter(), tmp_path)
    assert "-m" not in invocation.command
    assert invocation.env.get("CODEX_HOME") == "/codex-home"
    assert "OPENAI_API_KEY" not in invocation.env


def test_strip_model_catalog_removes_local_patch_shell_and_search_tools():
    from elves.brains.codex import strip_model_catalog

    raw = json.dumps(
        {
            "models": [
                {
                    "slug": "gpt-6.2-sol",
                    "apply_patch_tool_type": "freeform",
                    "shell_type": "unified_exec",
                    "supports_search_tool": True,
                    "experimental_supported_tools": ["clock"],
                    "node_repl_disabled": False,
                }
            ]
        }
    )
    stripped = json.loads(strip_model_catalog(raw))
    model = stripped["models"][0]
    assert model["apply_patch_tool_type"] is None
    assert model["shell_type"] == "disabled"
    assert model["supports_search_tool"] is False
    assert model["experimental_supported_tools"] == []
    assert model["node_repl_disabled"] is True


def test_codex_invocation_attaches_isolated_model_catalog_and_cleans_up(tmp_path, monkeypatch):
    import subprocess as sp
    import elves.brains.codex as codex_mod

    monkeypatch.setattr(codex_mod, "_CACHED_STRIPPED_CATALOG", None)
    raw = json.dumps(
        {
            "models": [
                {
                    "slug": "gpt-6.2-sol",
                    "apply_patch_tool_type": "freeform",
                    "shell_type": "unified_exec",
                    "supports_search_tool": True,
                    "experimental_supported_tools": ["clock"],
                }
            ]
        }
    )
    monkeypatch.setattr(sp, "run", lambda cmd, **kw: AuthResult(stdout=raw, returncode=0))
    invocation = invoke(CodexAdapter(), tmp_path)
    empty_dir = Path(invocation.cwd)
    assert len(invocation.cleanup_paths) == 2
    assert empty_dir in invocation.cleanup_paths
    catalog_path = next(p for p in invocation.cleanup_paths if p != empty_dir)
    assert catalog_path.parent == tmp_path
    assert list(empty_dir.iterdir()) == []
    parsed = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert parsed["models"][0]["apply_patch_tool_type"] is None
    assert f"model_catalog_json={json.dumps(str(catalog_path))}" in invocation.command


def test_codex_live_check_auth_fails_closed_if_model_catalog_unavailable(monkeypatch):
    import subprocess as sp
    import elves.brains.codex as codex_mod

    monkeypatch.setattr(codex_mod, "_CACHED_STRIPPED_CATALOG", None)

    def fake_run(cmd, **kw):
        if cmd[:3] == ["codex", "login", "status"]:
            return AuthResult(stdout="Logged in using ChatGPT", returncode=0)
        return AuthResult(stdout="", stderr="failed", returncode=1)

    monkeypatch.setattr(sp, "run", fake_run)
    status = CodexAdapter().check_auth()
    assert status.logged_in is False
    assert "apply_patch" in status.detail


def test_codex_auth_and_jsonl_event_parsing():
    adapter = CodexAdapter()
    good = AuthRunner(AuthResult(stdout="Logged in using ChatGPT"))
    status = adapter.check_auth(good)
    assert status.logged_in is True
    assert status.auth_method == "chatgpt"
    assert status.billing_risk is False
    assert good.calls[0][0] == ["codex", "login", "status"]

    risky = adapter.check_auth(AuthRunner(AuthResult(stdout="Logged in using API key")))
    assert risky.billing_risk is True

    noisy_unauth = adapter.check_auth(
        AuthRunner(
            AuthResult(
                stdout="",
                stderr="WARNING: proceeding even though we could not create PATH aliases\nNot logged in\n",
                returncode=1,
            )
        )
    )
    assert noisy_unauth.logged_in is False
    assert noisy_unauth.detail == "Codex is not logged in"

    event = adapter.parse_event(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "item_type": "mcp_tool_call",
                    "tool": "mcp__elves__bash",
                    "arguments": {"command": "ls"},
                    "error": "failed",
                },
            }
        )
    )[0]
    assert event.kind == "tool_use"
    assert event.tool == "bash"
    assert event.args == {"command": "ls"}
    assert event.ok is False
    assert adapter.parse_event(json.dumps({"type": "turn.completed", "result": "done"}))[0].kind == "result"
    assert adapter.parse_event(json.dumps({"type": "error", "message": "boom"}))[0].kind == "error"


def test_devin_invocation_writes_local_project_mcp_config(tmp_path):
    invocation = invoke(DevinAdapter(), tmp_path, model="devin-small")
    project_dir = Path(invocation.cwd)
    config = json.loads((project_dir / ".devin" / "mcp_config.local.json").read_text())

    assert config == {"mcpServers": {"elves": {"command": "elves", "args": expected_bridge_args()}}}
    assert invocation.command[:7] == [
        "devin",
        "-p",
        "--permission-mode",
        "dangerous",
        "--process-model",
        "in-process",
        "--sandbox",
    ]
    assert invocation.command[invocation.command.index("--model") + 1] == "devin-small"
    assert invocation.command[-2:] == ["--", "build the thing"]
    assert invocation.cleanup_paths == [project_dir]


def test_devin_auth_marks_commercial_usage_as_billing_risk():
    adapter = DevinAdapter()
    status = adapter.check_auth(AuthRunner(AuthResult(stdout="Logged in to Devin on a Max plan")))
    assert status.logged_in is True
    assert status.billing_risk is True
    assert "commercial max plan" in status.detail
    missing = adapter.check_auth(AuthRunner(AuthResult(stdout="not logged in", returncode=1)))
    assert missing.logged_in is False


def test_pi_invocation_writes_project_mcp_config_and_strict_tool_flags(tmp_path):
    invocation = invoke(PiAdapter(), tmp_path, model="claude-sonnet", effort="high")
    project_dir = Path(invocation.cwd)
    config = json.loads((project_dir / ".pi" / "mcp.json").read_text())

    assert config == {"mcpServers": {"elves": {"command": "elves", "args": expected_bridge_args()}}}
    command = invocation.command
    assert command[:4] == ["pi", "-p", "--mode", "json"]
    for flag in ["--no-session", "--no-extensions", "--no-builtin-tools", "--no-skills", "--no-context-files", "--approve"]:
        assert flag in command
    assert command[command.index("--tools") + 1] == "mcp__elves__*"
    assert command[command.index("--model") + 1] == "claude-sonnet"
    assert command[command.index("--thinking") + 1] == "high"
    assert command[-1] == "build the thing"
    assert invocation.cleanup_paths == [project_dir]


def test_pi_auth_detects_api_key_billing_risk_and_ready_state():
    adapter = PiAdapter()
    runner = AuthRunner(
        AuthResult(stdout=json.dumps({"provider": "anthropic", "status": "ready", "authType": "api_key"}))
    )
    status = adapter.check_auth(runner)
    assert status.logged_in is True
    assert status.auth_method == "api_key"
    assert status.billing_risk is True
    assert runner.calls[0][0] == [
        "pi",
        "auth",
        "check",
        "--json",
        "--no-refresh",
        "--model",
        "claude-sonnet-4-20250514",
    ]

    oauth = adapter.check_auth(AuthRunner(AuthResult(stdout=json.dumps({"status": "ready", "authType": "oauth"}))))
    assert oauth.logged_in is True
    assert oauth.billing_risk is False


def test_devin_and_pi_generic_event_parsing_and_text_fallback():
    for adapter in (DevinAdapter(), PiAdapter()):
        tool = adapter.parse_event(
            json.dumps({"type": "tool_use", "name": "mcp__elves__write_file", "input": {"path": "x"}})
        )[0]
        assert tool.kind == "tool_use"
        assert tool.tool == "write_file"
        assert tool.args == {"path": "x"}
        text = adapter.parse_event("plain output")[0]
        assert text.kind == "text"
        assert text.text == "plain output"


def test_detect_rate_limit_ignores_healthy_stream_frames_with_429_numbers():
    healthy = "\n".join(
        [
            json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "port 4290"}]}}),
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "uuid": "abc-429-def",
                    "usage": {"output_tokens": 429},
                    "result": "done",
                }
            ),
        ]
    )
    assert detect_rate_limit(healthy, 0) is None
    assert detect_rate_limit("built 429 items cleanly", 0) is None

    rejected = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 999}})
    assert detect_rate_limit(rejected, 1) is not None
    assert detect_rate_limit(json.dumps({"type": "result", "is_error": True, "result": "HTTP 429 error"}), 1) is not None
    assert detect_rate_limit("Error 429: usage limit reached", 1) is not None
