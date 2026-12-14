"""Regression tests: bash must not report a failed attempt's output next to the retried attempt's exit code.

``bash`` streamed every attempt of ``exec_with_retry`` into the same ``BoundedOutput``, which reset itself only when a
chunk restarted at offset 0. When the retried attempt printed nothing (``cp``, ``git add``, ``npm ci --silent``),
bash returned the lost attempt's stdout and stderr together with the new attempt's ``exit_code: 0``.
"""

from __future__ import annotations

import archil
import pytest

from fakes import FakeResult, MemDisk
import elves.archil_client as archil_client
from elves.bridge import BridgeCore


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda _s: None)


class AttemptsSandbox:
    """Streams each attempt's scripted chunks through ``on_output`` as the Archil SDK does; an exception ends it."""

    def __init__(self, attempts: list) -> None:
        self.attempts = attempts
        self.calls = 0

    def exec(self, command, *, on_output=None, **kwargs):
        attempt = self.attempts[self.calls]
        self.calls += 1
        offset = 0
        for item in attempt:
            if isinstance(item, BaseException):
                raise item
            stream, data = item
            on_output(archil.SandboxProcessOutput(stream=stream, offset=offset, data=data))
            offset += len(data)
        return FakeResult(exit_code=0, stdout="", stderr="")  # collect_output=False: the SDK keeps no copy


def test_a_retried_bash_command_that_prints_nothing_does_not_return_the_failed_attempts_output():
    # bash retries only a connection that never opened; the chunk before it stands for any failed attempt's output
    first = [("stderr", b"npm ERR! stale output from the failed attempt\n"), ConnectionError("Process connection failed")]
    sandbox = AttemptsSandbox([first, []])

    out = BridgeCore(sandbox, MemDisk(), job_id="j1", agent="elf-1", cwd="/work").bash("npm ci --silent")

    assert sandbox.calls == 2
    assert out == "exit_code: 0\nstatus: completed\n--- stdout ---\n", out


def test_exec_with_retry_calls_on_retry_before_each_new_attempt_and_does_not_pass_it_to_the_sandbox():
    events: list[str] = []

    class Box:
        def exec(self, command, **kwargs):
            assert "on_retry" not in kwargs  # the Archil SDK's exec does not take it
            events.append("exec")
            if events.count("exec") < 3:
                raise ConnectionError("Process connection failed")
            return FakeResult(stdout="ok")

    res = archil_client.exec_with_retry(Box(), "true", on_retry=lambda: events.append("retry"))

    assert res.stdout == "ok"
    assert events == ["exec", "retry", "exec", "retry", "exec"]
