"""The summary box printed at the end of ``elves run``: app, dashboard, report, time and cost in one place.

The box is framed by horizontal rules only and every line is printed with soft wrapping, so long share URLs are
never broken up by box borders and can be copied straight from the terminal. Only ASCII is used inside the box,
and the rules fall back to ``-`` when the terminal's encoding has no box-drawing characters.

The QR code of the live app is drawn black on white whatever the terminal theme (phone cameras expect dark modules
on a light quiet zone), and only when the terminal is wide enough to show it without wrapping.
"""

from __future__ import annotations

from rich.console import Console
from rich.text import Text

from .cost import approx_usd
from .models import RunResult
from .qr import render_terminal_qr
from .report_visuals import format_test_counts
from .run_progress import rule_characters
from .term import terminal_safe
from .watch_format import BAD_STYLE, OK_STYLE, format_elapsed

_LABEL_WIDTH = 10
_QR_INDENT = 12
_QR_STYLE = "color(16) on color(231)"  # #000000 on #ffffff from the 256-colour cube, which themes do not remap
# (step_timings key, phase name as printed by `elves run`)
_PHASE_TIMINGS = (
    ("init_s", "init"),
    ("plan_s", "plan"),
    ("spawn_s", "spawn"),
    ("work_s", "work"),
    ("integrate_s", "integrate"),
    ("showtime_s", "showtime"),
    ("report_s", "report"),
)


def _time_text(seconds: float) -> str:
    text = format_elapsed(seconds)
    return text if seconds < 60 else f"{text} ({seconds:.0f}s)"


def _offline(url: str, kept: bool) -> str:
    return url if kept else f"{url} (offline now: Santa's sandbox was deleted)"


def _phases_text(step_timings: dict[str, float]) -> str:
    """``plan 1m 05s, work 4m 10s, ...``: where the time went, in the order the phases ran (ASCII only)."""
    parts = [
        f"{name} {format_elapsed(float(step_timings[key]))}"
        for key, name in _PHASE_TIMINGS
        if isinstance(step_timings.get(key), (int, float)) and step_timings[key] >= 0
    ]
    return ", ".join(parts) if len(parts) > 1 else ""


def _qa_text(rounds: list[dict]) -> str:
    """One line for every QA elf round: ``round 1: 2 findings (@elf-2), repaired; round 2: passed (6 checks)``."""
    parts: list[str] = []
    for entry in rounds:
        number = entry.get("round", len(parts) + 1)
        findings = entry.get("findings") or []
        checks = int(entry.get("checks_run") or 0)
        if entry.get("passed"):
            text = f"round {number}: passed ({checks} checks)"
            if findings:
                text += f", {len(findings)} non-blocking finding{'s' if len(findings) != 1 else ''} noted"
        else:
            owners = ", ".join(dict.fromkeys(f"@{f['owner']}" for f in findings if f.get("owner")))
            text = f"round {number}: {len(findings)} finding{'s' if len(findings) != 1 else ''}"
            text += f" ({owners})" if owners else ""
            repaired = bool(findings) and all(f.get("repaired") for f in findings)
            text += ", repaired by Santa" if repaired else f" in {checks} checks"
        parts.append(text)
    return "; ".join(parts)


def summary_rows(result: RunResult) -> list[tuple[str, str]]:
    """``(label, value)`` rows of the summary box, in display order."""
    keep_alive_minutes = int(getattr(result, "keep_alive_minutes", 0) or 0)
    kept = keep_alive_minutes > 0
    status = str(getattr(result, "status", "unknown"))
    tests_passed = getattr(result, "tests_passed", None)
    if tests_passed is True:
        status += ", tests passed"
    elif tests_passed is False:
        status += ", tests FAILED"
    counts_text = format_test_counts(getattr(result, "test_counts", None))
    if counts_text:
        status += f" ({counts_text.replace(' · ', ', ')})"
    app_url = getattr(result, "app_url", None)
    dashboard_url = getattr(result, "dashboard_url", None)
    report_url = getattr(result, "report_url", None)
    duration_seconds = float(getattr(result, "duration_seconds", 0.0) or 0.0)
    cost_usd = getattr(result, "cost_usd", None)
    sandbox_minutes = float(getattr(result, "sandbox_minutes", 0.0) or 0.0)
    keep_alive_cost_usd = float(getattr(result, "keep_alive_cost_usd", 0.0) or 0.0)
    error = getattr(result, "error", None)
    rows = [("Status", status)]
    qa_text = _qa_text(list(getattr(result, "qa_rounds", None) or []))
    if qa_text:
        rows.append(("QA", qa_text))
    rows += [
        ("App", _offline(app_url, kept) if app_url else "-"),
        ("Dashboard", _offline(dashboard_url, kept) if dashboard_url else "-"),
        ("Report", report_url or "-"),
        ("Time", _time_text(duration_seconds)),
    ]
    phases = _phases_text(dict(getattr(result, "step_timings", None) or {}))
    if phases:
        rows.append(("Phases", phases))
    if cost_usd is None:
        rows.append(("Cost", "-"))
    else:
        cost = f"{approx_usd(cost_usd)} Archil compute estimate ({sandbox_minutes:.1f} sandbox-min"
        if keep_alive_cost_usd > 0:
            cost += f"; keep-alive adds up to {approx_usd(keep_alive_cost_usd)}"
        rows.append(("Cost", cost + ")"))
    if kept:
        rows.append(("Stays up", f"about {keep_alive_minutes} min (app and dashboard), then Archil deletes it"))
    if error:
        rows.append(("Error", error))
    bundle = getattr(result, "bundle_key", None)
    if bundle:
        rows.append(("Pull", f"uv run elves pull {getattr(result, 'job_id', '')}"))
    return rows


def _print_qr(console: Console, url: str, *, unicode: bool) -> None:
    """The app URL as a QR code under the box labels, black on white; skipped if it would wrap."""
    colored = console.color_system is not None and not console.no_color
    qr_text = render_terminal_qr(url, unicode=unicode, border=2 if colored else 1, trim=not colored)
    lines = qr_text.splitlines()
    if not lines:
        return
    indent = _QR_INDENT if max(len(line) for line in lines) + _QR_INDENT <= console.width else 0
    if max(len(line) for line in lines) + indent > console.width:
        console.print(" QR         (widen the terminal to show the QR code of the app)", style="dim", soft_wrap=True)
        return
    console.print(" QR         Scan to open temporary demo app on your phone", style="bold", soft_wrap=True)
    for qr_line in lines:
        line = Text(" " * indent)
        line.append(qr_line, style=_QR_STYLE if colored else "")
        console.print(line, soft_wrap=False, no_wrap=True, crop=False)


def print_run_summary(console: Console, result: RunResult, *, show_qr: bool = False) -> None:
    """Print the summary box for a finished run."""
    style = OK_STYLE if result.status == "done" else BAD_STYLE
    line_chars = rule_characters(console)
    console.print()
    console.rule(Text(f"Elves run summary: {result.job_id}", style=f"bold {style}"), characters=line_chars, style=style)
    for label, raw_value in summary_rows(result):
        value = terminal_safe(raw_value)  # the error row carries agent output (brain tails, git messages)
        line = Text()
        line.append(f" {label:<{_LABEL_WIDTH}} ", style="bold")  # bold label only, not the value
        if value.startswith(("https://", "http://")):
            url = value.split(" ", 1)[0]
            line.append(url, style=f"link {url}")
            line.append(value[len(url):])
        else:
            line.append(value, style=BAD_STYLE if label == "Error" else style if label == "Status" else "")
        console.print(line, soft_wrap=True)
    app_url = str(getattr(result, "app_url", "") or "")
    keep_alive = int(getattr(result, "keep_alive_minutes", 0) or 0)
    if show_qr and result.status == "done" and keep_alive > 0 and app_url.startswith(("http://", "https://")):
        _print_qr(console, app_url, unicode=(line_chars == "─"))
    console.rule(characters=line_chars, style=style)
