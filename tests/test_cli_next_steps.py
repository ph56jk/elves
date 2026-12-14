"""First-run onboarding shown by the bare CLI and by a successful ``elves init``."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from typer.testing import CliRunner

from elves import archil_client
from elves.cli import app

KEY = "key-test-123456789"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
NUMBERED_STEP = re.compile(r"^\s*[123]\.\s", re.MULTILINE)
DEMO_STEP = re.compile(r"^\s*0\. No Archil key yet\? elves demo$", re.MULTILINE)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def runner():
    return CliRunner()


def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def _plain(output: str) -> str:
    return ANSI.sub("", output)


def _three_steps(output: str) -> list[str]:
    return NUMBERED_STEP.findall(_plain(output))


def _assert_post_init_guide(output: str) -> None:
    plain = _plain(output)
    assert "What to do next:" in plain
    assert len(_three_steps(plain)) == 3
    assert "elves run --mock" in plain
    assert "elves watch" in plain
    assert "elves report" in plain
    assert "elves pull" in plain


def test_bare_elves_prints_three_setup_steps_before_the_command_help(runner, monkeypatch):
    _pretend_bundled_snapshots(monkeypatch, [])  # no recording shipped -> no step 0
    result = runner.invoke(app, [])

    plain = _plain(result.output)
    assert result.exit_code == 0
    assert "What to do next:" in plain
    assert not DEMO_STEP.search(plain)  # appears only when a demo recording is really bundled
    assert plain.index("What to do next:") < plain.index("Usage:")
    assert len(_three_steps(plain)) == 3
    assert "ARCHIL_API_KEY" in plain
    assert "cp .env.example .env" in plain
    assert "elves init" in plain
    assert "elves run --mock" in plain
    assert "init" in plain  # the normal command help is still present


def _pretend_bundled_snapshots(monkeypatch, snapshots: list[object]) -> None:
    module = ModuleType("elves.snapshot")
    module.bundled_snapshots = lambda: snapshots
    monkeypatch.setitem(sys.modules, "elves.snapshot", module)


def test_the_shipped_package_bundles_a_demo_recording_so_step_zero_is_real():
    from elves.snapshot import bundled_snapshots

    assert bundled_snapshots(), "elves/demo_data must ship at least one recorded run for `elves demo`"


def test_bare_elves_adds_step_zero_when_a_demo_recording_is_bundled(runner, monkeypatch):
    _pretend_bundled_snapshots(monkeypatch, [object()])

    result = runner.invoke(app, [])

    plain = _plain(result.output)
    assert result.exit_code == 0
    assert DEMO_STEP.search(plain)
    assert len(_three_steps(plain)) == 3


def test_bare_elves_omits_step_zero_when_no_demo_recording_is_bundled(runner, monkeypatch):
    _pretend_bundled_snapshots(monkeypatch, [])

    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert not DEMO_STEP.search(_plain(result.output))


def test_init_with_existing_disk_prints_three_next_steps(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=dsk-existing\n")
    monkeypatch.setattr(
        archil_client,
        "open_workshop_disk",
        lambda settings: SimpleNamespace(id=settings.elves_disk_id),
    )

    result = runner.invoke(app, ["init", "--env-file", str(env)])

    assert result.exit_code == 0, result.output
    assert "Workshop disk ready:" in result.output
    _assert_post_init_guide(result.output)


def test_init_after_creating_disk_prints_three_next_steps(runner, tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nELVES_DISK_ID=\n")
    monkeypatch.setattr(archil_client, "find_workshop_disks", lambda settings: [])
    monkeypatch.setattr(archil_client, "create_workshop_disk", lambda settings: ("dsk-new", object()))

    result = runner.invoke(app, ["init", "--env-file", str(env)])

    assert result.exit_code == 0, result.output
    assert "Created workshop disk" in result.output
    assert "Saved it as ELVES_DISK_ID" in result.output
    _assert_post_init_guide(result.output)
