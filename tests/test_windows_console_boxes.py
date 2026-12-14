"""Box pieces a stock Windows console window can draw.

`powershell` started from Win+R on Windows 10 draws in Lucida Console: the Default user profile (NTUSER.DAT) sets
FaceName "Lucida Console" for powershell.exe. Lucida Console has none of the heavy or rounded box pieces Rich draws by
default (┏ ━ ┳ ┓ ┃ ┡ ╇ ┩ for a table header, ╭ ╮ ╰ ╯ for a panel), so `elves doctor`'s table header and the demo's
summary panel came out as rows of boxes. Rich swaps them for square pieces (┌ ─ ┬ ┐, in both stock fonts) when
``ConsoleOptions.legacy_windows`` is set, which it does itself only before Windows 10.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys

import pytest
from rich.console import Console

from elves import cli, run_progress, term, watch
from elves.demo import run_demo
from elves.doctor import DoctorReport, format_doctor_table
from elves.snapshot import load_snapshot
from elves.term import FontSafeConsole
from test_doctor_next_steps import CLAUDE_OK, _claude, _codex
from test_windows_console_glyphs import RUN_10, STOCK_FONTS, _cmap_has, stock_console_font_has

HEAVY_OR_ROUNDED = set("┏━┳┓┃┡╇┩┗┻┛┣╋┫╭╮╰╯")


def _console(cls: type[Console] = FontSafeConsole) -> Console:
    return cls(file=io.StringIO(), width=120, color_system=None, force_terminal=False, legacy_windows=False)


def _classic(monkeypatch, classic: bool) -> None:
    for module in (term, watch, run_progress):  # the box pick (term) and the status-mark picks (watch, run_progress)
        monkeypatch.setattr(module, "classic_windows_console", lambda console: classic)


def _doctor(cls: type[Console] = FontSafeConsole) -> str:
    report = DoctorReport(offline=True, results=[_claude(**CLAUDE_OK), _codex(installed=False, isolation="not_installed")])
    console = _console(cls)
    console.print(format_doctor_table(report))
    return console.file.getvalue()


def _demo(tmp_path, cls: type[Console] = FontSafeConsole) -> str:
    console = _console(cls)
    run_demo(load_snapshot(RUN_10), console=console, replay=False, report_path=tmp_path / "report.html", open_browser=False)
    return console.file.getvalue()


def _undrawable(text: str) -> list[str]:
    return sorted({ch for ch in text if not ch.isspace() and not stock_console_font_has(ch)})


def test_the_cli_prints_through_font_safe_consoles():
    assert isinstance(cli.console, FontSafeConsole)
    assert isinstance(cli.err, FontSafeConsole) and cli.err.stderr


def test_a_classic_console_draws_the_doctor_table_with_square_pieces_in_the_same_layout(monkeypatch):
    _classic(monkeypatch, False)
    default = _doctor()
    _classic(monkeypatch, True)
    classic = _doctor()
    assert "┏" in default and "━" in default  # Rich's heavy header everywhere else
    assert not HEAVY_OR_ROUNDED & set(classic)
    assert "┌" in classic and "┬" in classic and "─" in classic
    assert _undrawable(classic) == []
    assert [len(line) for line in classic.splitlines()] == [len(line) for line in default.splitlines()]


def test_a_classic_console_demo_prints_only_characters_both_stock_fonts_draw(monkeypatch, tmp_path):
    """The whole zero-key demo (no replay): dashboard frame, summary panel and table, receipts, next steps."""
    _classic(monkeypatch, True)
    out = _demo(tmp_path)
    assert "Elves demo" in out and "√ done" in out
    assert not HEAVY_OR_ROUNDED & set(out)
    assert _undrawable(out) == []


def test_everywhere_else_the_output_is_byte_identical_to_a_plain_console(monkeypatch, tmp_path):
    _classic(monkeypatch, False)
    assert _doctor() == _doctor(Console)
    assert _demo(tmp_path) == _demo(tmp_path, Console)


@pytest.mark.skipif(not all(font.is_file() for font in STOCK_FONTS), reason="needs Windows' Consolas and Lucida Console")
@pytest.mark.parametrize("font", STOCK_FONTS, ids=lambda font: font.stem)
def test_the_installed_stock_fonts_draw_every_character_of_a_classic_console_demo(monkeypatch, tmp_path, font):
    _classic(monkeypatch, True)
    chars = sorted({ord(ch) for ch in _demo(tmp_path) + _doctor() if not ch.isspace()})
    has = _cmap_has(font, chars)
    assert [f"U+{cp:04X} {chr(cp)}" for cp in chars if not has[cp]] == []


@pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows console")
def test_in_a_real_new_console_window_only_the_render_option_changes():
    """PowerShell leaves VT processing on in its console window, so Rich itself calls it modern and would draw the
    heavy pieces; ours does not, and still writes through VT (Console.legacy_windows stays false). (In a window with
    VT off, such as cmd's, Rich already swaps the pieces itself.)"""
    env = {k: v for k, v in os.environ.items() if k not in term.MODERN_TERMINAL_MARKERS}
    code = (
        "import ctypes, msvcrt, sys\n"
        "kernel32, mode = ctypes.windll.kernel32, ctypes.c_uint32()\n"
        "handle = msvcrt.get_osfhandle(sys.stdout.fileno())\n"
        "kernel32.GetConsoleMode(handle, ctypes.byref(mode))\n"
        "kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING, as PowerShell\n"
        "from rich.console import Console\n"
        "from elves.term import FontSafeConsole\n"
        "safe, plain = FontSafeConsole(), Console()\n"
        "ok = safe.options.legacy_windows and not safe.legacy_windows and not plain.options.legacy_windows\n"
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
