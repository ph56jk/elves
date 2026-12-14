"""Every "install Claude Code" hint gives the installer for the judge's OS, not bash's on Windows.

On a Windows PC without Claude Code, `elves doctor --offline` (and `elves run`, `elves hands`) said
``curl -fsSL https://claude.ai/install.sh | bash``. In Windows PowerShell that line fails: `curl` is an alias of
Invoke-WebRequest, which rejects -fsSL, and there is no `bash` to pipe into. Anthropic's PowerShell installer is
``irm https://claude.ai/install.ps1 | iex`` (code.claude.com/docs/en/setup).
"""

from __future__ import annotations

import sys

import pytest
from test_hands import HandsClient, MemDisk, _run

import elves.snapshot as snapshot_mod
from elves.doctor import BrainDoctorResult, DoctorReport, doctor_next_steps
from elves.errors import format_friendly_error
from elves.hands import HandsError
from elves.orchestrator import OrchestratorError
from elves.preflight import (
    CLAUDE_INSTALL_COMMAND,
    CLAUDE_INSTALL_COMMAND_POSIX,
    CLAUDE_INSTALL_COMMAND_WINDOWS,
    claude_auth_problem,
    claude_install_command,
)

POWERSHELL = "irm https://claude.ai/install.ps1 | iex"
BASH = "curl -fsSL https://claude.ai/install.sh | bash"


@pytest.mark.parametrize(("platform", "expected"), [("win32", POWERSHELL), ("linux", BASH), ("darwin", BASH)])
def test_the_install_command_is_the_official_one_for_each_os(platform, expected):
    assert claude_install_command(platform) == expected
    assert (CLAUDE_INSTALL_COMMAND_WINDOWS, CLAUDE_INSTALL_COMMAND_POSIX) == (POWERSHELL, BASH)


def test_the_default_follows_this_machine():
    assert claude_install_command() == claude_install_command(sys.platform) == CLAUDE_INSTALL_COMMAND


def _claude_missing_hints() -> list[str]:
    """The three hints a judge without Claude Code can meet first: doctor, `elves run`, and a bare FileNotFoundError."""
    report = DoctorReport(
        offline=True,
        results=[BrainDoctorResult(brain="claude", enabled=True, installed=False, env_clean=True, isolation="not_installed")],
    )
    steps = [step for step in doctor_next_steps(report) if step.startswith("Install Claude Code")]
    _, run_hint = format_friendly_error(OrchestratorError(claude_auth_problem(None, installed=False, environ={})))
    missing = FileNotFoundError(2, "The system cannot find the file specified", "claude")
    _, spawn_hint = format_friendly_error(missing)
    return [*steps, run_hint or "", spawn_hint or ""]


@pytest.fixture
def no_recording(monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [])


@pytest.mark.parametrize(("platform", "shown", "never"), [("win32", POWERSHELL, BASH), ("linux", BASH, POWERSHELL)])
def test_doctor_and_run_hints_show_the_installer_for_the_os(monkeypatch, no_recording, platform, shown, never):
    monkeypatch.setattr(sys, "platform", platform)
    hints = _claude_missing_hints()
    assert len(hints) == 3
    for hint in hints:
        assert f"Install Claude Code (`{shown}`)" in hint, hint
        assert never not in hint


def test_hands_hint_shows_the_powershell_installer_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    client, disk = HandsClient(), MemDisk()
    with pytest.raises(HandsError) as caught:  # claude is not on PATH in the suite (conftest hides it)
        _run(tmp_path, client=client, disk=disk, claude_login=lambda: None)
    assert f"Install Claude Code (`{POWERSHELL}`)" in caught.value.hint and BASH not in caught.value.hint
    assert client.created == [] and disk.store == {}
