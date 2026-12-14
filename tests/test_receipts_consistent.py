"""The ``consistent`` receipts verdict: indirect evidence is never shown as ``verified``."""

from __future__ import annotations

import json

from elves.bench import BenchRow, render_results_markdown
from elves.models import ChatMessage
from elves.receipts import ClaimReceipt, ReceiptsReport, format_receipts_table, overall_verdict
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown


def _claim(verdict: str, index: int = 0, kind: str = "tests") -> ClaimReceipt:
    return ClaimReceipt(
        source="chat", source_index=index, agent="elf-1", kind=kind, claim=f"{kind} {verdict}",
        verdict=verdict, evidence=f"evidence for {verdict}",
    )


def test_overall_verdict_prefers_contradicted_then_consistent_then_verified():
    assert overall_verdict([]) is None
    assert overall_verdict(["verified", "unverifiable"]) == "verified"
    assert overall_verdict(["verified", "consistent", "unverifiable"]) == "consistent"
    assert overall_verdict(["consistent", "contradicted", "verified"]) == "contradicted"
    assert overall_verdict(["unverifiable"]) == "unverifiable"


def test_report_counts_and_json_include_consistent():
    rep = ReceiptsReport(
        job_id="20261214-consistent",
        bundle_inspected=True,
        claims=[_claim("verified"), _claim("consistent", 1), _claim("consistent", 1), _claim("unverifiable", 2)],
    )
    assert (rep.verified, rep.consistent, rep.contradicted, rep.unverifiable) == (1, 2, 0, 1)
    assert rep.summary_line() == "4 claims: 1 verified, 2 consistent, 0 contradicted, 1 unverifiable"
    assert rep.to_dict()["counts"] == {"total": 4, "verified": 1, "consistent": 2, "contradicted": 0, "unverifiable": 1}
    assert rep.chat_verdict(0) == "verified"
    assert rep.chat_verdict(1) == "consistent"
    assert rep.chat_verdict(3) is None
    json.dumps(rep.to_dict())
    assert format_receipts_table(rep).row_count == 4


def test_html_and_markdown_reports_label_consistent_claims_without_calling_them_verified():
    data = ReportData(
        job_id="20261214-consistent-report",
        chat=[
            ChatMessage(ts_ms=1000, agent="elf-1", message="first"),
            ChatMessage(ts_ms=2000, agent="elf-1", message="second"),
        ],
    )
    data.receipts = ReceiptsReport(
        job_id=data.job_id,
        bundle_inspected=True,
        claims=[_claim("consistent", 0), _claim("verified", 1), _claim("consistent", 1)],
    )
    html = render_report_html(data)
    assert 'class="pill planning receipt-badge" title="tests consistent: consistent">1 consistent</span>' in html
    assert ">1 consistent · 1 verified</span>" in html
    assert "1 verified &middot; 2 consistent &middot; 0 contradicted &middot; 0 unverifiable" in html
    assert '<span class="pill planning">consistent</span>' in html
    assert ">0 unverifiable</span>" not in html

    md = render_report_markdown(data)
    assert "3 claims: 1 verified, 2 consistent, 0 contradicted, 0 unverifiable" in md


def test_bench_results_show_consistent_only_for_rows_that_recorded_it():
    old = BenchRow(example="a.md", title="Old run", job_id="20261210-old", receipts={"total": 38, "verified": 38, "contradicted": 0, "unverifiable": 0})
    new = BenchRow(
        example="b.md", title="New run", job_id="20261214-new",
        receipts={"total": 10, "verified": 6, "consistent": 3, "contradicted": 0, "unverifiable": 1},
    )
    text = render_results_markdown([old, new])
    assert "38 claims checked (38 verified, 0 contradicted, 0 unverifiable)." in text
    assert "10 claims checked (6 verified, 3 consistent, 0 contradicted, 1 unverifiable)." in text
