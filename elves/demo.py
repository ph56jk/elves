"""``elves demo``: replay a recorded real run on a laptop with no Archil key, no sandbox and no LLM call.

The demo reads a job snapshot (see :mod:`elves.snapshot`) through :class:`~elves.snapshot.SnapshotDisk` and runs the
same read-only code paths a real job uses afterwards: the shared-disk layout (``elves disk``), the chronological
dashboard replay (``elves watch --replay``), claim receipts (``elves receipts``), the HTML report (``elves report``)
and, on request, the hardened git-bundle import (``elves pull``). Nothing it shows is computed for the demo: every
number comes from the recorded objects.
"""

from __future__ import annotations

import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .snapshot import JobSnapshot
from .term import safe_text

TARGET_REPLAY_SECONDS = 30.0
MIN_SPEED = 1.0
MAX_SPEED = 600.0


@dataclass
class DemoResult:
    job_id: str
    report_path: Path | None
    receipts_line: str
    speed: float | None
    opened: bool = False
    pulled_to: Path | None = None


_NOTES = {
    "task.md": "the task",
    "plan.json": "Santa's plan: contract, owners, dependency DAG",
    "meta.json": "team, sandboxes, timings, status",
    "board/": "one status object per agent",
    "chat/": "one object per message (a single atomic put each)",
    "logs/": "every MCP tool call, appended per agent",
    "export/": "git bundle with every branch the elves pushed",
    "result/": "summary, reports, live dashboard (served on port 8080)",
}


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _count(n: int) -> str:
    return f"{n} object{'' if n == 1 else 's'}"


def compact_disk_tree(disk: Any, job_id: str, *, max_items: int = 3, ascii_only: bool = False) -> str:
    """The job's shared-disk layout (like ``elves disk``) with long folders folded and what each part is for."""
    from .workshop import job_prefix

    prefix = f"{job_prefix(job_id)}/"
    objects = list(getattr(disk.list_objects(prefix, recursive=True), "objects", None) or [])
    if not objects:
        raise FileNotFoundError(f"No objects found for job {job_id} ({prefix}).")
    top: list[tuple[str, int]] = []
    folders: dict[str, list[tuple[str, int]]] = {}
    total = 0
    for obj in objects:
        rel = str(obj.key)[len(prefix) :]
        size = int(getattr(obj, "size", 0) or 0)
        total += size
        if "/" in rel:
            folder, rest = rel.split("/", 1)
            folders.setdefault(folder, []).append((rest, size))
        else:
            top.append((rel, size))
    entries: list[tuple[str, int, list[tuple[str, int]] | None]] = [(name, size, None) for name, size in sorted(top)]
    entries += [(f"{folder}/", sum(s for _, s in items), sorted(items)) for folder, items in sorted(folders.items())]
    # Windows pipes and legacy consoles are often cp1252, which has no box-drawing characters.
    mid, end, pipe, more, dot = ("|-- ", "`-- ", "|   ", "...", "-") if ascii_only else ("├── ", "└── ", "│   ", "…", "·")
    lines = [f"{prefix} ({_count(len(objects))}, {_size(total)})"]
    for index, (name, size, items) in enumerate(entries):
        last = index == len(entries) - 1
        branch, indent = (end, "    ") if last else (mid, pipe)
        note = f"  {dot} {_NOTES[name]}" if name in _NOTES else ""
        if items is None:
            lines.append(f"{branch}{name} ({_size(size)}){note}")
            continue
        lines.append(f"{branch}{name} ({_count(len(items))}, {_size(size)}){note}")
        shown = items if len(items) <= max_items + 1 else items[:max_items]
        for sub_index, (sub, sub_size) in enumerate(shown):
            sub_last = sub_index == len(shown) - 1 and len(shown) == len(items)
            lines.append(f"{indent}{end if sub_last else mid}{sub} ({_size(sub_size)})")
        if len(shown) < len(items):
            lines.append(f"{indent}{end}{more} {len(items) - len(shown)} more")
    return "\n".join(lines)


def auto_speed(duration_seconds: float, target_seconds: float = TARGET_REPLAY_SECONDS) -> float:
    """A replay speed that plays ``duration_seconds`` of recorded time in about ``target_seconds``."""
    if duration_seconds <= 0 or target_seconds <= 0:
        return MIN_SPEED
    return round(min(MAX_SPEED, max(MIN_SPEED, duration_seconds / target_seconds)), 1)


def _team_line(meta: Any) -> str:
    team = dict(getattr(meta, "team", None) or {})
    if not team:
        return "-"
    brains: dict[str, int] = {}
    for agent, brain in team.items():
        if agent != "santa":
            brains[str(brain)] = brains.get(str(brain), 0) + 1
    return ", ".join(f"{brain} x{count}" for brain, count in sorted(brains.items())) or "-"


def _header(snapshot: JobSnapshot, meta: Any, source_label: str, sep: str = " · ") -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column(overflow="fold")  # wrap long paths: an ellipsis is not printable on every console
    # Everything below comes from the snapshot file or from agent-written objects: print it literally (no markup,
    # no control sequences).
    task = (getattr(meta, "task", "") or "").strip().splitlines()
    table.add_row("Job", safe_text(snapshot.job_id))
    if task:
        table.add_row("Task", safe_text(task[0][:100]))
    if meta is not None:
        table.add_row("Recorded", safe_text(f"{meta.created_at or '-'}{sep}status {meta.status}{sep}mode {meta.mode}"))
        spawn = getattr(meta, "spawn_mode", None)
        table.add_row("Team", safe_text(f"Santa + {_team_line(meta)}" + (f"{sep}spawn {spawn}" if spawn else "")))
    if snapshot.source:
        table.add_row("Archil", safe_text(", ".join(f"{k} {v}" for k, v in sorted(snapshot.source.items()))))
    exported = f"{sep}exported {snapshot.exported_at}" if snapshot.exported_at else ""
    table.add_row(
        "Snapshot",
        safe_text(f"{source_label}{sep}{len(snapshot.objects)} objects{sep}{snapshot.total_bytes / 1024:.0f} KB{exported}"),
    )
    if snapshot.note:
        table.add_row("Note", safe_text(snapshot.note))
    caption = Text(
        "Offline replay of a recorded run. Nothing executes here: no sandbox, no LLM call, no API key. "
        "Every number below is read from the recorded shared-disk objects.",
        style="dim",
    )
    return Panel(Group(table, caption), title="Elves demo", border_style="green")


def run_demo(
    snapshot: JobSnapshot,
    *,
    console: Console | None = None,
    source_label: str = "snapshot",
    speed: float | None = None,
    replay: bool = True,
    report_path: Path | None = Path("elves-demo-report.html"),
    open_browser: bool = True,
    pull_dest: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    opener: Callable[[str], bool] = webbrowser.open,
) -> DemoResult:
    """Walk through ``snapshot`` step by step (disk layout, dashboard replay, receipts, report, optional pull)."""
    from .report import collect_report_data, render_report_html
    from .run_progress import can_draw
    from .watch import (
        load_replay_data,
        render_watch_view,
        replay_job,
        replay_time_bounds,
        snapshot_at,
    )
    from .workshop import read_job_meta

    console = console or Console()
    disk = snapshot.disk()
    job = snapshot.job_id
    meta = read_job_meta(disk, job)
    sep = " · " if can_draw(console, "·") else " - "
    console.print(_header(snapshot, meta, source_label, sep))

    console.rule("[bold]1/3 The shared Archil disk this job coordinated on[/bold] (elves disk)")
    tree = compact_disk_tree(disk, job, ascii_only=not can_draw(console, "├└│…"))
    console.print(safe_text(tree), soft_wrap=False)  # object keys are names agents chose
    for prefix, count in sorted(snapshot.skipped.items()):
        console.print(
            safe_text(f"({prefix} left out of the snapshot: {count} git object(s); export/repo.bundle holds the same history)", style="dim")
        )

    data = load_replay_data(disk, job)
    start_ms, end_ms = replay_time_bounds(data)
    duration_s = max(0.0, (end_ms - start_ms) / 1000.0)
    used_speed: float | None = None
    if replay:
        used_speed = speed if speed is not None else auto_speed(duration_s)
        console.rule(
            f"[bold]2/3 Live dashboard, replayed[/bold] (elves watch --replay){sep}{duration_s:.0f}s recorded at {used_speed:g}x{sep}Ctrl+C skips"
        )
        try:
            replay_job(disk, job, speed=used_speed, interval=0.25, console=console, sleep_fn=sleep_fn)
        except KeyboardInterrupt:
            console.print(render_watch_view(snapshot_at(data, end_ms)))
    else:
        console.rule("[bold]2/3 Final dashboard frame[/bold] (elves watch --replay, last frame)")
        console.print(render_watch_view(snapshot_at(data, end_ms)))

    console.rule(f"[bold]3/3 Receipts and report[/bold] (elves receipts{sep}elves report)")
    report_data = collect_report_data(disk, job)
    receipts_line = report_data.receipts.summary_line() if report_data.receipts is not None else "no receipts"
    console.print(safe_text(f"Receipts: {receipts_line} (agent claims checked against the disk and the git bundle)"), soft_wrap=True)

    written: Path | None = None
    opened = False
    if report_path is not None:
        banner = (
            '<div class="sub" style="margin:0 0 12px">Rebuilt offline by <code>elves demo</code> from a recorded job '
            "snapshot: nothing was executed and links to the app, dashboard and share URL have expired.</div>"
        )
        html = render_report_html(report_data, banner_html=banner, title_prefix="Elves demo report")
        written = Path(report_path).resolve()
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text(html, encoding="utf-8")
        console.print(safe_text(f"Report:   {written}"), soft_wrap=True)
        if open_browser:
            try:
                opened = bool(opener(written.as_uri()))
            except Exception:
                opened = False
            if opened:
                console.print(safe_text("          opened in your browser", style="dim"))

    pulled_to: Path | None = None
    if pull_dest is not None:
        from .pull import pull_job

        pulled = pull_job(disk, job, dest=pull_dest)
        pulled_to = pulled.dest
        console.print(
            safe_text(
                f"Code:     {pulled.dest} ({pulled.commits} commit(s), {len(pulled.branches)} branch(es)) "
                "imported from the recorded git bundle; zero agent code was executed.",
            ),
            soft_wrap=True,
        )
    else:
        console.print(safe_text("Code:     add --pull DIR to import the code the elves wrote (git bundle, nothing runs)", style="dim"), soft_wrap=True)

    console.rule("[bold]Run it for real[/bold]")
    console.print(safe_text(run_for_real_steps(in_checkout=in_source_checkout())), soft_wrap=True)
    return DemoResult(job_id=job, report_path=written, receipts_line=receipts_line, speed=used_speed, opened=opened, pulled_to=pulled_to)


REPO_URL = "https://github.com/ph56jk/elves"


def in_source_checkout(root: Path | None = None) -> bool:
    """True when ``root`` (default: the current directory) is an Elves clone, where `uv run elves ...` runs Elves."""
    try:
        text = ((root or Path.cwd()) / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return any(line.replace(" ", "") == 'name="elves"' for line in text.splitlines())


def run_for_real_steps(*, in_checkout: bool) -> str:
    """The commands after the demo, one per line so they paste into bash and Windows PowerShell 5.1 alike.

    `elves demo` is often started with `uvx --from git+...` outside any clone, where `uv run elves` would not find
    Elves, so the clone comes first there. Only a fresh clone gets `cp .env.example .env`: in an existing checkout it
    could overwrite a real .env.
    """
    lines = (
        []
        if in_checkout
        else [
            f"git clone {REPO_URL}",
            "cd elves",
            "uv sync",
            "cp .env.example .env                    # then put your ARCHIL_API_KEY in it",
        ]
    )
    lines += [
        "uv run elves doctor --offline           # is Claude Code logged in? (Codex is optional)",
        "uv run elves init                       # create the shared Archil disk (needs ARCHIL_API_KEY in .env)",
        'uv run elves run --mock "a tiny app"    # real Archil sandboxes, scripted elves, no Claude quota',
        "uv run elves run --task-file examples/secret-santa.md   # real Claude Code elves",
    ]
    return "\n".join(lines)
