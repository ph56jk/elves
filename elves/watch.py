"""``elves watch``: a live terminal view of a job, built only from object-API reads of the workshop disk.

The view adapts to the terminal: below ``WIDE_MIN_WIDTH`` columns every agent gets one compact row (agent and
brain, sandbox, status, what it is doing now); wider terminals add the task, the agent's own board summary, the
latest tool call, its age and a call count. When a height is given (the live view passes the terminal height),
rows of idle agents fold into one summary row and the chat shrinks, so 19 elves still fit on one screen.
"""

from __future__ import annotations

import heapq
import json
import math
import re
import time
from bisect import bisect_right
from collections.abc import Callable
from datetime import datetime, timezone, tzinfo
from typing import Any

from rich import box
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.live import Live
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .brains import ADAPTERS
from .cost import describe_cost, estimate_cost
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, WorkshopPlan
from .report_visuals import safe_time_hms
from .term import classic_windows_console, terminal_safe, terminal_safe_data
from .watch_format import (
    ACTIVE_STATUSES,
    ASCII_GLYPHS,
    LABEL_STYLE,
    LINK_STYLE,
    MUTED_STYLE,
    OK_STYLE,
    PHASES,
    UNICODE_GLYPHS,
    WARN_STYLE,
    WINDOWS_CONSOLE_GLYPHS,
    Glyphs,
    QAStatus,
    agent_color,
    dag_levels,
    dag_strip,
    format_age,
    format_duration_ms,
    format_elapsed,
    highlight_mentions,
    parse_qa_message,
    phase_index,
    progress_ratio,
    qa_status,
    running_call_text,
    short_sandbox_id,
    sort_agents,
    status_counts,
    status_style,
    task_state_counts,
    task_states_from_board,
    tool_call_text,
)
from .workshop import (
    MAX_LOG_BYTES,
    MAX_MESSAGE_BYTES,
    job_prefix,
    listed_size,
    read_all_tool_logs,
    read_board,
    read_chat,
    read_job_meta,
    read_object,
    read_plan,
    read_result,
    read_task,
)

TERMINAL_STATUSES = {"done", "failed", "cancelled"}
WIDE_MIN_WIDTH = 140
QUIET_AFTER_MS = 180_000  # a working agent without a tool call for this long gets its age highlighted
_LABEL_WIDTH = 8
_LOG_TAIL_LINES = 200
_STREAM_LINE = re.compile(r'"kind"\s*:\s*"stream"')


def agent_style(agent: str, agents: list[str]) -> str:
    """Kept for callers of the old API: the colour of ``agent`` among ``agents``."""
    return agent_color(agent, agents)


def _task_headline(task: str) -> str:
    """The first meaningful line of a task (a ``--task-file`` can be a whole Markdown document)."""
    for line in (task or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _live_elapsed(meta: JobMetadata, now_ms: int | None) -> float | None:
    """Run time so far: counted from ``created_at`` while the job runs (meta.json is only written now and then)."""
    elapsed = meta.duration_seconds
    if now_ms is None or meta.status in TERMINAL_STATUSES:
        return elapsed
    try:
        created = datetime.fromisoformat(meta.created_at)
    except (TypeError, ValueError):
        return elapsed
    if created.tzinfo is None:
        return elapsed
    since_created = now_ms / 1000 - created.timestamp()
    if since_created < 0 or since_created > 7 * 86400:  # clock skew or a stale job: trust the recorded value
        return elapsed
    return max(elapsed or 0.0, since_created)


def _clean_model(model: Any) -> Any:
    return None if model is None else type(model).model_validate(terminal_safe_data(model.model_dump()))


def terminal_safe_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The snapshot with control characters removed from every string: all of it comes from the shared disk, which
    any sandbox of the job can write, and an escape sequence must not reach the user's terminal."""
    replay_banner = snapshot.get("replay_banner")
    return {
        **snapshot,
        "job_id": terminal_safe(snapshot.get("job_id", "")),
        "task": terminal_safe(snapshot.get("task") or ""),
        "replay_banner": terminal_safe(replay_banner) if replay_banner else None,
        "meta": _clean_model(snapshot.get("meta")),
        "board": [_clean_model(entry) for entry in snapshot.get("board", [])],
        "chat": [_clean_model(msg) for msg in snapshot.get("chat", [])],
        "logs": {
            terminal_safe(agent): [_clean_model(event) for event in events]
            for agent, events in (snapshot.get("logs") or {}).items()
        },
        "in_flight": {
            terminal_safe(agent): _clean_model(event)
            for agent, event in (snapshot.get("in_flight") or {}).items()
        },
    }


# ----------------------------------------------------------------------------- reading the disk


class WatchReader:
    """Reads one job for the watch view and re-downloads only what changed between refreshes.

    Chat messages are immutable objects, so each is fetched once. Tool logs are append-only, so a log is fetched
    again only when its size changes. The plan and the task are written once; the result summary is read only
    once the job has finished.
    """

    def __init__(self, disk: Any, job_id: str) -> None:
        self.disk = disk
        self.job_id = job_id
        self._chat: dict[str, ChatMessage | None] = {}
        self._logs: dict[str, tuple[int, list[LogEvent], LogEvent | None, int]] = {}
        self._task = ""
        self._plan: WorkshopPlan | None = None
        self._result: dict[str, Any] | None = None

    def _read_chat(self) -> list[ChatMessage]:
        listing = self.disk.list_objects(f"{job_prefix(self.job_id)}/chat/", recursive=True)
        keys: list[tuple[int, str, int | None]] = []
        for obj in listing.objects:
            match = re.match(r"^([0-9]{1,20})-.+\.json$", obj.key.rsplit("/", 1)[-1])
            if match:
                keys.append((int(match.group(1)), obj.key, listed_size(obj)))
        for _, key, size in keys:
            if key not in self._chat:
                try:
                    raw = read_object(self.disk, key, MAX_MESSAGE_BYTES, size=size)
                    self._chat[key] = ChatMessage.model_validate(json.loads(raw))
                except Exception:
                    self._chat[key] = None  # half-written, oversized or foreign object: skip it, as read_chat does
        return [msg for _, key, _ in sorted(keys) if (msg := self._chat.get(key)) is not None]

    def _read_logs(self) -> tuple[dict[str, list[LogEvent]], dict[str, LogEvent], dict[str, int]]:
        listing = self.disk.list_objects(f"{job_prefix(self.job_id)}/logs/", recursive=True)
        latest: dict[str, list[LogEvent]] = {}
        in_flight: dict[str, LogEvent] = {}
        counts: dict[str, int] = {}
        for obj in listing.objects:
            name = obj.key.rsplit("/", 1)[-1]
            if not name.endswith(".jsonl"):
                continue
            agent = name[: -len(".jsonl")]
            size = int(getattr(obj, "size", -1) or -1)
            cached = self._logs.get(obj.key)
            if cached is None or size < 0 or cached[0] != size:
                try:
                    raw = read_object(
                        self.disk, obj.key, MAX_LOG_BYTES, size=size if size >= 0 else listed_size(obj)
                    ).decode("utf-8", "replace")
                except Exception:
                    if cached is None:
                        continue
                else:
                    cached = (size, *_parse_log_tail(raw))
                    self._logs[obj.key] = cached
            _, tools, stream_call, count = cached
            if tools:
                latest[agent] = tools
            if stream_call is not None:
                in_flight[agent] = stream_call
            counts[agent] = count
        return latest, in_flight, counts

    def fetch(self) -> dict[str, Any]:
        meta = read_job_meta(self.disk, self.job_id)
        if not self._task:
            self._task = read_task(self.disk, self.job_id).removeprefix("# Task\n\n").strip()
        if self._plan is None:
            try:
                self._plan = read_plan(self.disk, self.job_id)
            except Exception:
                self._plan = None
        if self._result is None and meta is not None and meta.status in TERMINAL_STATUSES:
            try:
                self._result = read_result(self.disk, self.job_id)
            except Exception:
                self._result = None
        logs, in_flight, counts = self._read_logs()
        return {
            "job_id": self.job_id,
            "meta": meta,
            "task": self._task,
            "plan": self._plan,
            "board": read_board(self.disk, self.job_id),
            "chat": self._read_chat(),
            "logs": logs,
            "in_flight": in_flight,
            "tool_counts": counts,
            "result": self._result,
            "now_ms": int(time.time() * 1000),
        }


def _parse_log_tail(raw: str) -> tuple[list[LogEvent], LogEvent | None, int]:
    """(latest finished tool calls, the newest tool call the brain started, number of finished tool calls)."""
    lines = raw.splitlines()
    # Bridge audit lines are finished tool calls (their "kind" defaults to "tool"); brain stream lines say so.
    count = sum(1 for line in lines if line.strip() and not _STREAM_LINE.search(line))
    tools: list[LogEvent] = []
    stream_call: LogEvent | None = None
    for line in lines[-_LOG_TAIL_LINES:]:
        try:
            event = LogEvent.model_validate(json.loads(line))
        except Exception:
            continue
        if event.kind == "tool":
            tools.append(event)
        elif event.kind == "stream" and event.tool and event.tool != "result":
            stream_call = event
    return tools[-1:], stream_call, count


def fetch_watch_snapshot(disk: Any, job_id: str) -> dict[str, Any]:
    """One full read of a job (``elves watch --once``); the live view keeps a ``WatchReader`` instead."""
    return WatchReader(disk, job_id).fetch()


# ----------------------------------------------------------------------------- rendering


def render_watch_view(
    snapshot: dict[str, Any],
    chat_lines: int = 12,
    *,
    height: int | None = None,
    live: bool = False,
    tz: tzinfo | None = None,
    footer: str | None = None,
) -> WatchView:
    """The watch frame for ``snapshot``. ``height`` (terminal rows) makes it fold rows to fit one screen; ``footer``
    replaces the default last line of a live frame (what Ctrl+C does)."""
    # Chat histories can be tens of thousands of messages while only a small tail is ever drawn. Deep-clean the
    # small non-chat state here; WatchView sanitizes just the chat rows and QA messages that can reach the terminal.
    safe_snapshot = terminal_safe_snapshot({**snapshot, "chat": []})
    safe_snapshot["chat"] = list(snapshot.get("chat") or [])
    return WatchView(safe_snapshot, chat_lines=chat_lines, height=height, live=live, tz=tz, footer=footer)


class _Row:
    def __init__(self, agent: str, entry: BoardEntry | None) -> None:
        self.agent = agent
        self.entry = entry
        self.status = entry.status if entry else "-"


def _contained_line(kinds: list[str], *, short: bool = False) -> Text:
    """The header line for brains a run used in contained mode (no MCP-only isolation).

    A run recorded before this version isolated those brains (codex in Runs #8 and #10, before 558ff5c) gets a
    muted line saying what contained meant; a brain that is still contained today stays a warning. ``short`` leaves
    out the folder check so the line fits 80 columns in a replay frame capped to the terminal's height; the final
    frame and live watch keep the whole line.
    """
    adapters = [ADAPTERS.get(str(kind).strip().lower()) for kind in kinds]
    if adapters and all(a is not None and a.isolation == "isolated" for a in adapters):
        names = " and ".join(dict.fromkeys(a.name for a in adapters if a is not None))
        checked = "" if short else ", empty folder checked after each run"
        return Text(
            f"Contained mode: {', '.join(kinds)} (before {names} isolation: no shell, read-only sandbox{checked})",
            style=MUTED_STYLE,
        )
    return Text(f"Contained mode: {', '.join(kinds)} (host files checked after each run)", style=WARN_STYLE)


class WatchView:
    """A Rich renderable that lays the job out for the width (and optional height) it is drawn at."""

    def __init__(
        self,
        snapshot: dict[str, Any],
        *,
        chat_lines: int = 12,
        height: int | None = None,
        live: bool = False,
        tz: tzinfo | None = None,
        footer: str | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.chat_lines = max(1, int(chat_lines))
        self.height = height
        self.live = live
        self.tz = tz
        self.footer = footer
        self.meta: JobMetadata | None = snapshot.get("meta")
        self.board: list[BoardEntry] = list(snapshot.get("board") or [])
        self.chat: list[ChatMessage] = list(snapshot.get("chat") or [])
        self.logs: dict[str, list[LogEvent]] = dict(snapshot.get("logs") or {})
        self.in_flight: dict[str, LogEvent] = dict(snapshot.get("in_flight") or {})
        self.tool_counts: dict[str, int] = dict(snapshot.get("tool_counts") or {})
        self.plan: WorkshopPlan | None = snapshot.get("plan")
        self.result: dict[str, Any] | None = snapshot.get("result")
        self.now_ms: int | None = snapshot.get("now_ms")
        chat_agents = self.snapshot.get("chat_agents")
        if chat_agents is None:
            chat_agents = {terminal_safe(msg.agent) for msg in self.chat}
        self.agents = sort_agents({entry.agent for entry in self.board} | set(chat_agents) | set(self.logs))

    # -- helpers ------------------------------------------------------------------------------------------------

    def color(self, agent: str) -> str:
        return agent_color(agent, self.agents)

    def _age(self, ts_ms: int) -> str | None:
        if self.now_ms is None or ts_ms <= 0:
            return None
        return format_age(self.now_ms - ts_ms)

    def _brain(self, agent: str, entry: BoardEntry | None) -> str | None:
        if self.meta is not None and self.meta.mode == "mock":
            return "mock"  # a mock run never starts a real brain: every agent is the local mock elf
        return (entry.brain if entry else None) or (self.meta.team.get(agent) if self.meta else None)

    def _rows(self) -> list[_Row]:
        by_agent = {entry.agent: entry for entry in self.board}
        agents = sort_agents((set(by_agent) | {agent for agent in self.logs if agent not in by_agent}) - {"you"})
        return [_Row(agent, by_agent.get(agent)) for agent in agents]

    # -- header -------------------------------------------------------------------------------------------------

    def _header(self, glyphs: Glyphs, width: int) -> Group:
        meta = self.meta
        grid = Table.grid(padding=0, expand=True)
        grid.add_column(width=_LABEL_WIDTH, no_wrap=True, style=LABEL_STYLE)
        grid.add_column(ratio=1)

        task = _task_headline(self.snapshot.get("task") or (meta.task if meta else "")) or "?"
        grid.add_row("Task:   ", Text(task, no_wrap=True, overflow="ellipsis"))

        replay_banner = self.snapshot.get("replay_banner")
        if replay_banner:
            # The row is already labelled "Replay:"; show "20x speed · +7s / 15m 06s", not "Replay: Replay (...)".
            shown = re.fullmatch(r"Replay \((.*)\)", str(replay_banner))
            value = shown.group(1) if shown else str(replay_banner)
            grid.add_row("Replay: ", Text(value, style=WARN_STYLE, no_wrap=True, overflow="ellipsis"))

        status = meta.status if meta else "unknown"
        line = Text()
        line.append(status, style=status_style(status))
        if meta:
            line.append(f"   mode={meta.mode}  elves={meta.elves_count}")
            elapsed = _live_elapsed(meta, self.now_ms)
            if elapsed is not None:
                line.append(f"   elapsed={format_elapsed(elapsed)}")
            if meta.tests_passed is not None:
                line.append("   tests=" + ("pass" if meta.tests_passed else "FAIL"))
        grid.add_row("Status: ", line)

        phase = self._phase_line(glyphs)
        if phase is not None:
            grid.add_row("Phase:  ", phase)

        self._progress_rows(grid, glyphs)

        if "qa_state" in self.snapshot:
            qa_messages: list[ChatMessage] = []
            qa_state = self.snapshot["qa_state"]
        else:
            qa_state = None
            qa_messages = [
                ChatMessage(
                    ts_ms=msg.ts_ms,
                    agent=agent,
                    message=terminal_safe(msg.message),
                    mentions=[terminal_safe(mention) for mention in msg.mentions],
                )
                for msg in self.chat
                if (agent := terminal_safe(msg.agent)) == "qa-elf"
            ]
        qa = qa_status(
            qa_messages,
            self.logs,
            job_status=status,
            qa_rounds=(self.result or {}).get("qa_rounds") if self.result is not None else None,
            chat_state=qa_state,
        )
        if qa is not None:
            grid.add_row("QA:     ", self._qa_text(qa, glyphs))

        if meta and meta.sandboxes:
            cost = describe_cost(estimate_cost(meta.sandboxes, now_ms=self.now_ms))
            suffix = " (Archil compute only)"
            fits = _LABEL_WIDTH + len(cost) + len(suffix) <= width
            grid.add_row("Cost:   ", Text(cost + (suffix if fits else ""), style=""))
        # A replay frame capped to the terminal's height leaves out the recorded dashboard link (its sandbox is gone;
        # the final frame still prints it): at 80x24 its two folded lines cost Run #10's replay most of its elf rows.
        capped_replay = bool(self.height and self.snapshot.get("replay_banner"))
        for label, url, style in (
            ("App:    ", meta.app_url if meta else None, OK_STYLE),
            ("Live:   ", None if capped_replay else (meta.dashboard_url if meta else None), LINK_STYLE),
            ("Report: ", meta.report_url if meta else None, LINK_STYLE),
        ):
            if url:
                link = f" link {url}" if url.startswith(("https://", "http://")) else ""
                grid.add_row(label, Text(url, style=style + link, overflow="fold"))  # whole URL, never cut

        title = Text("Elves workshop", style="bold")
        title.append(f" {glyphs.arrow} Job {self.snapshot['job_id']}", style="bold")
        parts: list[Any] = [Rule(title, align="left", style=MUTED_STYLE), grid]
        if meta and meta.contained_brains:
            parts.append(_contained_line(list(meta.contained_brains), short=capped_replay))
        return Group(*parts)

    def _phase_line(self, glyphs: Glyphs) -> Text | None:
        current = phase_index(self.meta.status if self.meta else None)
        if current is None:
            return None
        text = Text()
        for index, (_, name) in enumerate(PHASES):
            if index:
                text.append(f" {glyphs.arrow} ", style=MUTED_STYLE)
            if index < current:
                text.append(f"{glyphs.done} ", style=OK_STYLE)
                text.append(name)
            elif index == current:
                text.append(f"{glyphs.active} {name}", style=status_style("working"))
            else:
                text.append(name, style=MUTED_STYLE)
        return text

    def _progress_rows(self, grid: Table, glyphs: Glyphs) -> None:
        plan = self.plan
        if plan is None or not plan.tasks:
            if self.board:
                done = sum(1 for entry in self.board if entry.status == "done")
                progress = f"{done}/{len(self.board)} done ({progress_ratio(self.board):.0%})"
                grid.add_row("Board:  ", Text(f"{status_counts(self.board)}   progress {progress}"))
            return
        states = dict(task_states_from_board(self.board))
        if self.meta and self.meta.task_states:
            states.update(self.meta.task_states)
        ids = [task.id for task in plan.tasks]
        counts = task_state_counts(ids, states)
        parts = []
        wave = self.meta.wave if self.meta else 0
        if wave:
            parts.append(f"wave {wave}")
        parts.append(f"{counts['completed']}/{len(ids)} done")
        for state, word in (("running", "running"), ("pending", "waiting"), ("failed", "failed"), ("blocked", "blocked")):
            if counts[state]:
                parts.append(f"{counts[state]} {word}")
        grid.add_row("Tasks:  ", Text(" · ".join(parts)))
        levels = dag_levels(plan.tasks)
        strip = dag_strip(levels, states, glyphs)
        strip.append(f"   {len(levels)} level{'s' if len(levels) != 1 else ''}", style=MUTED_STYLE)
        strip.no_wrap = True
        strip.overflow = "ellipsis"
        grid.add_row("DAG:    ", strip)

    def _qa_text(self, qa: QAStatus, glyphs: Glyphs) -> Text:
        owners = ", ".join(f"@{owner}" for owner in qa.owners)
        found = f"{qa.findings} finding{'s' if qa.findings != 1 else ''}"
        if qa.state == "running":
            return Text(f"{glyphs.active} round {qa.round}: QA elf is testing the live app", style=status_style("working"))
        if qa.state == "passed":
            text = Text(f"{glyphs.done} passed in round {qa.round} ({qa.checks} checks)", style=OK_STYLE)
            if qa.findings:
                text.append(f", {found} noted", style="")
            return text
        if qa.state == "repairing":
            return Text(
                f"{glyphs.active} Santa is repairing {found} from round {qa.round}" + (f" ({owners})" if owners else ""),
                style=status_style("working"),
            )
        if qa.state == "failed":
            return Text(
                f"{glyphs.failed} round {qa.round} failed: {found}" + (f" for {owners}" if owners else "")
                + f" ({qa.checks} checks)",
                style=status_style("failed"),
            )
        return Text("not run", style=MUTED_STYLE)

    # -- agent table --------------------------------------------------------------------------------------------

    def _agent_cell(self, row: _Row) -> Text:
        text = Text(row.agent, style=self.color(row.agent))
        brain = self._brain(row.agent, row.entry)
        if brain:
            contained = bool(self.meta and brain in self.meta.contained_brains)
            text.append(f" [{brain}]", style=WARN_STYLE if contained else MUTED_STYLE)
        return text

    def _sandbox_cell(self, row: _Row, *, wide: bool, glyphs: Glyphs) -> Text:
        usage = None
        if self.meta:
            usage = next((u for u in reversed(self.meta.sandboxes) if u.agent == row.agent and u.sandbox_id), None)
        borrowed = False
        if usage is None and row.agent == "qa-elf" and self.meta:
            # The QA elf runs inside Santa's sandbox (orchestrator passes run.santa.id), so it has no
            # usage row of its own; showing "-" would pretend it ran nowhere.
            usage = next((u for u in reversed(self.meta.sandboxes) if u.agent == "santa" and u.sandbox_id), None)
            borrowed = usage is not None
        if usage is None:
            return Text("-", style=MUTED_STYLE)
        short = short_sandbox_id(usage.sandbox_id)
        if glyphs.ellipsis != "…":
            short = short.replace("…", "~")
        live = usage.ended_ms is None
        if borrowed:
            # Wide frames name the sandbox; narrow ones only whose it is — the full id plus the
            # annotation would widen the column for every row and starve the Now/fold columns.
            if wide:
                return Text(f"{short} (santa's)", style="" if live else MUTED_STYLE)
            return Text("(santa's)", style="" if live else MUTED_STYLE)
        if wide:
            return Text(f"{short} ({'live' if live else 'done'})", style="" if live else MUTED_STYLE)
        return Text(short, style="" if live else MUTED_STYLE)

    def _status_cell(self, row: _Row, glyphs: Glyphs) -> Text:
        if row.entry is None:
            return Text("-", style=MUTED_STYLE)
        return Text(f"{glyphs.status(row.status)} {row.status}", style=status_style(row.status))

    def _tool_cell(self, agent: str, glyphs: Glyphs, *, durations: bool) -> tuple[Text, Text]:
        """(latest tool call, how long ago). A call the brain has started but not finished shows as running."""
        events = self.logs.get(agent) or []
        finished = events[-1] if events else None
        started = self.in_flight.get(agent)
        active = status_style("working")
        if started is not None and (finished is None or started.ts_ms > finished.ts_ms):
            text = Text(running_call_text(started), style=active)
            return text, Text(self._age(started.ts_ms) or "", style=active)
        if finished is None:
            return Text("-", style=MUTED_STYLE), Text("")
        text = Text(tool_call_text(finished))
        if durations:
            text.append(f" · {format_duration_ms(finished.duration_ms)}", style=MUTED_STYLE)
        if not finished.ok:
            text.append(f" {glyphs.failed} failed", style=status_style("failed"))
        quiet = (
            self.now_ms is not None
            and self._row_status(agent) in ACTIVE_STATUSES
            and self.now_ms - finished.ts_ms > QUIET_AFTER_MS
        )
        return text, Text(self._age(finished.ts_ms) or "", style=WARN_STYLE if quiet else MUTED_STYLE)

    def _summary_is_newer(self, agent: str, entry: BoardEntry) -> bool:
        events = self.logs.get(agent) or []
        if not events:
            return False
        started = self.in_flight.get(agent)
        if started is not None and started.ts_ms > events[-1].ts_ms:
            return False
        return entry.updated_ms > events[-1].ts_ms

    def _row_status(self, agent: str) -> str:
        return next((entry.status for entry in self.board if entry.agent == agent), "")

    def _now_cells(self, row: _Row, glyphs: Glyphs) -> tuple[Text, Text]:
        """Narrow layout: what a working agent is doing now, otherwise its own board summary; and how long ago.

        A summary written after the agent's latest finished call is newer than that call (Santa's "waiting for the
        elves" after his CONTRACT.md write), so it is shown unless a call is running."""
        entry = row.entry
        if (row.status in ACTIVE_STATUSES or entry is None or not entry.summary) and not (
            entry is not None and entry.summary and self._summary_is_newer(row.agent, entry)
        ):
            tool, age = self._tool_cell(row.agent, glyphs, durations=False)
            if tool.plain != "-" or entry is None or not entry.summary:
                return tool, age
        age = self._age(entry.updated_ms) or ""
        return Text(entry.summary), Text(age, style=MUTED_STYLE)  # agent-written text: never parsed as markup

    def _table(self, rows: list[_Row], hidden: list[_Row], *, wide: bool, glyphs: Glyphs) -> Table:
        table = Table(
            box=box.SIMPLE_HEAD,
            expand=True,
            show_edge=False,
            pad_edge=False,
            header_style="bold",
            title=None,
        )
        table.add_column("Agent", no_wrap=True)
        table.add_column("Sandbox", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        if wide:
            table.add_column("Task", no_wrap=True, max_width=18, overflow="ellipsis")
            table.add_column("Summary", ratio=2, no_wrap=True, overflow="ellipsis")
            table.add_column("Latest tool call", ratio=3, no_wrap=True, overflow="ellipsis")
            table.add_column("Ago", no_wrap=True, justify="right")
            table.add_column("Calls", no_wrap=True, justify="right")
        else:
            table.add_column("Now", ratio=1, no_wrap=True, overflow="ellipsis")
            table.add_column("Ago", no_wrap=True, justify="right")
        for row in rows:
            cells: list[Text] = [
                self._agent_cell(row),
                self._sandbox_cell(row, wide=wide, glyphs=glyphs),
                self._status_cell(row, glyphs),
            ]
            if wide:
                tool, age = self._tool_cell(row.agent, glyphs, durations=True)
                task_id = (row.entry.task_id if row.entry else None) or ""
                cells += [
                    Text(task_id, style=MUTED_STYLE),
                    Text(row.entry.summary if row.entry else ""),  # agent-written text: never Rich markup
                    tool,
                    age,
                    Text(str(self.tool_counts.get(row.agent, "")), style=MUTED_STYLE),
                ]
            else:
                cells.extend(self._now_cells(row, glyphs))
            table.add_row(*cells)
        message_column = 4 if wide else 3  # Summary when wide, Now when narrow
        if hidden:
            cells = [Text("") for _ in table.columns]
            cells[0] = Text(f"+{len(hidden)} more", style=MUTED_STYLE)
            cells[message_column] = Text(f"{_fold_summary(hidden, glyphs)} (taller terminal: every row)", style=MUTED_STYLE)
            table.add_row(*cells)
        if not rows and not hidden:
            cells = [Text("-", style=MUTED_STYLE) for _ in table.columns]
            cells[message_column] = Text("no board entries yet", style=MUTED_STYLE)
            table.add_row(*cells)
        return table

    # -- chat ---------------------------------------------------------------------------------------------------

    def _chat(self, lines: int, glyphs: Glyphs) -> Group:
        feed: list[Text] = []
        for msg in self.chat[-lines:]:
            stamp = safe_time_hms(msg.ts_ms, self.tz)
            agent = terminal_safe(msg.agent)
            message = terminal_safe(msg.message)
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f"{stamp} ", style=MUTED_STYLE)
            if agent == "you":
                line.append("YOU [operator]: ", style="bold cyan")
                body = " | ".join(part for part in message.splitlines() if part.strip())
                line.append(body, style="bold")
            else:
                line.append(f"{agent}: ", style=self.color(agent))
                line.append_text(
                    highlight_mentions(" | ".join(part for part in message.splitlines() if part.strip()), self.color)
                )
            feed.append(line)
        if not self.chat:
            feed.append(Text("no messages yet", style=MUTED_STYLE))
        shown = len(self.chat[-lines:])
        total = self.snapshot.get("chat_total", len(self.chat))
        hidden = max(0, total - shown)
        title = "Chat" if hidden <= 0 else f"Chat (latest {shown} of {total})"
        return Group(Rule(Text(title, style="bold"), align="left", style=MUTED_STYLE), *feed)

    # -- layout -------------------------------------------------------------------------------------------------

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        if options.ascii_only:
            glyphs = ASCII_GLYPHS
        else:  # a classic Windows console window's fonts have no ✓, ✗ or ●
            glyphs = WINDOWS_CONSOLE_GLYPHS if classic_windows_console(console) else UNICODE_GLYPHS
        wide = options.max_width >= WIDE_MIN_WIDTH
        header = self._header(glyphs, options.max_width)
        replay_banner = self.snapshot.get("replay_banner")
        footer = (
            Text(
                self.footer
                or (
                    "Replay mode: reading recorded timestamps from the shared disk (Ctrl+C stops)"
                    if replay_banner
                    else "Ctrl+C stops watching; the job keeps running (watch only reads the shared disk)"
                ),
                style=MUTED_STYLE,
                no_wrap=True,
                overflow="ellipsis",
            )
            if self.live
            else None
        )
        rows = self._rows()
        shown, hidden = rows, []
        chat_lines = self.chat_lines
        if self.height:
            used = len(console.render_lines(header, options.update(height=None), pad=False)) + 1  # + spacer line
            used += 1 if footer else 0
            budget = max(0, self.height - 1 - used)  # one spare line: Live keeps the cursor below the frame
            table_overhead = 2 + (0 if rows else 1)  # column titles, the rule below them, "no board entries yet"
            min_chat = 1 + min(3, max(1, len(self.chat)))  # the chat rule and at least a few messages
            room = budget - table_overhead - min_chat
            if len(rows) > max(1, room):
                shown, hidden = _fold_rows(rows, max(1, room - 1))
            table_lines = table_overhead + len(shown) + (1 if hidden else 0)
            chat_lines = max(1, min(self.chat_lines, budget - table_lines - 1))
        parts: list[Any] = [header, Text(""), self._table(shown, hidden, wide=wide, glyphs=glyphs), self._chat(chat_lines, glyphs)]
        if footer is not None:
            parts.append(footer)
        yield Group(*parts)


_FOLD_PRIORITY = {"failed": 0, "blocked": 1, "working": 2, "planning": 2, "queued": 4, "done": 5}


def _fold_rows(rows: list[_Row], keep: int) -> tuple[list[_Row], list[_Row]]:
    """Keep the busiest agents (in their usual order), Santa first while not done; fold the rest into one row.

    A done Santa ranks like any done agent: on an 80x24 terminal, Run #10's QA phase otherwise kept Santa's
    "app live" row and folded away qa-elf, the one agent still working."""

    def rank(item: tuple[int, _Row]) -> tuple[int, int]:
        index, row = item
        if row.agent == "santa" and row.status != "done":
            return (-1, index)
        return (_FOLD_PRIORITY.get(row.status, 3), index)

    chosen = {index for index, _ in sorted(enumerate(rows), key=rank)[: max(0, keep)]}
    shown = [row for index, row in enumerate(rows) if index in chosen]
    hidden = [row for index, row in enumerate(rows) if index not in chosen]
    return shown, hidden


def _fold_summary(hidden: list[_Row], glyphs: Glyphs, max_names: int = 6) -> str:
    """``1 working: qa-elf · 6 done: elf-1, elf-2, …``: the folded statuses, the ones that need eyes first."""
    groups: dict[str, list[str]] = {}
    for row in hidden:
        groups.setdefault(row.status, []).append(row.agent)
    parts: list[str] = []
    room = max_names
    for status, agents in sorted(groups.items(), key=lambda item: _FOLD_PRIORITY.get(item[0], 3)):
        named = agents[: max(0, room)]
        room -= len(named)
        part = f"{len(agents)} {status}"
        if named:
            part += ": " + ", ".join(named) + (f", {glyphs.ellipsis}" if len(named) < len(agents) else "")
        parts.append(part)
    return " · ".join(parts)


# ----------------------------------------------------------------------------- the live loop


def _frame(snapshot: dict[str, Any], console: Console) -> WatchView:
    return render_watch_view(snapshot, height=console.size.height, live=True)


def watch_job(
    disk: Any,
    job_id: str,
    *,
    interval: float = 1.5,
    once: bool = False,
    until_done: bool = False,
    console: Console | None = None,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Show the job. ``once`` prints a single frame; otherwise refresh until Ctrl+C (or done with ``until_done``)."""
    console = console or Console()
    reader = WatchReader(disk, job_id)
    snapshot = reader.fetch()
    if once:
        console.print(render_watch_view(snapshot))
        return snapshot
    started = time.monotonic()
    with Live(_frame(snapshot, console), console=console, refresh_per_second=4, transient=False) as live:
        while True:
            time.sleep(interval)
            try:
                snapshot = reader.fetch()
            except Exception:  # one failed read (network blip, half-written object) keeps the last frame
                pass
            else:
                live.update(_frame(snapshot, console))
            meta = snapshot.get("meta")
            if until_done and meta and meta.status in TERMINAL_STATUSES:
                break
            if max_seconds is not None and time.monotonic() - started > max_seconds:
                break
    return snapshot


# ----------------------------------------------------------------------------- chronological disk replay


def _parse_created_ms(meta: JobMetadata | None) -> int | None:
    if meta is None or not meta.created_at:
        return None
    try:
        dt = datetime.fromisoformat(str(meta.created_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return int(dt.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        return None


def load_replay_data(disk: Any, job_id: str) -> dict[str, Any]:
    """Load all persisted job artifacts needed for chronological replay (reads the shared disk only)."""
    meta = read_job_meta(disk, job_id)
    task = read_task(disk, job_id).removeprefix("# Task\n\n").strip()
    try:
        plan = read_plan(disk, job_id)
    except Exception:
        plan = None
    board = read_board(disk, job_id)
    chat = sorted(read_chat(disk, job_id), key=lambda m: (m.ts_ms, m.agent))
    raw_logs = read_all_tool_logs(disk, job_id)
    logs = {
        agent: sorted(events, key=lambda ev: ev.ts_ms)
        for agent, events in raw_logs.items()
    }
    try:
        result = read_result(disk, job_id)
    except Exception:
        result = None

    if meta is None and plan is None and not board and not chat and not logs and not task:
        raise FileNotFoundError(f"Job {job_id!r} not found on the workshop disk.")

    return {
        "job_id": job_id,
        "meta": meta,
        "task": task,
        "plan": plan,
        "board": board,
        "chat": chat,
        "logs": logs,
        "result": result,
    }


def replay_time_bounds(data: dict[str, Any]) -> tuple[int, int]:
    """Return ``(start_ms, end_ms)`` spanning recorded metadata, sandboxes, chat, board, and logs."""
    meta: JobMetadata | None = data.get("meta")
    points: list[int] = []
    created_ms = _parse_created_ms(meta)
    if created_ms is not None:
        points.append(created_ms)
    if meta is not None:
        for usage in meta.sandboxes:
            if usage.started_ms > 0:
                points.append(usage.started_ms)
            if usage.ended_ms is not None and usage.ended_ms > 0:
                points.append(usage.ended_ms)
    for msg in data.get("chat") or []:
        if msg.ts_ms > 0:
            points.append(msg.ts_ms)
    for entry in data.get("board") or []:
        if entry.updated_ms > 0:
            points.append(entry.updated_ms)
    for events in (data.get("logs") or {}).values():
        for ev in events:
            if ev.ts_ms > 0:
                points.append(ev.ts_ms)
                started = ev.ts_ms - max(0, ev.duration_ms)
                if started > 0:
                    points.append(started)
    if not points:
        return 0, 0
    start_ms = created_ms if (created_ms is not None and created_ms <= min(points) + 5_000) else min(points)
    end_ms = max(points)
    if end_ms <= start_ms and meta and meta.duration_seconds:
        end_ms = start_ms + max(1000, int(meta.duration_seconds * 1000))
    recorded = _recorded_total_ms(data)
    if recorded is not None and meta is not None and meta.status in TERMINAL_STATUSES and start_ms == created_ms:
        # A finished job's cleanup and summary write leave no event, so its last object comes ~15 s before the end.
        # End at the recorded total instead: the banner, the status line and the demo's title then give one duration.
        end_ms = max(end_ms, start_ms + recorded)
    return start_ms, max(start_ms, end_ms)


def _recorded_total_ms(data: dict[str, Any]) -> int | None:
    """The run's measured total from summary.json (``step_timings.total_s``, else ``duration_seconds``), in ms."""
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    timings = result.get("step_timings") if isinstance(result.get("step_timings"), dict) else {}
    for value in (timings.get("total_s"), result.get("duration_seconds")):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            return int(round(value * 1000))
    return None


def _milestone_ms(data: dict[str, Any], start_ms: int, end_ms: int) -> dict[str, int | None]:
    meta: JobMetadata | None = data.get("meta")
    chat: list[ChatMessage] = data.get("chat") or []
    logs: dict[str, list[LogEvent]] = data.get("logs") or {}
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    timings = result.get("step_timings") if isinstance(result.get("step_timings"), dict) else {}

    def _chat_at(prefix: str) -> int | None:
        return next((m.ts_ms for m in chat if m.agent == "santa" and m.message.startswith(prefix)), None)

    elf_sandboxes = [u.started_ms for u in (meta.sandboxes if meta else []) if u.agent != "santa" and u.started_ms > 0]
    elf_events = [ev.ts_ms - max(0, ev.duration_ms) for a, evs in logs.items() if a not in {"santa", "qa-elf"} for ev in evs]
    elf_ends = [ev.ts_ms for a, evs in logs.items() if a not in {"santa", "qa-elf"} for ev in evs]

    plan_ready = _chat_at("Plan ready:")
    if plan_ready is None and isinstance(timings.get("init_s"), (int, float)) and isinstance(timings.get("plan_s"), (int, float)):
        plan_ready = start_ms + int((timings["init_s"] + timings["plan_s"]) * 1000)
    spawn_start = min(elf_sandboxes) if elf_sandboxes else plan_ready
    first_work = min(elf_events) if elf_events else _chat_at("Forked myself")
    merge_at = _chat_at("Merged ")
    if merge_at is None and elf_ends:
        merge_at = max(elf_ends) + 1000
    app_live = _chat_at("The app is live")
    qa_events = [ev.ts_ms for ev in logs.get("qa-elf", [])]
    if app_live is None and qa_events:
        app_live = min(qa_events)
    if app_live is None and merge_at is not None and meta and meta.app_url:
        app_live = min(end_ms, merge_at + 2000)
    return {
        "plan_ready": plan_ready,
        "spawn_start": spawn_start,
        "first_work": first_work,
        "merge": merge_at,
        "app_live": app_live,
    }


_REPLAY_INDEX_KEY = "__elves_replay_index"


def _sequence_signature(values: Any) -> tuple[int, int, int | None, int | None]:
    """Cheap identity/shape signature for replay input lists (they are immutable during normal playback)."""
    if not isinstance(values, list):
        return (id(values), 0, None, None)
    return (id(values), len(values), id(values[0]) if values else None, id(values[-1]) if values else None)


def _replay_fingerprint(data: dict[str, Any]) -> tuple[Any, ...]:
    """Invalidate the replay index when a caller replaces or extends any input collection."""
    # Do not use ``or []``/``or {}`` here: those allocate a fresh empty container and make every fingerprint differ.
    logs = data.get("logs")
    log_signature = (
        tuple(
            (str(agent), _sequence_signature(events))
            for agent, events in sorted(logs.items(), key=lambda item: str(item[0]))
        )
        if isinstance(logs, dict)
        else ()
    )
    return (
        id(data.get("meta")),
        id(data.get("plan")),
        id(data.get("result")),
        _sequence_signature(data.get("board")),
        _sequence_signature(data.get("chat")),
        id(logs),
        log_signature,
    )


class _ReplayIndex:
    """Sorted event indexes and frame-invariant replay facts, built once per immutable loaded job."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.fingerprint = _replay_fingerprint(data)
        self.bounds = replay_time_bounds(data)
        self.milestones = _milestone_ms(data, *self.bounds)

        self.chat = sorted(list(data.get("chat") or []), key=lambda msg: (msg.ts_ms, msg.agent))
        self.chat_ts = [msg.ts_ms for msg in self.chat]

        self.chat_agents = {terminal_safe(msg.agent) for msg in self.chat}
        self.qa_ts: list[int] = []
        self.qa_latest_report: list[QAStatus | None] = []
        latest_report: QAStatus | None = None
        for msg in self.chat:
            if terminal_safe(msg.agent) != "qa-elf":
                continue
            self.qa_ts.append(msg.ts_ms)
            parsed = parse_qa_message(terminal_safe(msg.message))
            if parsed is not None:
                latest_report = parsed
            self.qa_latest_report.append(latest_report)

        self.logs: dict[str, list[LogEvent]] = {}
        self.log_end_ts: dict[str, list[int]] = {}
        self.active_points: dict[str, list[int]] = {}
        self.active_orders: dict[str, list[int | None]] = {}
        self.board_updates: dict[str, list[tuple[int, str | None, str | None]]] = {}
        self.board_update_ts: dict[str, list[int]] = {}
        for agent, raw_events in (data.get("logs") or {}).items():
            events = sorted(list(raw_events or []), key=lambda ev: ev.ts_ms)
            self.logs[agent] = events
            end_ts: list[int] = []
            intervals: list[tuple[int, int, int]] = []
            updates: list[tuple[int, str | None, str | None]] = []
            update_ts: list[int] = []
            last_status: str | None = None
            last_summary: str | None = None
            for order, ev in enumerate(events):
                end_ts.append(ev.ts_ms)
                if ev.tool == "board_update":
                    args = ev.args if isinstance(ev.args, dict) else {}
                    raw_status = args.get("status")
                    raw_summary = args.get("summary")
                    if raw_status:
                        last_status = str(raw_status)
                    if raw_summary:
                        last_summary = str(raw_summary)
                    updates.append((ev.ts_ms, last_status, last_summary))
                    update_ts.append(ev.ts_ms)
                start = ev.ts_ms - max(0, ev.duration_ms)
                if start < ev.ts_ms:
                    intervals.append((start, ev.ts_ms, order))
            self.log_end_ts[agent] = end_ts
            self.board_updates[agent] = updates
            self.board_update_ts[agent] = update_ts
            self.active_points[agent], self.active_orders[agent] = self._active_timeline(intervals)

    @staticmethod
    def _active_timeline(intervals: list[tuple[int, int, int]]) -> tuple[list[int], list[int | None]]:
        """Sweep tool-call intervals once so an in-flight lookup is a binary search per frame.

        Each tuple is ``(start_ms, end_ms, order)`` with ``order`` positions in end-time order. When intervals
        overlap, the sweep keeps the one the old reverse scan chose: greatest end time, then greatest order.
        """
        if not intervals:
            return [], []
        intervals = sorted(intervals, key=lambda item: item[0])
        points = sorted({start for start, _, _ in intervals} | {end for _, end, _ in intervals})
        heap: list[tuple[int, int, int]] = []
        active: list[int | None] = []
        cursor = 0
        for point in points:
            while cursor < len(intervals) and intervals[cursor][0] <= point:
                _, end, order = intervals[cursor]
                heapq.heappush(heap, (-end, -order, order))
                cursor += 1
            while heap and -heap[0][0] <= point:
                heapq.heappop(heap)
            active.append(heap[0][2] if heap else None)
        return points, active

    def active_event_index(self, agent: str, at_ms: int) -> int | None:
        points = self.active_points.get(agent) or []
        position = bisect_right(points, at_ms) - 1
        if position < 0:
            return None
        return self.active_orders[agent][position]

    def board_update_at(self, agent: str, at_ms: int) -> tuple[int, str | None, str | None] | None:
        timestamps = self.board_update_ts.get(agent) or []
        position = bisect_right(timestamps, at_ms) - 1
        if position < 0:
            return None
        return self.board_updates[agent][position]

    def qa_state_at(self, at_ms: int) -> tuple[QAStatus | None, int]:
        position = bisect_right(self.qa_ts, at_ms) - 1
        if position < 0:
            return None, 0
        return self.qa_latest_report[position], self.qa_ts[position]


def _replay_index(data: dict[str, Any]) -> _ReplayIndex:
    fingerprint = _replay_fingerprint(data)
    cached = data.get(_REPLAY_INDEX_KEY)
    if isinstance(cached, _ReplayIndex) and cached.fingerprint == fingerprint:
        return cached
    index = _ReplayIndex(data)
    data[_REPLAY_INDEX_KEY] = index
    return index


_WALK_STATES = {"working": "running", "done": "completed", "failed": "failed", "blocked": "blocked"}


def _walk_elf_tasks(plan: WorkshopPlan | None, index: Any, at_ms: int) -> tuple[dict[str, str], dict[str, Any]]:
    """Task states at ``at_ms`` from each elf's own board updates, and the task each elf is on.

    The board keeps one row per elf, its latest, so a finished first task would vanish when the elf starts its next.
    An elf works through its tasks in plan order, posting ``working`` with the task's title when it starts one and
    ``done`` when it is finished; a task stays completed once its ``done`` is seen.
    """
    states: dict[str, str] = {}
    current: dict[str, Any] = {}
    if plan is None:
        return states, current
    by_agent: dict[str, list[Any]] = {}
    for task in plan.tasks:
        by_agent.setdefault(task.agent, []).append(task)
    for agent, tasks in by_agent.items():
        seen = bisect_right(index.board_update_ts.get(agent) or [], at_ms)
        position = 0
        for _ts, status, summary in (index.board_updates.get(agent) or [])[:seen]:
            state = _WALK_STATES.get(status or "")
            if state is None:
                continue
            if state == "running":
                open_tasks = [i for i, task in enumerate(tasks) if states.get(task.id) != "completed"]
                titled = [i for i in open_tasks if tasks[i].title == summary]
                if titled:
                    position = titled[0]
                elif states.get(tasks[position].id) == "completed" and open_tasks:
                    position = open_tasks[0]
            if states.get(tasks[position].id) != "completed":
                states[tasks[position].id] = state
        if seen:
            current[agent] = tasks[position]
    return states, current


def snapshot_at(
    data: dict[str, Any],
    at_ms: int,
    *,
    speed: float | None = None,
    banner: str | None = None,
    _chat_tail: int | None = None,
) -> dict[str, Any]:
    """Reconstruct the watch snapshot as of epoch millisecond ``at_ms``."""
    index = _replay_index(data)
    start_ms, end_ms = index.bounds
    clamped = max(start_ms, min(at_ms, end_ms)) if end_ms >= start_ms else at_ms
    at_end = clamped >= end_ms
    ms_info = index.milestones
    orig_meta: JobMetadata | None = data.get("meta")
    orig_plan: WorkshopPlan | None = data.get("plan")
    orig_board: dict[str, BoardEntry] = {entry.agent: entry for entry in (data.get("board") or [])}
    orig_chat: list[ChatMessage] = index.chat
    orig_logs: dict[str, list[LogEvent]] = index.logs

    plan_ready_ms = ms_info["plan_ready"]
    plan_visible = orig_plan is not None and (plan_ready_ms is None or clamped >= plan_ready_ms or at_end)
    visible_plan = orig_plan if plan_visible else None

    visible_chat_count = bisect_right(index.chat_ts, clamped)
    first_chat = max(0, visible_chat_count - _chat_tail) if _chat_tail is not None else 0
    visible_chat = orig_chat[first_chat:visible_chat_count]

    visible_logs: dict[str, list[LogEvent]] = {}
    in_flight: dict[str, LogEvent] = {}
    tool_counts: dict[str, int] = {}
    for agent, events in orig_logs.items():
        finished_count = bisect_right(index.log_end_ts[agent], clamped)
        if finished_count:
            visible_logs[agent] = [events[finished_count - 1]]
            tool_counts[agent] = finished_count
        elif events:
            tool_counts[agent] = 0
        active_order = index.active_event_index(agent, clamped)
        if active_order is not None:
            in_flight[agent] = events[active_order]

    # Reconstruct board chronologically
    board_map: dict[str, BoardEntry] = {}
    if orig_meta is not None:
        santa_brain = (
            (orig_meta.team.get("santa") if orig_meta.team else None)
            or (orig_board["santa"].brain if "santa" in orig_board else None)
            or "claude"
        )
        santa_elapsed = max(0, int((clamped - start_ms) / 1000))
        if visible_plan is None:
            board_map["santa"] = BoardEntry(
                agent="santa",
                status="planning",
                summary=f"planning... {santa_elapsed}s elapsed",
                updated_ms=clamped,
                brain=santa_brain,
            )
        else:
            integrating = bool(ms_info["merge"] and clamped >= ms_info["merge"] and not at_end)
            board_map["santa"] = BoardEntry(
                agent="santa",
                status="working" if not at_end else orig_board.get("santa", BoardEntry(agent="santa", status="done")).status,
                # The orchestrator's own words once the plan is written; dated when the phase began, like live.
                summary="integrating" if integrating else "waiting for the elves",
                updated_ms=(ms_info["merge"] if integrating else plan_ready_ms) or clamped,
                brain=santa_brain,
            )
            for task in visible_plan.tasks:
                if task.agent not in board_map:
                    brain = orig_meta.team.get(task.agent) if orig_meta else None
                    board_map[task.agent] = BoardEntry(
                        agent=task.agent,
                        status="queued",
                        summary=task.title,
                        updated_ms=plan_ready_ms or clamped,
                        task_id=task.id,
                        title=task.title,
                        brain=brain,
                    )

    walked_states, current_task = _walk_elf_tasks(visible_plan, index, clamped)
    for agent in orig_logs:
        update = index.board_update_at(agent, clamped)
        if update is None:
            continue
        updated_ms, explicit_status, explicit_summary = update
        prev = board_map.get(agent)
        task = current_task.get(agent)
        board_map[agent] = BoardEntry(
            agent=agent,
            status=explicit_status or (prev.status if prev else "working"),
            summary=explicit_summary or (prev.summary if prev else ""),
            updated_ms=updated_ms,
            task_id=task.id if task else (prev.task_id if prev else None),
            title=task.title if task else (prev.title if prev else None),
            brain=orig_meta.team.get(agent) if orig_meta else (prev.brain if prev else None),
        )

    # An agent that logs but never writes the board (the QA elf) is done once the recorded job ended done.
    finished = at_end and orig_meta is not None and orig_meta.status == "done"
    for agent in set(visible_logs) | set(in_flight):
        if agent not in board_map:
            board_map[agent] = BoardEntry(
                agent=agent,
                status="done" if finished else "working",
                summary="",
                updated_ms=clamped,
                brain=orig_meta.team.get(agent) if orig_meta else None,
            )
        elif agent not in {"santa"} and board_map[agent].status in {"queued", "pending"}:
            board_map[agent] = board_map[agent].model_copy(update={"status": "working", "updated_ms": clamped})

    if at_end:
        for agent, entry in orig_board.items():
            board_map[agent] = entry
    else:
        for agent, entry in orig_board.items():
            if entry.updated_ms > 0 and clamped >= entry.updated_ms:
                board_map[agent] = entry

    # Brain labels are display metadata the live board never recorded on every row: Santa writes his
    # own entries without one, so a rebuild or an overlay of the recorded rows would otherwise drop
    # the tag the replay showed him with from the start. Fill the gaps from the team table (which the
    # view layer falls back to as well) and, for Santa, from the same fallback the seeding used.
    if orig_meta is not None:
        for agent, entry in list(board_map.items()):
            if entry.brain is not None:
                continue
            fallback = (orig_meta.team.get(agent) if orig_meta.team else None) or (santa_brain if agent == "santa" else None)
            if fallback:
                board_map[agent] = entry.model_copy(update={"brain": fallback})

    reconstructed_board = sorted(board_map.values(), key=lambda entry: entry.agent)

    # Reconstruct meta state at `clamped`
    visible_meta: JobMetadata | None = None
    if orig_meta is not None:
        if at_end:
            status = orig_meta.status
        elif ms_info["app_live"] is not None and clamped >= ms_info["app_live"]:
            status = "showtime"
        elif ms_info["merge"] is not None and clamped >= ms_info["merge"]:
            status = "integrating"
        elif ms_info["first_work"] is not None and clamped >= ms_info["first_work"]:
            status = "working"
        elif ms_info["spawn_start"] is not None and clamped >= ms_info["spawn_start"]:
            status = "spawning"
        elif plan_visible:
            status = "spawning"
        else:
            status = "planning" if any(u.agent == "santa" and u.started_ms <= clamped for u in orig_meta.sandboxes) else "starting"

        sandboxes = [
            usage.model_copy(
                update={
                    "ended_ms": usage.ended_ms if (usage.ended_ms is not None and usage.ended_ms <= clamped) else None,
                    "keep_alive_seconds": usage.keep_alive_seconds if at_end else 0,
                }
            )
            for usage in orig_meta.sandboxes
            if usage.started_ms <= clamped
        ]
        merge_passed = ms_info["merge"] is not None and clamped >= ms_info["merge"]
        app_visible = at_end or (ms_info["app_live"] is not None and clamped >= ms_info["app_live"])
        if at_end and orig_meta.task_states:
            task_states = dict(orig_meta.task_states)
        else:
            task_states = task_states_from_board(reconstructed_board)
            for task_id, state in walked_states.items():
                if task_states.get(task_id) != "completed":
                    task_states[task_id] = state
        visible_meta = orig_meta.model_copy(
            update={
                "status": status,
                "duration_seconds": round(max(0.0, (clamped - start_ms) / 1000.0), 1),
                "sandboxes": sandboxes,
                "tests_passed": orig_meta.tests_passed if (at_end or merge_passed) else None,
                "app_url": orig_meta.app_url if app_visible else None,
                "report_url": orig_meta.report_url if at_end else None,
                "task_states": task_states,
                "wave": orig_meta.wave if at_end else 0,
            }
        )

    if banner is None:
        speed_label = f"{speed:g}x speed · " if speed is not None else ""
        elapsed_txt = format_elapsed(max(0.0, (clamped - start_ms) / 1000.0))
        total_txt = format_elapsed(max(0.0, (end_ms - start_ms) / 1000.0))
        banner_text = f"Replay ({speed_label}+{elapsed_txt} / {total_txt})"
    else:
        banner_text = banner

    return {
        "job_id": data["job_id"],
        "meta": visible_meta,
        "task": data.get("task") or "",
        "plan": visible_plan,
        "board": reconstructed_board,
        "chat": visible_chat,
        "chat_total": visible_chat_count,
        "chat_agents": index.chat_agents,
        "logs": visible_logs,
        "in_flight": in_flight,
        "tool_counts": tool_counts,
        "result": data.get("result") if at_end else None,
        "now_ms": clamped,
        "replay_banner": banner_text,
        "qa_state": index.qa_state_at(clamped),
    }


def replay_job(
    disk: Any,
    job_id: str,
    *,
    speed: float = 20.0,
    interval: float = 0.1,
    console: Console | None = None,
    tz: tzinfo | None = None,
    max_frames: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    transient: bool = False,
    footer: str | None = None,
) -> dict[str, Any]:
    """Play back a finished job chronologically from recorded shared-disk timestamps.

    ``transient=True`` clears the height-capped animated frame when playback ends (or is interrupted), so the caller
    can print the final frame in full instead. ``footer`` replaces the frames' last line (what Ctrl+C does).
    """
    if not math.isfinite(speed) or speed <= 0:
        raise ValueError("speed must be positive and finite")
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("interval must be positive and finite")

    data = load_replay_data(disk, job_id)
    start_ms, end_ms = _replay_index(data).bounds
    console = console or Console()
    step_ms = max(1, int(interval * 1000 * speed))

    if end_ms <= start_ms:
        times = [end_ms]
    else:
        n_steps = (end_ms - start_ms - 1) // step_ms + 2
        if max_frames is not None and max_frames > 0 and n_steps > max_frames:
            if max_frames == 1:
                times = [end_ms]
            else:
                stride = (end_ms - start_ms) / (max_frames - 1)
                times = [min(end_ms, int(round(start_ms + i * stride))) for i in range(max_frames - 1)] + [end_ms]
        else:
            times = [*range(start_ms, end_ms, step_ms), end_ms]

    # Rendering needs only the small visible chat tail plus its total count/QA state. Intermediate frames therefore
    # avoid copying a long history that no widget can display; the final returned snapshot remains complete.
    first = snapshot_at(data, times[0], speed=speed, _chat_tail=None if len(times) == 1 else 12)
    last_snapshot = first
    height = console.size.height or None
    with Live(
        render_watch_view(first, height=height, live=True, tz=tz, footer=footer),
        console=console,
        refresh_per_second=10,
        transient=transient,
    ) as live:
        for position, cursor in enumerate(times[1:], start=1):
            sleep_fn(interval)
            last_snapshot = snapshot_at(data, cursor, speed=speed, _chat_tail=None if position == len(times) - 1 else 12)
            live.update(render_watch_view(last_snapshot, height=height, live=True, tz=tz, footer=footer))
    return last_snapshot

