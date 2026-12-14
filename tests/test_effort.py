"""ELVES_SANTA_EFFORT / ELVES_ELF_EFFORT reach every claude command line, and the planning call is isolated."""

import json
from pathlib import Path
from types import SimpleNamespace

import elves.santa as santa
from elves.brain_runner import build_claude_brain_cmd
from elves.mock_elf import build_mock_plan
from elves.orchestrator import _build_task_spec


def test_brain_command_pins_effort_only_when_given():
    cmd = build_claude_brain_cmd("do it", Path("/tmp/x.json"), "sonnet", effort="high")
    assert cmd[cmd.index("--effort") + 1] == "high" and "--disable-slash-commands" in cmd
    assert "--effort" not in build_claude_brain_cmd("do it", Path("/tmp/x.json"), "sonnet")


def test_planning_call_is_isolated_and_pins_effort(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        config_path = Path(cmd[cmd.index("--mcp-config") + 1])
        seen["mcp_config"] = json.loads(config_path.read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=0, stdout='{"result": "{}"}', stderr="")

    monkeypatch.setattr(santa.subprocess, "run", fake_run)
    santa.run_claude_json("plan it", "{}", "opus", 30, effort="low")
    cmd = seen["cmd"]
    assert cmd[cmd.index("--effort") + 1] == "low"
    assert "--strict-mcp-config" in cmd and seen["mcp_config"] == {"mcpServers": {}}
    assert "--disable-slash-commands" in cmd and "--no-session-persistence" in cmd and "--bare" not in cmd


def test_plan_with_santa_passes_its_effort_to_the_default_runner(monkeypatch):
    seen = {}
    plan = build_mock_plan("x", 2)

    def fake_runner(prompt, schema, model, timeout, effort=None):
        seen["effort"] = effort
        return json.dumps({"structured_output": plan.model_dump()})

    monkeypatch.setattr(santa, "run_claude_json", fake_runner)
    santa.plan_with_santa("x", "", 2, "opus", effort="xhigh")
    assert seen["effort"] == "xhigh"


def test_elf_brains_use_the_elf_effort(tmp_path):
    run = SimpleNamespace(
        job_id="job-effort",
        settings=SimpleNamespace(elves_model="sonnet", elves_elf_effort="high"),
        elves={"elf-1": SimpleNamespace(id="sbx-1"), "elf-2": SimpleNamespace(id="sbx-2")},
    )
    plan = build_mock_plan("x", 2)
    specs = [
        _build_task_spec(
            run, plan, t, "x", slot=t.agent, branch=t.agent, brain_kind="claude", attempt=1, mock=False,
            brain_dir=str(tmp_path), brain_timeout=60, env_file=None,
        )[0]
        for t in plan.tasks
    ]
    assert len(specs) == 2
    for spec in specs:
        assert spec.command[spec.command.index("--effort") + 1] == "high"
