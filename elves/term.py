"""Make agent-written text safe to print in the user's terminal.

Chat messages, board summaries, commit subjects, file names and error output come from sandboxes and the shared
disk, which any agent can write. Rich's ``Text`` keeps ESC, so a sequence such as OSC 52 (write the clipboard),
OSC 8 (a hidden hyperlink) or CSI (move the cursor, clear the screen) would reach the terminal as is. Every C0 and
C1 control character except newline and tab is removed; wrapping the result in ``Text`` also stops Rich markup.
"""

from __future__ import annotations

import re
from typing import Any

from rich.text import Text

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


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
