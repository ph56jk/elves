"""``elves bench``: run the example tasks one after another and record how every job went.

For each example file (``examples/*.md`` by default, smallest first) the bench runs the same pipeline as
``elves run``, reads the job's ``result/summary.json`` back from the workshop disk, runs the example's acceptance
checks (``elves/acceptance.py``) against the live app URL, and rewrites ``docs/RESULTS.md`` and
``docs/RESULTS.json`` after every job, so an interrupted bench still keeps the results it has. With ``--mock`` every
job builds the fixed demo app, so the mock app's own checks run instead of the example's.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.text import Text

from .acceptance import (
    Check,
    CheckResult,
    CheckSyntaxError,
    Fetch,
    checks_from_markdown,
    http_fetch,
    is_number,
    mock_checks,
    run_checks,
)

DEFAULT_RESULTS_MD = "docs/RESULTS.md"
DEFAULT_RESULTS_JSON = "docs/RESULTS.json"
DEFAULT_KEEP_ALIVE_MINUTES = 5
RESULTS_VERSION = 1

PHASES: tuple[tuple[str, str], ...] = (
    ("init_s", "init"),
    ("plan_s", "plan"),
    ("spawn_s", "spawn"),
    ("work_s", "work"),
    ("integrate_s", "integrate"),
    ("showtime_s", "showtime"),
    ("report_s", "report"),
)

# ----------------------------------------------------------------------------- example tasks


@dataclass
class BenchTask:
    path: Path
    title: str
    text: str
    checks: list[Check]

    @property
    def name(self) -> str:
        return self.path.name


def load_bench_task(path: Path) -> BenchTask:
    """Load an example task with the same rules as ``--task-file`` and parse its acceptance checks."""
    from .task_loader import resolve_task

    text = resolve_task(None, path)
    heading = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), "")
    try:
        checks = checks_from_markdown(text)
    except CheckSyntaxError as exc:
        where = f"{path}:{exc.line_no}" if exc.line_no else str(path)
        raise CheckSyntaxError(f"{where}: {exc.message}" + (f"\n  {exc.line}" if exc.line else "")) from None
    return BenchTask(path=path, title=heading or path.stem, text=text, checks=checks)


def display_path(path: Path) -> str:
    """``path`` relative to the working directory (never an absolute local path in the results files)."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (ValueError, OSError):
        return path.name


def default_example_paths(cwd: Path | None = None) -> list[Path]:
    """``examples/*.md`` of the current directory (else of this checkout), smallest task first."""
    for root in (cwd or Path.cwd(), Path(__file__).resolve().parents[1]):
        found = [p for p in (root / "examples").glob("*.md") if p.is_file()]
        if found:
            return sorted(found, key=lambda p: (p.stat().st_size, p.name))
    return []


# ----------------------------------------------------------------------------- results


@dataclass
class BenchRow:
    """What one bench job produced; ``to_dict`` is the JSON shape written to RESULTS.json."""

    example: str
    title: str
    example_path: str = ""
    job_id: str | None = None
    status: str = "error"
    mode: str = "claude"
    team: dict[str, str] = field(default_factory=dict)
    elves: int | None = None
    step_timings: dict[str, float] = field(default_factory=dict)
    duration_seconds: float | None = None
    tests_passed: bool | None = None
    test_counts: dict[str, int] | None = None
    merge_conflicts: int = 0
    heal_rounds: int = 0
    qa: dict[str, Any] = field(default_factory=dict)
    acceptance: dict[str, Any] = field(default_factory=dict)
    app_url: str | None = None
    dashboard_url: str | None = None
    report_url: str | None = None
    cost_usd: float | None = None
    keep_alive_cost_usd: float = 0.0
    sandbox_minutes: float = 0.0
    error: str | None = None
    receipts: dict[str, int] | None = None

    @property
    def ok(self) -> bool:
        return (
            self.status == "done"
            and self.tests_passed is not False
            and not self.acceptance.get("failed")
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"ok": self.ok}


def qa_summary(qa_rounds: Any) -> dict[str, Any]:
    """Bugs the QA elf found in its first round, and how many were still open after its last round."""
    rounds = [r for r in qa_rounds if isinstance(r, dict)] if isinstance(qa_rounds, list) else []
    if not rounds:
        return {"ran": False}

    def findings(entry: dict[str, Any]) -> list[Any]:
        items = entry.get("findings")
        return items if isinstance(items, list) else []

    last = rounds[-1]
    passed = bool(last.get("passed"))
    return {
        "ran": True,
        "rounds": len(rounds),
        "found": len(findings(rounds[0])),
        "left": 0 if passed else len(findings(last)),
        "passed": passed,
        "checks_run": sum(int(r.get("checks_run") or 0) for r in rounds if not isinstance(r.get("checks_run"), bool)),
    }


def acceptance_summary(results: Sequence[CheckResult], source: str) -> dict[str, Any]:
    passed = sum(1 for r in results if r.ok)
    return {
        "source": source,
        "passed": passed,
        "failed": len(results) - passed,
        "total": len(results),
        "results": [r.to_dict() for r in results],
    }


def _team_from(summary: dict[str, Any], meta: Any) -> dict[str, str]:
    team = summary.get("team")
    if not isinstance(team, dict) or not team:
        team = getattr(meta, "team", None) or {}
    return {str(k): str(v) for k, v in team.items()} if isinstance(team, dict) else {}


def build_row(
    task: BenchTask,
    result: Any,
    summary: dict[str, Any] | None,
    meta: Any = None,
    *,
    mode: str,
    acceptance: dict[str, Any] | None = None,
) -> BenchRow:
    """Combine the in-process ``RunResult`` (authoritative) with ``summary.json`` and ``meta.json`` from the disk."""
    summary = summary if isinstance(summary, dict) else {}
    team = _team_from(summary, meta)
    timings = dict(getattr(result, "step_timings", None) or summary.get("step_timings") or {})
    conflicts = getattr(result, "merge_conflicts", None)
    if conflicts is None:
        conflicts = summary.get("merge_conflicts") or []
    elves = len(team) or getattr(meta, "elves_count", None)
    return BenchRow(
        example=task.name,
        title=task.title,
        example_path=display_path(task.path),
        job_id=getattr(result, "job_id", None),
        status=str(getattr(result, "status", summary.get("status", "unknown"))),
        mode=mode,
        team=team,
        elves=elves,
        step_timings={k: float(v) for k, v in timings.items() if is_number(v)},
        duration_seconds=getattr(result, "duration_seconds", None) or summary.get("duration_seconds"),
        tests_passed=getattr(result, "tests_passed", summary.get("tests_passed")),
        test_counts=getattr(result, "test_counts", None) or summary.get("test_counts"),
        merge_conflicts=len(conflicts) if isinstance(conflicts, list) else 0,
        heal_rounds=int(getattr(result, "heal_rounds", None) or summary.get("heal_rounds") or 0),
        qa=qa_summary(summary.get("qa_rounds")),
        acceptance=acceptance or {},
        app_url=getattr(result, "app_url", None) or summary.get("app_url"),
        dashboard_url=getattr(result, "dashboard_url", None),
        report_url=getattr(result, "report_url", None) or getattr(meta, "report_url", None),
        cost_usd=getattr(result, "cost_usd", None),
        keep_alive_cost_usd=float(getattr(result, "keep_alive_cost_usd", 0.0) or 0.0),
        sandbox_minutes=float(getattr(result, "sandbox_minutes", 0.0) or 0.0),
        error=getattr(result, "error", None),
    )


def totals(rows: Sequence[BenchRow]) -> dict[str, Any]:
    def count(key: str) -> int:
        return sum(int((r.test_counts or {}).get(key) or 0) for r in rows if isinstance(r.test_counts, dict))

    return {
        "jobs": len(rows),
        "done": sum(1 for r in rows if r.status == "done"),
        "ok": sum(1 for r in rows if r.ok),
        "tests": {"passed": count("passed"), "failed": count("failed"), "skipped": count("skipped")},
        "acceptance": {
            "passed": sum(int(r.acceptance.get("passed") or 0) for r in rows),
            "total": sum(int(r.acceptance.get("total") or 0) for r in rows),
        },
        "merge_conflicts": sum(r.merge_conflicts for r in rows),
        "heal_rounds": sum(r.heal_rounds for r in rows),
        "qa_bugs_found": sum(int(r.qa.get("found") or 0) for r in rows),
        "duration_seconds": round(sum(float(r.duration_seconds or 0) for r in rows), 1),
        "cost_usd": round(sum(float(r.cost_usd or 0) for r in rows), 6),
        "keep_alive_cost_usd": round(sum(r.keep_alive_cost_usd for r in rows), 6),
    }


def results_document(rows: Sequence[BenchRow], *, command: str = "", generated_at: str = "") -> dict[str, Any]:
    """The RESULTS.json content."""
    return {
        "version": RESULTS_VERSION,
        "generated_at": generated_at,
        "command": command,
        "totals": totals(rows),
        "rows": [r.to_dict() for r in rows],
    }


# ----------------------------------------------------------------------------- Markdown


def _clean(text: Any, limit: int = 160) -> str:
    """Untrusted text for a Markdown table cell: one line, redacted, no HTML, pipes or link syntax."""
    from .archil_client import redact_secrets

    value = " ".join(redact_secrets(str(text)).split())
    if len(value) > limit:
        value = value[: limit - 3] + "..."
    for char, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("|", "&#124;"), ("[", "&#91;"),
                         ("]", "&#93;"), ("`", "&#96;")):
        value = value.replace(char, entity)
    return value


def _code(text: Any, limit: int = 240) -> str:
    """Untrusted text as inline code (HTML is never interpreted inside it)."""
    from .archil_client import redact_secrets

    value = " ".join(redact_secrets(str(text)).split()).replace("`", "'")
    if len(value) > limit:
        value = value[: limit - 3] + "..."
    return f"`{value}`" if value else ""


_SAFE_URL = re.compile(r"https?://[^\s()<>\[\]`|\"']+")


def _link(label: str, url: Any) -> str:
    return f"[{label}]({url})" if isinstance(url, str) and _SAFE_URL.fullmatch(url) else "–"


def _report_cell(row: BenchRow) -> str:
    """The report's share link and the UTC day it stops working: job start (from the job id) + run time + 7 days."""
    from .report import SHARE_SECONDS

    link = _link("report", row.report_url)
    started = re.match(r"(\d{8}-\d{4})Z-", row.job_id or "")
    if link == "–" or not started or not is_number(row.duration_seconds):
        return link
    start = datetime.strptime(started.group(1), "%Y%m%d-%H%M").replace(tzinfo=timezone.utc)
    ends = start + timedelta(seconds=float(row.duration_seconds) + SHARE_SECONDS)
    return f"{link} (until {ends:%Y-%m-%d})"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def fmt_seconds(seconds: Any) -> str:
    if not is_number(seconds):
        return "–"
    if seconds < 10:
        return f"{seconds:.1f}s"
    from .watch_format import format_elapsed

    return format_elapsed(seconds)


def _status_cell(row: BenchRow) -> str:
    icon = {"done": "✅", "failed": "❌", "cancelled": "⏹️"}.get(row.status, "⚠️")
    return f"{icon} {_clean(row.status)}"


def _team_cell(row: BenchRow) -> str:
    if row.mode == "mock":
        return "mock"
    counts = Counter(row.team.values())
    return ", ".join(f"{_clean(brain)} ×{n}" for brain, n in counts.items()) or "–"


def _tests_cell(row: BenchRow) -> str:
    counts = row.test_counts if isinstance(row.test_counts, dict) else {}
    values = [counts.get(k) for k in ("passed", "failed", "skipped")]
    if all(is_number(v) for v in values):
        return " / ".join(str(int(v)) for v in values)
    return {True: "passed", False: "FAILED"}.get(row.tests_passed, "–")


def _acceptance_cell(row: BenchRow) -> str:
    acc = row.acceptance
    if not acc.get("total"):
        return _clean(acc.get("skipped", "–"), 40) if acc.get("skipped") else "–"
    mark = "✅" if not acc.get("failed") else "❌"
    suffix = " (mock app)" if acc.get("source") == "mock app" else ""
    return f"{mark} {acc['passed']}/{acc['total']}{suffix}"


def _qa_cell(row: BenchRow) -> str:
    qa = row.qa
    if not qa.get("ran"):
        return "mock" if row.mode == "mock" else "–"
    text = f"{qa.get('found', 0)} found, {qa.get('left', 0)} left"
    return text + (" ✅" if qa.get("passed") else " ❌")


def _cost_cell(cost: Any, keep_alive: Any) -> str:
    from .cost import approx_usd

    if not is_number(cost):
        return "–"
    text = approx_usd(cost)
    if is_number(keep_alive) and keep_alive > 0:
        text += f" (+≤{approx_usd(keep_alive)} keep-alive)"
    return text


def _task_cell(row: BenchRow, out_dir: Path | None) -> str:
    title = _clean(row.title, 60)
    if out_dir is None or not row.example_path:
        return title
    target = Path(row.example_path)
    target = target if target.is_absolute() else Path.cwd() / target
    if not target.is_file():  # an example outside the working directory: no link rather than a broken one
        return title
    try:
        rel = Path(os.path.relpath(target.resolve(), out_dir.resolve())).as_posix()
    except ValueError:  # another drive on Windows
        return title
    return f"[{title}]({rel})" if not re.search(r"[\s()<>]", rel) else title


_HEADER = (
    "| Task | Status | Team | Elves | Tests (pass / fail / skip) | Acceptance | Conflicts | Heal rounds | QA bugs "
    "| Time | Cost (est.) | App | Report |\n"
    "|---|---|---|---:|---|---|---:|---:|---|---:|---|---|---|"
)
_PHASE_HEADER = (
    "| Task | " + " | ".join(label for _, label in PHASES) + " | total |\n"
    "|---|" + "---:|" * (len(PHASES) + 1)
)

_INTRO = """\
`elves bench` runs every task in `examples/` through the same pipeline as `elves run`, one job after another. \
After each job it reads the job's `result/summary.json` from the workshop disk, runs the example's \
`acceptance` checks against the live app URL, and rewrites this file and `docs/RESULTS.json`."""

_HOW_TO_READ = """\
## How to read the tables

- **Tests** are the `node:test` counts parsed from the final `npm test` in Santa's sandbox.
- **Acceptance** counts the example's `acceptance` checks that passed against the live app URL (plain HTTP \
requests from the laptop; no agent code runs locally). With `--mock` every job builds the fixed demo app, so the \
mock app's own checks run instead.
- **Conflicts** are merge conflicts Santa had to repair; **heal rounds** are Santa's repair rounds (at most 2).
- **QA bugs**: findings of the QA elf's first round, and how many were still open after its last round.
- **Cost** is the Archil compute estimate of `elves/cost.py` (sandbox minutes x vCPU and GiB hourly rates), not a \
bill; Claude usage is not included. Keep-alive is the most Santa's kept-up sandbox can add.
- App links work while Santa's sandbox stays up (`--keep-alive`); report links are seven-day share links, minted \
when the job ends: the Report column gives the last day each one works."""


def render_results_markdown(
    rows: Sequence[BenchRow],
    *,
    command: str = "",
    generated_at: str = "",
    out_dir: Path | None = None,
    note: str = "",
) -> str:
    """RESULTS.md; with no rows this is the committed template. ``note`` is a provenance paragraph under "Recorded"."""
    lines = ["# Elves bench results", "", _INTRO, ""]
    if not rows:
        lines += [
            "_No bench run has been recorded yet._ Record one with:",
            "",
            "```bash",
            "uv run elves bench --mock   # real Archil sandboxes, no Claude: every task builds the fixed demo app",
            "uv run elves bench          # Claude elves build every example task",
            "```",
            "",
            "## Results",
            "",
            _HEADER,
            "| – | – | – | – | – | – | – | – | – | – | – | – | – |",
            "",
            "## Time per phase",
            "",
            _PHASE_HEADER,
            "| – | " + " | ".join("–" for _ in range(len(PHASES) + 1)) + " |",
            "",
            _HOW_TO_READ,
            "",
        ]
        return "\n".join(lines)

    total = totals(rows)
    from .cost import approx_usd

    recorded = f"Recorded {_clean(generated_at)}" if generated_at else "Recorded"
    if command:
        recorded += f" with {_code(command)}"
    tests = total["tests"]
    acc = total["acceptance"]
    lines += [recorded + ".", ""]
    if note.strip():
        lines += [" ".join(note.split()), ""]
    lines += [
        f"**{total['done']}/{total['jobs']} jobs done** · tests {tests['passed']} passed, {tests['failed']} failed, "
        f"{tests['skipped']} skipped · acceptance {acc['passed']}/{acc['total']} checks · "
        f"{_plural(total['merge_conflicts'], 'conflict')} · {_plural(total['heal_rounds'], 'heal round')} · "
        f"{fmt_seconds(total['duration_seconds'])} in total · {approx_usd(total['cost_usd'])} Archil estimate",
        "",
        "## Results",
        "",
        _HEADER,
    ]
    for row in rows:
        cells = [
            _task_cell(row, out_dir),
            _status_cell(row),
            _team_cell(row),
            str(row.elves) if row.elves else "–",
            _tests_cell(row),
            _acceptance_cell(row),
            str(row.merge_conflicts),
            str(row.heal_rounds),
            _qa_cell(row),
            fmt_seconds(row.duration_seconds),
            _cost_cell(row.cost_usd, row.keep_alive_cost_usd),
            _link("app", row.app_url),
            _report_cell(row),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    if out_dir is not None and (out_dir / "demo-run" / "README.md").is_file():
        lines += ["", "Archived copies of the reports, readable after the links expire: [demo-run/](demo-run/README.md)."]
    lines += ["", "## Time per phase", "", _PHASE_HEADER]
    for row in rows:
        phases = [fmt_seconds(row.step_timings.get(key)) for key, _ in PHASES]
        lines.append(f"| {_clean(row.title, 60)} | " + " | ".join(phases) + f" | {fmt_seconds(row.duration_seconds)} |")
    lines += ["", "## Acceptance checks", ""]
    for row in rows:
        acc_row = row.acceptance
        head = f"- **{_clean(row.title, 60)}**"
        if row.job_id:
            head += f" (job {_code(row.job_id, 80)})"
        if not acc_row.get("total"):
            reason = acc_row.get("skipped") or "no checks ran"
            lines.append(f"{head}: {_clean(reason)}.")
        else:
            source = "mock app checks" if acc_row.get("source") == "mock app" else "checks from the example"
            lines.append(f"{head}: {acc_row['passed']}/{acc_row['total']} {source} passed.")
            for item in acc_row.get("results", []):
                if item.get("ok"):
                    continue
                lines.append(f"  - ❌ {_code(item.get('line', ''))}: {_clean(item.get('detail', ''), 200)}")
                if item.get("curl"):
                    lines.append(f"    reproduce: {_code(item['curl'], 400)}")
        if row.error:
            lines.append(f"  - error: {_clean(row.error, 300)}")
    receipt_rows = [row for row in rows if isinstance(row.receipts, dict) and row.receipts]
    if receipt_rows:
        lines += [
            "",
            "## Claim receipts",
            "",
            "Offline verification against stored disk and git bundle (`export/repo.bundle`) artifacts (`elves receipts JOB`):",
            "",
        ]
        if any("consistent" in (row.receipts or {}) for row in receipt_rows):
            lines += [
                "*Verified* means hard evidence (a recorded commit SHA, an attributed commit, a test run in the tool "
                "log); *consistent* means the evidence agrees but is indirect (for example a board says done and the "
                "branch exists, but no commit is attributed to that elf). Reproduce offline with `elves demo`.",
                "",
            ]
        for row in receipt_rows:
            rc = row.receipts or {}
            head = f"- **{_clean(row.title, 60)}**"
            if row.job_id:
                head += f" (job {_code(row.job_id, 80)})"
            # Rows recorded before the `consistent` verdict existed have no such count: keep their line as it was.
            consistent = f"{int(rc.get('consistent', 0))} consistent, " if "consistent" in rc else ""
            lines.append(
                f"{head}: {int(rc.get('total', 0))} claims checked "
                f"({int(rc.get('verified', 0))} verified, {consistent}{int(rc.get('contradicted', 0))} contradicted, "
                f"{int(rc.get('unverifiable', 0))} unverifiable)."
            )
    lines += ["", _HOW_TO_READ, ""]
    return "\n".join(lines)


def write_results(
    rows: Sequence[BenchRow],
    markdown_path: Path,
    json_path: Path | None,
    *,
    command: str = "",
    generated_at: str = "",
) -> None:
    """Write RESULTS.md (and RESULTS.json) through a temporary file, so readers never see half a file."""
    outputs = [(markdown_path, render_results_markdown(rows, command=command, generated_at=generated_at,
                                                       out_dir=markdown_path.parent))]
    if json_path is not None:
        document = results_document(rows, command=command, generated_at=generated_at)
        outputs.append((json_path, json.dumps(document, indent=2, ensure_ascii=False) + "\n"))
    for path, content in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temporary, path)


# ----------------------------------------------------------------------------- the bench loop


@dataclass
class BenchOptions:
    mock: bool = False
    elves: int | str = "auto"
    team: str | None = None
    allow_contained: bool = False
    enable_qa: bool = True
    keep_alive_minutes: int = DEFAULT_KEEP_ALIVE_MINUTES
    brain_timeout: int = 1200
    env_file: Path | None = None
    fail_fast: bool = False


def _read_job_state(disk: Any, job_id: str) -> tuple[dict[str, Any], Any]:
    from .workshop import read_job_meta, read_result

    try:
        summary = read_result(disk, job_id) or {}
    except Exception:
        summary = {}
    try:
        meta = read_job_meta(disk, job_id)
    except Exception:
        meta = None
    return summary, meta


def _acceptance_for(
    task: BenchTask, result: Any, row_elves: int | None, options: BenchOptions, fetch: Fetch
) -> dict[str, Any]:
    if options.mock:
        checks, source = mock_checks(row_elves), "mock app"
    else:
        checks, source = task.checks, "example"
    if not checks:
        return {"source": source, "skipped": "the example has no acceptance block", "total": 0}
    if getattr(result, "status", None) != "done":
        return {"source": source, "skipped": "the job did not finish", "total": 0}
    app_url = getattr(result, "app_url", None)
    if not app_url:
        return {"source": source, "skipped": "no app URL", "total": 0}
    if options.keep_alive_minutes <= 0:
        return {"source": source, "skipped": "the app was deleted with --keep-alive 0", "total": 0}
    return acceptance_summary(run_checks(app_url, checks, fetch=fetch), source)


def _error_row(task: BenchTask, options: BenchOptions, status: str, error: str) -> BenchRow:
    """A row for a job that never returned a result (it failed before starting, or Ctrl+C reached the bench)."""
    return BenchRow(
        example=task.name,
        title=task.title,
        example_path=display_path(task.path),
        status=status,
        mode="mock" if options.mock else "claude",
        error=error,
    )


def _friendly(exc: BaseException) -> str:
    from .errors import format_friendly_error

    message, hint = format_friendly_error(exc)
    return message + (f" Hint: {hint}" if hint else "")


def _rule_characters(console: Console) -> str:
    """A box-drawing rule where the console can encode it, else ASCII (a cp1252 pipe on Windows cannot)."""
    try:
        "─".encode(console.encoding or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return "-"
    return "─"


def run_bench(
    settings: Any,
    tasks: Sequence[BenchTask],
    options: BenchOptions,
    *,
    console: Console,
    client: Any = None,
    disk: Any = None,
    runner: Callable[..., Any] | None = None,
    fetch: Fetch = http_fetch,
    on_row: Callable[[list[BenchRow]], None] | None = None,
) -> list[BenchRow]:
    """Run every task in order through ``run_job`` and return one row per task that ran.

    ``on_row`` gets all rows so far after every job (the CLI rewrites the results files there). A cancelled job
    (Ctrl+C) ends the bench; ``fail_fast`` also ends it after the first job that is not ``done``.
    """
    from .run_summary import print_run_summary

    if runner is None:
        from .orchestrator import run_job as runner
    mode = "mock" if options.mock else "claude"
    rows: list[BenchRow] = []
    for number, task in enumerate(tasks, start=1):
        console.rule(Text(f"Bench {number}/{len(tasks)}: {task.title} ({task.name})", style="bold"),
                     characters=_rule_characters(console))
        try:
            result = runner(
                settings,
                task.text,
                elves=options.elves,
                team=options.team,
                allow_contained=options.allow_contained,
                enable_qa=options.enable_qa,
                mock=options.mock,
                keep_alive_minutes=options.keep_alive_minutes,
                brain_timeout=options.brain_timeout,
                env_file=options.env_file,
                console=console,
                client=client,
                disk=disk,
            )
        except KeyboardInterrupt:
            rows.append(_error_row(task, options, "cancelled", "cancelled by user"))
            if on_row:
                on_row(rows)
            break
        except Exception as exc:
            rows.append(_error_row(task, options, "error", _friendly(exc)))
            console.print(Text(f"Bench job failed before it started: {rows[-1].error}", style="red"), soft_wrap=True)
            if on_row:
                on_row(rows)
            if options.fail_fast:
                break
            continue
        print_run_summary(console, result)
        summary, meta = _read_job_state(disk, result.job_id) if disk is not None else ({}, None)
        row = build_row(task, result, summary, meta, mode=mode)
        row.acceptance = _acceptance_for(task, result, row.elves, options, fetch)
        rows.append(row)
        acc = row.acceptance
        if acc.get("total"):
            style = "green" if not acc["failed"] else "red"
            console.print(
                Text(f"Acceptance: {acc['passed']}/{acc['total']} checks passed against {row.app_url}", style=style),
                soft_wrap=True,
            )
            for item in acc["results"]:
                if not item["ok"]:
                    console.print(Text(f"  FAIL {item['line']}\n       {item['detail']}", style="red"), soft_wrap=True)
        elif acc.get("skipped"):
            console.print(Text(f"Acceptance checks skipped: {acc['skipped']}.", style="yellow"), soft_wrap=True)
        if on_row:
            on_row(rows)
        if row.status == "cancelled":
            break
        if options.fail_fast and row.status != "done":
            break
    return rows


def print_bench_table(console: Console, rows: Sequence[BenchRow]) -> None:
    """A short terminal summary of the bench (plain ASCII, so any console encoding can print it)."""
    from rich import box
    from rich.table import Table

    from .cost import approx_usd

    table = Table("Task", "Status", "Tests", "Acceptance", "QA bugs", "Time", "Cost", title="Elves bench",
                  box=box.ASCII)
    for row in rows:
        acc = row.acceptance
        if acc.get("total"):
            acceptance = Text(f"{acc['passed']}/{acc['total']}", style="green" if not acc["failed"] else "red")
        else:
            acceptance = Text(str(acc.get("skipped") or "-"), style="yellow")
        qa = row.qa
        table.add_row(
            Text(row.title[:40]),
            Text(row.status, style="green" if row.ok else "red"),
            _tests_cell(row).replace("–", "-"),
            acceptance,
            f"{qa.get('found', 0)} found, {qa.get('left', 0)} left" if qa.get("ran") else "-",
            fmt_seconds(row.duration_seconds).replace("–", "-"),
            approx_usd(row.cost_usd) if is_number(row.cost_usd) else "-",
        )
    console.print(table)


# ----------------------------------------------------------------------------- CLI


def _command_line(argv: Iterable[str]) -> str:
    """The bench command as recorded in the results; absolute paths become relative (or just the file name)."""
    words = []
    for arg in argv:
        if "=" in arg and arg.startswith("--"):
            flag, _, value = arg.partition("=")
            words.append(f"{flag}={_portable(value)}")
        else:
            words.append(_portable(arg))
    return " ".join(["elves", "bench", *(shlex.quote(w) for w in words)])


def _portable(arg: str) -> str:
    return display_path(Path(arg)) if Path(arg).is_absolute() else arg


def bench_command(
    examples: Optional[list[Path]] = typer.Argument(
        None, help="Example task files to run, in order (default: every examples/*.md, smallest first)."
    ),
    mock: bool = typer.Option(
        False, "--mock", help="Use scripted mock elves (no Claude): every job builds the fixed demo app."
    ),
    elves: str = typer.Option("auto", "--elves", help="Number of elves (1-19) or 'auto', for every task."),
    team: Optional[str] = typer.Option(None, "--team", help="Brain team spec for every task, e.g. claude:2,codex:2."),
    allow_contained: bool = typer.Option(
        False, "--allow-contained", help="Allow brains classified as contained instead of isolated."
    ),
    no_qa: bool = typer.Option(False, "--no-qa", help="Skip the QA elf after each job."),
    keep_alive: int = typer.Option(
        DEFAULT_KEEP_ALIVE_MINUTES, "--keep-alive", help="Minutes each app stays up after its job (checks need 1+)."
    ),
    timeout: int = typer.Option(1200, "--timeout", help="Per-elf brain timeout in seconds."),
    out: Path = typer.Option(DEFAULT_RESULTS_MD, "--out", help="Markdown results file."),
    json_out: Path = typer.Option(DEFAULT_RESULTS_JSON, "--json", help="JSON results file."),
    check_url: Optional[str] = typer.Option(
        None, "--check-url", help="Run no job: check one example (or, with --mock, the mock app) against this URL."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Run no job: validate the examples' acceptance checks and list them."
    ),
    fail_fast: bool = typer.Option(False, "--fail-fast", help="Stop after the first job that does not end done."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Run example tasks one after another and record the results in docs/RESULTS.md and JSON."""
    import sys

    from .cli import _fail, _fail_friendly, _parse_elves_option, console

    paths = list(examples) if examples else default_example_paths()
    if not paths:
        _fail("No example tasks found: pass task files or run from the repository root (examples/*.md).")
        return
    try:
        tasks = [load_bench_task(path) for path in paths]
    except (CheckSyntaxError, ValueError, FileNotFoundError) as exc:
        _fail(str(exc), soft_wrap=True)
        return

    if dry_run:
        for task in tasks:
            console.print(
                Text(f"{task.name}: {task.title} ({len(task.text):,} chars, {len(task.checks)} acceptance checks)",
                     style="bold"),
                soft_wrap=True,
            )
            for check in task.checks:
                console.print(Text(f"  {check.line}"), soft_wrap=True)
        if mock:
            console.print(Text("--mock: every job builds the fixed demo app, checked with:", style="bold"))
            for check in mock_checks(2):
                console.print(Text(f"  {check.line}"), soft_wrap=True)
        missing = [t.name for t in tasks if not t.checks]
        if missing:
            _fail(f"No acceptance block in: {', '.join(missing)}.", soft_wrap=True)
        return

    if check_url is not None:
        if not _SAFE_URL.fullmatch(check_url):
            _fail(f"--check-url must be an http(s) URL, got {check_url!r}.", soft_wrap=True)
            return
        if not mock and len(tasks) != 1:
            _fail("--check-url checks one example: pass exactly one task file (or --mock for the mock app).",
                  soft_wrap=True)
            return
        checks = mock_checks(2) if mock else tasks[0].checks
        results = run_checks(check_url, checks)
        for item in results:
            mark = Text("PASS ", style="green") if item.ok else Text("FAIL ", style="red")
            console.print(mark + Text(item.check.line), soft_wrap=True)
            if not item.ok:
                console.print(Text(f"     {item.detail}\n     {item.curl}", style="red"), soft_wrap=True)
        passed = sum(1 for r in results if r.ok)
        console.print(f"{passed}/{len(results)} acceptance checks passed against {escape(check_url)}.", soft_wrap=True)
        if passed != len(results):
            raise typer.Exit(1)
        return

    try:
        parsed_elves = _parse_elves_option(elves)
    except ValueError as exc:
        _fail(str(exc), soft_wrap=True)
        return
    if keep_alive < 0:
        _fail("--keep-alive must be 0 or more minutes.")
        return

    from . import preflight
    from .archil_client import create_client, open_workshop_disk
    from .config import load_settings

    try:
        settings = load_settings(env_file)
        preflight.check_run(settings, env_file, mock=mock)
        client = create_client(settings)
        disk = open_workshop_disk(settings)
    except Exception as exc:  # ConfigError, a failed preflight check or an unreachable Archil API
        _fail_friendly(exc)
        return
    if keep_alive == 0:
        console.print(Text("--keep-alive 0 deletes each app right away, so acceptance checks are skipped.",
                           style="yellow"), soft_wrap=True)
    options = BenchOptions(
        mock=mock,
        elves=parsed_elves,
        team=team,
        allow_contained=allow_contained,
        enable_qa=not no_qa,
        keep_alive_minutes=keep_alive,
        brain_timeout=timeout,
        env_file=env_file.resolve(),
        fail_fast=fail_fast,
    )
    command = _command_line(sys.argv[2:] if len(sys.argv) > 2 and sys.argv[1] == "bench" else [])
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def save(rows: list[BenchRow]) -> None:
        try:
            write_results(rows, out, json_out, command=command, generated_at=generated_at)
        except OSError as exc:
            console.print(Text(f"Could not write the results: {exc}", style="yellow"), soft_wrap=True)

    console.print(
        Text(f"Bench: {len(tasks)} task(s), {'mock' if mock else 'Claude'} mode, results in {out} and {json_out}.",
             style="bold"),
        soft_wrap=True,
    )
    try:
        rows = run_bench(settings, tasks, options, console=console, client=client, disk=disk, on_row=save)
    except KeyboardInterrupt:
        console.print(Text(f"Bench interrupted; finished jobs are recorded in {out}.", style="yellow"),
                      soft_wrap=True)
        raise typer.Exit(130) from None
    console.print()
    print_bench_table(console, rows)
    console.print(f"Results written to {escape(str(out))} and {escape(str(json_out))}.", soft_wrap=True)
    if len(rows) < len(tasks) or not all(row.ok for row in rows):
        raise typer.Exit(1)
