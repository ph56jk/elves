"""Pure formatting helpers for the ``elves watch`` live view (and the ``elves run`` progress lines).

Colours: every colour below comes from the fixed xterm-256 cube (themes rarely remap it, unlike the 16 ANSI
colours) and keeps at least 3:1 contrast on a black *and* on a white background, so the view reads the same in
light and dark terminals. Nothing relies on colour alone: statuses also carry a glyph and a word.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from rich.text import Text

from .models import BoardEntry, ChatMessage, LogEvent, TaskSpec

ACTIVITY_ARG_MAX_CHARS = 48

# Agent name colours, cycled in elf order (contrast on black / white: all >= 4.0:1 except color(27), 4.1 / 5.2).
AGENT_COLORS = (
    "color(31)",  # #0087af blue-teal
    "color(28)",  # #008700 green
    "color(130)",  # #af5f00 brown-orange
    "color(98)",  # #875fd7 violet
    "color(162)",  # #d70087 pink
    "color(30)",  # #008787 teal
    "color(63)",  # #5f5fff indigo
    "color(64)",  # #5f8700 olive
    "color(131)",  # #af5f5f rose
    "color(133)",  # #af5faf orchid
    "color(27)",  # #005fff blue
    "color(163)",  # #d700af magenta
)
SANTA_STYLE = "bold color(160)"  # #d70000
OK_STYLE = "bold color(28)"  # #008700
ACTIVE_STYLE = "bold color(32)"  # #0087d7
BAD_STYLE = "bold color(160)"
WARN_STYLE = "color(166)"  # #d75f00, used instead of yellow, which vanishes on white backgrounds
LINK_STYLE = "color(31)"
LABEL_STYLE = "bold"
MUTED_STYLE = "dim"

STATUS_STYLES = {
    "queued": MUTED_STYLE,
    "pending": MUTED_STYLE,
    "starting": ACTIVE_STYLE,
    "running": ACTIVE_STYLE,
    "planning": ACTIVE_STYLE,
    "spawning": ACTIVE_STYLE,
    "working": ACTIVE_STYLE,
    "integrating": ACTIVE_STYLE,
    "showtime": ACTIVE_STYLE,
    "done": OK_STYLE,
    "completed": OK_STYLE,
    "passed": OK_STYLE,
    "failed": BAD_STYLE,
    "blocked": WARN_STYLE,
    "cancelled": WARN_STYLE,
}
ACTIVE_STATUSES = frozenset({"starting", "running", "planning", "spawning", "working", "integrating", "showtime"})


@dataclass(frozen=True)
class Glyphs:
    """Status marks; ``ASCII_GLYPHS`` is used when the terminal encoding cannot draw the Unicode ones, and
    ``WINDOWS_CONSOLE_GLYPHS`` in a classic Windows console window, whose fonts lack some of them."""

    done: str
    active: str
    waiting: str
    failed: str
    blocked: str
    other: str
    arrow: str
    ellipsis: str

    def status(self, status: str | None) -> str:
        status = (status or "").lower()
        if status in {"done", "completed", "passed"}:
            return self.done
        if status in ACTIVE_STATUSES:
            return self.active
        if status in {"queued", "pending"}:
            return self.waiting
        if status == "failed":
            return self.failed
        if status in {"blocked", "cancelled"}:
            return self.blocked
        return self.other


UNICODE_GLYPHS = Glyphs(done="✓", active="●", waiting="○", failed="✗", blocked="■", other="·", arrow="›", ellipsis="…")
ASCII_GLYPHS = Glyphs(done="+", active="*", waiting=".", failed="x", blocked="!", other="-", arrow=">", ellipsis="...")
# A classic Windows console window (see term.classic_windows_console) draws with Consolas or Lucida Console and has no
# font fallback: neither font has ✓ (U+2713) or ✗ (U+2717), Lucida Console has no ● (U+25CF), so those came out as
# boxes. Every mark here is a Windows-1252 or code page 437 character, which both fonts draw.
WINDOWS_CONSOLE_GLYPHS = Glyphs(
    done="√", active="•", waiting="○", failed="×", blocked="■", other="·", arrow="›", ellipsis="…"
)


def status_style(status: str | None) -> str:
    """Rich style of a board, task or job status; the terminal's default colour for anything unknown."""
    return STATUS_STYLES.get((status or "").lower(), "")


def agent_sort_key(agent: str) -> tuple[int, int, str]:
    """Santa first, then ``elf-1 .. elf-19`` in numeric order (not ``elf-1, elf-10, elf-11``), then the rest."""
    if agent == "santa":
        return (0, 0, "")
    match = re.fullmatch(r"elf-(\d+)", agent)
    if match:
        return (1, int(match.group(1)), "")
    if agent.startswith("qa"):
        return (3, 0, agent)
    return (2, 0, agent)


def sort_agents(agents: Iterable[str]) -> list[str]:
    return sorted(set(agents), key=agent_sort_key)


def agent_color(agent: str, agents: Iterable[str]) -> str:
    """A stable colour per agent: Santa is red, elves cycle through ``AGENT_COLORS`` in elf order."""
    if agent == "santa":
        return SANTA_STYLE
    ordered = [name for name in sort_agents(agents) if name != "santa"]
    if agent not in ordered:
        return ""
    return AGENT_COLORS[ordered.index(agent) % len(AGENT_COLORS)]


def short_sandbox_id(sandbox_id: str | None) -> str:
    """A sandbox id short enough for a table cell that still tells parallel sandboxes apart.

    Time-ordered ids share their first characters when sandboxes are created together, so long ids keep the
    8-character prefix (what reports show) plus the last 4 characters: ``01a2600f…89ab``.
    """
    text = str(sandbox_id or "").strip()
    if len(text) <= 13:
        return text
    return f"{text[:8]}…{text[-4:]}"


def format_age(age_ms: int | float) -> str:
    """How long ago something happened, in one short word: ``now``, ``42s``, ``3m``, ``2h``, ``3d``."""
    seconds = max(0, int(age_ms // 1000))
    if seconds < 2:
        return "now"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 48 * 3600:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def format_duration_ms(duration_ms: int) -> str:
    """Tool-call durations: ``812ms`` below one second, then ``3.4s``, then ``2m 05s``."""
    duration_ms = max(0, int(duration_ms))
    if duration_ms < 1000:
        return f"{duration_ms}ms"
    if duration_ms < 60_000:
        return f"{duration_ms / 1000:.1f}s"
    return format_elapsed(duration_ms / 1000)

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


def tool_activity(event: LogEvent) -> str:
    """One tool event as a short present-tense activity, without the agent name: ``writing server.js``."""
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
    return action


def describe_activity(agent: str, event: LogEvent) -> str:
    """Describe one tool event as a short present-tense activity for the board."""
    return f"{agent} {tool_activity(event)}"


def tool_call_text(event: LogEvent) -> str:
    """The compact form used in the watch table: ``$ npm test`` for shell commands, else the activity."""
    if (event.tool or "") == "bash":
        command = _compact_arg(event.args.get("command"))
        return f"$ {command}" if command else "$ (bash)"
    return tool_activity(event)


def running_call_text(event: LogEvent) -> str:
    """A call still in flight: a ``chat_read`` that blocks for a teammate reads as waiting, not ``chatting``.

    In Run #10 elf-2 and elf-3 sat ~25 s in ``chat_read(wait_seconds=60, mentions_only=True)`` until elf-1's
    ``READY store`` arrived: the soft handoff the dashboard should show. A finished call keeps ``chatting``."""
    if (event.tool or "") == "chat_read":
        wait = event.args.get("wait_seconds")
        if isinstance(wait, (int, float)) and not isinstance(wait, bool) and math.isfinite(wait) and wait > 0:
            target = "an @mention" if event.args.get("mentions_only") is True else "a chat message"
            return f"waiting for {target} (up to {wait:g}s)"
    return tool_call_text(event) + " (running)"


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


# ----------------------------------------------------------------------------- phases, DAG and QA


# (meta.json status, phase name) in run order; ``running`` is the status before the first update is written.
PHASES = (
    (("running", "starting"), "init"),
    (("planning",), "plan"),
    (("spawning",), "spawn"),
    (("working",), "work"),
    (("integrating",), "integrate"),
    (("showtime",), "showtime"),
)


def phase_index(status: str | None) -> int | None:
    """Index into ``PHASES`` for a job status; ``len(PHASES)`` once done, ``None`` if failed or unknown."""
    if status == "done":
        return len(PHASES)
    for index, (statuses, _) in enumerate(PHASES):
        if status in statuses:
            return index
    return None


def dag_levels(tasks: list[TaskSpec]) -> list[list[str]]:
    """Task ids grouped by dependency depth (longest path from a root), in plan order inside each level.

    Level 1 holds tasks without dependencies; a task sits one level below its deepest dependency. Unknown or
    cyclic dependencies (rejected by the scheduler anyway) never raise: such tasks are placed after the rest.
    """
    by_id = {task.id: task for task in tasks}
    depth: dict[str, int] = {}

    def resolve(task_id: str, trail: frozenset[str]) -> int:
        if task_id in depth:
            return depth[task_id]
        deps = [dep for dep in by_id[task_id].depends_on if dep in by_id and dep not in trail]
        level = 1 + max((resolve(dep, trail | {task_id}) for dep in deps), default=0)
        depth[task_id] = level
        return level

    for task in tasks:
        resolve(task.id, frozenset())
    levels: list[list[str]] = [[] for _ in range(max(depth.values(), default=0))]
    seen: set[str] = set()
    for task in tasks:
        if task.id not in seen:
            seen.add(task.id)
            levels[depth[task.id] - 1].append(task.id)
    return levels


def task_states_from_board(board: list[BoardEntry]) -> dict[str, str]:
    """Best-effort task states for jobs whose metadata has none: the task each board row last reported."""
    mapping = {"done": "completed", "working": "running", "queued": "pending", "failed": "failed", "blocked": "blocked"}
    states: dict[str, str] = {}
    for entry in board:
        if entry.task_id and entry.status in mapping:
            states[entry.task_id] = mapping[entry.status]
    return states


def task_state_counts(task_ids: Iterable[str], states: dict[str, str]) -> Counter[str]:
    return Counter(states.get(task_id, "pending") for task_id in task_ids)


def dag_strip(levels: list[list[str]], states: dict[str, str], glyphs: Glyphs) -> Text:
    """One mark per task, level by level: ``✓✓✓ › ●●○ › ○``."""
    text = Text()
    for index, level in enumerate(levels):
        if index:
            text.append(f" {glyphs.arrow} ", style=MUTED_STYLE)
        for task_id in level:
            state = states.get(task_id, "pending")
            text.append(glyphs.status(state), style=status_style(state))
    return text


_QA_RESULT = re.compile(r"^QA round (\d+) (passed|failed) \((\d+) checks\)")


@dataclass(frozen=True)
class QAStatus:
    round: int
    state: str  # running | passed | failed | repairing | not run
    checks: int = 0
    findings: int = 0
    owners: tuple[str, ...] = ()


def parse_qa_message(message: str) -> QAStatus | None:
    """Read a QA elf chat message (``elves.qa.format_qa_chat_message``) back into a status."""
    first, *rest = message.splitlines() or [""]
    match = _QA_RESULT.match(first)
    if not match:
        return None
    findings = [line for line in rest if line.startswith("- ")]
    owners = tuple(dict.fromkeys(m for line in findings for m in re.findall(r"@([a-zA-Z0-9_-]+)", line)))
    counted = re.search(r"\((\d+) non-blocking finding", first)
    return QAStatus(
        round=int(match.group(1)),
        state=match.group(2),
        checks=int(match.group(3)),
        findings=len(findings) or (int(counted.group(1)) if counted else 0),
        owners=owners,
    )


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def qa_status(
    chat: list[ChatMessage],
    logs: dict[str, list[LogEvent]],
    *,
    job_status: str | None,
    qa_rounds: list[dict[str, Any]] | None = None,
    chat_state: tuple[QAStatus | None, int] | None = None,
) -> QAStatus | None:
    """What the QA elf is doing, from its chat reports and tool calls; ``None`` before showtime.

    ``chat_state`` is an optional precomputed ``(latest parsed report, latest qa-elf timestamp)`` pair. Replay
    supplies it so rendering a frame does not have to rescan the whole chat history; normal callers omit it.
    """
    if chat_state is None:
        reports = [status for msg in chat if msg.agent == "qa-elf" and (status := parse_qa_message(msg.message))]
        last = reports[-1] if reports else None
        last_report_ms = max((msg.ts_ms for msg in chat if msg.agent == "qa-elf"), default=0)
    else:
        last, last_report_ms = chat_state
    rounds_list = qa_rounds if isinstance(qa_rounds, list) else None
    if rounds_list and not last:
        entry = rounds_list[-1]
        if isinstance(entry, dict):
            raw_findings = entry.get("findings")
            findings_list = raw_findings if isinstance(raw_findings, list) else []
            last = QAStatus(
                round=_safe_int(entry.get("round"), len(rounds_list)) or len(rounds_list),
                state="passed" if entry.get("passed") else "failed",
                checks=_safe_int(entry.get("checks_run"), 0),
                findings=len(findings_list),
                owners=tuple(
                    dict.fromkeys(
                        str(f.get("owner"))
                        for f in findings_list
                        if isinstance(f, dict) and f.get("owner")
                    )
                ),
            )
    qa_events = logs.get("qa-elf") or []
    busy = bool(qa_events) and qa_events[-1].ts_ms > last_report_ms
    if job_status == "showtime":
        if busy:
            return QAStatus(round=(last.round + 1) if last else 1, state="running")
        if last and last.state == "failed":
            santa_events = logs.get("santa") or []
            if santa_events and santa_events[-1].ts_ms > last_report_ms:
                return QAStatus(last.round, "repairing", last.checks, last.findings, last.owners)
        return last or QAStatus(round=1, state="running")
    if last:
        return last
    if job_status in {"done", "failed", "cancelled"} and rounds_list is not None:
        return QAStatus(round=0, state="not run")
    return None
