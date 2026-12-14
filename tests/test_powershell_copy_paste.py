"""Shell blocks in the judge-facing Markdown must also parse in Windows PowerShell 5.1.

A Windows judge pastes the README's command blocks into the PowerShell 5.1 window Windows ships with. There,
``git clone https://github.com/ph56jk/elves && cd elves`` stops with a red ``ParserError`` ("The token '&&' is not
a valid statement separator in this version") and runs nothing; ``||`` fails the same way, and a ``<job-id>``
placeholder fails with "The '<' operator is reserved for future use". docs/index.html has its own check
(tests/test_site_quickstart.py); this one covers the Markdown a judge reads on GitHub.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Commands a judge copies: the README, the submission page and the docs. docs/demo-run holds recorded reports
# (agent-written text quoted as it was), not instructions.
DOCS = [ROOT / "README.md", ROOT / "SUBMISSION.md"] + sorted(
    path for path in (ROOT / "docs").rglob("*.md") if "demo-run" not in path.relative_to(ROOT / "docs").parts
)
SHELL_FENCES = {"", "bash", "sh", "shell", "console", "powershell", "pwsh", "ps1", "ps", "cmd", "bat"}
FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+-]*)")
PS51_PARSE_ERRORS = {
    "&&": re.compile(r"&&"),
    "||": re.compile(r"\|\|"),
    "<placeholder>": re.compile(r"(?<![<\w-])<[A-Za-z][\w.-]*>"),  # `<job-id>`, not `2>&1` or a heredoc `<<EOF`
}


def shell_block_lines(text: str) -> list[tuple[int, str]]:
    """(line number, line) of every line inside a fenced block whose info string is a shell or empty."""
    lines: list[tuple[int, str]] = []
    language: str | None = None  # None: outside a fence
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if match:
            language = None if language is not None else match.group(2).lower()
            continue
        if language is not None and language in SHELL_FENCES:
            lines.append((number, line))
    return lines


def ps51_hazards(text: str) -> list[str]:
    found = []
    for number, line in shell_block_lines(text):
        command = line.split(" #", 1)[0]  # a trailing comment is not parsed as a command
        found += [f"{number}: {name} in {line.strip()!r}" for name, rx in PS51_PARSE_ERRORS.items() if rx.search(command)]
    return found


@pytest.mark.parametrize("path", DOCS, ids=lambda path: str(path.relative_to(ROOT)))
def test_shell_blocks_parse_in_windows_powershell_51(path: Path) -> None:
    hazards = ps51_hazards(path.read_text(encoding="utf-8"))
    assert not hazards, f"{path.relative_to(ROOT)}: one command per line, JOB_ID not <job-id>: " + "; ".join(hazards)


def test_readme_run_for_real_block_clones_then_changes_directory_on_separate_lines() -> None:
    lines = [line.strip() for _, line in shell_block_lines((ROOT / "README.md").read_text(encoding="utf-8"))]
    clone = lines.index("git clone https://github.com/ph56jk/elves")
    assert lines[clone + 1] == "cd elves"


def test_platforms_windows_quickstart_starts_with_the_zero_key_demo_then_a_clone() -> None:
    """Its first line was `uv sync`, which stops in an empty folder ("No `pyproject.toml` found"), and it never
    named the zero-key demo."""
    text = (ROOT / "docs" / "PLATFORMS.md").read_text(encoding="utf-8")
    section = text[text.index("## Windows quickstart (PowerShell)") : text.index("## Known platform caveats")]
    lines = [line.strip() for _, line in shell_block_lines(section) if line.strip() and not line.strip().startswith("#")]
    assert lines[:4] == ["uvx --from git+https://github.com/ph56jk/elves elves demo", "git clone https://github.com/ph56jk/elves",
                         "cd elves", "uv sync"]
    assert lines.index("Copy-Item .env.example .env") < lines.index("uv run elves init")


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ("```bash\ngit clone https://github.com/ph56jk/elves && cd elves\n```\n", ["&&"]),
        ("```\nuv run elves report <job-id>\n```\n", ["<placeholder>"]),
        ("```sh\nnpm test || true\n```\n", ["||"]),
        ("```powershell\nuv run elves watch JOB_ID 2>&1\n```\n", []),
        ("```bash\ncat <<EOF\nhi\nEOF\n```\n", []),
        ("```bash\nuv sync  # then && is only a comment\n```\n", []),
        ("```text\njobs/<id>/ && more\n```\n", []),  # a diagram, not a command
        ("Prose with `a && b` outside any fence.\n", []),
    ],
)
def test_the_scan_finds_exactly_the_powershell_parse_errors(block: str, expected: list[str]) -> None:
    assert [hazard.split(" in ", 1)[0].split(": ", 1)[1] for hazard in ps51_hazards(block)] == expected
