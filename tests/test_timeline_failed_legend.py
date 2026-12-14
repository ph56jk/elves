"""Cycle-9 rank judge (rank-4): the report's Timeline puts red ▲ marks on all six elves of real Run #10 under a
legend that only says "failed call". All 15 were one tool, chat_say(attach_commit=true), refused by a bridge bug
fixed later (2f2c0e4): the legend now says so, so the marks read as one cause, not six elves in trouble."""

from __future__ import annotations

import re

from elves.models import LogEvent
from elves.report import ReportData, collect_report_data, render_report_html
from elves.report_visuals import _SVG_W, failed_call_legend, render_timeline_svg
from elves.snapshot import bundled_snapshots, load_snapshot

T0 = 1_765_357_200_000


def test_the_legend_names_the_tool_when_one_tool_made_every_failed_call() -> None:
    assert failed_call_legend({"chat_say": 15}) == "failed call (15, all chat_say)"
    assert failed_call_legend({"bash": 1}) == "failed call (bash)"
    assert failed_call_legend({"bash": 2, "chat_say": 1}) == "failed call (3)"
    assert failed_call_legend({"x" * 40: 2}) == f"failed call (2, all {'x' * 23}…)"


def _legends(svg: str) -> list[tuple[float, str]]:
    return [(float(x), label) for x, label in re.findall(r'<text class="tl-legend" x="([\d.]+)"[^>]*>([^<]*)</text>', svg)]


def test_the_timeline_counts_failed_calls_per_tool_and_escapes_the_tool_name() -> None:
    data = ReportData(
        job_id="legend",
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=T0 + 1_000, agent="elf-1", tool="read_file", duration_ms=500),
                LogEvent(ts_ms=T0 + 2_000, agent="elf-1", tool="<b>x</b>", duration_ms=500, ok=False),
                LogEvent(ts_ms=T0 + 3_000, agent="elf-1", tool="<b>x</b>", duration_ms=500, ok=False),
            ],
            "elf-2": [LogEvent(ts_ms=T0 + 2_500, agent="elf-2", tool="bash", duration_ms=500)],
        },
    )
    svg = render_timeline_svg(data, ["elf-1", "elf-2"])
    assert _legends(svg)[-1][1] == "failed call (2, all &lt;b&gt;x&lt;/b&gt;)"
    assert "<b>" not in svg
    clean = ReportData(job_id="ok", tool_logs={"elf-1": [LogEvent(ts_ms=T0, agent="elf-1", tool="bash", duration_ms=9)]})
    assert "failed call" not in render_timeline_svg(clean, ["elf-1"])


def test_real_run_10s_timeline_says_its_15_marks_are_all_chat_say_and_the_legend_fits() -> None:
    path = next(path for path in bundled_snapshots() if path.name.startswith("20261210-1622Z"))
    snapshot = load_snapshot(path)
    html = render_report_html(collect_report_data(snapshot.disk(), snapshot.job_id))
    svg = html[html.index('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860'): html.index("</svg>", html.index("<h2>Timeline</h2>"))]
    assert svg.count('class="tl-fail-mark"') == 15 + 1  # one per failed call, plus the legend's own mark
    legends = _legends(svg)
    assert legends[-1][1] == "failed call (15, all chat_say)"
    x, label = legends[-1]
    assert x + len(label) * 6.6 <= _SVG_W, "the legend stays inside the SVG"
