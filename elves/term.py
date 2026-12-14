"""Make agent-written text safe to print in the user's terminal.

Chat messages, board summaries, commit subjects, file names and error output come from sandboxes and the shared
disk, which any agent can write. Rich's ``Text`` keeps ESC, so a sequence such as OSC 52 (write the clipboard),
OSC 8 (a hidden hyperlink) or CSI (move the cursor, clear the screen) would reach the terminal as is. Every C0 and
C1 control character except newline and tab is removed; wrapping the result in ``Text`` also stops Rich markup.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any

from rich.console import Console, ConsoleOptions
from rich.text import Text

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

# Set by terminals that draw any character through font fallback: Windows Terminal, VS Code (and other
# TERM_PROGRAM terminals), ConEmu/Cmder.
MODERN_TERMINAL_MARKERS = ("WT_SESSION", "TERM_PROGRAM", "ConEmuANSI")


def _is_console_handle(stream: Any) -> bool:
    """True when ``stream`` writes to a Windows console screen buffer (not a pipe, a file or a buffer)."""
    try:
        fileno = stream.fileno()
        import ctypes
        import msvcrt

        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(fileno), ctypes.byref(mode)))
    except Exception:  # no fileno (StringIO), not Windows (no msvcrt), a closed or invalid handle
        return False


def classic_windows_console(console: Any) -> bool:
    """True when ``console`` (a Rich Console) draws in a classic Windows console window (conhost).

    That is what PowerShell and cmd open on Windows 10: Consolas from the Start menu, Lucida Console from Win+R, and
    no font fallback, so characters such as ✓ (U+2713) show as boxes. Windows Terminal, VS Code and ConEmu say who they
    are in the environment and keep the Unicode marks, and so does anything that is not a real console: a pipe, a file
    or a test buffer.
    """
    if sys.platform != "win32" or any(os.environ.get(name) for name in MODERN_TERMINAL_MARKERS):
        return False
    return _is_console_handle(getattr(console, "file", None))


class FontSafeConsole(Console):
    """A Rich ``Console`` that draws, in a classic Windows console window, only box pieces its fonts have.

    `powershell` started from Win+R on Windows 10 draws in Lucida Console (the Default user profile sets it for
    powershell.exe), which has no heavy or rounded box pieces: the doctor table's ┏━┳┓ and the demo panel's ╭╮╰╯
    were boxes there. Rich already swaps those for square ones (┌─┬┐, in Consolas and Lucida Console alike), plain
    progress bars and tree guides when ``ConsoleOptions.legacy_windows`` is set, but sets it only before Windows 10.
    Only that render option is set here, never ``Console.legacy_windows``: output still goes through VT, colours
    and all. Anywhere else (Windows Terminal, VS Code, macOS, Linux, a pipe, a test buffer) nothing changes.
    """

    @property
    def options(self) -> ConsoleOptions:
        options = super().options
        if classic_windows_console(self):
            options.legacy_windows = True
        return options


def terminal_safe(value: Any) -> str:
    """``str(value)`` without control characters (ESC, BEL, CR, 8-bit CSI/OSC...); newlines and tabs stay."""
    return _CONTROL.sub("", str(value))


def safe_text(value: Any, style: str = "") -> Text:
    """A Rich ``Text`` of ``terminal_safe(value)``: printed literally, never parsed as markup."""
    return Text(terminal_safe(value), style=style)


def terminal_safe_data(value: Any) -> Any:
    """``terminal_safe`` applied to every string inside nested dicts, lists and tuples."""
    if isinstance(value, str):
        return terminal_safe(value)
    if isinstance(value, dict):
        return {terminal_safe_data(key): terminal_safe_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [terminal_safe_data(item) for item in value]
    return value


def encodable(value: Any, encoding: str | None) -> str:
    """``str(value)`` with each character ``encoding`` cannot write replaced by ``?``.

    On Windows, stdout on a pipe or redirect is usually cp1252, and Rich makes only its own borders ASCII: agent-written
    text such as a Vietnamese task or file name would raise UnicodeEncodeError mid-output.
    """
    codec = encoding or "utf-8"
    try:
        return str(value).encode(codec, "replace").decode(codec)
    except LookupError:  # an encoding Python does not know: print the text as it is
        return str(value)
