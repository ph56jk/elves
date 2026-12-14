"""Claim receipts in the reports and the live dashboard: never fatal, and the bundle is not re-read per refresh."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
import elves.live as live_module
import elves.receipts as receipts
from elves.config import Settings
from elves.live import LiveDashboard, live_key
from elves.models import ChatMessage, JobMetadata
from elves.pull import bundle_key, legacy_bundle_key
from elves.receipts import ReceiptsReport
from elves.report import ReportData, collect_report_data, publish_report, render_report_html
from elves.report_md import render_report_markdown
from elves.workshop import post_chat, write_job_meta, write_result, write_task

from fakes import MemDisk
from test_receipts_bundle import _bare_repo, _commit, _file_tree, _git

JOB = "20261214-0900Z-live-receipts"


class CountingDisk(MemDisk):
    """Counts the downloads of every key."""

    def __init__(self) -> None:
        super().__init__()
        self.gets: Counter[str] = Counter()

    def get_object(self, key):
        self.gets[key] += 1
        return super().get_object(key)


class UnlistableBundleDisk(CountingDisk):
    """Cannot list the bundle's folders, so nothing cheap tells whether the bundle changed."""

    def list_objects(self, prefix=None, **kwargs):
        if str(prefix or "").startswith((f"jobs/{JOB}/export/", f"jobs/{JOB}/result/")):
            raise ConnectionError("connection_closed")
        return super().list_objects(prefix, **kwargs)


def _bundle(repo: Path, tmp_path: Path) -> bytes:
    out = tmp_path / "repo.bundle"
    _git(repo, "bundle", "create", str(out), "--all")
    return out.read_bytes()


def _seeded_disk(disk: MemDisk | None = None) -> MemDisk:
    disk = disk if disk is not None else MemDisk()
    write_task(disk, JOB, "Build a tiny app")
    write_job_meta(disk, JobMetadata(job_id=JOB, task="Build a tiny app", created_at="2026-12-14T09:00:00+00:00"))
    write_result(disk, JOB, {"status": "done", "tests_passed": True})
    post_chat(disk, JOB, "elf-1", "pushed elf-1/api at abc1234; 5 pass, 0 fail")
    return disk


def test_a_receipts_failure_never_takes_the_reports_or_the_dashboard_down_and_is_never_silent(monkeypatch, caplog):
    def broken(*_args, **_kwargs):
        raise ValueError("Exceeds the limit (4300 digits) for integer string conversion")

    monkeypatch.setattr(receipts, "verify_job_receipts", broken)
    disk = _seeded_disk()

    error = "ValueError: Exceeds the limit (4300 digits) for integer string conversion"
    with caplog.at_level("WARNING", logger="elves.report"):
        data = collect_report_data(disk, JOB)
    assert data.receipts == ReceiptsReport(job_id=JOB, bundle_inspected=False, error=error)
    assert f"verifying the claim receipts of {JOB} failed: {error}" in caplog.text
    assert [m.message for m in data.chat] == ["pushed elf-1/api at abc1234; 5 pass, 0 fail"]

    assert publish_report(disk, JOB).startswith("https://share.invalid/")
    assert b"pushed elf-1/api at abc1234" in disk.store[f"jobs/{JOB}/result/report.html"]
    # The page says the claims were not checked: no Receipts section at all reads as a job that made no claims.
    assert f"The claims could not be checked ({error}).".encode() in disk.store[f"jobs/{JOB}/result/report.html"]

    live = LiveDashboard(disk, JOB)
    assert live.write_now() is True, live.last_error
    assert live.write_now(final=True) is True, live.last_error
    assert b"Final report" in disk.store[live_key(JOB)]

    # Report data whose receipts were never computed goes through the same fallback when rendered.
    bare = ReportData(job_id=JOB, chat=[ChatMessage(ts_ms=1, agent="elf-1", message="pushed at abc1234")])
    page = render_report_html(bare)
    assert "pushed at abc1234" in page
    assert f'<h2>Receipts</h2><p class="sub"><span class="fail">The claims could not be checked ({error}).</span>' in page
    markdown = render_report_markdown(bare)
    assert f"## Receipts\n\nThe claims could not be checked ({error}). No claim here is verified or contradicted.\n" in markdown

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    # `elves receipts` exists to check the claims: a failure to check them must not read as "no claims" (exit 0,
    # counts.total == 0 passes a script that tests contradicted == 0).
    for args in (["receipts", JOB, "--json"], ["receipts", JOB]):
        res = CliRunner().invoke(cli.app, args)
        assert res.exit_code == 1, res.output
        assert f"Could not inspect receipts: {error}" in res.output
        assert res.stdout == ""


def test_the_dashboard_downloads_and_clones_an_unchanged_bundle_only_once(tmp_path):
    disk = _seeded_disk(CountingDisk())
    live = LiveDashboard(disk, JOB)
    for _ in range(3):  # no bundle before the merge step: no refresh tries to download one
        assert live.write_now() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 0 and disk.gets[legacy_bundle_key(JOB)] == 0

    repo = _bare_repo(tmp_path)
    tree = _file_tree(repo)
    first = _commit(repo, tree, "init")
    _git(repo, "update-ref", "refs/heads/main", first)
    disk.put_object(bundle_key(JOB), _bundle(repo, tmp_path))
    for _ in range(4):
        assert live.write_now() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 1
    assert live.bundle_facts().commit_shas == {first}

    # A new bundle (the QA repairs export one) is inspected once more; publish_report and the final page reuse it.
    second = _commit(repo, tree, "fix", first)
    _git(repo, "update-ref", "refs/heads/main", second)
    disk.put_object(bundle_key(JOB), _bundle(repo, tmp_path))
    post_chat(disk, JOB, "elf-1", f"pushed at {second[:7]}")
    assert live.write_now() is True and live.write_now() is True, live.last_error
    assert publish_report(disk, JOB, bundle_facts=live.bundle_facts()).startswith("https://share.invalid/")
    assert live.finish() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 2
    assert f"commit {second[:7]}: verified" in disk.store[live_key(JOB)].decode()
    assert f"commit {second[:7]}: verified" in disk.store[f"jobs/{JOB}/result/report.html"].decode()


@pytest.mark.parametrize("unlistable", [True, False], ids=["unlistable-disk", "unreadable-bundle"])
def test_a_bundle_of_unknown_state_is_inspected_at_most_once_a_minute_and_for_the_final_page(
    tmp_path, monkeypatch, unlistable
):
    disk = _seeded_disk(UnlistableBundleDisk() if unlistable else CountingDisk())
    if unlistable:
        repo = _bare_repo(tmp_path)
        _git(repo, "update-ref", "refs/heads/main", _commit(repo, _file_tree(repo), "init"))
        disk.put_object(bundle_key(JOB), _bundle(repo, tmp_path))
    else:  # a bundle that cannot be read this time must not be given up on for the rest of the run
        disk.put_object(bundle_key(JOB), b"not a git bundle")
    live = LiveDashboard(disk, JOB)
    for _ in range(3):
        assert live.write_now() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 1
    assert live.bundle_facts().available is unlistable

    monkeypatch.setattr(live_module, "BUNDLE_RECHECK_SECONDS", 0.0)  # a minute later
    assert live.write_now() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 2
    monkeypatch.setattr(live_module, "BUNDLE_RECHECK_SECONDS", 3600.0)
    assert live.finish() is True, live.last_error
    assert disk.gets[bundle_key(JOB)] == 3
