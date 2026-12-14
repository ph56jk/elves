"""Review tables keep the recorded reason when a requested revision does not land."""

from __future__ import annotations

from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown


def _report() -> ReportData:
    return ReportData(
        job_id="review-revision",
        task="Build an API",
        summary={
            "status": "done",
            "reviews": [
                {
                    "agent": "elf-1",
                    "branch": "elf-1/api",
                    "reviewer": "reviewer-elf-1",
                    "reviewer_brain": "claude",
                    "verdict": "request_changes",
                    "findings": [],
                    "revised": False,
                    "revision_reason": "the revision pushed no new commit to origin/elf-1/api",
                },
                {
                    "agent": "elf-2",
                    "branch": "elf-2/ui",
                    "reviewer": "reviewer-elf-2",
                    "reviewer_brain": "claude",
                    "verdict": "request_changes",
                    "findings": [],
                    "revised": False,
                    "revision_cancelled": True,
                },
            ],
        },
    )


def _html_reviews(html: str) -> str:
    return html.split("<h2>Reviews</h2>", 1)[1].split("</table>", 1)[0]


def _md_reviews(md: str) -> str:
    return md.split("\n## Reviews\n", 1)[1].split("\n## ", 1)[0]


def test_report_html_keeps_the_recorded_revision_failure_reason_and_cancellation():
    reviews = _html_reviews(render_report_html(_report()))

    assert "the revision pushed no new commit to origin/elf-1/api" in reviews
    assert "cancelled" in reviews


def test_report_markdown_keeps_the_recorded_revision_failure_reason_and_cancellation():
    reviews = _md_reviews(render_report_markdown(_report()))

    assert "the revision pushed no new commit to origin/elf-1/api" in reviews
    assert "cancelled" in reviews


def test_revision_reason_is_html_escaped():
    report = _report()
    report.summary["reviews"][0]["revision_reason"] = "revision failed: <script>alert(1)</script>"

    reviews = _html_reviews(render_report_html(report))

    assert "<script>alert(1)</script>" not in reviews
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in reviews
