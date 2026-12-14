"""Bidirectional parity between ``elves <cmd> --help`` and docs/CLI.md.

The tests invoke the real Typer commands with ``--help`` (which exits before any command body or network
client is touched), parse the options Rich renders, and compare them with the command tables in the CLI
reference.  Hidden options are not expected in help, but a documented hidden option still has to exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from elves.cli import app

ROOT = Path(__file__).resolve().parents[1]
CLI_MD = ROOT / "docs" / "CLI.md"

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# Panel corners: rounded, square (Rich on a Windows console without VT, such as a pipe) or ASCII.
_OPTIONS_HEADING = re.compile(r"^[╭┌+][─\- ]*\bOptions\b")
_HELP_OPTION_ROW = re.compile(r"^[│|] {1,4}(?:\*\s+)?(--[A-Za-z0-9][A-Za-z0-9-]*)\b")
_SHOWN_DEFAULT = re.compile(r"\[default: ([^\]]+)\]")
# The reference sometimes describes what an omitted None-valued option means ("a fresh repository",
# for --repo) instead of writing the less helpful literal "none".  Those spellings are the same default.
_ABSENT_DEFAULTS = frozenset({"none", "a fresh repository", "claude code's default", "all jobs"})


@dataclass(frozen=True)
class HelpOption:
    flag: str
    shown_default: str | None


@dataclass(frozen=True)
class DocumentedOption:
    flags: tuple[str, ...]
    default: str


def _command_group():
    return typer.main.get_command(app)


def _command_names() -> list[str]:
    return sorted(_command_group().commands)


def _panel_text(line: str) -> str:
    text = line.strip()
    if text.startswith(("│", "|")):
        text = text[1:]
    if text.endswith(("│", "|")):
        text = text[:-1]
    return " ".join(text.split())


def _help_options(command_name: str) -> dict[str, HelpOption]:
    """Options visible in ``elves <command> --help``, keyed by long flag."""
    result = CliRunner().invoke(
        app,
        [command_name, "--help"],
        # A wide, colorless terminal keeps the rich table stable; only the corner style still follows the console.
        env={"COLUMNS": "200", "NO_COLOR": "1"},
    )
    assert result.exit_code == 0, result.output

    rows: dict[str, str] = {}
    current = None
    in_options = False
    for line in _ANSI.sub("", result.output).splitlines():
        if not in_options:
            in_options = bool(_OPTIONS_HEADING.match(line))
            continue
        if line.startswith(("╰", "└", "+")):
            break
        match = _HELP_OPTION_ROW.match(line)
        if match:
            current = match.group(1)
            rows[current] = _panel_text(line)
        elif current is not None and line.startswith(("│", "|")):
            rows[current] = f"{rows[current]} {_panel_text(line)}"

    assert rows, f"no options table found in `elves {command_name} --help`"
    return {
        flag: HelpOption(flag, default.group(1) if (default := _SHOWN_DEFAULT.search(text)) else None)
        for flag, text in rows.items()
        if flag != "--help"
    }


def _cli_section(text: str, command_name: str) -> str:
    heading = rf"^## `elves {re.escape(command_name)}(?:\s[^`\n]*)?`[^\n]*\n"
    match = re.search(heading + r"(?P<body>.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"docs/CLI.md has no section for `elves {command_name}`"
    return match.group("body")


def _documented_options(command_name: str) -> list[DocumentedOption]:
    rows = []
    for line in _cli_section(CLI_MD.read_text(encoding="utf-8"), command_name).splitlines():
        if not line.startswith("| `"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        spans = re.findall(r"`([^`]+)`", cells[0])
        flags = tuple(
            flag
            for span in spans
            if re.fullmatch(r"--?[A-Za-z0-9][A-Za-z0-9-]*", flag := span.split()[0])
        )
        if any(flag.startswith("--") for flag in flags):
            rows.append(DocumentedOption(flags=flags, default=cells[1]))
    assert rows, f"docs/CLI.md has no option table for `elves {command_name}`"
    return rows


def _long_flags(param) -> list[str]:
    return [flag for flag in [*param.opts, *param.secondary_opts] if flag.startswith("--")]


def _all_flags(param) -> list[str]:
    return [*param.opts, *param.secondary_opts]


def _option_params(command) -> list:
    return [
        param
        for param in command.params
        if param.param_type_name == "option" and "--help" not in _all_flags(param)
    ]


def _unbacktick(text: str) -> str:
    return re.sub(r"`([^`]*)`", r"\1", text)


def _normalize_value(text: str) -> str:
    # `./.env` and `.env` spell the same user-facing path default.
    if text.startswith(("./", ".\\")):
        return text[2:]
    return text


def _canonical_default_text(text: str) -> tuple[str, str]:
    compact = " ".join(_unbacktick(text).split())
    lowered = compact.lower()
    if lowered in _ABSENT_DEFAULTS:
        return ("absent", "")
    if lowered in {"off", "on"}:
        return ("boolean", lowered)
    if lowered in {"required", "empty"}:
        return (lowered, "")
    return ("value", _normalize_value(compact))


def _canonical_cli_default(param) -> tuple[str, str]:
    if param.required:
        return ("required", "")
    if param.is_flag:
        return ("boolean", "on" if param.default else "off")
    if param.default is None:
        # bridge passes None through to load_settings(); that function's documented fallback is cwd/.env,
        # so the effective user-facing default is the same as the explicit Path(".env") on other commands.
        if param.name == "env_file":
            return ("value", ".env")
        return ("absent", "")
    if param.default == "":
        return ("empty", "")
    return ("value", _normalize_value(str(param.default)))


def _describe_default(default: tuple[str, str]) -> str:
    kind, value = default
    if kind == "value":
        return repr(value)
    if kind == "boolean":
        return value
    return kind


def test_cli_reference_has_no_sections_for_removed_commands():
    text = CLI_MD.read_text(encoding="utf-8")
    documented_commands = {
        match.group(1)
        for match in re.finditer(r"^## `elves\s+([a-z0-9][a-z0-9-]*)(?:\s[^`\n]*)?`", text, re.M)
    }
    unknown = sorted(documented_commands - set(_command_names()))
    assert not unknown, f"docs/CLI.md documents removed commands: {unknown}"


@pytest.mark.parametrize("command_name", _command_names())
def test_help_options_and_cli_reference_match(command_name: str):
    command = _command_group().commands[command_name]
    params = _option_params(command)
    help_options = _help_options(command_name)
    documented = _documented_options(command_name)

    expected_visible = sorted(
        _long_flags(param)[0] for param in params if not param.hidden and _long_flags(param)
    )
    assert sorted(help_options) == expected_visible

    actual_by_flag = {
        flag: param
        for param in params
        for flag in _all_flags(param)
    }
    documented_by_flag = {}
    problems = []
    for row in documented:
        for flag in row.flags:
            if flag in documented_by_flag:
                problems.append(f"{flag}: documented more than once")
            else:
                documented_by_flag[flag] = row

    for flag in help_options:
        if flag not in documented_by_flag:
            problems.append(f"{flag}: missing from docs/CLI.md")

    for row in documented:
        unknown = [flag for flag in row.flags if flag not in actual_by_flag]
        if unknown:
            problems.append(f"{', '.join(unknown)}: documented but not an option of `elves {command_name}`")
            continue

        primary = next(flag for flag in row.flags if flag.startswith("--"))
        param = actual_by_flag[primary]
        help_option = help_options.get(primary)
        if help_option is not None and help_option.shown_default is not None:
            expected = _canonical_default_text(help_option.shown_default)
        else:
            expected = _canonical_cli_default(param)
        actual = _canonical_default_text(row.default)
        if actual != expected:
            problems.append(
                f"{primary}: docs/CLI.md default {row.default!r} != "
                f"CLI default {_describe_default(expected)}"
            )

    assert not problems, "\n".join(problems)
