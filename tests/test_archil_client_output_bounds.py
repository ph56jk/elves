"""``exec_with_retry`` must never buffer an unbounded sandbox output stream on the laptop."""

from __future__ import annotations

import base64

import archil
import pytest

import elves.archil_client as archil_client
from elves.bridge import MAX_FILE_BYTES
from fakes import FakeResult


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archil_client.time, "sleep", lambda _seconds: None)


class StreamingSandbox:
    """A sandbox that delivers scripted chunks through ``on_output`` as the Archil SDK does."""

    def __init__(self, chunks: list[tuple[str, bytes]]) -> None:
        self.chunks = chunks
        self.kwargs: dict = {}

    def exec(self, command: str, **kwargs):
        self.kwargs = kwargs
        on_output = kwargs.get("on_output")
        offset = 0
        if on_output is not None:
            for stream, data in self.chunks:
                on_output(archil.SandboxProcessOutput(stream=stream, offset=offset, data=data))
                offset += len(data)
        # collect_output=False means the SDK itself keeps no stdout/stderr copy.
        return FakeResult(exit_code=0, status="completed", stdout="", stderr="")


def test_default_exec_collects_streamed_output_without_the_sdks_unbounded_buffer() -> None:
    sandbox = StreamingSandbox([("stdout", b"hello\n"), ("stderr", b"warn\n"), ("stdout", b"done\n")])

    res = archil_client.exec_with_retry(sandbox, "printf hi")

    assert res.stdout == "hello\ndone\n"
    assert res.stderr == "warn\n"
    assert sandbox.kwargs["collect_output"] is False
    assert callable(sandbox.kwargs["on_output"])


def test_default_exec_bounds_a_huge_stream_and_keeps_its_head_and_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archil_client, "MAX_EXEC_STREAM_BYTES", 32)
    payload = b"abcdefghijklmnopqrstuvwxyz0123456789ABCD"  # 40 bytes with a 16-byte head and tail at this cap
    sandbox = StreamingSandbox([("stdout", payload)])

    res = archil_client.exec_with_retry(sandbox, "cat huge.log")

    assert res.stdout.startswith(payload[:16].decode())
    assert res.stdout.endswith(payload[-16:].decode())
    assert "... [truncated 8 bytes] ..." in res.stdout
    assert payload[16:24].decode() not in res.stdout


def test_stream_collector_never_retains_more_than_the_cap() -> None:
    captured = archil_client._BoundedExecOutput(max_bytes=32)

    captured(archil.SandboxProcessOutput(stream="stdout", offset=0, data=b"x" * 1000))
    captured(archil.SandboxProcessOutput(stream="stderr", offset=1000, data=b"y" * 1000))

    assert len(captured._head["stdout"]) + len(captured._tail["stdout"]) <= 32
    assert len(captured._head["stderr"]) + len(captured._tail["stderr"]) <= 32


def test_default_exec_still_delivers_chunks_to_a_caller_supplied_output_handler() -> None:
    seen: list[tuple[str, bytes]] = []

    def user_handler(output) -> None:
        seen.append((output.stream, bytes(output.data)))

    chunks = [("stdout", b"one"), ("stderr", b"two"), ("stdout", b"three")]
    res = archil_client.exec_with_retry(StreamingSandbox(chunks), "npm test", on_output=user_handler)

    assert seen == chunks
    assert res.stdout == "onethree"
    assert res.stderr == "two"


def test_retried_exec_drops_output_streamed_by_the_failed_attempt() -> None:
    class Attempts:
        def __init__(self) -> None:
            self.calls = 0

        def exec(self, command: str, **kwargs):
            self.calls += 1
            on_output = kwargs["on_output"]
            if self.calls == 1:
                on_output(archil.SandboxProcessOutput(stream="stdout", offset=0, data=b"stale\n"))
                raise ConnectionError("Process connection closed")
            on_output(archil.SandboxProcessOutput(stream="stdout", offset=0, data=b"fresh\n"))
            return FakeResult(exit_code=0, status="completed", stdout="", stderr="")

    res = archil_client.exec_with_retry(Attempts(), "npm test", retries=2, backoff_seconds=0)

    assert res.stdout == "fresh\n"
    assert "stale" not in res.stdout


def test_default_cap_accepts_the_bridge_helpers_largest_base64_file_read() -> None:
    """The output cap must not truncate the largest file the bridge's read helper is allowed to return."""
    encoded = base64.b64encode(bytes(MAX_FILE_BYTES))
    sandbox = StreamingSandbox([("stdout", encoded + b"\n")])

    res = archil_client.exec_with_retry(sandbox, "python3 read-helper")

    assert res.stdout == (encoded + b"\n").decode()
    assert "truncated" not in res.stdout


def test_exec_result_is_preserved_when_no_stream_events_arrive() -> None:
    """Fakes and any SDK path that does not invoke ``on_output`` still return their result's stdout/stderr."""

    class QuietSandbox:
        def exec(self, command: str, **kwargs):
            return FakeResult(exit_code=0, status="completed", stdout="direct\n", stderr="direct err\n")

    res = archil_client.exec_with_retry(QuietSandbox(), "true")

    assert res.stdout == "direct\n"
    assert res.stderr == "direct err\n"
