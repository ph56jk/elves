"""``elves watch``: a live terminal view of a job, built only from object-API reads of the workshop disk."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .cost import describe_cost, estimate_cost
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent
from .term import terminal_safe, terminal_safe_data
from .watch_format import (
    describe_activity,
    format_elapsed,
    highlight_mentions,
    progress_ratio,
    status_counts,
)
from .workshop import read_board, read_chat, read_job_meta, read_latest_logs, read_task

TERMINAL_STATUSES = {"done", "failed", "cancelled"}
_PALETTE = ["bright_cyan", "bright_green", "bright_yellow", "bright_magenta", "bright_blue", "orange1"]
_STATUS_STYLE = {
    "queued": "dim",
    "working": "yellow",
    "done": "bold green",
    "failed": "bold red",
    "planning": "cyan",
    "blocked": "red",
}


def fetch_watch_snapshot(disk: Any, job_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "meta": read_job_meta(disk, job_id),
        "task": read_task(disk, job_id).replace("# Task", "").strip(),
        "board": read_board(disk, job_id),
        "chat": read_chat(disk, job_id),
        "logs": read_latest_logs(disk, job_id),
    }


def agent_style(agent: str, agents: list[str]) -> str:
    if agent == "santa":
        return "bold red"
    ordered = sorted(a for a in set(agents) if a != "santa")
    return _PALETTE[ordered.index(agent) % len(_PALETTE)] if agent in ordered else "white"


def _latest_tool(events: list[LogEvent] | None) -> str:
    if not events:
        return "-"
    ev = events[-1]
    arg = ""
    for key in ("command", "path", "message", "pattern", "status"):
        if key in ev.args:
            arg = str(ev.args[key]).replace("\n", " ")[:38]
            break
    mark = "" if ev.ok else " (failed)"
    return f"{ev.tool}({arg}) {ev.duration_ms}ms{mark}"


def _latest_activity(agent: str, events: list[LogEvent] | None) -> str:
    if not events:
        return "-"
    ev = events[-1]
    if ev.tool == "bash":
        return _latest_tool(events)
    activity = describe_activity(agent, ev)
    mark = "" if ev.ok else " (failed)"
    return f"{activity} · {ev.duration_ms}ms{mark}"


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
    }


def render_watch_view(snapshot: dict[str, Any], chat_lines: int = 12) -> Group:
    snapshot = terminal_safe_snapshot(snapshot)
    meta: JobMetadata | None = snapshot.get("meta")
    board: list[BoardEntry] = snapshot.get("board", [])
    chat: list[ChatMessage] = snapshot.get("chat", [])
    logs: dict[str, list[LogEvent]] = snapshot.get("logs", {})
    agents = sorted({b.agent for b in board} | {m.agent for m in chat} | set(logs))
    style_for = lambda a: agent_style(a, agents)  # noqa: E731

    header = Text()
    header.append(f"Job {snapshot['job_id']}\n", style="bold")
    header.append(f"Task:   {snapshot.get('task') or (meta.task if meta else '?')}\n")
    status = meta.status if meta else "unknown"
    header.append("Status: ")
    header.append(status, style=_STATUS_STYLE.get(status, "white"))
    if meta:
        header.append(f"   mode={meta.mode}  elves={meta.elves_count}")
        if meta.duration_seconds is not None:
            header.append(f"   elapsed={format_elapsed(meta.duration_seconds)}")
        if meta.tests_passed is not None:
            header.append("   tests=" + ("pass" if meta.tests_passed else "FAIL"))
    if board:
        done = sum(1 for entry in board if entry.status == "done")
        progress = f"{done}/{len(board)} done ({progress_ratio(board):.0%})"
        header.append(f"\nBoard:  {status_counts(board)}   progress {progress}")
    if meta and meta.sandboxes:
        cost = estimate_cost(meta.sandboxes, now_ms=snapshot.get("now_ms"))
        header.append(f"\nCost:   {describe_cost(cost)} (Archil compute only)")
    if meta and meta.app_url:
        header.append(f"\nApp:    {meta.app_url}", style="bold green")
    if meta and meta.contained_brains:
        header.append(f"\nContained mode: {', '.join(meta.contained_brains)}", style="yellow dim")
    if meta and meta.dashboard_url:
        header.append(f"\nLive:   {meta.dashboard_url}", style="cyan")

    sandbox_by_agent = {u.agent: u for u in meta.sandboxes} if meta and meta.sandboxes else {}

    table = Table(expand=True, title="Board", title_justify="left")
    table.add_column("Agent", no_wrap=True)
    table.add_column("Sandbox", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Summary", ratio=2, overflow="ellipsis")
    table.add_column("Latest tool call", ratio=3, overflow="ellipsis")
    for entry in board:
        agent_label = Text(entry.agent, style=style_for(entry.agent))
        brain = entry.brain or (meta.team.get(entry.agent) if meta else None)
        if brain:
            agent_label.append(f" [{brain}]", style="dim")
        usage = sandbox_by_agent.get(entry.agent)
        if usage and usage.sandbox_id:
            state = "live" if usage.ended_ms is None else "done"
            sandbox_cell = f"{usage.sandbox_id[:12]} ({state})"
        else:
            sandbox_cell = "-"
        table.add_row(
            agent_label,
            Text(sandbox_cell, style="dim"),
            Text(entry.status, style=_STATUS_STYLE.get(entry.status, "white")),
            Text(entry.summary),  # agent-written text: never parse it as Rich markup
            Text(_latest_activity(entry.agent, logs.get(entry.agent))),
        )
    if not board:
        table.add_row("-", "-", "-", "no board entries yet", "-")

    feed = Text()
    for msg in chat[-chat_lines:]:
        stamp = datetime.fromtimestamp(msg.ts_ms / 1000).strftime("%H:%M:%S")
        feed.append(f"{stamp} ", style="dim")
        feed.append(f"{msg.agent}: ", style=style_for(msg.agent))
        feed.append_text(highlight_mentions(msg.message, style_for))
        feed.append("\n")
    if not chat:
        feed.append("no messages yet", style="dim")

    return Group(Panel(header, title="Elves workshop"), table, Panel(feed, title="Chat", title_align="left"))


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
    snapshot = fetch_watch_snapshot(disk, job_id)
    if once:
        console.print(render_watch_view(snapshot))
        return snapshot
    started = time.monotonic()
    with Live(render_watch_view(snapshot), console=console, refresh_per_second=4, transient=False) as live:
        while True:
            time.sleep(interval)
            try:
                snapshot = fetch_watch_snapshot(disk, job_id)
            except Exception:  # one failed read (network blip, half-written object) keeps the last frame
                pass
            else:
                live.update(render_watch_view(snapshot))
            meta = snapshot.get("meta")
            if until_done and meta and meta.status in TERMINAL_STATUSES:
                break
            if max_seconds is not None and time.monotonic() - started > max_seconds:
                break
    return snapshot
