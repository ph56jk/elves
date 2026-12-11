"""Offline tests for deterministic ``PATCH_NOTES.md`` generation, report embedding, and ``elves pull``."""

from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.models import (
    BoardEntry,
    IntegrationConfig,
    JobMetadata,
    TaskSpec,
    WorkshopPlan,
)
from elves.patch_notes import (
    PATCH_NOTES_FILENAME,
    patch_notes_key,
    read_patch_notes,
    render_patch_notes,
    write_patch_notes,
)
from elves.pull import bundle_key, pull_job
from elves.report import ReportData, publish_report, render_report_html
from elves.workshop import job_prefix, write_job_meta, write_plan, write_result, write_task
from tests.fakes import MemDisk


def _sample_data(*, with_repo: bool = False, with_qa_findings: bool = True) -> ReportData:
    repo_info = (
        {
            "url": "https://user:ghp_secretToken123456@github.com/acme/demo.git",
            "default_branch": "main",
            "shallow": True,
            "file_count": 12,
        }
        if with_repo
        else None
    )
    qa_rounds = (
        [
            {
                "round": 1,
                "status": "failed",
                "checks_run": 10,
                "findings": [
                    {
                        "mention": "@elf-2",
                        "text": "POST /api/draw returned 500 on empty input (key-topsecret999)",
                        "repaired": True,
                    }
                ],
            }
        ]
        if with_qa_findings
        else [{"round": 1, "passed": True, "checks_run": 14, "findings": []}]
    )
    return ReportData(
        job_id="20261211-patch-demo",
        task="Build Secret Santa app\nsk-ant-supersecret123456",
        meta=JobMetadata(
            job_id="20261211-patch-demo",
            task="Build Secret Santa app",
            created_at="2026-12-11T00:00:00Z",
            mode="claude",
            elves_count=2,
            status="done",
            tests_passed=True,
            repo_info=repo_info,
        ),
        plan=WorkshopPlan(
            summary="Two elves build core + API.",
            contract="Contract text",
            tasks=[
                TaskSpec(id="draw", agent="elf-1", title="Draw logic", instructions="Write draw", owns=["lib/draw.js"]),
                TaskSpec(id="api", agent="elf-2", title="HTTP server", instructions="Write server", owns=["server.js"]),
            ],
            integration=IntegrationConfig(install="npm install", test="npm test", start="npm start", port=3000),
        ),
        summary={
            "status": "done",
            "tests_passed": True,
            "test_counts": {"passed": 18, "failed": 0, "skipped": 1, "total": 19},
            "merge_conflicts": [],
            "heal_rounds": 1,
            "repo_info": repo_info,
            "commits_by_agent": {
                "elf-1": ["111aaaa Implement draw logic"],
                "elf-2": ["222bbbb Add HTTP routes"],
                "santa": ["333cccc Merge elf-1/draw"],
            },
            "ownership_checks": [
                {
                    "agent": "elf-1",
                    "branch": "elf-1/draw",
                    "touched": ["lib/draw.js"] if not with_qa_findings else ["lib/draw.js", "tests/draw.test.js"],
                    "owned": ["lib/draw.js"],
                    "violations": [] if not with_qa_findings else ["tests/draw.test.js"],
                    "clean": not with_qa_findings,
                },
                {
                    "agent": "elf-2",
                    "branch": "elf-2/api",
                    "touched": ["server.js"],
                    "owned": ["server.js"],
                    "violations": [],
                    "clean": True,
                },
            ],
            "qa_rounds": qa_rounds,
        },
        board=[
            BoardEntry(agent="elf-1", status="done", summary="draw ready", brain="claude"),
            BoardEntry(agent="elf-2", status="done", summary="server ready", brain="codex"),
        ],
    )


def _make_git_bundle(tmp_path: Path) -> bytes:
    src = tmp_path / "src-repo"
    src.mkdir()
    env = {
        "GIT_AUTHOR_NAME": "Elves",
        "GIT_AUTHOR_EMAIL": "elves@example.invalid",
        "GIT_COMMITTER_NAME": "Elves",
        "GIT_COMMITTER_EMAIL": "elves@example.invalid",
    }
    subprocess.run(["git", "init", "-b", "main", str(src)], check=True, capture_output=True)
    (src / "server.js").write_text("console.log('hi');\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "commit", "-m", "initial commit"], check=True, capture_output=True, env=env)
    bundle = tmp_path / "repo.bundle"
    subprocess.run(["git", "-C", str(src), "bundle", "create", str(bundle), "--all"], check=True, capture_output=True)
    return bundle.read_bytes()


def test_render_patch_notes_is_deterministic_grouped_and_redacted():
    data = _sample_data(with_repo=False, with_qa_findings=True)
    first = render_patch_notes(data)
    second = render_patch_notes(data)
    assert first == second
    assert "## Changes" in first
    assert "### elf-1 [claude] — Draw logic" in first
    assert "### elf-2 [codex] — HTTP server" in first
    assert "### santa (integration)" in first
    assert "111aaaa Implement draw logic" in first
    assert "`lib/draw.js`, `tests/draw.test.js`" in first
    assert "Ownership guard violations: `tests/draw.test.js`" in first
    assert "## Tests" in first
    assert "PASS (18 passed · 0 failed · 1 skipped)" in first
    assert "`npm test`" in first
    assert "## Known issues" in first
    assert "@elf-2 POST /api/draw returned 500 on empty input" in first
    assert "key-topsecret999" not in first
    assert "sk-ant-supersecret123456" not in first
    assert "[REDACTED]" in first
    assert "## PR description" not in first


def test_render_patch_notes_includes_pr_description_only_when_repo_info_present():
    with_repo = render_patch_notes(_sample_data(with_repo=True, with_qa_findings=False))
    assert "## PR description" in with_repo
    assert "### Summary" in with_repo
    assert "### What changed" in with_repo
    assert "### Testing" in with_repo
    assert "No open QA findings (QA round 1 passed, 14 checks)." in with_repo
    assert "ghp_secretToken123456" not in with_repo
    assert "https://[REDACTED]@github.com/acme/demo.git" in with_repo


def test_publish_report_writes_patch_notes_embeds_html_and_pull_exports_it(tmp_path, monkeypatch):
    disk = MemDisk()
    data = _sample_data(with_repo=True)
    job_id = data.job_id
    write_task(disk, job_id, data.task)
    assert data.meta is not None and data.plan is not None
    write_job_meta(disk, data.meta)
    write_plan(disk, job_id, data.plan)
    write_result(disk, job_id, data.summary)
    disk.put_object(f"{job_prefix(job_id)}/board/elf-1.json", data.board[0].model_dump_json().encode(), "application/json")
    disk.put_object(bundle_key(job_id), _make_git_bundle(tmp_path), "application/octet-stream")

    share_url = publish_report(disk, job_id)
    assert share_url
    stored_notes = read_patch_notes(disk, job_id)
    assert stored_notes is not None
    assert patch_notes_key(job_id) in disk.store
    assert "## PR description" in stored_notes

    html = disk.get_object(f"{job_prefix(job_id)}/result/report.html").decode("utf-8")
    assert "<h2>Patch notes</h2>" in html
    assert "## Changes" in html
    assert "<h2>Patch notes</h2>" in render_report_html(data)

    dest = tmp_path / "pulled"
    pulled = pull_job(disk, job_id, dest=dest)
    assert pulled.patch_notes_path == dest.resolve() / PATCH_NOTES_FILENAME
    assert pulled.patch_notes_path.read_text(encoding="utf-8") == stored_notes

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)
    cli_dest = tmp_path / "cli-pulled"
    res = CliRunner().invoke(cli.app, ["pull", job_id, str(cli_dest)])
    assert res.exit_code == 0, res.output
    assert f"Patch notes: {cli_dest.resolve() / PATCH_NOTES_FILENAME}" in res.output


def test_write_patch_notes_handles_missing_disk_object_on_read():
    disk = MemDisk()
    assert read_patch_notes(disk, "20261211-missing") is None
    data = _sample_data(with_repo=False)
    written = write_patch_notes(disk, data.job_id, data)
    assert read_patch_notes(disk, data.job_id) == written
