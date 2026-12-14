"""Santa's restart after the fork waits out a capacity refusal instead of failing the job (Archil judge, cycle 5).

archil 0.27.0 retries a start the region has no capacity for during ``max_throttle_wait`` seconds only (10 by
default), and Elves never raised it; a failed restart ends the job after Santa's planning call already ran.
"""

from __future__ import annotations

import io
import threading
from types import SimpleNamespace

import pytest
from archil.errors import ArchilApiError
from rich.console import Console

from elves import orchestrator
from elves.orchestrator import SantaRestartError


class Santa:
    def __init__(self, failures: list[Exception]) -> None:
        self.failures = list(failures)
        self.starts = 0

    def start(self, wait: bool = True) -> None:
        self.starts += 1
        if self.failures:
            raise self.failures.pop(0)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _run(santa: Santa) -> SimpleNamespace:
    out = io.StringIO()
    return SimpleNamespace(santa=santa, cancel=threading.Event(), console=Console(file=out, width=200), out=out)


def no_capacity() -> ArchilApiError:
    return ArchilApiError("no capacity in us-east-1", 503, "no_capacity")


def test_a_capacity_refusal_is_retried_with_growing_waits_until_santa_starts() -> None:
    santa, clock = Santa([no_capacity(), ArchilApiError("slow down", 429), no_capacity()]), Clock()
    run = _run(santa)

    orchestrator._restart_santa(run, restart_dashboard=False, sleep=clock.sleep, clock=lambda: clock.now)

    assert santa.starts == 4 and clock.sleeps == [5.0, 10.0, 20.0]
    assert run.out.getvalue().count("Archil has no capacity to restart Santa yet") == 3


def test_the_job_fails_once_the_capacity_wait_is_spent() -> None:
    santa, clock = Santa([no_capacity() for _ in range(50)]), Clock()

    with pytest.raises(SantaRestartError, match="did not restart after forking"):
        orchestrator._restart_santa(_run(santa), restart_dashboard=False, sleep=clock.sleep, clock=lambda: clock.now)

    assert sum(clock.sleeps) <= orchestrator.SANTA_RESTART_CAPACITY_WAIT_S
    assert clock.sleeps == [5.0, 10.0, 20.0, 30.0, 30.0, 30.0, 30.0]  # 155 s; one more 30 s wait would pass 180 s


@pytest.mark.parametrize(
    "error",
    [RuntimeError("start exploded"), ArchilApiError("bad request", 400, "invalid"), ArchilApiError("down", 503, "oops")],
)
def test_other_start_failures_fail_at_once(error: Exception) -> None:
    santa, clock = Santa([error]), Clock()

    with pytest.raises(SantaRestartError):
        orchestrator._restart_santa(_run(santa), restart_dashboard=False, sleep=clock.sleep, clock=lambda: clock.now)

    assert santa.starts == 1 and clock.sleeps == []


def test_a_cancelled_run_stops_waiting_for_capacity() -> None:
    santa, clock = Santa([no_capacity(), no_capacity()]), Clock()
    run = _run(santa)
    run.cancel.set()

    with pytest.raises(SantaRestartError):
        orchestrator._restart_santa(run, restart_dashboard=False, sleep=clock.sleep, clock=lambda: clock.now)

    assert santa.starts == 1 and clock.sleeps == []


def test_archil_notes_state_the_sdk_throttle_rule_and_the_extra_wait() -> None:
    """The doc's numbers are the SDK's and the code's, and the retry is not claimed as seen live."""
    from pathlib import Path

    from archil import _http_spec

    notes = (Path(__file__).resolve().parents[1] / "docs" / "ARCHIL_NOTES.md").read_text(encoding="utf-8")
    assert _http_spec.DEFAULT_MAX_THROTTLE_WAIT_SECONDS == 10
    assert set(_http_spec.THROTTLED_CODES) == orchestrator._CAPACITY_CODES == {"no_capacity", "runtime_retryable"}
    assert "(HTTP 429, or 503 `no_capacity`/`runtime_retryable`) for `max_throttle_wait` seconds, 10 by default" in notes
    assert orchestrator.SANTA_RESTART_CAPACITY_WAIT_S == 180
    assert "for up to `180 s` more (5 s, doubling to 30 s; `SANTA_RESTART_CAPACITY_WAIT_S`)" in notes
    assert "Only offline tests exercise this retry" in notes
