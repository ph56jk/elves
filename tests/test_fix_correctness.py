"""Regression tests for the findings in the correctness review (REPORT-correctness.md)."""

from __future__ import annotations

import io

from rich.console import Console

from elves import orchestrator
from elves.config import Settings
from elves.orchestrator import MAX_HEAL_ROUNDS, elf_ttl_seconds, run_job, santa_ttl_seconds

from fakes import FakeClient, MemDisk


def quiet() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


# ----------------------------------------------------------------------------- 1. sandbox TTLs
def test_santa_ttl_outlives_the_whole_pipeline_with_the_demo_settings():
    # demo.sh uses --keep-alive 10 with the default --timeout 1200; the old formula gave 1800 s in total.
    brain_timeout, keep_alive = 1200, 10
    plan = 2 * 600
    work = 2 * brain_timeout  # includes the zero-tool retry
    integrate = 2 * 300 + MAX_HEAL_ROUNDS * (600 + 2 * 300)
    assert santa_ttl_seconds(brain_timeout, keep_alive) >= plan + work + integrate + keep_alive * 60


def test_elf_ttl_grows_with_the_brain_timeout():
    assert elf_ttl_seconds(1200) >= 2 * 1200
    assert elf_ttl_seconds(3600) >= 2 * 3600
    assert elf_ttl_seconds(60) == 1800  # never shorter than the old fixed value


def test_run_job_creates_sandboxes_with_budgeted_ttls():
    client, disk = FakeClient(fail_on="git clone -q"), MemDisk()
    run_job(
        Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(),
        verify_url=False, brain_timeout=1800, keep_alive_minutes=10,
    )
    by_agent = {box.kwargs["labels"]["agent"]: box.kwargs["max_ttl_seconds"] for box in client.created}
    assert by_agent["santa"] == santa_ttl_seconds(1800, 10)
    assert by_agent["elf-1"] == by_agent["elf-2"] == elf_ttl_seconds(1800)
    assert orchestrator.elf_ttl_seconds(1800) >= 2 * 1800
