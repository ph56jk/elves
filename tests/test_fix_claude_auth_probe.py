"""A failed `claude auth status` probe is reported as what went wrong, not as a missing login.

``claude_login_method`` turned every probe failure (a timeout, a program that could not start, output without the
JSON status) into ``None``, which ``elves run`` and ``elves hands`` word as "Claude Code is not logged in with a
claude.ai account", sending a user who is logged in to /login. Only a missing program and a logged-out status may
read that way.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from elves import brain_runner, orchestrator, preflight
from elves.errors import format_friendly_error

ARGV = ["claude", "auth", "status"]


def _preflight_says(monkeypatch, outcome, *, installed=True) -> tuple[str, str | None]:
    """What `elves run` tells the user when `claude auth status` raises or returns ``outcome``."""

    def run(argv, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    fake = SimpleNamespace(
        run=run,
        DEVNULL=subprocess.DEVNULL,
        SubprocessError=subprocess.SubprocessError,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    monkeypatch.setattr(brain_runner, "subprocess", fake)
    monkeypatch.setattr(
        preflight.shutil, "which", lambda name, *a, **k: "/usr/bin/claude" if installed and name == "claude" else None
    )
    for name in preflight.ANTHROPIC_AUTH_VARS:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises((orchestrator.OrchestratorError, preflight.PreflightError)) as caught:
        orchestrator._preflight_brains(["claude"], allow_contained=False, mock=False)
    return format_friendly_error(caught.value)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (subprocess.TimeoutExpired(ARGV, 30), "`claude auth status` did not answer within 30s"),
        (PermissionError(13, "Permission denied"), "`claude auth status` could not run ([Errno 13] Permission denied)"),
        (
            subprocess.CompletedProcess(ARGV, 127, stdout="", stderr="env: 'node': No such file or directory\n"),
            "`claude auth status` exited 127 without a JSON status: env: 'node': No such file or directory",
        ),
    ],
    ids=["timeout", "blocked", "broken-install"],
)
def test_a_failed_probe_is_not_reported_as_a_missing_login(monkeypatch, outcome, expected):
    message, hint = _preflight_says(monkeypatch, outcome)
    assert "not logged in" not in message  # before: "Claude Code is not logged in with a claude.ai account. ..."
    assert message.startswith("Could not check the Claude Code login: ") and expected in message
    assert hint and "claude auth status" in hint


@pytest.mark.parametrize(
    ("outcome", "installed", "expected"),
    [
        (FileNotFoundError(2, "No such file or directory"), False, "Claude Code (`claude`) is not installed"),
        (
            subprocess.CompletedProcess(ARGV, 1, stdout='{"loggedIn": false}', stderr=""),
            True,
            "Claude Code is not logged in with a claude.ai account.",
        ),
    ],
    ids=["not-installed", "logged-out"],
)
def test_a_missing_program_or_login_still_reads_that_way(monkeypatch, outcome, installed, expected):
    message, _ = _preflight_says(monkeypatch, outcome, installed=installed)
    assert expected in message
