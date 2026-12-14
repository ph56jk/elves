"""Progress output of ``elves run``: numbered phase headers, step lines, a planning heartbeat and quiet logs.

A run prints one header per phase (``2/6 PLAN · 14s``), one ``>>`` line per step, and a few indented detail lines
(waves, tests, the app URL). Long silent waits get a heartbeat: a spinner with the elapsed time in an interactive
terminal, or one line every 30 seconds in logs and pipes. Warnings that libraries log (for example Archil retrying
a throttled request) are shown once as dim notes instead of raw interleaved log lines.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from rich.console import Console
from rich.text import Text

from .term import classic_windows_console, safe_text
from .watch_format import ACTIVE_STYLE, MUTED_STYLE, WARN_STYLE, format_elapsed

PHASE_NAMES = ("INIT", "PLAN", "SPAWN", "WORK", "INTEGRATE", "SHOWTIME & QA")
HEARTBEAT_SECONDS = 30.0  # non-interactive output: one "still planning" line this often
LOG_REPEAT_SECONDS = 30.0  # the same library warning is shown at most once in this window
_LIBRARY_LOGGERS = ("archil", "elves")


def can_draw(console: Console, text: str = "─") -> bool:
    """True when the console's encoding can print ``text`` (Windows pipes are often cp1252)."""
    try:
        text.encode(console.encoding or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def rule_characters(console: Console) -> str:
    return "─" if can_draw(console) else "-"


def print_phase(console: Console, name: str, elapsed_seconds: float) -> None:
    """A full-width header such as ``── 2/6 PLAN · 14s ──────``."""
    number = PHASE_NAMES.index(name) + 1 if name in PHASE_NAMES else 0
    title = Text(f"{number}/{len(PHASE_NAMES)} {name}" if number else name, style="bold")
    title.append(f" · {format_elapsed(elapsed_seconds)}", style=MUTED_STYLE)
    console.print()
    console.rule(title, align="left", characters=rule_characters(console), style=MUTED_STYLE)


def print_step(console: Console, markup: str) -> None:
    """One ``>>`` step line; ``markup`` is trusted orchestrator text that may use Rich markup."""
    console.print(f"[{ACTIVE_STYLE}]>>[/] {markup}", soft_wrap=True, highlight=False)  # no bright auto-colours


def print_detail(console: Console, text: str, *, style: str = "") -> None:
    """An indented detail under the current step (plain text: never parsed as markup or control codes)."""
    console.print(safe_text(f"   {text}", style=style), soft_wrap=True)


def print_warning(console: Console, text: str) -> None:
    """A warning that stays readable on light and dark terminals and strips terminal control sequences."""
    console.print(safe_text(text, style=WARN_STYLE), soft_wrap=True)


class _Elapsed:
    """A spinner label whose elapsed time is recomputed at every refresh."""

    def __init__(self, label: str, started: float) -> None:
        self.label = label
        self.started = started

    def __rich__(self) -> Text:
        text = Text(f"{self.label} ")
        text.append(format_elapsed(time.monotonic() - self.started), style="bold")
        text.append("  (Ctrl+C cancels and deletes the sandboxes)", style=MUTED_STYLE)
        return text


@contextmanager
def heartbeat(console: Console, label: str, *, interval: float | None = None) -> Iterator[None]:
    """Show that a long silent step is alive: a live spinner on terminals, a line every ``interval`` s otherwise."""
    interval = HEARTBEAT_SECONDS if interval is None else interval
    started = time.monotonic()
    if console.is_terminal and not console.is_dumb_terminal:
        # Braille dots are missing from a classic Windows console window's fonts too: they would spin as boxes.
        spinner = "dots" if can_draw(console, "⠋") and not classic_windows_console(console) else "line"
        with console.status(_Elapsed(label, started), spinner=spinner, spinner_style=ACTIVE_STYLE):
            yield
        return
    stop = threading.Event()

    def tick() -> None:
        while not stop.wait(max(0.01, interval)):
            print_detail(console, f"{label} ({format_elapsed(time.monotonic() - started)} so far)", style=MUTED_STYLE)

    thread = threading.Thread(target=tick, name="elves-run-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


class _ConsoleNotes(logging.Handler):
    """Shows library warnings as dim one-line notes, each distinct message at most once per window."""

    def __init__(self, console: Console, repeat_seconds: float) -> None:
        super().__init__(level=logging.WARNING)
        self.console = console
        self.repeat_seconds = repeat_seconds
        self._seen: dict[str, float] = {}
        self._lock_seen = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            from .archil_client import redact_secrets

            message = redact_secrets(" ".join(record.getMessage().split()))[:300]
            now = time.monotonic()
            with self._lock_seen:
                last = self._seen.get(message)
                if last is not None and now - last < self.repeat_seconds:
                    return
                self._seen[message] = now
            source = record.name.split(".", 1)[0]
            print_detail(self.console, f"note ({source}): {message}", style=MUTED_STYLE)
        except Exception:  # a log line must never break a run
            pass


def route_library_logs(console: Console, *, repeat_seconds: float = LOG_REPEAT_SECONDS) -> Callable[[], None]:
    """Send ``archil`` and ``elves`` warnings to ``console`` as notes; returns a function that undoes it.

    Without this, Python prints them raw on stderr (its last-resort handler), interleaved with the progress lines.
    """
    handler = _ConsoleNotes(console, repeat_seconds)
    saved: list[tuple[logging.Logger, bool]] = []
    for name in _LIBRARY_LOGGERS:
        logger = logging.getLogger(name)
        if logger.handlers:  # someone configured logging on purpose (for example the bridge): leave it alone
            continue
        saved.append((logger, logger.propagate))
        logger.addHandler(handler)
        logger.propagate = False

    def restore() -> None:
        for logger, propagate in saved:
            logger.removeHandler(handler)
            logger.propagate = propagate

    return restore


def wave_started_text(wave: int, started: list[dict[str, Any]], waiting: int) -> str:
    agents = [str(item.get("slot")) for item in started]
    shown = ", ".join(agents[:6]) + (f" +{len(agents) - 6} more" if len(agents) > 6 else "")
    text = f"wave {wave}: {len(started)} task{'s' if len(started) != 1 else ''} started ({shown})"
    if waiting:
        text += f"; {waiting} waiting"
    return text


def wave_finished_text(
    wave: int, seconds: float, *, pushed: int, retrying: int, failed: int, done: int, total: int, blocked: int = 0
) -> str:
    """One line per wave. A retry may run on the same brain (a one-brain team, or a rerun after a teammate's retry),
    so it says "retrying"; Santa's chat names the brain. A task blocked by a failed dependency is not retrying."""
    parts = [f"{pushed} pushed"]
    if retrying:
        parts.append(f"{retrying} retrying")
    if failed:
        parts.append(f"{failed} failed")
    if blocked:
        parts.append(f"{blocked} blocked")
    return f"wave {wave} finished in {format_elapsed(seconds)}: {', '.join(parts)} ({done}/{total} tasks done)"
