"""``elves watch``: a live terminal view of a job, built only from object-API reads of the workshop disk.

The view adapts to the terminal: below ``WIDE_MIN_WIDTH`` columns every agent gets one compact row (agent and
brain, sandbox, status, what it is doing now); wider terminals add the task, the agent's own board summary, the
latest tool call, its age and a call count. When a height is given (the live view passes the terminal height),
rows of idle agents fold into one summary row and the chat shrinks, so 19 elves still fit on one screen.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, tzinfo
from typing import Any

from rich import box
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.live import Live
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .cost import describe_cost, estimate_cost
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, WorkshopPlan
from .report_visuals import safe_time_hms
from .term import terminal_safe, terminal_safe_data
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
    Glyphs,
    QAStatus,
    agent_color,
    dag_levels,
    dag_strip,
    format_age,
    format_duration_ms,
    format_elapsed,
    highlight_mentions,
    phase_index,
    progress_ratio,
    qa_status,
    short_sandbox_id,
    sort_agents,
    status_counts,
    status_style,
    task_state_counts,
    task_states_from_board,
    tool_call_text,
)
from .workshop import job_prefix, read_board, read_job_meta, read_plan, read_result, read_task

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
    return {
        **snapshot,
        "job_id": terminal_safe(snapshot.get("job_id", "")),
        "task": terminal_safe(snapshot.get("task") or ""),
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
        keys: list[tuple[int, str]] = []
        for obj in listing.objects:
            match = re.match(r"^(\d+)-.+\.json$", obj.key.rsplit("/", 1)[-1])
            if match:
                keys.append((int(match.group(1)), obj.key))
        for _, key in keys:
            if key not in self._chat:
                try:
                    self._chat[key] = ChatMessage.model_validate(json.loads(self.disk.get_object(key)))
                except Exception:
                    self._chat[key] = None  # half-written or foreign object: skip it, as read_chat does
        return [msg for _, key in sorted(keys) if (msg := self._chat.get(key)) is not None]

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
                    raw = self.disk.get_object(obj.key).decode("utf-8", "replace")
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
            self._task = read_task(self.disk, self.job_id).replace("# Task", "").strip()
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
) -> WatchView:
    """The watch frame for ``snapshot``. ``height`` (terminal rows) makes it fold rows to fit one screen."""
    return WatchView(terminal_safe_snapshot(snapshot), chat_lines=chat_lines, height=height, live=live, tz=tz)


class _Row:
    def __init__(self, agent: str, entry: BoardEntry | None) -> None:
        self.agent = agent
        self.entry = entry
        self.status = entry.status if entry else "-"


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
    ) -> None:
        self.snapshot = snapshot
        self.chat_lines = max(1, int(chat_lines))
        self.height = height
        self.live = live
        self.tz = tz
        self.meta: JobMetadata | None = snapshot.get("meta")
        self.board: list[BoardEntry] = list(snapshot.get("board") or [])
        self.chat: list[ChatMessage] = list(snapshot.get("chat") or [])
        self.logs: dict[str, list[LogEvent]] = dict(snapshot.get("logs") or {})
        self.in_flight: dict[str, LogEvent] = dict(snapshot.get("in_flight") or {})
        self.tool_counts: dict[str, int] = dict(snapshot.get("tool_counts") or {})
        self.plan: WorkshopPlan | None = snapshot.get("plan")
        self.result: dict[str, Any] | None = snapshot.get("result")
        self.now_ms: int | None = snapshot.get("now_ms")
        self.agents = sort_agents(
            {entry.agent for entry in self.board} | {msg.agent for msg in self.chat} | set(self.logs)
        )

    # -- helpers ------------------------------------------------------------------------------------------------

    def color(self, agent: str) -> str:
        return agent_color(agent, self.agents)

    def _age(self, ts_ms: int) -> str | None:
        if self.now_ms is None or ts_ms <= 0:
            return None
        return format_age(self.now_ms - ts_ms)

    def _brain(self, agent: str, entry: BoardEntry | None) -> str | None:
        return (entry.brain if entry else None) or (self.meta.team.get(agent) if self.meta else None)

    def _rows(self) -> list[_Row]:
        by_agent = {entry.agent: entry for entry in self.board}
        agents = sort_agents(set(by_agent) | {agent for agent in self.logs if agent not in by_agent})
        return [_Row(agent, by_agent.get(agent)) for agent in agents]

    # -- header -------------------------------------------------------------------------------------------------

    def _header(self, glyphs: Glyphs, width: int) -> Group:
        meta = self.meta
        grid = Table.grid(padding=0, expand=True)
        grid.add_column(width=_LABEL_WIDTH, no_wrap=True, style=LABEL_STYLE)
        grid.add_column(ratio=1)

        task = _task_headline(self.snapshot.get("task") or (meta.task if meta else "")) or "?"
        grid.add_row("Task:   ", Text(task, no_wrap=True, overflow="ellipsis"))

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

        qa = qa_status(
            self.chat,
            self.logs,
            job_status=status,
            qa_rounds=(self.result or {}).get("qa_rounds") if self.result is not None else None,
        )
        if qa is not None:
            grid.add_row("QA:     ", self._qa_text(qa, glyphs))

        if meta and meta.sandboxes:
            cost = describe_cost(estimate_cost(meta.sandboxes, now_ms=self.now_ms))
            suffix = " (Archil compute only)"
            fits = _LABEL_WIDTH + len(cost) + len(suffix) <= width
            grid.add_row("Cost:   ", Text(cost + (suffix if fits else ""), style=""))
        for label, url, style in (
            ("App:    ", meta.app_url if meta else None, OK_STYLE),
            ("Live:   ", meta.dashboard_url if meta else None, LINK_STYLE),
            ("Report: ", meta.report_url if meta else None, LINK_STYLE),
        ):
            if url:
                link = f" link {url}" if url.startswith(("https://", "http://")) else ""
                grid.add_row(label, Text(url, style=style + link, overflow="fold"))  # whole URL, never cut

        title = Text("Elves workshop", style="bold")
        title.append(f" {glyphs.arrow} Job {self.snapshot['job_id']}", style="bold")
        parts: list[Any] = [Rule(title, align="left", style=MUTED_STYLE), grid]
        if meta and meta.contained_brains:
            parts.append(
                Text(
                    f"Contained mode: {', '.join(meta.contained_brains)} (host files checked after each run)",
                    style=WARN_STYLE,
                )
            )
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
        if usage is None:
            return Text("-", style=MUTED_STYLE)
        short = short_sandbox_id(usage.sandbox_id)
        if glyphs.ellipsis != "…":
            short = short.replace("…", "~")
        live = usage.ended_ms is None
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
            text = Text(tool_call_text(started), style=active)
            text.append(" (running)", style=active)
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

    def _row_status(self, agent: str) -> str:
        return next((entry.status for entry in self.board if entry.agent == agent), "")

    def _now_cells(self, row: _Row, glyphs: Glyphs) -> tuple[Text, Text]:
        """Narrow layout: what a working agent is doing now, otherwise its own board summary; and how long ago."""
        entry = row.entry
        if row.status in ACTIVE_STATUSES or entry is None or not entry.summary:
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
            counts: dict[str, int] = {}
            for row in hidden:
                counts[row.status] = counts.get(row.status, 0) + 1
            names = ", ".join(row.agent for row in hidden[:6]) + (f", {glyphs.ellipsis}" if len(hidden) > 6 else "")
            detail = " · ".join(f"{count} {status}" for status, count in counts.items())
            cells = [Text("") for _ in table.columns]
            cells[0] = Text(f"+{len(hidden)} more", style=MUTED_STYLE)
            cells[message_column] = Text(f"{detail}: {names} (taller terminal: every row)", style=MUTED_STYLE)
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
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f"{stamp} ", style=MUTED_STYLE)
            line.append(f"{msg.agent}: ", style=self.color(msg.agent))
            line.append_text(highlight_mentions(" | ".join(part for part in msg.message.splitlines() if part.strip()), self.color))
            feed.append(line)
        if not self.chat:
            feed.append(Text("no messages yet", style=MUTED_STYLE))
        hidden = len(self.chat) - lines
        title = "Chat" if hidden <= 0 else f"Chat (latest {lines} of {len(self.chat)})"
        return Group(Rule(Text(title, style="bold"), align="left", style=MUTED_STYLE), *feed)

    # -- layout -------------------------------------------------------------------------------------------------

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        glyphs = ASCII_GLYPHS if options.ascii_only else UNICODE_GLYPHS
        wide = options.max_width >= WIDE_MIN_WIDTH
        header = self._header(glyphs, options.max_width)
        footer = (
            Text(
                "Ctrl+C stops watching; the job keeps running (watch only reads the shared disk)",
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


def _fold_rows(rows: list[_Row], keep: int) -> tuple[list[_Row], list[_Row]]:
    """Keep Santa and the busiest agents (in their usual order); fold the rest into one summary row."""
    priority = {"failed": 0, "blocked": 1, "working": 2, "planning": 2, "queued": 4, "done": 5}

    def rank(item: tuple[int, _Row]) -> tuple[int, int]:
        index, row = item
        return (-1 if row.agent == "santa" else priority.get(row.status, 3), index)

    chosen = {index for index, _ in sorted(enumerate(rows), key=rank)[: max(0, keep)]}
    shown = [row for index, row in enumerate(rows) if index in chosen]
    hidden = [row for index, row in enumerate(rows) if index not in chosen]
    return shown, hidden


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

