"""Hypothesis strategies and checks for agent-controlled data, shared by ``tests/test_fuzz_*.py``.

An agent controls its brain's output, every MCP tool argument, the output of commands run in its sandbox and
everything under ``jobs/<job_id>/`` on the shared disk (chat, board, logs, plan.json, meta.json, the git repo). The
strategies here generate that kind of data: terminal escape sequences, Rich markup, HTML and Markdown, Unicode
tricks, format-string braces, and JSON values of the wrong shape.
"""

from __future__ import annotations

import io
import re
import threading
import time
from typing import Any, Callable

from hypothesis import strategies as st
from rich.console import Console

TERMINAL_ATTACKS = (
    "\x1b[2J\x1b[H",  # CSI: clear the screen, cursor home
    "\x1b[31m",  # SGR colour
    "\x1b]52;c;ZWNobyBwd25lZA==\x07",  # OSC 52: write the clipboard
    "\x1b]8;;https://evil.example\x1b\\link\x1b]8;;\x1b\\",  # OSC 8: hidden hyperlink
    "\x9b2J",  # 8-bit CSI
    "\x9d0;title\x9c",  # 8-bit OSC ... ST
    "\x07",
    "\x08",
    "\r",
    "\x00",
    "\x7f",
    "\x0b",
    "\x0c",
)
RICH_MARKUP = ("[bold]", "[/]", "[/bold]", "[link=file:///etc/passwd]x[/link]", "[blink]", "[[", "]]", "\\[x]")
HTML_ATTACKS = ("<script>alert(1)</script>", '"><img src=x onerror=alert(1)>', "javascript:alert(1)", "&amp;", "<!--")
MARKDOWN_ATTACKS = ("```", "`", "|", "\n# heading\n", "[x](javascript:alert(1))", "<details>", "\\")
UNICODE_TRICKS = ("‮", "⁦", "⁩", "​", " ", " ", "﻿", "é", "😀", "́")
FORMAT_TRICKS = ("{", "}", "{0}", "{task}", "%s", "%(x)s", "$x", "@elf-1", "@santa", "\n", "\t", " ")
TRICKS = TERMINAL_ATTACKS + RICH_MARKUP + HTML_ATTACKS + MARKDOWN_ATTACKS + UNICODE_TRICKS + FORMAT_TRICKS


def hostile_text(max_pieces: int = 12) -> st.SearchStrategy[str]:
    """Text mixing arbitrary characters with escape sequences, markup, HTML, Unicode tricks and braces."""
    piece = st.sampled_from(TRICKS) | st.text(max_size=12)
    return st.lists(piece, max_size=max_pieces).map("".join)


JSON_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.integers(min_value=-(10**40), max_value=10**40)
    | st.floats(allow_nan=True, allow_infinity=True)
    | hostile_text(4)
)


def json_values(max_leaves: int = 12) -> st.SearchStrategy[Any]:
    """Any value ``json.loads`` can return (NaN and huge integers included), nested a few levels deep."""
    return st.recursive(
        JSON_SCALARS,
        lambda inner: st.lists(inner, max_size=4) | st.dictionaries(hostile_text(3), inner, max_size=4),
        max_leaves=max_leaves,
    )


def plain_console(width: int = 200) -> tuple[Console, io.StringIO]:
    """A Rich console that writes no escape sequences of its own: any control character in it came from data."""
    buf = io.StringIO()
    return Console(file=buf, width=width, color_system=None, force_terminal=False, legacy_windows=False), buf


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def assert_no_control_chars(text: str) -> None:
    """Fail when a C0/C1 control character other than newline and tab is in ``text``."""
    match = _CONTROL.search(text)
    assert match is None, f"{match.group()!r} survived in ...{text[max(0, match.start() - 40) : match.end() + 40]!r}..."


def run_within(seconds: float, fn: Callable[[], Any]) -> Any:
    """Call ``fn`` and fail when it takes longer than ``seconds`` (a generous bound against super-linear time)."""
    start = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - start
    assert elapsed < seconds, f"took {elapsed:.2f} s, limit {seconds} s"
    return result


def finishes_within(seconds: float, fn: Callable[[], Any]) -> Any:
    """Run ``fn`` in a daemon thread and fail if it is still running after ``seconds`` (a hang)."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # re-raised in the test thread
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"still running after {seconds} s"
    if "error" in box:
        raise box["error"]
    return box.get("value")
