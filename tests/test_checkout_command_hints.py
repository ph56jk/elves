"""In an Elves clone, every "what to do next" hint names a command that runs there: `uv run elves ...`.

The README's run-for-real path is `git clone`, `cd elves`, `uv sync`, then `uv run elves ...`. `uv sync` does not
activate the venv, so `elves` is not on PATH: a bare `elves demo` is "The term 'elves' is not recognized" in Windows
PowerShell and "command not found" in bash. Seen in a real PowerShell 5.1 console window: `uv run elves init` and
`uv run elves run --mock` with the .env.example placeholder key printed "0. No Archil key yet? elves demo",
"elves init" and `elves run --mock ...`, and `uv run elves doctor --offline` printed "Next: `elves init` ...".
Outside a clone (`uv tool install`, pip) `elves` is on PATH and the hints keep the bare command.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from elves import doctor, preflight
from elves import snapshot as snapshot_mod
from elves.cli import app
from elves.config import Settings
from elves.doctor import DoctorReport, doctor_next_steps
from test_doctor_next_steps import CLAUDE_OK, _claude

SUBCOMMANDS = ("demo", "init", "run", "doctor", "watch", "report", "pull")
# `elves <subcommand>` that is not `uv run elves <subcommand>`: a command the shell in a clone cannot find.
BARE = re.compile(rf"(?<!uv run )(?<![\w-])elves (?:{'|'.join(SUBCOMMANDS)})\b")
PLACEHOLDER_ENV = "ARCHIL_API_KEY=key-...\n"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "200")


@pytest.fixture
def clone(tmp_path, monkeypatch) -> Path:
    """The current directory is an Elves clone (what `git clone` + `cd elves` gives)."""
    root = tmp_path / "elves"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "elves"\nversion = "0.1.0"\n', encoding="utf-8")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def elsewhere(tmp_path, monkeypatch) -> Path:
    """The current directory is any other folder (Elves installed with `uv tool install` or pip)."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _flat(text: str) -> str:
    return " ".join(text.split())


def _bare(text: str) -> list[str]:
    return BARE.findall(_flat(text))


def test_the_command_is_uv_run_elves_in_a_clone_and_elves_elsewhere(tmp_path):
    clone = tmp_path / "elves"
    clone.mkdir()
    (clone / "pyproject.toml").write_text('[project]\nname = "elves"\n', encoding="utf-8")
    other = tmp_path / "app"
    other.mkdir()
    (other / "pyproject.toml").write_text('[project]\nname = "north-pole"\n', encoding="utf-8")
    assert preflight.elves_command("demo", clone) == "uv run elves demo"
    assert preflight.elves_command(root=clone) == "uv run elves"
    assert preflight.elves_command("demo", other) == "elves demo"
    assert preflight.elves_command("demo", tmp_path) == "elves demo"
    assert preflight.elves_command() in ("elves", "uv run elves")


def test_the_scan_catches_a_bare_command_and_spares_uv_run_and_prose():
    assert _bare("0. No Archil key yet? elves demo") == ["elves demo"]
    assert _bare('Try: `elves run --mock "x"`.') == ["elves run"]
    assert _bare("No key yet? `uv run elves demo` replays") == []
    assert _bare("Try scripted elves on Archil, then 3 Codex elves on Archil.") == []


def test_init_without_a_key_in_a_clone_names_uv_run_elves(clone):
    result = CliRunner().invoke(app, ["init"])
    out = _flat(result.output)
    assert result.exit_code == 1
    assert "ARCHIL_API_KEY is not set" in out
    assert "0. No Archil key yet? uv run elves demo" in out
    assert "2. Create the shared workshop disk: uv run elves init." in out
    assert '3. Try scripted elves on Archil: uv run elves run --mock "Build a tiny app".' in out
    assert _bare(result.output) == []


def test_init_with_the_example_placeholder_key_in_a_clone_names_uv_run_elves(clone):
    (clone / ".env").write_text(PLACEHOLDER_ENV, encoding="utf-8")
    result = CliRunner().invoke(app, ["init"])
    assert result.exit_code == 1
    assert "placeholder" in result.output
    assert "0. No Archil key yet? uv run elves demo" in _flat(result.output)
    assert _bare(result.output) == []


def test_mock_run_with_the_example_placeholder_key_in_a_clone_points_at_uv_run_elves_demo(clone, monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [clone / "run10.snapshot.json.gz"])
    (clone / ".env").write_text(PLACEHOLDER_ENV, encoding="utf-8")
    result = CliRunner().invoke(app, ["run", "--mock", "a tiny app"])
    assert result.exit_code == 1
    assert "No key yet? `uv run elves demo` replays a recorded real run offline" in _flat(result.output)
    assert _bare(result.output) == []


def test_offline_doctor_in_a_clone_names_uv_run_elves(clone, monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [clone / "run10.snapshot.json.gz"])
    report = DoctorReport(offline=True, results=[_claude(**CLAUDE_OK)])
    steps = doctor_next_steps(report)
    assert any(step.startswith("Next: `uv run elves init` (needs ARCHIL_API_KEY in .env)") for step in steps)
    assert any('`uv run elves run --mock "a tiny app"`' in step for step in steps)
    assert any("Without --offline, `uv run elves doctor` also proves" in step for step in steps)
    assert any(step.startswith("No Archil key yet? `uv run elves demo` replays") for step in steps)
    assert _bare("\n".join(steps)) == []

    monkeypatch.setattr(doctor, "run_doctor", lambda settings, **kw: report)
    result = CliRunner().invoke(app, ["doctor", "--offline"])
    assert result.exit_code == 0, result.output
    assert "Next: `uv run elves init`" in _flat(result.stdout)
    assert _bare(result.stdout) == []


def test_the_bare_cli_in_a_clone_names_uv_run_elves(clone):
    result = CliRunner().invoke(app, [])
    out = _flat(result.output)
    assert "What to do next:" in out
    assert "Create the shared workshop disk: uv run elves init." in out
    assert _bare(out.split("Usage:")[0]) == []  # Typer's own usage line names the program, not a command to copy


def test_outside_a_clone_the_hints_keep_the_bare_command(elsewhere, monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [elsewhere / "run10.snapshot.json.gz"])
    result = CliRunner().invoke(app, ["init"])
    out = _flat(result.output)
    assert "0. No Archil key yet? elves demo" in out
    assert "2. Create the shared workshop disk: elves init." in out
    assert "uv run" not in out
    steps = doctor_next_steps(DoctorReport(offline=True, results=[_claude(**CLAUDE_OK)]))
    assert any(step.startswith("Next: `elves init`") for step in steps)
    with pytest.raises(preflight.PreflightError) as caught:
        preflight.check_archil_key_or_point_at_demo(Settings(archil_api_key="key-..."), elsewhere / "none.env")
    assert "No key yet? `elves demo` replays" in caught.value.hint
