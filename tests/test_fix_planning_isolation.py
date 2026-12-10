"""Regression tests: Santa's planning call must not load the user's own MCP servers or project settings.

The planning prompt carries untrusted text (the task and a ``--repo`` file tree). Without
``--strict-mcp-config`` the planner would inherit every user-scope MCP server and connector, i.e. tools that
run on the laptop with the user's credentials.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from elves import santa
from elves.brain_runner import build_claude_brain_cmd


def _capture_planning_call(monkeypatch):
    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        seen["kwargs"] = kwargs
        config = Path(cmd[cmd.index("--mcp-config") + 1])
        seen["mcp_config"] = json.loads(config.read_text(encoding="utf-8"))
        seen["cwd_entries"] = sorted(p.name for p in Path(kwargs["cwd"]).iterdir())
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "{}"}', stderr="")

    monkeypatch.setattr(santa.subprocess, "run", fake_run)
    return seen


def test_planning_call_uses_strict_empty_mcp_config(monkeypatch):
    seen = _capture_planning_call(monkeypatch)

    santa.run_claude_json("plan this", "{}", "opus", 30)

    cmd = seen["cmd"]
    assert cmd[0] == "claude" and "--bare" not in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd
    assert seen["mcp_config"] == {"mcpServers": {}}


def test_planning_call_runs_in_a_fresh_directory_not_the_user_cwd(monkeypatch):
    seen = _capture_planning_call(monkeypatch)

    santa.run_claude_json("plan this", "{}", "opus", 30)

    workdir = Path(seen["kwargs"]["cwd"])
    assert workdir.resolve() != Path(os.getcwd()).resolve()
    assert seen["cwd_entries"] == ["mcp-none.json"]  # no .mcp.json, .claude/ or CLAUDE.md to pick up
    assert not workdir.exists()  # cleaned up after the call


def test_every_claude_brain_command_is_strict_about_mcp(monkeypatch, tmp_path):
    seen = _capture_planning_call(monkeypatch)
    santa.run_claude_json("plan this", "{}", "opus", 30)

    brain = build_claude_brain_cmd("work", tmp_path / "mcp.json")
    for cmd in (seen["cmd"], brain):
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--tools") + 1] == ""
