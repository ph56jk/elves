"""Edge-case tests for deterministic patch notes: empty/failed jobs, missing commits, injection and ``--repo``."""

from __future__ import annotations

import unicodedata

from elves.models import BoardEntry, IntegrationConfig, JobMetadata, TaskSpec, WorkshopPlan
from elves.patch_notes import read_patch_notes, render_patch_notes, write_patch_notes
from elves.report import ReportData, render_report_html
from elves.workshop import MAX_DOC_BYTES
from tests.fakes import MemDisk


def _meta(job_id: str, *, status: str = "done", repo_info: dict | None = None) -> JobMetadata:
    return JobMetadata(
        job_id=job_id,
        task="Edge-case task",
        created_at="2026-12-14T00:00:00Z",
        status=status,
        tests_passed=status == "done",
        repo_info=repo_info,
    )


def _plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="One elf owns the app.",
        contract="Keep the app working.",
        tasks=[TaskSpec(id="app", agent="elf-1", title="Build app", instructions="Build it", owns=["app.js"])],
        integration=IntegrationConfig(install="npm install", test="pytest -q", start="npm start", port=3000),
    )


def _unsafe_control_chars(text: str) -> list[str]:
    return [
        char
        for char in text
        if char not in "\n\t" and unicodedata.category(char) in {"Cc", "Cf", "Cs"}
    ]


def test_empty_job_renders_unknown_status_and_honest_empty_sections():
    notes = render_patch_notes(ReportData(job_id="20261214-empty"))

    assert notes.startswith("# Patch Notes: 20261214-empty\n")
    assert "Job `20261214-empty` · Status: `unknown`" in notes
    assert "_No agent commits recorded._" in notes
    assert "- Result: **not run**" in notes
    assert "- Merge conflicts: 0 · Repair rounds: 0" in notes
    assert "- None recorded." in notes
    assert "## PR description" not in notes

    disk = MemDisk()
    assert write_patch_notes(disk, "20261214-empty") == notes
    assert read_patch_notes(disk, "20261214-empty") == notes


def test_failed_job_error_is_redacted_one_line_control_free_and_bounded():
    secret = "sk-ant-1234567890abcdef"
    error = f"boom {secret} \x1b[31m\u202e\n" + ("x" * 400)
    data = ReportData(
        job_id="20261214-failed",
        meta=_meta("20261214-failed", status="failed"),
        summary={"status": "failed", "tests_passed": False, "error": error},
    )

    notes = render_patch_notes(data)

    assert "Job `20261214-failed` · Status: `failed`" in notes
    assert "- Result: **FAIL**" in notes
    error_line = next(line for line in notes.splitlines() if line.startswith("- Run error: "))
    assert error_line.endswith("...")
    assert secret not in notes
    assert not _unsafe_control_chars(notes)


def test_no_commits_still_describes_board_and_planned_files_without_commit_claims():
    data = ReportData(
        job_id="20261214-no-commits",
        meta=_meta("20261214-no-commits"),
        plan=_plan(),
        summary={"status": "failed", "tests_passed": False, "commits_by_agent": {}},
        board=[BoardEntry(agent="elf-1", status="blocked", summary="blocked before the first commit")],
    )

    notes = render_patch_notes(data)

    assert "### elf-1 — Build app" in notes
    assert "- Board: `blocked` — blocked before the first commit" in notes
    assert "- Files planned (1): `app.js`" in notes
    assert "- Commits:" not in notes
    assert "_No agent commits recorded._" not in notes


def test_huge_file_lists_are_capped_while_the_total_count_stays_visible():
    files = [f"src/file-{index:04d}.py" for index in range(250)]
    data = ReportData(
        job_id="20261214-many-files",
        summary={
            "status": "done",
            "ownership_checks": [{"agent": "elf-1", "touched": files, "violations": [], "clean": True}],
        },
    )

    notes = render_patch_notes(data)
    file_line = next(line for line in notes.splitlines() if line.startswith("- Files changed "))

    assert file_line.startswith("- Files changed (250):")
    assert "`src/file-0099.py`" in file_line
    assert "`src/file-0100.py`" not in file_line
    assert "150 more not shown" in file_line
    assert len(file_line) < 5_000


def test_file_list_large_enough_to_pass_the_document_read_limit_still_roundtrips():
    files = [f"src/{index:04d}-" + ("x" * 1800) + ".py" for index in range(2500)]
    data = ReportData(
        job_id="20261214-oversize-files",
        summary={
            "status": "done",
            "ownership_checks": [{"agent": "elf-1", "touched": files, "violations": [], "clean": True}],
        },
    )
    disk = MemDisk()

    written = write_patch_notes(disk, data.job_id, data)

    assert len(written.encode("utf-8")) <= MAX_DOC_BYTES
    assert "more not shown" in written
    assert read_patch_notes(disk, data.job_id) == written


def test_unicode_injection_is_neutralised_everywhere_it_appears_in_report_html():
    payload = (
        "<script>alert(1)</script> ![x](javascript:alert(1)) [click](https://evil.example) "
        "`close` \x1b[31m\x1b]8;;https://evil.example\aLINK\x1b]8;;\a "
        "\u202eREVERSED\u202c\u200b é🎄"
    )
    data = ReportData(
        job_id="20261214-injection",
        meta=_meta("20261214-injection"),
        summary={
            "status": "done",
            "tests_passed": True,
            "commits_by_agent": {"elf-1": ["abc1234 fix: " + payload, "`abc1234` fix: boundary`"]},
        },
        board=[BoardEntry(agent="elf-1", status="done", summary=payload, brain="claude")],
    )

    notes = render_patch_notes(data)
    html = render_report_html(data)

    assert "é🎄" in notes
    assert not _unsafe_control_chars(notes)
    board_line = next(line for line in notes.splitlines() if line.startswith("- Board: "))
    assert "\\<script\\>" in board_line
    assert "\\[click\\]" in board_line
    assert "\\`close\\`" in board_line
    assert "![x](javascript:alert" not in board_line
    commit_line = next(line for line in notes.splitlines() if "abc1234 fix:" in line)
    assert "``abc1234 fix:" in commit_line
    assert commit_line.endswith("``")
    boundary_line = next(line for line in notes.splitlines() if "fix: boundary" in line)
    assert boundary_line == "  - `` `abc1234` fix: boundary` ``"
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "é🎄" in html
    assert not _unsafe_control_chars(html)


def test_lone_surrogates_are_removed_instead_of_breaking_patch_notes_writes():
    data = ReportData(
        job_id="20261214-surrogate",
        summary={"status": "done", "commits_by_agent": {"elf-1": ["abc1234 lone \ud800 surrogate"]}},
    )
    disk = MemDisk()

    written = write_patch_notes(disk, data.job_id, data)

    assert "\ud800" not in written
    assert "abc1234 lone surrogate" in written
    assert read_patch_notes(disk, data.job_id) == written


def test_repo_pr_description_neutralises_board_summary_markdown():
    payload = "<script>alert(1)</script> [click](https://evil.example)"
    job_id = "20261214-repo-injection"
    data = ReportData(
        job_id=job_id,
        meta=_meta(job_id, repo_info={"url": "https://github.com/acme/demo.git", "default_branch": "main"}),
        summary={"status": "done", "tests_passed": True},
        board=[BoardEntry(agent="elf-1", status="done", summary=payload)],
    )

    section = render_patch_notes(data).split("## PR description", 1)[1]
    bullet = next(line for line in section.splitlines() if line.startswith("- **elf-1**"))

    assert "\\<script\\>" in bullet
    assert "\\[click\\]" in bullet
    assert "<script>alert(1)</script> [click](https://evil.example)" not in bullet


def test_repo_pr_description_block_is_complete_even_without_commits():
    job_id = "20261214-repo-edges"
    repo_info = {"url": "https://github.com/acme/demo.git", "default_branch": "main", "shallow": True}
    data = ReportData(
        job_id=job_id,
        task="Patch notes PR edge case",
        meta=_meta(job_id, repo_info=repo_info),
        summary={"status": "failed", "tests_passed": False},
    )

    notes = render_patch_notes(data)

    assert "Repo: `https://github.com/acme/demo.git` · Base branch: `main`" in notes
    assert "## PR description" in notes
    section = notes.split("## PR description", 1)[1]
    assert "### Summary" in section
    assert "- Task: Patch notes PR edge case" in section
    assert "- Base branch: `main`" in section
    assert "### What changed" in section
    assert "- See commits listed above." in section
    assert "### Testing" in section
    assert "- Integration tests: **FAIL**" in section
    assert "### Notes" in section
    assert f"elves pull {job_id}" in section
