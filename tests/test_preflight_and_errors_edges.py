"""Edge-case tests for the least-covered lines of ``elves/preflight.py`` and ``elves/errors.py``.

preflight: an unreadable or undecodable ``.env`` is treated as empty (never crashes the run),
a future archil SDK without ``_regions`` disables the region check instead of breaking it, and
``check_env_file_matches_shell`` is silent when shell and file agree. errors: Archil errors without
an HTTP status still format cleanly, and codex job failures hint at login/install instead of Claude.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import archil
import pytest

from elves import preflight
from elves.config import Settings
from elves.errors import format_friendly_error
from elves.orchestrator import OrchestratorError
from elves.preflight import PreflightError

KEY = "key-real-1234567890"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID", *preflight.ANTHROPIC_AUTH_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


# ----------------------------------------------------------------------------- unreadable/undecodable .env


def test_undecodable_env_file_is_treated_as_empty_not_a_crash(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_bytes(b"ARCHIL_API_KEY=key-\xff\xfe\n")  # not valid UTF-8: a stray-encoded corporate file
    monkeypatch.setenv("ARCHIL_API_KEY", KEY)
    # the file cannot be read, so the shell-only key must be reported instead of raising UnicodeDecodeError
    assert preflight.shell_only_settings(env) == ["ARCHIL_API_KEY"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read chmod-000 files")
def test_unreadable_env_file_is_treated_as_empty_not_a_crash(tmp_path, monkeypatch):
    env = _env(tmp_path, "ARCHIL_API_KEY=key-in-file\n")
    os.chmod(env, 0o000)
    try:
        monkeypatch.setenv("ARCHIL_API_KEY", KEY)
        assert preflight.shell_only_settings(env) == ["ARCHIL_API_KEY"]
    finally:
        os.chmod(env, 0o600)


def test_missing_env_file_is_treated_as_empty(tmp_path):
    assert preflight.shell_only_settings(tmp_path / ".env", {"ARCHIL_API_KEY": KEY}) == ["ARCHIL_API_KEY"]


# ----------------------------------------------------------------------------- known_regions / the SDK region table


def test_known_regions_empty_when_the_sdk_drops_the_region_table(monkeypatch):
    import archil._regions

    monkeypatch.delattr(archil._regions, "_REGION_URLS")
    assert preflight.known_regions() == ()
    # nothing can be checked, so even a bogus region passes instead of breaking every run
    preflight.check_region(Settings(archil_region="bogus-region"))


def test_known_regions_empty_when_the_sdk_drops_the_regions_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "archil._regions", None)  # import system: known not to exist
    assert preflight.known_regions() == ()
    preflight.check_region(Settings(archil_region="bogus-region"))


def test_region_error_without_a_region_list_has_no_valid_suffix():
    exc = preflight.region_error("nowhere")
    assert str(exc) == "ARCHIL_REGION='nowhere' is not an Archil region."
    assert preflight.DEFAULT_REGION in (exc.hint or "")


# ----------------------------------------------------------------------------- check_env_file_matches_shell


def test_matching_shell_and_file_pass_silently(tmp_path, monkeypatch):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\nARCHIL_REGION=aws-eu-west-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", KEY)
    monkeypatch.setenv("ARCHIL_REGION", "aws-eu-west-1")
    assert preflight.shell_only_settings(env) == []
    assert preflight.check_env_file_matches_shell(env) is None  # no exception, no noise


def test_no_shell_exports_and_no_file_passes_silently(tmp_path):
    assert preflight.check_env_file_matches_shell(tmp_path / ".env") is None


def test_whitespace_only_shell_values_are_not_reported(tmp_path, monkeypatch):
    env = _env(tmp_path, "ELVES_DISK_ID=dsk-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", "   ")
    monkeypatch.setenv("ARCHIL_REGION", "  ")
    assert preflight.shell_only_settings(env) == []
    preflight.check_env_file_matches_shell(env)


def test_key_in_file_but_not_in_shell_is_not_reported(tmp_path):
    env = _env(tmp_path, f"ARCHIL_API_KEY={KEY}\n")
    assert preflight.shell_only_settings(env, {}) == []
    assert preflight.check_env_file_matches_shell(env) is None


def test_both_settings_differing_are_named_together(tmp_path, monkeypatch):
    env = _env(tmp_path, "ARCHIL_API_KEY=key-other\nARCHIL_REGION=aws-eu-west-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", KEY)
    monkeypatch.setenv("ARCHIL_REGION", "aws-us-west-2")
    assert preflight.shell_only_settings(env) == ["ARCHIL_API_KEY", "ARCHIL_REGION"]
    with pytest.raises(PreflightError) as caught:
        preflight.check_env_file_matches_shell(env)
    assert "ARCHIL_API_KEY and ARCHIL_REGION" in str(caught.value)
    assert "unset ARCHIL_API_KEY ARCHIL_REGION" in (caught.value.hint or "")


# ----------------------------------------------------------------------------- ARCHIL_API_KEY shape validation


def test_anthropic_key_is_rejected_as_the_wrong_product(tmp_path):
    settings = Settings(archil_api_key="sk-ant-api03-aaaaaaaaaaaaaaaa")
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(settings, tmp_path / ".env")
    assert "Anthropic API key" in str(caught.value)
    assert "not an Archil API key" in str(caught.value)
    assert "sk-ant-api03-aaaaaaaaaaaaaaaa" not in str(caught.value) + (caught.value.hint or "")
    assert "claude.ai login" in (caught.value.hint or "")


def test_openai_style_key_is_rejected_as_the_wrong_product(tmp_path):
    settings = Settings(archil_api_key="sk-proj-bbbbbbbbbbbb")
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(settings, tmp_path / ".env")
    assert "OpenAI API key" in str(caught.value)
    assert "sk-proj-bbbbbbbbbbbb" not in str(caught.value) + (caught.value.hint or "")


@pytest.mark.parametrize(
    "bad_key",
    [
        "key-has a space",
        "key-trailing-space ",
        " key-leading-space",
        "key-with\ttab",
        "key-with\nnewline",
        "key-with\x07bell",
        "key-with\x7fdelete",
        '"key-quoted-double"',
        "'key-quoted-single'",
    ],
)
def test_keys_with_whitespace_control_characters_or_quotes_are_rejected(tmp_path, bad_key):
    settings = Settings(archil_api_key=bad_key)
    with pytest.raises(PreflightError) as caught:
        preflight.check_archil_key(settings, tmp_path / ".env")
    assert "whitespace, control characters, or surrounding quotes" in str(caught.value)
    # the malformed value is never echoed back: the message only says how to fix the line
    assert bad_key not in str(caught.value) + (caught.value.hint or "")
    assert "ARCHIL_API_KEY=<key-without-spaces-or-quotes>" in (caught.value.hint or "")


def test_clean_key_without_surrounding_quotes_passes(tmp_path):
    preflight.check_archil_key(Settings(archil_api_key=KEY), tmp_path / ".env")


# ----------------------------------------------------------------------------- describe_sandboxes edge cases


def test_describe_sandboxes_without_any_labels_groups_them_as_unknown():
    boxes = [SimpleNamespace(), SimpleNamespace(labels=None, kwargs=None)]
    assert preflight.describe_sandboxes(boxes) == "2 sandbox(es) from 1 job(s): ? (2)"


def test_describe_sandboxes_non_mapping_labels_fall_back_to_kwargs():
    boxes = [SimpleNamespace(labels=["not", "a", "mapping"], kwargs={"labels": {"job": "job-x"}})]
    assert preflight.describe_sandboxes(boxes) == "1 sandbox(es) from 1 job(s): job-x (1)"


def test_describe_sandboxes_empty_job_label_is_unknown():
    boxes = [SimpleNamespace(labels={"job": ""})]
    assert preflight.describe_sandboxes(boxes) == "1 sandbox(es) from 1 job(s): ? (1)"


# ----------------------------------------------------------------------------- errors: Archil errors without an HTTP status


def test_generic_archil_error_without_status_uses_the_code_only():
    exc = archil.ArchilApiError("backend exploded", None, "weird_code")
    message, hint = format_friendly_error(exc)
    assert "HTTP" not in message
    assert "weird_code" in message and "backend exploded" in message
    assert message.startswith("Archil error (weird_code):")
    assert hint is not None and "elves cleanup" in hint


def test_generic_archil_error_with_neither_status_nor_code_has_a_bare_prefix():
    exc = archil.ArchilError("something went wrong", None)
    message, hint = format_friendly_error(exc)
    assert message == "Archil error: something went wrong"
    assert "(" not in message.split(":", 1)[0]
    assert hint is not None and "Archil" in hint


def test_plan_keywords_at_other_statuses_are_not_plan_limit_errors():
    exc = archil.ArchilApiError("plan required for this disk size", 400, "plan_required")
    message, _ = format_friendly_error(exc)
    assert "plan limits do not allow" not in message
    assert "HTTP 400" in message


# ----------------------------------------------------------------------------- errors: codex job failures hint at codex, not Claude


def test_orchestrator_codex_not_installed_hint_points_at_codex_install():
    exc = OrchestratorError("Codex CLI (`codex`) is not installed or not on PATH")
    message, hint = format_friendly_error(exc)
    assert message.startswith("The job failed")
    assert hint is not None
    assert "npm install -g @openai/codex" in hint and "codex login" in hint
    assert "claude.ai" not in hint


def test_orchestrator_codex_not_logged_in_hint_points_at_codex_login():
    exc = OrchestratorError("codex is not logged in on this machine")
    _, hint = format_friendly_error(exc)
    assert hint is not None
    assert "codex login" in hint and "ChatGPT" in hint
    assert "--team" in hint
