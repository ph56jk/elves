"""Edge paths of the run-progress display: the terminal spinner heartbeat and log-note robustness.

The spinner path is invisible to coverage when the whole suite runs with ``TERM=dumb`` (rich then treats
every console as a dumb terminal), so these tests pin the terminal explicitly.
"""

from __future__ import annotations

import io
import logging
import time

from rich.console import Console

from elves.run_progress import _ConsoleNotes, _Elapsed, heartbeat


def _terminal_console(monkeypatch, width: int = 100) -> Console:
    monkeypatch.setenv("TERM", "xterm-256color")  # rich decides dumb-ness from TERM at construction time
    return Console(file=io.StringIO(), width=width, force_terminal=True, legacy_windows=False)


def test_heartbeat_on_a_real_terminal_uses_the_spinner_not_tick_lines(monkeypatch):
    console = _terminal_console(monkeypatch)
    with heartbeat(console, "Santa is planning", interval=0.02):
        time.sleep(0.06)
    out = console.file.getvalue()
    assert "Santa is planning" in out
    assert "so far" not in out  # tick lines are the non-terminal fallback, a terminal gets the spinner


def test_heartbeat_spinner_label_shows_elapsed_time_and_the_ctrl_c_hint(monkeypatch):
    console = _terminal_console(monkeypatch)
    with heartbeat(console, "Merging", interval=0.02):
        time.sleep(0.05)
    assert "(Ctrl+C cancels and deletes the sandboxes)" in console.file.getvalue()


def test_elapsed_label_recomputes_the_time_at_every_render(monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr("elves.run_progress.time.monotonic", lambda: now + 75)
    text = _Elapsed("Planning", now).__rich__()
    assert "Planning" in text.plain
    assert "1m 15s" in text.plain
    assert "Ctrl+C cancels" in text.plain


def test_heartbeat_on_a_dumb_terminal_falls_back_to_tick_lines(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    console = Console(file=io.StringIO(), width=100, force_terminal=True, legacy_windows=False)
    with heartbeat(console, "Santa is planning", interval=0.02):
        time.sleep(0.06)
    assert "so far" in console.file.getvalue()


# ----------------------------------------------------------------------------- log notes must never break a run


def _record(message: str, name: str = "archil.client") -> logging.LogRecord:
    return logging.LogRecord(name, logging.WARNING, __file__, 1, message, None, None)


def test_console_notes_survive_a_console_that_raises():
    class ExplodingConsole:
        def print(self, *_args, **_kwargs):
            raise RuntimeError("console blew up mid-run")

    handler = _ConsoleNotes(ExplodingConsole(), repeat_seconds=30)
    handler.emit(_record("a warning"))  # a log line must never break a run


def test_console_notes_redact_secrets_and_show_the_source_once_per_window():
    console = Console(file=io.StringIO(), width=200, force_terminal=False)
    handler = _ConsoleNotes(console, repeat_seconds=30)
    handler.emit(_record("connection to key-abcdef1234567890 dropped"))
    handler.emit(_record("connection to key-abcdef1234567890 dropped"))  # same message inside the window: dropped
    handler.emit(_record("a different warning"))
    out = console.file.getvalue()
    assert out.count("note (archil)") == 2
    assert "key-abcdef1234567890" not in out and "[REDACTED]" in out


def test_console_notes_repeat_after_the_window():
    console = Console(file=io.StringIO(), width=200, force_terminal=False)
    handler = _ConsoleNotes(console, repeat_seconds=30)
    handler.emit(_record("flaky"))
    handler._seen["flaky"] = time.monotonic() - 31  # last shown outside the window
    handler.emit(_record("flaky"))
    assert console.file.getvalue().count("flaky") == 2
