"""Regression tests for run_job's exit and cleanup paths.

Offline: the real ``run_job`` on ``FakeArchil`` with ``FakeClaude`` brains (``E2EHarness``)."""

from __future__ import annotations

import io
import signal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from rich.console import Console

import fakes
from elves import orchestrator
from elves.config import Settings
from fakes import E2EHarness, MemDisk


# A quit after the report ------------------------------------------------------------------------------------------
def _brain_files(h: E2EHarness) -> list[Path]:
    env_files = [Path(s.bridge["env-file"]) for s in h.claude.sessions if s.bridge.get("env-file")]
    return env_files + [Path(env.parent) for env in env_files]


@pytest.mark.parametrize("how", ["second-ctrl-c", "sigterm"])
def test_a_quit_after_the_report_still_removes_child_env(monkeypatch, how):
    h = E2EHarness(monkeypatch)
    final_page = lambda e: e.key.endswith("/result/live.html") and any(ev == "share" for ev, _ in h.world.fired)  # noqa: E731
    if how == "second-ctrl-c":
        h.world.on("share", "sigint")  # swallowed by guard_cleanup_from_ctrl_c ("press Ctrl+C again to quit")
        h.world.on("put", "sigint", when=final_page)  # the guard's quit: KeyboardInterrupt
    else:
        h.world.on("share", lambda e: None)  # only records that the report was shared
        h.world.on("put", lambda e: signal.raise_signal(signal.SIGTERM), when=final_page)  # run_job's own handler
    with pytest.raises(AssertionError, match="KeyboardInterrupt escaped run_job"):  # quitting is the guard's design
        h.run()
    assert h.world.leaked() == []
    files = _brain_files(h)
    assert files and not [p for p in files if p.exists()]  # before the fix: child.env (ARCHIL_API_KEY) survived
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == h.signals_before


# Ctrl+C while the failure bundle is exported ----------------------------------------------------------------------
def test_ctrl_c_while_exporting_the_failure_bundle_still_returns_the_failed_result(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-2", 1): "crash", ("elf-2", 2): "crash"})
    h.world.on("exec", "ctrl_c", when=lambda e: "test -d .git" in e.command and "git bundle create" in e.command)
    h.run()  # before the fix: AssertionError 'KeyboardInterrupt escaped run_job'
    summary = h.assert_clean_exit("failed")
    assert "elves failed: elf-2" in summary["error"] and h.world.fired
    assert h.result.bundle_key is None


# Ctrl+C while the live dashboard starts ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(lambda h: h.world.on("run", "ctrl_c", when=lambda e: "http.server" in e.command), id="serve"),
        pytest.param(lambda h: h.world.on("expose", "ctrl_c", when=lambda e: e.port == 8080), id="expose"),
    ],
)
def test_ctrl_c_while_the_dashboard_starts_stops_its_writer(monkeypatch, setup):
    h = E2EHarness(monkeypatch)
    setup(h)
    h.run()
    h.assert_clean_exit("cancelled")  # before the fix: threads left running: ['elves-live-...']
    assert h.world.fired and h.result.dashboard_url is None


# A failed fork announcement ---------------------------------------------------------------------------------------
def test_a_failed_fork_announcement_keeps_the_forks(monkeypatch):
    h = E2EHarness(monkeypatch)
    real = orchestrator.post_chat

    def flaky(disk, job_id, agent, message):
        if message.startswith("Forked myself"):
            raise ConnectionError("archil: disk put failed (connection reset)")
        return real(disk, job_id, agent, message)

    monkeypatch.setattr(orchestrator, "post_chat", flaky)
    h.run()
    summary = h.assert_clean_exit("done")  # before the fix: failed, KeyError: 'elf-1' (forks deleted, no fallback)
    assert summary["spawn_mode"] == "fork"
    assert "falling back" not in h.console_text()


# A Santa stop that raises after it took effect --------------------------------------------------------------------
def test_a_santa_stop_that_raises_after_stopping_restarts_santa_before_the_fallback(monkeypatch):
    h = E2EHarness(monkeypatch)
    real_stop, raised = fakes.ArchilSandbox.stop, []

    def stop(self, *, wait=True, **kw):
        res = real_stop(self, wait=wait, **kw)  # Archil applied the stop (processes killed, status stopped)
        if self.agent == "santa" and not raised:
            raised.append(1)
            raise httpx.ConnectError("[Errno 10061] connection refused")  # the SDK's status poll ran out of retries
        return res

    monkeypatch.setattr(fakes.ArchilSandbox, "stop", stop)
    h.run()
    h.assert_clean_exit("done")  # before the fix: failed, 'exec on stopped sandbox santa' after a full wave
    assert h.result.spawn_mode == "create" and raised
    santa = h.world.by_agent("santa")[0]
    assert sum("http.server" in cmd for cmd, _ in santa.runs) == 2  # the dashboard was served again


def test_the_stop_check_reads_archils_status_not_the_stale_handle():
    """archil returns a new Sandbox from stop/start: the old handle keeps saying 'running'."""

    class Santa:
        id = "sbx-santa"
        status = "running"  # stale, as on a real SDK handle

        def __init__(self) -> None:
            self.server, self.events = "running", []

        def stop(self, *, wait=True):
            self.events.append("stop")
            self.server = "stopped"
            raise httpx.ConnectError("status poll failed")

        def refresh(self):
            return SimpleNamespace(status=self.server)

        def start(self, *, wait=True):
            self.events.append("start")
            self.server = "running"
            return self

        def run(self, command, **kw):
            self.events.append("serve")
            return SimpleNamespace(disconnect=lambda: None)

        def fork(self, **kw):
            raise AssertionError("no fork after a failed stop")

    run = orchestrator._Run(Settings(), None, MemDisk(), "job-x", Console(file=io.StringIO()))
    run.santa = Santa()
    with pytest.raises(httpx.ConnectError):
        orchestrator._spawn_elves_via_fork(run, ["elf-1"], 600, restart_dashboard=True)
    assert run.santa.events == ["stop", "start", "serve"] and run.santa.server == "running"  # before: ["stop"]
