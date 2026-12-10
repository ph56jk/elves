"""Regression tests for two small hardening gaps found in the second security audit.

1. ``clean_claude_env`` (used for every default Claude brain, Santa's planning and repair calls and the QA elf)
   had no secret-name denial, although README and SECURITY.md say it does: ``ELVES_*`` names such as
   ``ELVES_GITHUB_API_KEY`` passed. It now applies the same denial as ``filter_env``.
2. The contained-brain check reported a clean run when the brain's empty working directory had been removed or
   replaced by a file or link, which is a host write too.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from elves.brain_runner import clean_claude_env
from elves.orchestrator import _verify_contained_empty_dirs
from fakes import MemDisk


def test_clean_claude_env_denies_secret_names_even_in_the_allowed_namespace():
    env = clean_claude_env(
        {
            "PATH": "/bin",
            "ELVES_DISK_ID": "dsk-1",
            "ELVES_GITHUB_API_KEY": "x",
            "ELVES_DB_PASSWORD": "x",
            "ELVES_SECRET": "x",
            "HTTPS_PROXY": "http://proxy:8080",
            "NODE_EXTRA_CA_CERTS": "/ca.pem",
            "ANTHROPIC_API_KEY": "x",
            "GITHUB_TOKEN": "x",
        }
    )
    assert env == {
        "PATH": "/bin",
        "ELVES_DISK_ID": "dsk-1",
        "HTTPS_PROXY": "http://proxy:8080",
        "NODE_EXTRA_CA_CERTS": "/ca.pem",
    }


def _run():
    return SimpleNamespace(console=Console(file=io.StringIO(), force_terminal=False, width=200), disk=MemDisk(), job_id="j")


def test_contained_check_still_reports_an_untouched_directory_as_clean(tmp_path):
    work = tmp_path / "codex-empty"
    work.mkdir()
    checks: list[dict] = []
    _verify_contained_empty_dirs(_run(), [{"agent": "elf-1", "brain": "codex", "cwd": str(work)}], checks)
    assert checks == [{"agent": "elf-1", "brain": "codex", "clean": True, "unexpected_entries": []}]


def test_contained_check_reports_a_removed_working_directory_as_not_clean(tmp_path):
    checks: list[dict] = []
    run = _run()
    _verify_contained_empty_dirs(run, [{"agent": "elf-1", "brain": "codex", "cwd": str(tmp_path / "gone")}], checks)
    assert checks[0]["clean"] is False
    assert "Post-run check failed for elf-1" in run.console.file.getvalue()


def test_contained_check_reports_a_directory_replaced_by_a_file_as_not_clean(tmp_path):
    work = tmp_path / "codex-empty"
    work.write_text("not a directory any more", encoding="utf-8")
    checks: list[dict] = []
    _verify_contained_empty_dirs(_run(), [{"agent": "elf-1", "brain": "codex", "cwd": str(work)}], checks)
    assert checks[0]["clean"] is False


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need extra privileges on Windows")
def test_contained_check_reports_a_directory_replaced_by_a_link_as_not_clean(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    work = tmp_path / "codex-empty"
    Path(work).symlink_to(elsewhere, target_is_directory=True)
    checks: list[dict] = []
    _verify_contained_empty_dirs(_run(), [{"agent": "elf-1", "brain": "codex", "cwd": str(work)}], checks)
    assert checks[0]["clean"] is False
