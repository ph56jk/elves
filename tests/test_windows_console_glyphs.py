"""Status marks a stock Windows console window can draw.

A judge on Windows 10 who opens PowerShell from the Start menu gets a classic console window (conhost) drawn in
Consolas; `powershell` from Win+R gets Lucida Console. Neither font has U+2713 CHECK MARK or U+2717 BALLOT X, Lucida
Console also lacks U+25CF BLACK CIRCLE, and conhost has no font fallback: one `elves demo` replay drew 194 tofu boxes
where the dashboard marks a task, a phase or a QA round done (seen in a real conhost window on Windows 10 22H2).
Windows Terminal, VS Code and terminals on other systems fall back to another font, so they keep the Unicode marks.
"""

from __future__ import annotations

import io
import os
import struct
import subprocess
import sys
import time
from datetime import timezone
from pathlib import Path

import pytest
from rich.console import Console

from elves import run_progress, term, watch
from elves.snapshot import bundled_snapshots, load_snapshot
from elves.watch import load_replay_data, render_watch_view, replay_time_bounds, snapshot_at
from elves.watch_format import ASCII_GLYPHS, UNICODE_GLYPHS, WINDOWS_CONSOLE_GLYPHS, Glyphs

FIELDS = ("done", "active", "waiting", "failed", "blocked", "other", "arrow", "ellipsis")
TOFU = ("✓", "✗", "●")  # U+2713, U+2717, U+25CF: drawn as boxes by a stock console font

# Code page 437's glyphs for the bytes 0x01-0x1F and 0x7F (the codec decodes those bytes as control characters).
CP437_GRAPHICS = "☺☻♥♦♣♠•◘○◙♂♀♪♫☼►◄↕‼¶§▬↨↑↓→←∟↔▲▼⌂"


def stock_console_font_has(ch: str) -> bool:
    """True for the characters both stock console fonts draw: every printable Windows-1252 and code page 437
    character. Measured on Windows 10 22H2 (consola.ttf, lucon.ttf): both fonts have all 319 of them."""
    if ch in CP437_GRAPHICS:
        return True
    for codec in ("cp1252", "cp437"):
        try:
            if ch.isprintable() and len(ch.encode(codec)) == 1:
                return True
        except UnicodeEncodeError:
            continue
    return False


def _clear_terminal_markers(monkeypatch) -> None:
    for name in term.MODERN_TERMINAL_MARKERS:
        monkeypatch.delenv(name, raising=False)


# ----------------------------------------------------------------------------- which consoles are classic


@pytest.mark.parametrize(
    ("platform", "console_handle", "env", "classic"),
    [
        ("win32", True, {}, True),  # PowerShell or cmd in a classic console window
        ("win32", True, {"WT_SESSION": "4a6d1c5e"}, False),  # Windows Terminal
        ("win32", True, {"TERM_PROGRAM": "vscode"}, False),  # VS Code's terminal
        ("win32", True, {"ConEmuANSI": "ON"}, False),  # ConEmu / Cmder
        ("win32", False, {}, False),  # a pipe or a file: no glyphs are drawn at all
        ("linux", True, {}, False),
        ("darwin", True, {}, False),
    ],
)
def test_only_a_classic_windows_console_window_counts(monkeypatch, platform, console_handle, env, classic):
    console = Console(file=io.StringIO(), width=100)
    _clear_terminal_markers(monkeypatch)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(term.sys, "platform", platform)
    monkeypatch.setattr(term, "_is_console_handle", lambda stream: console_handle)
    assert term.classic_windows_console(console) is classic


def test_a_buffer_or_a_file_is_never_a_console_handle(tmp_path):
    with open(tmp_path / "out.txt", "w", encoding="utf-8") as fh:
        assert term._is_console_handle(fh) is False
    assert term._is_console_handle(io.StringIO()) is False
    assert term._is_console_handle(object()) is False


def test_a_test_console_on_windows_is_never_classic(monkeypatch):
    """force_terminal or not, a console writing to a buffer draws nothing on a screen: the Unicode marks stay, so
    golden frames are the same on every machine."""
    _clear_terminal_markers(monkeypatch)
    monkeypatch.setattr(term.sys, "platform", "win32")
    for forced in (True, False):
        assert term.classic_windows_console(Console(file=io.StringIO(), force_terminal=forced)) is False


@pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows console")
def test_a_real_new_console_window_is_classic():
    """The positive case for real: a child process in its own (hidden) console window."""
    env = {k: v for k, v in os.environ.items() if k not in term.MODERN_TERMINAL_MARKERS}
    code = (
        "import sys\n"
        "from rich.console import Console\n"
        "from elves.term import _is_console_handle, classic_windows_console\n"
        "ok = _is_console_handle(sys.stdout) and classic_windows_console(Console())\n"
        "sys.exit(0 if ok else 3)\n"
    )
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE
    result = subprocess.run(
        [sys.executable, "-c", code],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        startupinfo=startup,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0


# ----------------------------------------------------------------------------- the marks themselves


def test_the_windows_console_marks_are_drawn_by_both_stock_fonts():
    for field in FIELDS:
        mark = getattr(WINDOWS_CONSOLE_GLYPHS, field)
        assert all(stock_console_font_has(ch) for ch in mark), (field, mark)
    assert not any(stock_console_font_has(ch) for ch in TOFU)  # the rule above does catch the tofu marks


def test_the_windows_console_marks_tell_states_apart_like_the_unicode_ones():
    marks = [getattr(WINDOWS_CONSOLE_GLYPHS, field) for field in FIELDS[:6]]
    assert len(set(marks)) == len(marks)
    for field in FIELDS:  # one cell each, so a classic frame keeps the exact layout of the Unicode frame
        assert len(getattr(WINDOWS_CONSOLE_GLYPHS, field)) == len(getattr(UNICODE_GLYPHS, field))
    assert WINDOWS_CONSOLE_GLYPHS.status("done") == "√" and WINDOWS_CONSOLE_GLYPHS.status("failed") == "×"


def _cmap_has(font: Path, codepoints: list[int]) -> dict[int, bool]:
    """Which ``codepoints`` the TrueType font maps to a glyph (its Windows Unicode BMP cmap, format 4)."""
    data = font.read_bytes()
    count = struct.unpack_from(">H", data, 4)[0]  # the table directory: tag, checksum, offset, length
    tables = {data[12 + 16 * i : 16 + 16 * i]: struct.unpack_from(">I", data, 20 + 16 * i)[0] for i in range(count)}
    cmap = tables[b"cmap"]
    sub = None
    for i in range(struct.unpack_from(">H", data, cmap + 2)[0]):
        platform_id, encoding_id, offset = struct.unpack_from(">HHI", data, cmap + 4 + 8 * i)
        if (platform_id, encoding_id) == (3, 1):
            sub = cmap + offset
    assert sub is not None and struct.unpack_from(">H", data, sub)[0] == 4
    segs = struct.unpack_from(">H", data, sub + 6)[0] // 2
    ends = struct.unpack_from(f">{segs}H", data, sub + 14)
    starts = struct.unpack_from(f">{segs}H", data, sub + 16 + 2 * segs)
    deltas = struct.unpack_from(f">{segs}h", data, sub + 16 + 4 * segs)
    range_at = sub + 16 + 6 * segs
    ranges = struct.unpack_from(f">{segs}H", data, range_at)
    found = {}
    for cp in codepoints:
        found[cp] = False
        for i in range(segs):
            if starts[i] <= cp <= ends[i]:
                if ranges[i] == 0:
                    glyph = (cp + deltas[i]) & 0xFFFF
                else:
                    glyph = struct.unpack_from(">H", data, range_at + 2 * i + ranges[i] + 2 * (cp - starts[i]))[0]
                    glyph = (glyph + deltas[i]) & 0xFFFF if glyph else 0
                found[cp] = glyph != 0
                break
    return found


STOCK_FONTS = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name for name in ("consola.ttf", "lucon.ttf")]


@pytest.mark.skipif(not all(font.is_file() for font in STOCK_FONTS), reason="needs Windows' Consolas and Lucida Console")
@pytest.mark.parametrize("font", STOCK_FONTS, ids=lambda font: font.stem)
def test_the_installed_stock_fonts_have_every_windows_console_mark_and_lack_the_unicode_ones(font):
    marks = sorted({ord(ch) for field in FIELDS for ch in getattr(WINDOWS_CONSOLE_GLYPHS, field)})
    has = _cmap_has(font, marks + [ord(ch) for ch in "✓✗"])
    assert all(has[cp] for cp in marks), [f"U+{cp:04X}" for cp in marks if not has[cp]]
    assert not has[0x2713] and not has[0x2717]


# ----------------------------------------------------------------------------- the dashboard uses them


RUN_10 = next(path for path in bundled_snapshots() if "north-pole" in path.name)


def _frames(classic: bool, monkeypatch) -> list[str]:
    monkeypatch.setattr(watch, "classic_windows_console", lambda console: classic)
    snap = load_snapshot(RUN_10)
    data = load_replay_data(snap.disk(), snap.job_id)
    start, end = replay_time_bounds(data)
    frames = []
    for at in list(range(start, end, 60_000)) + [end]:
        console = Console(file=io.StringIO(), width=120, color_system=None, force_terminal=False, legacy_windows=False)
        console.print(render_watch_view(snapshot_at(data, at, speed=30.0), tz=timezone.utc))
        frames.append(console.file.getvalue())
    return frames


def test_a_classic_console_replay_draws_no_tofu_and_changes_nothing_but_the_marks(monkeypatch):
    unicode_frames = _frames(False, monkeypatch)
    classic_frames = _frames(True, monkeypatch)
    swaps = {(getattr(UNICODE_GLYPHS, f), getattr(WINDOWS_CONSOLE_GLYPHS, f)) for f in FIELDS}
    seen: set[tuple[str, str]] = set()
    for unicode_frame, classic_frame in zip(unicode_frames, classic_frames, strict=True):
        assert not any(mark in classic_frame for mark in TOFU)
        assert len(unicode_frame) == len(classic_frame)  # same layout: every mark is one cell
        for a, b in zip(unicode_frame, classic_frame):
            if a != b:
                assert (a, b) in swaps, (a, b)
                seen.add((a, b))
    assert ("✓", "√") in seen and ("●", "•") in seen  # done and working rows were really drawn
    assert any("✓ done" in frame for frame in unicode_frames)  # everywhere else: the Unicode marks, unchanged
    assert "√ done" in classic_frames[-1]


class _AsciiBuffer(io.StringIO):
    encoding = "ascii"  # what Rich reads to decide that only ASCII can be printed


def test_ascii_output_still_wins_over_the_classic_console_marks(monkeypatch):
    """A console that cannot encode Unicode at all gets ASCII marks, classic window or not."""
    monkeypatch.setattr(watch, "classic_windows_console", lambda console: True)
    snap = load_snapshot(RUN_10)
    data = load_replay_data(snap.disk(), snap.job_id)
    _, end = replay_time_bounds(data)
    console = Console(file=_AsciiBuffer(), width=120, color_system=None, force_terminal=False, legacy_windows=False)
    console.print(render_watch_view(snapshot_at(data, end, speed=30.0), tz=timezone.utc))
    out = console.file.getvalue()
    assert f"{ASCII_GLYPHS.done} done" in out and "√" not in out


# ----------------------------------------------------------------------------- elves run's spinner


def test_a_classic_console_gets_an_ascii_spinner_instead_of_braille(monkeypatch):
    """`elves run`'s planning spinner is braille (U+280B...), which neither stock font has either."""
    monkeypatch.setenv("TERM", "xterm-256color")
    picked: list[str] = []

    def fake_status(self, status, *, spinner="dots", **kwargs):
        picked.append(spinner)
        return original_status(self, status, spinner=spinner, **kwargs)

    original_status = Console.status
    monkeypatch.setattr(Console, "status", fake_status)
    for classic in (True, False):
        monkeypatch.setattr(run_progress, "classic_windows_console", lambda console, classic=classic: classic)
        console = Console(file=io.StringIO(), width=100, force_terminal=True, legacy_windows=False)
        with run_progress.heartbeat(console, "Santa is planning", interval=0.02):
            time.sleep(0.03)
    assert picked == ["line", "dots"]


def test_glyph_sets_are_plain_dataclasses():
    assert isinstance(WINDOWS_CONSOLE_GLYPHS, Glyphs)
