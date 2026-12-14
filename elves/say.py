"""Human-in-the-loop chat (``elves say``): send sanitized high-priority messages to running jobs."""

from __future__ import annotations

from typing import Any

from .archil_client import redact_secrets
from .models import ChatMessage
from .pull import validate_job_id
from .term import terminal_safe
from .workshop import post_chat, read_job_meta

HUMAN_AUTHOR = "you"
MAX_SAY_CHARS = 1000
ACTIVE_JOB_STATUSES = frozenset(
    {"starting", "planning", "spawning", "working", "integrating", "showtime", "running"}
)


def sanitize_say_message(message: str) -> str:
    """Strip terminal control characters, redact leaked secrets, and enforce non-empty length bounds."""
    cleaned = redact_secrets(terminal_safe(str(message or ""))).strip()
    if not cleaned:
        raise ValueError("Message must not be empty.")
    if len(cleaned) > MAX_SAY_CHARS:
        raise ValueError(f"Message exceeds maximum length of {MAX_SAY_CHARS} characters (got {len(cleaned)}).")
    return cleaned


def post_human_message(disk: Any, job_id: str, message: str) -> ChatMessage:
    """Validate an active job id and post a sanitized ``you`` chat message onto the workshop disk."""
    validate_job_id(job_id)
    meta = read_job_meta(disk, job_id)
    if meta is None:
        raise ValueError(f"Job {job_id!r} was not found on the workshop disk.")
    if meta.status not in ACTIVE_JOB_STATUSES:
        raise ValueError(
            f"Job {job_id} is not running (status: {meta.status}); `elves say` only accepts active jobs."
        )
    cleaned = sanitize_say_message(message)
    return post_chat(disk, job_id, HUMAN_AUTHOR, cleaned)


def format_operator_notes_for_santa(chat: list[ChatMessage], *, max_chars: int = 2000) -> str:
    """Format stored human operator (``you``) chat messages cleanly for Santa's planning or repair prompt.

    A later message may correct an earlier one, so when the notes do not all fit in ``max_chars`` the newest whole
    notes are kept, after a first line that says how many earlier ones were left out. A note is never cut.
    """
    notes: list[str] = []
    for msg in chat:
        if msg.agent != HUMAN_AUTHOR:
            continue
        cleaned = " ".join(redact_secrets(terminal_safe(msg.message)).split())
        if cleaned:
            notes.append(f"- [from the human operator]: {cleaned}")
    if not notes:
        return ""
    combined = "\n".join(notes)
    if len(combined) <= max_chars:
        return combined

    def omitted(count: int) -> str:
        return f"- ({count} earlier operator message{'' if count == 1 else 's'} omitted)"

    kept: list[str] = []  # newest first
    size = 0  # len("\n".join(kept))
    for note in reversed(notes):
        grown = size + len(note) + (1 if kept else 0)
        older = len(notes) - len(kept) - 1  # notes still left out if this one is the oldest kept
        if grown + (len(omitted(older)) + 1 if older else 0) > max_chars:
            break
        kept.append(note)
        size = grown
    if not kept:  # not even the newest note fits next to the omission line
        line = f"- ({len(notes)} operator message{'' if len(notes) == 1 else 's'} omitted: too long to include)"
        return line if len(line) <= max_chars else ""
    older = len(notes) - len(kept)
    return "\n".join(([omitted(older)] if older else []) + kept[::-1])
