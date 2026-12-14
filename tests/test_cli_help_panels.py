"""The top-level help is a task-oriented launcher, not an implementation inventory."""

from __future__ import annotations

import re

import typer
from typer.testing import CliRunner

from elves.cli import app

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_KNOWN_COMMANDS = {
    "demo",
    "init",
    "doctor",
    "run",
    "watch",
    "jobs",
    "ps",
    "disk",
    "say",
    "report",
    "receipts",
    "pull",
    "export",
    "hands",
    "cleanup",
    "bench",
    "bridge",
}


def _root_help() -> str:
    result = CliRunner().invoke(app, ["--help"], env={"COLUMNS": "160", "NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    return _ANSI.sub("", result.output)


def _commands_by_panel(help_text: str) -> dict[str, list[str]]:
    panels: dict[str, list[str]] = {}
    current_panel: str | None = None
    for line in help_text.splitlines():
        # Rounded corners, or square ones when Rich writes to a Windows console without VT (such as a pipe).
        panel_match = re.match(r"^[╭┌+][─-] (Start|Watch|Results|Tools|Commands)\s", line)
        if panel_match:
            current_panel = panel_match.group(1)
            panels.setdefault(current_panel, [])
            continue
        if line.startswith(("╰", "└", "+")):
            current_panel = None
            continue
        if current_panel is None or not line.startswith(("│", "|")):
            continue
        command_match = re.match(r"^[│|] ([a-z][a-z0-9-]*)\s", line)
        if command_match and command_match.group(1) in _KNOWN_COMMANDS:
            panels[current_panel].append(command_match.group(1))
    return panels


def test_root_help_groups_commands_by_task():
    panels = _commands_by_panel(_root_help())

    assert set(panels) == {"Start", "Watch", "Results", "Tools"}
    assert {name: set(commands) for name, commands in panels.items()} == {
        "Start": {"demo", "init", "doctor", "run"},
        "Watch": {"watch", "jobs", "ps", "disk", "say"},
        "Results": {"report", "receipts", "pull", "export"},
        "Tools": {"hands", "cleanup", "bench"},
    }


def test_bridge_is_registered_but_hidden_from_root_help():
    group = typer.main.get_command(app)

    assert "bridge" in group.commands
    assert group.commands["bridge"].hidden

    help_text = _root_help()
    assert "Run the MCP stdio bridge" not in help_text
    assert not re.search(r"^│ bridge\s", help_text, re.M)


def _help(*args: str) -> str:
    result = CliRunner().invoke(app, [*args, "--help"], env={"COLUMNS": "160", "NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    return _ANSI.sub("", result.output)


def test_flags_show_no_bool_type_but_options_with_a_value_keep_theirs() -> None:
    """Typer 0.29 labels every on/off flag `<bool>` (`--no-open <bool>`), as if it took a value; a judge then tries
    `elves demo --no-replay true` and gets "Snapshot file true does not exist"."""
    for command in ([], *([name] for name in sorted(_KNOWN_COMMANDS))):
        text = _help(*command)
        assert "<bool>" not in text, f"elves {' '.join(command)} --help still labels a flag <bool>"
    demo = _help("demo")
    no_replay = next(line for line in demo.splitlines() if "--no-replay" in line)
    assert re.search(r"--no-replay\s+Skip the animated replay", no_replay), no_replay
    assert re.search(r"--speed\s+<float>", demo) and re.search(r"--report\s+<path>", demo)
