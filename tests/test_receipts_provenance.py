"""Agent-written vs orchestrator-written provenance in receipts."""

from __future__ import annotations

import io
import json
from pathlib import Path

from rich.console import Console

from elves.models import BoardEntry, ChatMessage
from elves.receipts import BundleFacts, ClaimReceipt, ReceiptsReport, format_receipts_table, verify_job_receipts
from elves.report import ReportData, collect_report_data, render_report_html
from elves.report_md import render_report_markdown
from elves.snapshot import load_snapshot

_URL = "https://3000-demo.example.invalid"
_ELF1_SHORT = "abc1234"
_ELF2_SHORT = "def5678"
_ELF1_SHA = _ELF1_SHORT + "0" * 33
_ELF2_SHA = _ELF2_SHORT + "0" * 33


def _claim(verdict: str, provenance: str) -> ClaimReceipt:
    return ClaimReceipt(
        source="chat",
        source_index=0,
        agent="elf-1",
        kind="tests",
        claim=f"{provenance} {verdict}",
        verdict=verdict,
        evidence="evidence",
        provenance=provenance,
    )


def test_summary_line_shows_the_run10_style_agent_orchestrator_split():
    claims = (
        [_claim("verified", "agent") for _ in range(58)]
        + [_claim("consistent", "agent") for _ in range(17)]
        + [_claim("verified", "orchestrator") for _ in range(18)]
    )
    report = ReceiptsReport(job_id="job-provenance", bundle_inspected=True, claims=claims)

    assert report.provenance_counts() == {
        "agent": {"total": 75, "verified": 58, "consistent": 17, "contradicted": 0, "unverifiable": 0},
        "orchestrator": {"total": 18, "verified": 18, "consistent": 0, "contradicted": 0, "unverifiable": 0},
    }
    assert report.summary_line() == (
        "93 claims: 75 agent (58 verified, 17 consistent), 18 orchestrator (18 verified); 0 contradicted, 0 unverifiable"
    )
    assert json.dumps(report.to_dict())


def _provenance_job() -> tuple[ReportData, BundleFacts]:
    facts = BundleFacts(
        available=True,
        commit_shas=frozenset({_ELF1_SHA, _ELF2_SHA}),
        branches=frozenset({"main", "elf-1/store", "elf-2/children-api"}),
    )
    data = ReportData(
        job_id="job-provenance-lines",
        summary={
            "status": "done",
            "tests_passed": True,
            "test_counts": {"passed": 42, "failed": 0, "skipped": 0, "total": 42},
            "app_url": _URL,
            "commits_by_agent": {
                "elf-1": [f"{_ELF1_SHORT} implement store"],
                "elf-2": [f"{_ELF2_SHORT} implement children api"],
            },
            "ownership_checks": [
                {"agent": "elf-1", "branch": "elf-1/store", "touched": [], "violations": [], "clean": True},
                {"agent": "elf-2", "branch": "elf-2/children-api", "touched": [], "violations": [], "clean": True},
            ],
            "qa_rounds": [{"round": 1, "passed": True, "checks_run": 15, "findings": []}],
        },
        board=[
            BoardEntry(agent="elf-1", status="done", summary="store committed and pushed"),
            BoardEntry(agent="elf-2", status="done", summary="children-api committed and pushed"),
            BoardEntry(agent="qa-elf", status="done", summary="QA round 1 passed: no findings"),
            BoardEntry(agent="santa", status="done", summary=f"app live at {_URL}"),
        ],
        chat=[
            ChatMessage(ts_ms=1000, agent="elf-1", message=f"pushed elf-1/store at {_ELF1_SHORT}: 9 pass, 0 fail."),
            ChatMessage(ts_ms=2000, agent="santa", message="Merged @elf-1/store, @elf-2/children-api. Tests PASSED."),
            ChatMessage(ts_ms=3000, agent="santa", message=f"The app is live at {_URL}"),
            ChatMessage(ts_ms=4000, agent="qa-elf", message="QA round 1 passed (15 checks): all checks passed."),
        ],
    )
    return data, facts


def test_orchestrator_written_merge_app_qa_and_board_lines_are_tagged():
    data, facts = _provenance_job()
    report = verify_job_receipts(data, bundle_facts=facts)

    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 0} == {"agent"}
    merge_claims = [item for item in report.claims if item.source == "chat" and item.source_index == 1]
    assert len(merge_claims) == 3  # two branch claims plus the integration Tests PASSED claim
    assert {item.provenance for item in merge_claims} == {"orchestrator"}
    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 2} == {"orchestrator"}
    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 3} == {"orchestrator"}

    board_provenance = {
        (item.source_index, item.agent): item.provenance for item in report.claims if item.source == "board"
    }
    assert board_provenance == {
        (0, "elf-1"): "orchestrator",
        (1, "elf-2"): "orchestrator",
        (2, "qa-elf"): "agent",  # the independent QA elf writes its own board row
        (3, "santa"): "orchestrator",
    }
    assert report.provenance_counts()["agent"]["total"] == 4
    assert report.provenance_counts()["orchestrator"]["total"] == 8
    assert all("provenance" in item for item in report.to_dict()["claims"])


def test_agent_written_lookalikes_and_freeform_board_summaries_stay_agent_written():
    data, facts = _provenance_job()
    data.chat[1].message = "I think I merged @elf-1/store and the result is Tests PASSED."
    data.chat[2].message = f"The app is live at {_URL} unless the sandbox was stopped."
    data.chat[3].message = "I checked the app myself: QA round 1 passed (15 checks) is my conclusion."
    data.board[0].summary = "store committed and pushed."
    data.board[3].summary = "done"

    report = verify_job_receipts(data, bundle_facts=facts)

    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 1} == {"agent"}
    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 2} == {"agent"}
    assert {item.provenance for item in report.claims if item.source == "chat" and item.source_index == 3} == {"agent"}
    board_provenance = {
        (item.source_index, item.agent): item.provenance for item in report.claims if item.source == "board"
    }
    assert board_provenance[(0, "elf-1")] == "agent"
    assert board_provenance[(3, "santa")] == "agent"


def test_reports_render_the_orchestrator_provenance_tag_and_split():
    data, facts = _provenance_job()
    data.receipts = verify_job_receipts(data, bundle_facts=facts)

    html = render_report_html(data)
    assert "(orchestrator)" in html
    assert "8 orchestrator (8 verified)" in html

    markdown = render_report_markdown(data)
    assert "8 orchestrator (8 verified)" in markdown
    assert "santa (orchestrator)" in markdown

    terminal = Console(file=io.StringIO(), width=140, color_system=None)
    terminal.print(format_receipts_table(data.receipts))
    assert "santa (orchestrator)" in terminal.file.getvalue()


def test_bundled_run10_recording_reproduces_the_priority_split_exactly():
    root = Path(__file__).resolve().parents[1]
    snapshot = load_snapshot(root / "elves" / "demo_data" / "20261210-1622Z-north-pole-workshop-dashboard.snapshot.json.gz")

    report = collect_report_data(snapshot.disk(), snapshot.job_id).receipts

    assert report.provenance_counts() == {
        "agent": {"total": 75, "verified": 58, "consistent": 17, "contradicted": 0, "unverifiable": 0},
        "orchestrator": {"total": 18, "verified": 18, "consistent": 0, "contradicted": 0, "unverifiable": 0},
    }
    assert report.summary_line() == (
        "93 claims: 75 agent (58 verified, 17 consistent), 18 orchestrator (18 verified); 0 contradicted, 0 unverifiable"
    )
