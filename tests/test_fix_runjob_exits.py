"""Regression tests for run_job's exit and cleanup paths.

Offline: the real ``run_job`` on ``FakeArchil`` with ``FakeClaude`` brains (``E2EHarness``)."""

from __future__ import annotations

import signal
from pathlib import Path

import pytest

from elves import orchestrator
from fakes import E2EHarness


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
