"""Regression tests for defensive edges in report visualisation helpers."""

from __future__ import annotations

import math
from datetime import timezone

import pytest

import elves.report_visuals as visuals
from elves.models import JobMetadata, LogEvent
from elves.report import ReportData
from elves.report_visuals import (
    format_offset,
    parse_test_counts,
    render_merge_graph_html,
    render_timeline_svg,
    report_origin_ms,
    safe_int,
)

T0 = 1_765_357_200_000  # 2025-12-10T09:00:00Z


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_safe_int_rejects_non_finite_floats(value):
    assert safe_int(value, default=7) == 7


@pytest.mark.parametrize(
    "output",
    [
        pytest.param("# suites 4\n", id="node-suites-only"),
        pytest.param("1 deselected in 0.01s\n", id="pytest-deselected-only"),
        pytest.param("      Tests  1 pending (1)\n", id="vitest-unknown-outcome"),
        pytest.param("Ran 5 tests in 0.002s\n", id="unittest-missing-result"),
        pytest.param("Ran 5 tests in 0.002s\n\n\n\n\nOK\n", id="unittest-distant-result"),
    ],
)
def test_incomplete_runner_summaries_do_not_fabricate_test_results(output):
    assert parse_test_counts(output) is None


def test_naive_created_at_is_interpreted_as_utc():
    data = ReportData(
        job_id="naive-time",
        meta=JobMetadata(job_id="naive-time", task="t", created_at="2025-12-10T09:00:00"),
    )
    assert report_origin_ms(data) == T0


def test_unrepresentable_creation_time_falls_back_to_the_first_activity(monkeypatch):
    """Windows-style timestamp range errors must not discard an otherwise valid timeline."""

    class BrokenTimestamp:
        tzinfo = timezone.utc

        def timestamp(self):
            raise OSError("timestamp out of range")

    class BrokenDateTime:
        @staticmethod
        def fromisoformat(_value):
            return BrokenTimestamp()

    monkeypatch.setattr(visuals, "datetime", BrokenDateTime)
    data = ReportData(
        job_id="broken-clock",
        meta=JobMetadata(job_id="broken-clock", task="t", created_at="2025-12-10T09:00:00Z"),
        tool_logs={"elf-1": [LogEvent(ts_ms=T0 + 1_000, agent="elf-1", tool="bash", duration_ms=1_000)]},
    )
    assert report_origin_ms(data) == T0


def test_timeline_ignores_events_without_a_positive_end_timestamp():
    data = ReportData(
        job_id="unstamped",
        tool_logs={"elf-1": [LogEvent(ts_ms=0, agent="elf-1", tool="bash", duration_ms=500)]},
    )
    assert render_timeline_svg(data, ["elf-1"]) == ""


def test_format_offset_keeps_hours_and_minutes_for_long_runs():
    assert format_offset(3661) == "1h 01m"
    assert format_offset(100_000) == "27h 46m"


def test_very_long_timeline_keeps_the_axis_readable():
    data = ReportData(
        job_id="long-run",
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=T0 + 1_000, agent="elf-1", tool="bash", duration_ms=1_000),
                LogEvent(ts_ms=T0 + 100_000_000, agent="elf-1", tool="read_file", duration_ms=1_000),
            ]
        },
    )
    svg = render_timeline_svg(data, ["elf-1"])
    assert svg and svg.count('class="tl-axis"') <= 10


def test_merge_graph_without_known_agents_still_escapes_and_renders():
    out = render_merge_graph_html("* 1a2b3c4 initial <b>commit</b>\n", [])
    assert '<span class="gh">1a2b3c4</span>' in out
    assert "&lt;b&gt;commit&lt;/b&gt;" in out and "<b>" not in out
    assert 'class="chip"' not in out


def test_merge_graph_ignores_empty_decoration_entries():
    out = render_merge_graph_html("* 1a2b3c4 (HEAD -> main,) subject\n", ["elf-1"])
    assert out.count('<span class="gref') == 1
    assert '<span class="gref head">HEAD -&gt; main</span>' in out
    assert '<span class="gref"></span>' not in out
