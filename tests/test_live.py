"""Offline tests for the live web dashboard (elves/live.py) and its wiring in the orchestrator."""

import io
import time

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.live import (
    DASHBOARD_PORT,
    LiveDashboard,
    dashboard_url,
    index_key,
    live_key,
    render_final_html,
    render_index_html,
    render_live_html,
    serve_command,
)
from elves.mock_elf import build_mock_plan
from elves.models import JobMetadata, SandboxUsage
from elves.orchestrator import run_job
from elves.report import CSS, ReportData
from elves.santa import validate_plan
from elves.workshop import write_job_meta, write_task

from fakes import FakeClient, MemDisk, ScriptedClient

JOB = "20261210-0900Z-demo"
CREATED = "2026-12-10T09:00:00+00:00"
CREATED_MS = 1_796_893_200_000  # 2026-12-10T09:00:00Z


def meta(status="working", **kw):
    return JobMetadata(job_id=JOB, task="Build a Secret Santa app", created_at=CREATED, status=status, mode="claude", **kw)


# ----------------------------------------------------------------------------- pure helpers
def test_serve_command_serves_the_result_folder_on_the_dashboard_port():
    assert DASHBOARD_PORT == 8080
    cmd = serve_command(JOB)
    assert cmd == "python3 -m http.server 8080 --bind 0.0.0.0 --directory /workshop/result"
    assert ";" not in cmd and "&&" not in cmd


def test_dashboard_url_points_at_live_html():
    assert dashboard_url("https://8080-abc.archil.app") == "https://8080-abc.archil.app/live.html"
    assert dashboard_url("https://8080-abc.archil.app/") == "https://8080-abc.archil.app/live.html"
    assert live_key(JOB) == f"jobs/{JOB}/result/live.html" and index_key(JOB) == f"jobs/{JOB}/result/index.html"


def test_index_redirects_to_the_live_page():
    page = render_index_html()
    assert 'http-equiv="refresh" content="0; url=live.html"' in page and 'href="live.html"' in page


# ----------------------------------------------------------------------------- rendering
def test_live_page_looks_like_the_report_and_refreshes_every_three_seconds():
    usage = [SandboxUsage(agent="santa", started_ms=CREATED_MS)]
    data = ReportData(job_id=JOB, task="Build a Secret Santa app", meta=meta(sandboxes=usage))
    page = render_live_html(data, now_ms=CREATED_MS + 130_000)
    assert '<meta http-equiv="refresh" content="3">' in page
    assert CSS in page and "report-header" in page and '<div class="cards">' in page
    assert "<title>Elves live: Build a Secret Santa app</title>" in page
    assert "<b>LIVE</b>" in page and "status <b>working</b>" in page and "refreshes every 3 s" in page
    assert "elapsed 2m 10s" in page and "130s" in page  # banner and Time card both show live elapsed time
    assert "Archil cost ~$" in page and "1 still running" in page


def test_final_page_is_the_report_without_the_refresh_tag():
    data = ReportData(
        job_id=JOB,
        meta=meta("done"),
        summary={"status": "done", "duration_seconds": 369.0, "tests_passed": True},
    )
    page = render_final_html(data, now_ms=CREATED_MS)
    assert 'http-equiv="refresh"' not in page
    assert "<b>Final report</b>" in page and "finished in 6m 09s" in page and "no longer refreshes" in page
    assert 'class="live-banner final"' in page
    failed = render_final_html(ReportData(job_id=JOB, meta=meta("failed"), summary={"status": "failed"}))
    assert 'class="live-banner final failed"' in failed


def test_live_page_escapes_agent_controlled_text():
    data = ReportData(job_id=JOB, task="<script>alert(1)</script>", meta=meta("<img src=x onerror=1>"))
    page = render_live_html(data, now_ms=CREATED_MS)
    assert "<script>alert(1)</script>" not in page and "<img src=x" not in page
    assert "&lt;img src=x onerror=1&gt;" in page


def test_live_page_handles_a_job_with_no_metadata_yet():
    page = render_live_html(ReportData(job_id=JOB), now_ms=CREATED_MS)
    assert "<b>LIVE</b>" in page and "status <b>starting</b>" in page and "no plan stored" in page


# ----------------------------------------------------------------------------- the writer thread
def seeded_disk(status="working"):
    disk = MemDisk()
    write_task(disk, JOB, "Build a Secret Santa app")
    write_job_meta(disk, meta(status))
    return disk


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_dashboard_writes_index_and_keeps_live_html_fresh_until_finished():
    disk = seeded_disk()
    live = LiveDashboard(disk, JOB, interval=0.01)
    live.start()
    try:
        assert index_key(JOB) in disk.store and live_key(JOB) in disk.store
        assert wait_for(lambda: live.writes >= 3), live.last_error
        assert b'http-equiv="refresh"' in disk.store[live_key(JOB)]
        write_job_meta(disk, meta("done"))
    finally:
        assert live.finish() is True
    final = disk.store[live_key(JOB)].decode()
    assert 'http-equiv="refresh"' not in final and "Final report" in final
    # nothing can overwrite the final page afterwards
    assert live.write_now() is False and live.write_now(final=True) is False
    assert disk.store[live_key(JOB)].decode() == final


class FlakyDisk(MemDisk):
    def __init__(self):
        super().__init__()
        self.fail_live = True

    def put_object(self, key, body, content_type=None):
        if self.fail_live and key.endswith("/live.html"):
            raise ConnectionError("connection_closed")
        super().put_object(key, body, content_type)


def test_write_failures_are_counted_and_never_raised():
    disk = FlakyDisk()
    live = LiveDashboard(disk, JOB, interval=0.01)
    live.start()
    assert wait_for(lambda: live.errors >= 2)
    live.stop()
    assert "ConnectionError" in live.last_error and live_key(JOB) not in disk.store
    disk.fail_live = False
    assert live.finish() is True and live_key(JOB) in disk.store


# ----------------------------------------------------------------------------- orchestrator wiring
@pytest.fixture
def wiring(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=3) for s in specs},
    )


def capture():
    return Console(file=io.StringIO(), force_terminal=False, width=400)


def test_run_serves_the_dashboard_from_santa_and_prints_the_url_first(wiring):
    client, disk, console = ScriptedClient({}), MemDisk(), capture()
    result = run_job(Settings(), "Build a tiny Secret Santa app", elves=2, client=client, disk=disk, console=console,
                     verify_url=False, keep_alive_minutes=10, mock=False, live_interval=0.01)
    assert result.status == "done", result.error
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    command, kwargs, proc = santa.runs[0]
    assert command == serve_command(result.job_id)
    assert kwargs["cwd"] == "/workshop/result" and proc.disconnected
    assert santa.exposed[0] == 8080 and 3000 in santa.exposed
    assert any("/workshop/result" in c and c.find("mkdir -p") >= 0 for c in santa.commands)
    assert result.dashboard_url == "https://8080-fake.example.app/live.html"
    output = console.file.getvalue()
    assert f"Live dashboard: {result.dashboard_url}" in output
    assert output.index("Live dashboard:") < output.index("Santa is planning")
    meta_json = disk.store[f"jobs/{result.job_id}/meta.json"].decode()
    assert result.dashboard_url in meta_json
    page = disk.store[live_key(result.job_id)].decode()
    assert "Final report" in page and 'http-equiv="refresh"' not in page and "status <b>done</b>" in page
    assert index_key(result.job_id) in disk.store
    assert result.keep_alive_minutes == 10


def test_dashboard_problems_never_fail_the_job():
    client, disk, console = FakeClient(fail_on="git clone -q"), MemDisk(), capture()
    result = run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=console,
                     verify_url=False, live_interval=0.01)
    # FakeSandbox has no run()/expose_port(): the dashboard is skipped and the job goes on to its real failure
    assert result.status == "failed" and "could not set up elves" in result.error
    assert result.dashboard_url is None and result.keep_alive_minutes == 0
    assert "live dashboard unavailable" in console.file.getvalue()
    assert all(box.deleted for box in client.created)


def test_plans_may_not_take_the_dashboard_port():
    plan = build_mock_plan("x", 2)
    plan.integration.port = 8080
    assert any("reserved for the live dashboard" in p for p in validate_plan(plan, 2))
    plan.integration.port = 3000
    assert not any("reserved" in p for p in validate_plan(plan, 2))


def test_watch_shows_the_dashboard_url():
    from test_cost_display import render_text

    snapshot = {"job_id": JOB, "task": "t", "meta": meta(dashboard_url="https://8080-x.app/live.html"),
                "board": [], "chat": [], "logs": {}}
    assert "Live:   https://8080-x.app/live.html" in render_text(snapshot)


def test_write_now_refuses_to_write_when_lock_times_out():
    class _BusyLock:
        def acquire(self, timeout=None):
            return False

        def release(self):
            raise AssertionError("release called when acquire failed")

    disk = seeded_disk()
    live = LiveDashboard(disk, JOB)
    live._write_lock = _BusyLock()  # type: ignore[assignment]
    assert live.write_now() is False
    assert live.errors == 1
    assert live.last_error == "TimeoutError: live dashboard write lock timed out"
    assert live_key(JOB) not in disk.store


def test_stop_joins_thread_even_if_ctrl_c_hits_during_join(monkeypatch):
    import threading

    disk = seeded_disk()
    live = LiveDashboard(disk, JOB, interval=0.02)
    live.start()
    orig_join = threading.Thread.join
    interrupted = {"done": False}

    def flaky_join(self, timeout=None):
        if self is live._thread and not interrupted["done"]:
            interrupted["done"] = True
            raise KeyboardInterrupt()
        return orig_join(self, timeout=timeout)

    monkeypatch.setattr(threading.Thread, "join", flaky_join)
    live.stop()
    assert interrupted["done"] is True
    assert live._thread is not None and not live._thread.is_alive()
