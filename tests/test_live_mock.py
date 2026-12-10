"""Live end-to-end test on real Archil (mock elves, no Claude). Run with ELVES_LIVE_TESTS=1."""

import os
from pathlib import Path

import pytest

from elves.archil_client import create_client, open_workshop_disk
from elves.config import load_settings
from elves.orchestrator import http_check, run_job
from elves.workshop import read_board, read_chat

pytestmark = pytest.mark.skipif(os.getenv("ELVES_LIVE_TESTS") != "1", reason="set ELVES_LIVE_TESTS=1 to run on real Archil")

ROOT = Path(__file__).resolve().parents[1]


def test_mock_run_end_to_end_on_real_archil():
    settings = load_settings(ROOT / ".env")
    disk = open_workshop_disk(settings)
    result = run_job(settings, "Live test tiny Node app", elves=2, mock=True, keep_alive_minutes=0, env_file=ROOT / ".env")
    assert result.status == "done", result.error
    assert result.tests_passed is True
    assert result.merged_branches == ["elf-1", "elf-2"]
    assert result.app_url and result.app_url.startswith("https://")
    chat = read_chat(disk, result.job_id)
    assert any("@elf-2" in m.message or "@elf-1" in m.message for m in chat)
    assert {b.agent: b.status for b in read_board(disk, result.job_id)}["elf-1"] == "done"
    left = create_client(settings).sandboxes.list(labels={"app": "elves", "job": result.job_id})
    assert left == []
    # With keep_alive=0 the app is torn down together with Santa's sandbox.
    status, _ = http_check(result.app_url + "/api/health", tries=1, delay=0)
    assert status != 200
