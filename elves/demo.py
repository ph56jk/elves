"""``elves demo``: replay a recorded real run on a laptop with no Archil key, no sandbox and no LLM call.

The demo reads a job snapshot (see :mod:`elves.snapshot`) through :class:`~elves.snapshot.SnapshotDisk` and runs the
same read-only code paths a real job uses afterwards: the shared-disk layout (``elves disk``), the chronological
dashboard replay (``elves watch --replay``), claim receipts (``elves receipts``), the HTML report (``elves report``)
and, on request, the hardened git-bundle import (``elves pull``). Nothing it shows is computed for the demo: every
number comes from the recorded objects.
"""

from __future__ import annotations

import math
import os
import re
import time
import unicodedata
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path
from typing import Any

from rich.console import Console, Group
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .snapshot import JobSnapshot
from .term import safe_text
from .watch_format import format_elapsed

# The animated frames' last line: in the demo Ctrl+C skips to the final frame (watch --replay stops).
REPLAY_FOOTER = "Replaying the recording (Ctrl+C skips to the final frame)"
# Chat times in UTC, like the "Recorded" row (meta.created_at): a recording's clock is not the viewer's.
RECORDED_TZ = timezone.utc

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
    "chat/": "one object per message, one atomic put",
    "logs/": "every MCP tool call, appended per agent",
    "export/": "git bundle of every branch the elves pushed",
    "result/": "summary, reports, live page (port 8080)",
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


_PORT_URL = re.compile(r"^https?://(\d{2,5})-")  # Archil exposes a sandbox port as https://<port>-<sandbox host>/


def _url_port(url: Any) -> str | None:
    match = _PORT_URL.match(str(url or ""))
    return match.group(1) if match else None


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def archil_rows(snapshot: JobSnapshot, meta: Any, summary: dict[str, Any], sep: str = " · ") -> list[tuple[str, str]]:
    """How the recorded run used Archil, from recorded facts only (the snapshot source, meta.json, summary.json)."""
    where = ", ".join(f"{k} {v}" for k, v in sorted(snapshot.source.items()))
    rows = [("Archil", f"{where}{sep if where else ''}one shared disk for the whole team: chat, board, logs, git remote")]
    used = summary.get("sandboxes_used")
    spawn_s = _seconds((summary.get("step_timings") or {}).get("spawn_s"))  # recorded only once the spawn step finished
    how = {
        "fork": "forked from Santa's sandbox in parallel",
        "create": "each in a new sandbox",
    }.get(str(summary.get("spawn_mode")))
    if how and spawn_s is not None and isinstance(used, int) and not isinstance(used, bool) and used > 1:
        rows.append(("Sandboxes", f"{used}: Santa + {used - 1} elves {how} (spawn step {spawn_s:.1f} s)"))
    ports = [
        f"{port} {what}"
        for port, what in (
            (_url_port(summary.get("app_url") or getattr(meta, "app_url", None)), "app"),
            (_url_port(getattr(meta, "dashboard_url", None)), "live dashboard"),
        )
        if port
    ]
    if ports:
        rows.append(("Ports", f"{sep.join(ports)}{sep}exposed as Archil HTTPS URLs during the run"))
    return rows


def recorded_links_note(meta: Any, share_days: int) -> str | None:
    """One line under the final frame: its App, Live and Report links are shown as recorded, not checked."""
    served = [label for label, url in (("App", getattr(meta, "app_url", None)), ("Live", getattr(meta, "dashboard_url", None))) if url]
    parts = []
    if served:
        parts.append(f"{' and '.join(served)} {'was' if len(served) == 1 else 'were'} served by Santa's Archil sandbox during the run")
    if getattr(meta, "report_url", None):
        parts.append(f"Report is the run's {share_days}-day Archil share link")
    return f"(Recorded links: {'; '.join(parts)}.)" if parts else None


_SHARE_URL = re.compile(r"https?://([^/\s]+)/api/shared/\S+")


def short_share_link(meta: Any, share_seconds: int) -> str | None:
    """The recorded share link without its token, for the demo's final frame: the token filled 4 to 6 terminal lines
    with base64, and the link stops working 7 days after the run, so most judges would see a dead bearer URL.

    ``control.example/api/shared/... (7-day share link, valid until about 2026-12-17 16:37 UTC)``. Not ``https://``:
    the watch view turns a value that starts with it into a hyperlink. Live `elves watch` and the recording keep the
    whole URL."""
    match = _SHARE_URL.fullmatch(str(getattr(meta, "report_url", None) or ""))
    if match is None:
        return None
    until = ""
    try:
        created = datetime.fromisoformat(str(getattr(meta, "created_at", "")))
        duration = float(getattr(meta, "duration_seconds", None) or 0.0)
        if created.tzinfo is not None and math.isfinite(duration) and duration > 0:
            ends = created + timedelta(seconds=duration + share_seconds)  # the link is minted as the run ends
            until = f", valid until about {ends.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC"
    except (TypeError, ValueError, OverflowError):
        pass
    return f"{match.group(1)}/api/shared/... ({share_seconds // 86400}-day share link{until})"


def _header(snapshot: JobSnapshot, meta: Any, source_label: str, sep: str = " · ", summary: dict[str, Any] | None = None) -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column(overflow="fold")  # wrap long paths: an ellipsis is not printable on every console
    # Everything below comes from the snapshot file or from agent-written objects: print it literally (no markup,
    # no control sequences).
    from .watch import _task_headline

    task = _task_headline(getattr(meta, "task", "") or "")  # the first line of a task file, without its Markdown "#"
    table.add_row("Job", safe_text(snapshot.job_id))
    if task:
        table.add_row("Task", safe_text(task[:100]))
    if meta is not None:
        kind = "mock run (scripted elves)" if meta.mode == "mock" else "live run"
        table.add_row("Recorded", safe_text(f"{meta.created_at or '-'}{sep}status {meta.status}{sep}{kind}"))
        table.add_row("Team", safe_text(f"Santa + {_team_line(meta)}"))
    for label, value in archil_rows(snapshot, meta, summary or {}, sep):
        table.add_row(label, safe_text(value))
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


DEFAULT_REPORT_NAME = "elves-demo-report.html"
CONSISTENT_LEGEND = "verified: hard evidence such as a commit in the git bundle; consistent: the evidence agrees but is indirect"


def replay_title(duration_s: float, speed: float, sep: str = " · ") -> str:
    """Step 2's title, short enough for an 80-column terminal (a Rule cuts a longer title, ending and all)."""
    return f"[bold]2/3 Replay[/bold] (elves watch --replay){sep}{format_elapsed(duration_s)} at {speed:g}x{sep}Ctrl+C skips"


def ascii_only_output(console: Console) -> bool:
    """Output into a pipe or a file in a legacy code page (no terminal, not UTF-8): the demo then prints only ASCII.

    That is what Windows gives ``elves demo > out.txt`` or ``| more``: Python encodes in the ANSI code page (cp1252),
    which cannot encode the recorded chat's arrows (a strict stream raises), and Windows PowerShell 5.1 and cmd decode
    the bytes in the OEM code page (cp437), so even a middle dot comes out as mojibake. UTF-8 output
    (``PYTHONUTF8=1`` or ``PYTHONIOENCODING=utf-8``) is left as it is.
    """
    encoding = (console.encoding or "").lower().replace("-", "").replace("_", "")
    return not console.is_terminal and encoding != "utf8"


_ASCII_LOOKALIKES = str.maketrans(
    {
        "·": "-", "•": "*", "…": "...", "→": "->", "←": "<-", "—": "-", "–": "-", "─": "-", "│": "|", "├": "|",
        "└": "`", "✓": "+", "✔": "+", "✗": "x", "✘": "x", "●": "*", "○": ".", "■": "!", "›": ">", "‹": "<",
        "»": ">>", "«": "<<", "“": '"', "”": '"', "‘": "'", "’": "'", "×": "x", " ": " ",
    }
)


def ascii_text(text: str) -> str:
    """``text`` in plain ASCII: common symbols get look-alikes, accents are dropped, anything else becomes '?'."""
    if text.isascii():
        return text
    decomposed = unicodedata.normalize("NFKD", text.translate(_ASCII_LOOKALIKES))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).encode("ascii", "replace").decode("ascii")


class _AsciiStream:
    """A text stream that passes only ASCII on to ``raw`` (see :func:`ascii_text`)."""

    encoding = "ascii"

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def write(self, text: str) -> int:
        self._raw.write(ascii_text(text))
        return len(text)

    def flush(self) -> None:
        self._raw.flush()

    def isatty(self) -> bool:
        return False


def ascii_console(console: Console) -> Console:
    """A console writing to the same place as ``console``, in ASCII only and with no styling."""
    return Console(
        file=_AsciiStream(console.file),
        width=console.width,
        height=console.height,
        color_system=None,
        force_terminal=False,
        highlight=False,
        emoji=False,
    )


class DemoError(ValueError):
    """A demo option that cannot work (shown as one line, without a traceback)."""


def report_target(report_path: Path | None) -> Path | None:
    """Where the HTML report goes: a folder gets elves-demo-report.html inside it; an unusable path fails early."""
    if report_path is None:
        return None
    target = Path(report_path)
    if target.is_dir():
        target = target / DEFAULT_REPORT_NAME
    target = target.resolve()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DemoError(
            f"Cannot write the report to {target} ({exc.strerror or exc}); pass --report with a file or folder you can write to."
        ) from exc
    if target.is_dir():
        raise DemoError(f"Cannot write the report to {target}: it is a folder.")
    existed = target.exists()
    try:  # a read-only file or folder fails now, not after the whole replay
        with open(target, "a", encoding="utf-8"):
            pass
    except OSError as exc:
        raise DemoError(
            f"Cannot write the report to {target} ({exc.strerror or exc}); pass --report with a file or folder you can write to."
        ) from exc
    if not existed:
        target.unlink(missing_ok=True)
    return target


def pull_target(pull_dest: Path | None) -> Path | None:
    """Where --pull imports the code; checked before the replay, so a used folder fails now, not after it."""
    if pull_dest is None:
        return None
    target = Path(pull_dest).resolve()
    try:
        used = target.exists() and (not target.is_dir() or any(target.iterdir()))
    except OSError as exc:
        raise DemoError(f"Cannot import the code into {target} ({exc.strerror or exc}); pass --pull with a new or empty folder.") from exc
    if used:
        raise DemoError(f"Cannot import the code into {target}: it is not an empty folder; pass --pull with a new or empty folder.")
    # The lookup pull itself uses (absolute PATH entries only), so this check cannot pass where pull then fails.
    from .pull import _git_executable

    if _git_executable() is None:
        raise DemoError(
            "--pull needs git in a folder on PATH given as a full path to import the recorded git bundle; install "
            "git, or leave out --pull."
        )
    return target


def demo_ledger_line(ledger: Any, snapshot: JobSnapshot, sep: str) -> str:
    """The ledger `elves disk` prints first; objects are counted in the snapshot, which leaves the git objects out."""
    from .archil_ledger import format_archil_ledger_line

    line = format_archil_ledger_line(ledger)
    if snapshot.skipped:
        line = line.replace(" disk object", " snapshot object", 1)
    return line.replace(" · ", sep)


def _clip(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 3].rsplit(" ", 1)[0] or flat[: limit - 3]
    return cut + "..."


def _clip_clauses(text: Any, limit: int) -> str:
    """:func:`_clip` for evidence: a cut ends after the last whole clause ("; "-separated) that fits, if any, so a
    sample never stops mid-explanation."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    head = flat[: limit - 5]
    if "; " in head:
        return head[: head.rindex("; ")] + "; ..."
    return _clip(flat, limit)


def claim_sample_rows(receipts: Any, arrow: str = "->", limit: int = 3) -> list[tuple[str, str]]:
    """Concrete receipts under the counts, as (verdict, text): the contradicted claims (up to ``limit``), or else two
    verified ones and one consistent one.

    Verified samples prefer commit claims from different agents, the claims a reader can check in the git bundle; the
    consistent sample shows what indirect evidence looks like, preferably from an agent not shown yet.
    """
    claims = list(getattr(receipts, "claims", None) or [])
    picked = [claim for claim in claims if claim.verdict == "contradicted"][:limit]
    if not picked:
        verified = [claim for claim in claims if claim.verdict == "verified"]
        seen: set[str] = set()
        for claim in [c for c in verified if c.kind == "commit"] + verified:
            if claim.agent not in seen and len(picked) < 2:
                picked.append(claim)
                seen.add(claim.agent)
        consistent = [claim for claim in claims if claim.verdict == "consistent"]
        picked += sorted(consistent, key=lambda claim: claim.agent in seen)[:1]  # not-yet-shown agents first
    return [
        (claim.verdict, f"{claim.agent}: {_clip(claim.claim, 60)} {arrow} {_clip_clauses(claim.evidence, 90)}")
        for claim in picked
    ]


def claim_samples(receipts: Any, arrow: str = "->", limit: int = 3) -> list[str]:
    """:func:`claim_sample_rows` as the plain lines a wide terminal shows."""
    return [f"  {verdict:<12} {text}" for verdict, text in claim_sample_rows(receipts, arrow, limit)]


def _claim_sample_grid(rows: list[tuple[str, str]]) -> Padding:
    """The samples as a grid, so a long claim wraps by words under its own column instead of mid-word."""
    grid = Table.grid(padding=(0, 1))
    grid.add_column(min_width=12, no_wrap=True)
    grid.add_column(overflow="fold")
    for verdict, text in rows:
        grid.add_row(safe_text(verdict), safe_text(text))  # agent-written claims: printed literally
    return Padding(grid, (0, 0, 0, 2), expand=False)


def run_demo(
    snapshot: JobSnapshot,
    *,
    console: Console | None = None,
    source_label: str = "snapshot",
    speed: float | None = None,
    replay: bool = True,
    report_path: Path | None = Path(DEFAULT_REPORT_NAME),
    open_browser: bool = True,
    pull_dest: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    opener: Callable[[str], bool] = webbrowser.open,
) -> DemoResult:
    """Walk through ``snapshot`` step by step (disk layout, dashboard replay, receipts, report, optional pull)."""
    from .report import SHARE_SECONDS, collect_report_data, render_report_html
    from .run_progress import can_draw
    from .watch import (
        load_replay_data,
        render_watch_view,
        replay_job,
        replay_time_bounds,
        snapshot_at,
    )
    from .workshop import read_job_meta, read_result

    console = console or Console()
    if ascii_only_output(console):
        console = ascii_console(console)
    disk = snapshot.disk()
    job = snapshot.job_id
    meta = read_job_meta(disk, job)
    try:
        summary = read_result(disk, job) or {}
    except Exception:  # a damaged summary.json still gets a demo, just without the Archil numbers
        summary = {}
    sep = " · " if can_draw(console, "·") else " - "
    arrow = "→" if can_draw(console, "→") else "->"
    target = report_target(report_path)  # checked up front: a bad --report fails now, not after the replay
    pull_to = pull_target(pull_dest)  # and so is the --pull folder
    console.print(_header(snapshot, meta, source_label, sep, summary))

    console.rule("[bold]1/3 The shared Archil disk this job coordinated on[/bold] (elves disk)")
    from .archil_ledger import build_archil_ledger

    try:
        ledger = build_archil_ledger(disk, job, meta=meta, summary=summary)
    except Exception:  # best effort, like the summary: a snapshot from an older Elves may lack what it counts
        ledger = None
    if ledger is not None:
        console.print(safe_text(demo_ledger_line(ledger, snapshot, sep), style="bold"))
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
    if replay and console.is_terminal:
        used_speed = speed if speed is not None else auto_speed(duration_s)
        console.rule(replay_title(duration_s, used_speed, sep))
        try:
            # The animated frame is capped to the terminal height; it is cleared at the end (or on Ctrl+C) and the
            # last frame is printed in full below, so every elf row stays on screen.
            replay_job(
                disk, job, speed=used_speed, interval=0.25, console=console, sleep_fn=sleep_fn, transient=True,
                tz=RECORDED_TZ, footer=REPLAY_FOOTER,
            )
        except KeyboardInterrupt:
            pass
    else:
        console.rule("[bold]2/3 Final dashboard frame[/bold] (elves watch --replay, last frame)")
        if replay:  # a pipe or a file cannot animate: waiting out the replay would print nothing for half a minute
            console.print(safe_text("(Not a terminal, so no animation; run it in a terminal to watch the replay.)", style="dim"))
    final = snapshot_at(data, end_ms)
    if final.get("meta") is not None and (short := short_share_link(final["meta"], SHARE_SECONDS)) is not None:
        final["meta"] = final["meta"].model_copy(update={"report_url": short})
    console.print(render_watch_view(final, tz=RECORDED_TZ))
    if note := recorded_links_note(meta, share_days=SHARE_SECONDS // 86400):
        console.print(safe_text(note, style="dim"))  # prose wraps by words; paths and commands below do not

    console.rule(f"[bold]3/3 Receipts and report[/bold] (elves receipts{sep}elves report)")
    report_data = collect_report_data(disk, job)
    receipts = report_data.receipts
    receipts_line = receipts.summary_line() if receipts is not None else "no receipts"
    # Only claims that were checked get "checked against ..."; Santa's lines are written by the orchestrator, so
    # these are the chat and board claims, not the agents' claims alone.
    checked = receipts is not None and receipts.error_text() is None
    suffix = " (chat and board claims checked against the disk and the git bundle)" if checked else ""
    console.print(safe_text(f"Receipts: {receipts_line}{suffix}"))
    if rows := claim_sample_rows(report_data.receipts, arrow):
        console.print(_claim_sample_grid(rows))
    if report_data.receipts is not None and report_data.receipts.consistent:
        console.print(safe_text(f"({CONSISTENT_LEGEND})", style="dim"))

    written: Path | None = None
    opened = False
    if target is not None:
        left_out = "".join(
            f" The disk counts below are the snapshot's: it left out {html_escape(prefix)} ({count} git objects); "
            "export/repo.bundle holds the same history."
            for prefix, count in sorted(snapshot.skipped.items())
        )
        banner = (
            '<div class="sub" style="margin:0 0 12px">Rebuilt offline by <code>elves demo</code> from a recorded job '
            "snapshot: nothing was executed. The app and dashboard links pointed at the run's own sandboxes; the share "
            f"URL stops working {SHARE_SECONDS // 86400} days after the run.{left_out}</div>"
        )
        html = render_report_html(report_data, banner_html=banner, title_prefix="Elves demo report")
        written = target
        try:  # still possible if the path changed during the replay: one line, not "Could not play the demo"
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(html, encoding="utf-8")
        except OSError as exc:
            raise DemoError(
                f"Cannot write the report to {written} ({exc.strerror or exc}); pass --report with a file or folder you can write to."
            ) from exc
        console.print(safe_text(f"Report:   {written}"), soft_wrap=True)
        if open_browser:
            try:
                opened = bool(opener(written.as_uri()))
            except Exception:
                opened = False
            if opened:
                console.print(safe_text("          opened in your browser", style="dim"))

    pulled_to: Path | None = None
    if pull_to is not None:
        from .pull import pull_job

        try:
            pulled = pull_job(disk, job, dest=pull_to)
        except (OSError, RuntimeError, ValueError) as exc:  # the folder filled up meanwhile, git failed, ...
            raise DemoError(f"The demo played, but --pull could not import the code: {exc}") from exc
        pulled_to = pulled.dest
        elf_branches = [b for b in pulled.branches if b.startswith("origin/") and b[len("origin/"):] not in pulled.branches]
        console.print(safe_text(f"Code:     {pulled.dest}"), soft_wrap=True)  # a path: never broken by Rich
        rows = Table.grid()
        rows.add_column(no_wrap=True)
        rows.add_column()
        rows.add_row(
            "          ",
            safe_text(f"({pulled.commits} commit(s), {len(elf_branches)} elf branch(es)) imported from the recorded "
                      "git bundle; zero agent code was executed."),
        )
        if elf_branches:
            rows.add_row("Branches: ", safe_text(", ".join(elf_branches), style="dim"))
        console.print(rows)
        folder = str(pulled.dest)
        if any(ch.isspace() for ch in folder):
            folder = f'"{folder}"'
        console.print(
            safe_text(f"Next:     git -C {folder} log --oneline --graph --all (how Santa merged the elf branches; runs nothing)"),
            soft_wrap=True,
        )
    else:
        console.print(safe_text("Code:     add --pull DIR to import the code the elves wrote (git bundle, nothing runs)", style="dim"))

    console.rule("[bold]Run it for real[/bold]")
    has_env = Path(".env").is_file() or bool(os.environ.get("ARCHIL_API_KEY"))
    console.print(safe_text(run_for_real_steps(in_checkout=in_source_checkout(), has_env=has_env)), soft_wrap=True)
    return DemoResult(job_id=job, report_path=written, receipts_line=receipts_line, speed=used_speed, opened=opened, pulled_to=pulled_to)


REPO_URL = "https://github.com/ph56jk/elves"


def in_source_checkout(root: Path | None = None) -> bool:
    """True when ``root`` (default: the current directory) is an Elves clone, where `uv run elves ...` runs Elves."""
    try:
        text = ((root or Path.cwd()) / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return any(line.replace(" ", "") == 'name="elves"' for line in text.splitlines())


def run_for_real_steps(*, in_checkout: bool, has_env: bool = True) -> str:
    """The commands after the demo, one per line so they paste into bash and Windows PowerShell 5.1 alike.

    `elves demo` is often started with `uvx --from git+...` outside any clone, where `uv run elves` would not find
    Elves, so the clone comes first there. `cp .env.example .env` is printed for a fresh clone and for a checkout
    without a .env (``has_env`` false: no .env file and no ARCHIL_API_KEY in the environment), never where it could
    overwrite a real .env. Each comment has its own line (``#`` starts a comment in both shells), so no line is
    wider than an 80-column terminal and a command never wraps mid-word.
    """
    lines = [] if in_checkout else [f"git clone {REPO_URL}", "cd elves", "uv sync"]
    if not in_checkout or not has_env:
        lines += ["cp .env.example .env", "# then put your ARCHIL_API_KEY in .env"]
    lines += [
        "# is Claude Code logged in? (Codex is optional)",
        "uv run elves doctor --offline",
        "# create the shared Archil disk (needs ARCHIL_API_KEY in .env)",
        "uv run elves init",
        "# real Archil sandboxes, scripted elves, no Claude quota",
        'uv run elves run --mock "a tiny app"',
        "# real Claude Code elves",
        "uv run elves run --task-file examples/secret-santa.md",
    ]
    return "\n".join(lines)
