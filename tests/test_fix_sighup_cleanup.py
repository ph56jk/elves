"""Regression tests: a hangup (SIGHUP) during ``elves run`` is a cancelled run that cleans up.

run_job turned SIGTERM into a KeyboardInterrupt but left SIGHUP alone, so closing the terminal or a dropped SSH
session on macOS/Linux killed the CLI at once: Santa and the elves kept billing until their Archil TTL, and child.env
(the Archil key) stayed in the temp dir. Under nohup (SIGHUP ignored) a hangup must stay ignored.

Offline: the real ``run_job`` on ``FakeArchil`` (``E2EHarness``). Windows has no SIGHUP, so there SIGBREAK, which
``signal.signal`` and ``signal.raise_signal`` accept, stands in for it. The test installs its own handler first, so a
raised signal never meets the default action (which would end pytest).
"""

from __future__ import annotations

import signal
import threading

import pytest

from fakes import E2EHarness


class _HungUp(Exception):
    """Raised by the test's own SIGHUP handler: the hangup reached it instead of run_job's handler."""


@pytest.fixture
def sighup(monkeypatch):
    """The hangup signal number; its handler is restored after the test (SIGBREAK stands in on Windows)."""
    if not hasattr(signal, "SIGHUP"):
        if not hasattr(signal, "SIGBREAK"):
            pytest.skip("this platform has neither SIGHUP nor SIGBREAK")
        monkeypatch.setattr(signal, "SIGHUP", signal.SIGBREAK, raising=False)
    sig = signal.SIGHUP
    original = signal.getsignal(sig)
    yield sig
    signal.signal(sig, original if original is not None else signal.SIG_DFL)


def _first_elf_step_on_the_main_thread(e) -> bool:
    """The slot preparation before WORK: Santa and the elves are up and child.env is on disk."""
    return getattr(e.box, "agent", "").startswith("elf-") and threading.current_thread() is threading.main_thread()


def _hang_up(sig: int) -> None:
    if signal.getsignal(sig) not in (signal.SIG_DFL, None):  # never the default action: it would end pytest
        signal.raise_signal(sig)


def test_a_hangup_mid_run_is_a_cancelled_run_that_cleans_up(monkeypatch, sighup):
    h = E2EHarness(monkeypatch)
    reached_caller = []

    def callers_handler(signum, frame):  # stands in for the default action, which ends the process
        reached_caller.append(signum)
        raise _HungUp()

    signal.signal(sighup, callers_handler)
    h.world.on("exec", lambda e: _hang_up(sighup), when=_first_elf_step_on_the_main_thread)
    h.run()
    assert h.world.fired, "the hangup was never sent"
    assert reached_caller == [], "run_job left the hangup to the previous handler (by default: the process dies)"
    h.assert_clean_exit("cancelled")  # no leaked sandboxes, child.env and the MCP configs are gone
    assert signal.getsignal(sighup) is callers_handler  # restored after the run


def test_a_hangup_under_nohup_stays_ignored(monkeypatch, sighup):
    h = E2EHarness(monkeypatch)
    signal.signal(sighup, signal.SIG_IGN)  # nohup
    during_run = []

    def hang_up(e):
        during_run.append(signal.getsignal(sighup))
        _hang_up(sighup)

    h.world.on("exec", hang_up, when=_first_elf_step_on_the_main_thread)
    h.run()
    assert during_run == [signal.SIG_IGN]  # run_job did not take over a hangup the user chose to ignore
    h.assert_clean_exit("done")
    assert signal.getsignal(sighup) is signal.SIG_IGN
