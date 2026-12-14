"""Offline tests for the derived Archil operations ledger."""

from __future__ import annotations


from typer.testing import CliRunner

import elves.cli as cli
from elves import archil_client
from elves.archil_ledger import ArchilLedger, build_archil_ledger, format_archil_ledger_line
from elves.cli import app
from elves.config import Settings
from elves.models import JobMetadata, LogEvent, SandboxUsage
from elves.report import collect_report_data, render_report_html
from elves.snapshot import bundled_snapshots, load_snapshot
from elves.workshop import append_log_event, write_job_meta, write_result, write_task

from fakes import MemDisk

JOB = "j-ledger"


def _usage(agent: str) -> SandboxUsage:
    return SandboxUsage(agent=agent, sandbox_id=f"sbx-{agent}", started_ms=1)


def _seed_disk() -> MemDisk:
    disk = MemDisk()
    write_task(disk, JOB, "Build a ledger test app")
    write_job_meta(
        disk,
        JobMetadata(
            job_id=JOB,
            task="Build a ledger test app",
            created_at="2026-12-10T10:00:00+00:00",
            status="done",
            mode="claude",
            app_url="https://3000-demo.archil.app",
            dashboard_url="https://8080-demo.archil.app",
            report_url="https://share.example/report",
            sandboxes=[_usage("santa"), _usage("elf-1"), _usage("elf-2")],
        ),
    )
    write_result(
        disk,
        JOB,
        {
            "status": "done",
            "spawn_mode": "fork",
            "app_url": "https://3000-demo.archil.app",
            "dashboard_url": "https://8080-demo.archil.app",
            "report_url": "https://share.example/report",
        },
    )
    events = [
        LogEvent(ts_ms=1, agent="elf-1", tool="bash"),
        LogEvent(ts_ms=2, agent="elf-1", tool="bash", ok=False),
        LogEvent(ts_ms=3, agent="elf-1", tool="read_file"),
        LogEvent(ts_ms=4, agent="elf-1", tool="edit_file"),
        LogEvent(ts_ms=5, agent="elf-1", tool="write_file"),
        LogEvent(ts_ms=5, agent="elf-1", tool="write_file", ok=False),  # no upload is proven when the call fails
        LogEvent(ts_ms=6, agent="elf-1", tool="list_files"),
        LogEvent(ts_ms=7, agent="elf-1", tool="grep"),
        LogEvent(ts_ms=8, agent="elf-1", tool="chat_say", args={"attach_commit": True}),
        LogEvent(ts_ms=9, agent="elf-1", tool="chat_say", args={"attach_commit": False}),
        LogEvent(ts_ms=10, agent="elf-1", tool="board_update"),
        LogEvent(ts_ms=11, agent="elf-1", tool="bash", kind="stream"),
    ]
    for event in events:
        append_log_event(disk, JOB, event)
    disk.put_object(f"jobs/{JOB}/result/report.html", b"<html></html>", "text/html")
    return disk


def test_build_archil_ledger_derives_operations_from_recorded_meta_logs_and_objects():
    disk = _seed_disk()

    ledger = build_archil_ledger(disk, JOB)

    assert ledger.sandboxes_total == 3
    assert ledger.sandboxes_created == 1
    assert ledger.sandboxes_forked == 2
    # bash calls count once; read/edit pay for their scan+download helper execs; list/grep count once;
    # attach_commit pays for its git revision probe. Retries and orchestrator execs are not knowable from logs.
    assert ledger.execs == 9
    assert ledger.uploads == 2  # edit_file + write_file
    assert ledger.disk_objects == len(disk.store)
    assert ledger.disk_bytes == sum(len(value) for value in disk.store.values())
    assert ledger.ports_exposed == 2
    assert ledger.ports == (3000, 8080)
    assert ledger.share_links == 1  # the same report URL in meta and summary is counted once
    assert not ledger.disk_truncated


def test_collect_report_data_carries_the_ledger_into_html():
    disk = _seed_disk()

    data = collect_report_data(disk, JOB)

    assert data.ledger is not None
    assert data.ledger.execs == 9
    html = render_report_html(data)
    assert "Archil ledger" in html
    assert ".card.ledger-card { grid-column: 1 / -1; }" in html
    assert "1 created + 2 forked" in html
    assert "9+ recorded execs" in html
    assert "2 uploads" in html
    assert "ports 3000, 8080" in html
    assert "1 share link" in html
    assert "orchestrator setup/merge execs" in html


def test_create_spawn_mode_counts_every_sandbox_as_created():
    disk = MemDisk()
    write_job_meta(
        disk,
        JobMetadata(
            job_id=JOB,
            task="t",
            created_at="2026-12-10T10:00:00+00:00",
            sandboxes=[_usage("santa"), _usage("elf-1")],
        ),
    )
    write_result(disk, JOB, {"spawn_mode": "create"})

    ledger = build_archil_ledger(disk, JOB)

    assert (ledger.sandboxes_total, ledger.sandboxes_created, ledger.sandboxes_forked) == (2, 2, 0)


def test_unknown_spawn_mode_leaves_the_created_forked_split_unknown():
    disk = MemDisk()
    write_job_meta(
        disk,
        JobMetadata(
            job_id=JOB,
            task="t",
            created_at="2026-12-10T10:00:00+00:00",
            sandboxes=[_usage("santa")],
        ),
    )

    ledger = build_archil_ledger(disk, JOB)

    assert ledger.sandboxes_total == 1
    assert ledger.sandboxes_created is None
    assert ledger.sandboxes_forked is None
    assert "1 sandbox" in format_archil_ledger_line(ledger)
    assert "created" not in format_archil_ledger_line(ledger)


def test_bundled_real_run_recordings_derive_expected_ledgers():
    expected = {
        "20261210-1622Z-north-pole-workshop-dashboard": (7, 1, 6, 94, 31, 47, 558943, 1),
        "20261210-1611Z-secret-santa-web-app-build-a-s": (4, 1, 3, 20, 12, 28, 253900, 1),
    }
    snapshots = {path.name.removesuffix(".snapshot.json.gz"): path for path in bundled_snapshots()}
    assert set(expected) <= set(snapshots)
    for job_prefix, (total, created, forked, execs, uploads, objects, byte_count, shares) in expected.items():
        snapshot = load_snapshot(snapshots[job_prefix])
        ledger = build_archil_ledger(snapshot.disk(), snapshot.job_id)
        assert (
            ledger.sandboxes_total,
            ledger.sandboxes_created,
            ledger.sandboxes_forked,
            ledger.execs,
            ledger.uploads,
            ledger.disk_objects,
            ledger.disk_bytes,
            ledger.share_links,
        ) == (total, created, forked, execs, uploads, objects, byte_count, shares)
        assert ledger.ports == (3000, 8080)


def test_truncated_disk_listing_is_formatted_as_a_lower_bound():
    ledger = ArchilLedger(disk_objects=17, disk_bytes=2048, disk_truncated=True)

    line = format_archil_ledger_line(ledger)

    assert "at least 17 disk objects" in line
    assert "2.0 KB" in line


def test_disk_command_prints_the_ledger_header_before_the_object_tree(monkeypatch):
    disk = _seed_disk()
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    result = CliRunner().invoke(app, ["disk", JOB])

    assert result.exit_code == 0, result.output
    assert "Archil ledger:" in result.output
    assert "3 sandboxes (1 created, 2 forked)" in result.output
    assert result.output.index("Archil ledger:") < result.output.index(f"jobs/{JOB}/")
