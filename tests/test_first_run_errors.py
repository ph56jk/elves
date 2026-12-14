"""Friendly messages for the errors a first-time user is most likely to hit."""

from __future__ import annotations

import archil
import httpx
import pytest

from elves.errors import format_friendly_error
from elves.orchestrator import OrchestratorError
from elves.preflight import PreflightError, claude_auth_problem, claude_install_command


def test_preflight_errors_keep_their_own_hint():
    message, hint = format_friendly_error(PreflightError("ARCHIL_REGION='x' is not an Archil region.", "Set it."))
    assert message == "ARCHIL_REGION='x' is not an Archil region."
    assert hint == "Set it."


@pytest.mark.parametrize(
    ("exc", "prefix"),
    [
        (httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known"), "Could not reach Archil"),
        (httpx.ConnectTimeout("timed out"), "Timed out talking to Archil"),
        (httpx.ReadError("connection reset"), "Could not reach Archil"),
    ],
)
def test_archil_http_transport_errors_get_the_network_hint(exc, prefix):
    message, hint = format_friendly_error(exc)
    assert message.startswith(prefix)
    assert hint is not None and "network connection" in hint


def test_permission_errors_point_at_the_file_not_the_network():
    message, hint = format_friendly_error(PermissionError(13, "Permission denied", ".env.tmp"))
    assert message.startswith("Could not access a local file")
    assert hint is not None and "network" not in hint and ".env" in hint


def test_disk_404_hint_breaks_the_init_loop():
    _, hint = format_friendly_error(archil.ArchilApiError("disk not found", 404, "not_found"))
    assert hint is not None
    assert "ARCHIL_REGION" in hint and "empty the ELVES_DISK_ID= line" in hint and "elves init" in hint


def test_rejected_disk_name_is_not_explained_with_sandbox_rules():
    exc = archil.ArchilApiError("disk with name elves-workshop already exists", 409, "conflict")
    message, hint = format_friendly_error(exc)
    assert message.startswith("Archil rejected the disk name")
    assert hint is not None and "ELVES_DISK_ID" in hint and "lowercase" not in hint


def test_rejected_sandbox_name_still_gets_naming_rules():
    exc = archil.ArchilApiError("sandbox name must use lowercase letters", 400, "invalid_name")
    message, hint = format_friendly_error(exc)
    assert message.startswith("Archil rejected the sandbox name")
    assert hint is not None and "lowercase" in hint


def test_claude_not_installed_gets_an_install_hint_not_a_login_hint():
    exc = OrchestratorError(claude_auth_problem(None, installed=False, environ={}))
    message, hint = format_friendly_error(exc)
    assert "not installed" in message
    assert hint is not None and "Install Claude Code" in hint and f"(`{claude_install_command()}`)" in hint


def test_claude_not_logged_in_hint_mentions_login_and_mock():
    exc = OrchestratorError(claude_auth_problem(None, installed=True, environ={}))
    _, hint = format_friendly_error(exc)
    assert hint is not None and "/login" in hint and "claude.ai account" in hint and "--mock" in hint
