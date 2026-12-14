"""The read-only reviewer of a one-elf ``--review`` team (``reviewer-<slot>``) in report.html, report.md and PATCH_NOTES.md.

It chats, updates the board and logs tool calls under its own name, so the reports still show it there and in the
reviews table, but it has no task, branch or commits: it is not counted as an elf nor listed as a worker.
A malformed ``reviews`` entry in summary.json never breaks the reviews table.
"""

from __future__ import annotations

import pytest

from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, TaskSpec, WorkshopPlan
from elves.patch_notes import render_patch_notes
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.review import is_reviewer_identity, pick_reviewer

REVIEWER = pick_reviewer("elf-1", "claude", {"elf-1": "claude"}, ["claude"])[0]
T0 = 1_765_670_400_000


def _review_job(reviewer: str = REVIEWER, **summary_over) -> ReportData:
    """elf-1's job reviewed by ``reviewer``; without ``sandboxes_used``, as the live dashboard renders it mid-run."""
    summary = {
        "status": "done",
        "tests_passed": True,
        "commits_by_agent": {"elf-1": ["abc1234 feat: api"], "santa": ["def5678 Merge elf-1/api"]},
        "reviews": [
            {
                "agent": "elf-1",
                "author_brain": "claude",
                "branch": "elf-1/api",
                "task_id": "api",
                "reviewer": reviewer,
                "reviewer_brain": "claude",
                "verdict": "approve",
                "findings": [],
                "revised": False,
                "duration_s": 4.2,
            }
        ],
    }
    summary.update(summary_over)
    return ReportData(
        job_id="20261214-one-elf-review",
        task="Build a tiny API",
        meta=JobMetadata(
            job_id="20261214-one-elf-review",
            task="Build a tiny API",
            created_at="2026-12-14T00:00:00Z",
            mode="claude",
            elves_count=1,
            status="done",
            tests_passed=True,
            team={"elf-1": "claude"},
        ),
        plan=WorkshopPlan(
            summary="One elf builds the API.",
            contract="# Contract",
            tasks=[TaskSpec(id="api", agent="elf-1", title="API", instructions="Write the API", owns=["server.js"])],
        ),
        summary=summary,
        board=[
            BoardEntry(agent="elf-1", status="done", summary="api ready"),
            BoardEntry(agent=reviewer, status="done", summary="reviewed the api branch"),
        ],
        chat=[
            ChatMessage(ts_ms=T0, agent="santa", message="@elf-1 takes the API"),
            ChatMessage(ts_ms=T0 + 1000, agent="elf-1", message="API ready"),
            ChatMessage(ts_ms=T0 + 2000, agent=reviewer, message="@elf-1 looks good to me"),
        ],
        tool_logs={
            "elf-1": [LogEvent(ts_ms=T0 + 500, agent="elf-1", tool="write_file", args={"path": "server.js"})],
            reviewer: [LogEvent(ts_ms=T0 + 1500, agent=reviewer, tool="read_file", args={"path": "server.js"})],
        },
    )


def _md_section(md: str, heading: str) -> str:
    return md.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_fixture_reviewer_is_the_reviewer_only_identity():
    assert REVIEWER == "reviewer-elf-1" and is_reviewer_identity(REVIEWER)


def test_report_html_does_not_count_the_reviewer_as_an_elf_but_still_shows_it():
    html = render_report_html(_review_job())

    assert '<div class="k">Elves</div><div class="v">1</div>' in html
    assert '<div class="k">Sandboxes</div><div class="v">2</div>' in html  # santa + elf-1 (the reviewer used elf-1's)
    board = html.split("<h2>Board</h2>", 1)[1].split("</table>", 1)[0]
    chat = html.split("<h2>Chat</h2>", 1)[1].split("<h2>", 1)[0]
    reviews = html.split("<h2>Reviews</h2>", 1)[1].split("</table>", 1)[0]
    assert f">{REVIEWER}</span>" in board and "reviewed the api branch" in board
    assert f">{REVIEWER}</span>" in chat and "looks good to me" in chat
    assert f"<code>{REVIEWER} [claude]</code>" in reviews


def test_report_markdown_does_not_count_the_reviewer_as_an_elf_but_still_shows_it():
    md = render_report_markdown(_review_job())

    assert "| Elves | 1 |" in md
    assert "| Sandboxes | 2 |" in md
    assert f"| {REVIEWER} | done | reviewed the api branch |" in _md_section(md, "Board")
    assert f"| {REVIEWER} | @elf-1 looks good to me |" in _md_section(md, "Chat timeline")
    assert f"| {REVIEWER} (claude) | elf-1/api | approve |" in _md_section(md, "Reviews")


def test_patch_notes_do_not_list_the_reviewer_as_a_worker():
    repo_info = {"url": "https://github.com/acme/api.git", "default_branch": "main"}
    notes = render_patch_notes(_review_job(repo_info=repo_info))

    changes = _md_section(notes, "Changes")
    assert "### elf-1 [claude] — API" in changes
    assert REVIEWER not in changes
    what_changed = notes.split("\n### What changed\n", 1)[1].split("\n### ", 1)[0]
    assert "- **elf-1**: API" in what_changed
    assert REVIEWER not in what_changed


def test_a_teammate_slot_that_reviews_stays_a_worker():
    reviewer, _brain = pick_reviewer("elf-1", "claude", {"elf-1": "claude", "elf-2": "codex"}, ["claude", "codex"])
    assert reviewer == "elf-2" and not is_reviewer_identity(reviewer)
    report = _review_job(reviewer)

    assert '<div class="k">Elves</div><div class="v">2</div>' in render_report_html(report)
    assert "| Elves | 2 |" in render_report_markdown(report)
    assert "### elf-2" in _md_section(render_patch_notes(report), "Changes")


@pytest.mark.parametrize("findings", [3, True, "src/api.js:8 handle the empty body", {"file": "src/api.js"}])
def test_reviews_tables_survive_findings_that_are_not_a_list(findings):
    report = _review_job()
    review = {**report.summary["reviews"][0], "verdict": "request_changes", "findings": findings}
    report.summary["reviews"] = ["not a review entry", review]

    html = render_report_html(report)
    md = render_report_markdown(report)

    reviews_html = html.split("<h2>Reviews</h2>", 1)[1].split("</table>", 1)[0]
    assert reviews_html.count("<tr>") == 2  # the header and the one dict entry
    assert '<span class="pill failed">request_changes</span></td><td><span class="muted">none</span></td>' in reviews_html
    assert "| elf-1/api | request_changes | none | no |" in _md_section(md, "Reviews")


def test_reviews_tables_keep_the_dict_findings_of_a_findings_list():
    report = _review_job()
    finding = {"file": "src/api.js", "line": 8, "severity": "high", "summary": "handle the empty body"}
    report.summary["reviews"][0].update(verdict="request_changes", findings=[finding, "stray text", 7])

    reviews_html = render_report_html(report).split("<h2>Reviews</h2>", 1)[1].split("</table>", 1)[0]
    assert "<li><code>high</code> src/api.js:8 &mdash; handle the empty body</li>" in reviews_html
    assert "stray text" not in reviews_html
    md_reviews = _md_section(render_report_markdown(report), "Reviews")
    assert "| request_changes | \\[high\\] src/api.js:8: handle the empty body | no |" in md_reviews
