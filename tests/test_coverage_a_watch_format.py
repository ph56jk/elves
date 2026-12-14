"""Regression tests for rare fallback paths in watch formatting."""

import math

from elves.watch_format import ASCII_GLYPHS, UNICODE_GLYPHS, qa_status


def test_unknown_statuses_use_the_visible_fallback_glyph():
    """A future or misspelled task state must still leave a visible mark in the DAG strip."""
    assert UNICODE_GLYPHS.status("paused") == "·"
    assert ASCII_GLYPHS.status("") == "-"
    assert ASCII_GLYPHS.status(None) == "-"


def test_qa_status_tolerates_non_finite_and_non_numeric_summary_metadata():
    """Malformed summary.json values (JSON parsers can produce NaN) must not crash the watch view."""
    status = qa_status(
        [],
        {},
        job_status="done",
        qa_rounds=[{"round": math.nan, "passed": True, "checks_run": "not-a-number", "findings": []}],
    )
    assert status is not None
    assert (status.round, status.state, status.checks, status.findings, status.owners) == (1, "passed", 0, 0, ())
