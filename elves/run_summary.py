"""The summary box printed at the end of ``elves run``: app, dashboard, report, time and cost in one place.

The box is framed by horizontal rules only and every line is printed with soft wrapping, so long share URLs are
never broken up by box borders and can be copied straight from the terminal. Only ASCII is used inside the box,
and the rules fall back to ``-`` when the terminal's encoding has no box-drawing characters.
"""

from __future__ import annotations

from rich.console import Console
from rich.text import Text

from .cost import approx_usd
from .models import RunResult
from .qr import render_terminal_qr
from .report_visuals import format_test_counts
from .term import terminal_safe
from .watch_format import format_elapsed

_LABEL_WIDTH = 10


def _time_text(seconds: float) -> str:
    text = format_elapsed(seconds)
    return text if seconds < 60 else f"{text} ({seconds:.0f}s)"


def _offline(url: str, kept: bool) -> str:
    return url if kept else f"{url} (offline now: Santa's sandbox was deleted)"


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
    rows = [
        ("Status", status),
        ("App", _offline(app_url, kept) if app_url else "-"),
        ("Dashboard", _offline(dashboard_url, kept) if dashboard_url else "-"),
        ("Report", report_url or "-"),
        ("Time", _time_text(duration_seconds)),
    ]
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


def _rule_characters(console: Console) -> str:
    try:
        "─".encode(console.encoding or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return "-"
    return "─"


def print_run_summary(console: Console, result: RunResult, *, show_qr: bool = False) -> None:
    """Print the summary box for a finished run."""
    style = "green" if result.status == "done" else "red"
    line_chars = _rule_characters(console)
    console.print()
    console.rule(Text(f"Elves run summary: {result.job_id}", style=f"bold {style}"), characters=line_chars, style=style)
    for label, raw_value in summary_rows(result):
        value = terminal_safe(raw_value)  # the error row carries agent output (brain tails, git messages)
        line = Text(f" {label:<{_LABEL_WIDTH}} ", style="bold")
        if value.startswith(("https://", "http://")):
            url = value.split(" ", 1)[0]
            line.append(url, style=f"link {url}")
            line.append(value[len(url):])
        else:
            line.append(value, style="red" if label == "Error" else "")
        console.print(line, soft_wrap=True)
    app_url = str(getattr(result, "app_url", "") or "")
    keep_alive = int(getattr(result, "keep_alive_minutes", 0) or 0)
    if show_qr and result.status == "done" and keep_alive > 0 and app_url.startswith(("http://", "https://")):
        qr_text = render_terminal_qr(app_url, unicode=(line_chars == "─"))
        if qr_text:
            console.print(" QR         Scan to open temporary demo app on your phone", style="bold")
            for qr_line in qr_text.splitlines():
                console.print(f"            {qr_line}", soft_wrap=False)
    console.rule(characters=line_chars, style=style)
