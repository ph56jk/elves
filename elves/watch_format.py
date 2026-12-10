"""Pure formatting helpers for the ``elves watch`` live view."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from rich.text import Text

from .models import BoardEntry, LogEvent

ACTIVITY_ARG_MAX_CHARS = 48

_STATUS_ORDER = ("done", "working", "blocked", "failed", "queued")
_MENTION = re.compile(r"@[a-zA-Z0-9_-]+")


def format_elapsed(seconds: float) -> str:
    """Format a duration compactly, omitting smaller units once hours are shown."""
    if not math.isfinite(seconds):
        raise ValueError("seconds must be finite")
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m"


def status_counts(board: list[BoardEntry]) -> str:
    """Summarise board statuses in a stable, human-readable order."""
    counts = Counter(entry.status or "unknown" for entry in board)
    if not counts:
        return ""
    ordered = [status for status in _STATUS_ORDER if status in counts]
    ordered.extend(sorted(status for status in counts if status not in _STATUS_ORDER))
    return " · ".join(f"{counts[status]} {status}" for status in ordered)


def _compact_arg(value: Any) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if len(text) <= ACTIVITY_ARG_MAX_CHARS:
        return text
    return text[: ACTIVITY_ARG_MAX_CHARS - 1].rstrip() + "…"


def _path_activity(verb: str, event: LogEvent) -> str:
    path = _compact_arg(event.args.get("path"))
    return f"{verb} {path}" if path else verb


def describe_activity(agent: str, event: LogEvent) -> str:
    """Describe one tool event as a short present-tense activity for the board."""
    tool = event.tool or ""
    if tool == "bash":
        command = _compact_arg(event.args.get("command"))
        action = f"running bash: {command}" if command else "running bash"
    elif tool == "write_file":
        action = _path_activity("writing", event)
    elif tool == "edit_file":
        action = _path_activity("editing", event)
    elif tool == "read_file":
        action = _path_activity("reading", event)
    elif tool == "list_files":
        action = _path_activity("listing", event)
    elif tool == "grep":
        pattern = _compact_arg(event.args.get("pattern"))
        action = f"searching for {pattern}" if pattern else "searching"
    elif tool in {"chat_say", "chat_read"}:
        action = "chatting"
    elif tool == "board_update":
        action = "updating board"
    else:
        action = tool or "using an unknown tool"
    return f"{agent} {action}"


def highlight_mentions(message: str, style_for: Callable[[str], str]) -> Text:
    """Return chat text with every ``@agent`` mention styled by ``style_for``."""
    text = Text()
    pos = 0
    for match in _MENTION.finditer(message):
        text.append(message[pos : match.start()])
        text.append(match.group(0), style=f"bold underline {style_for(match.group(0)[1:])}")
        pos = match.end()
    text.append(message[pos:])
    return text


def progress_ratio(board: list[BoardEntry]) -> float:
    """Return the share of board entries whose status is ``done``."""
    if not board:
        return 0.0
    return sum(1 for entry in board if entry.status == "done") / len(board)
