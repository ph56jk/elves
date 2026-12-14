"""Offline tests for ``elves.receipts`` claim extraction, verification, reporting, and CLI output."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent
from elves.pull import bundle_key
from elves.receipts import BundleFacts, inspect_bundle_facts, verify_job_receipts
from elves.report import ReportData, collect_report_data, render_report_html
from elves.report_md import render_report_markdown
from elves.workshop import (
    job_prefix,
    post_chat,
    update_board,
    write_job_meta,
    write_result,
    write_task,
)
from tests.fakes import MemDisk


def _build_bundle(tmp_path: Path) -> tuple[bytes, str, str]:
    repo = tmp_path / "repo-src"
    repo.mkdir()
    env = {
        "GIT_AUTHOR_NAME": "Elves",
        "GIT_AUTHOR_EMAIL": "elves@example.invalid",
        "GIT_COMMITTER_NAME": "Elves",
        "GIT_COMMITTER_EMAIL": "elves@example.invalid",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    (repo / "lib").mkdir()
    (repo / "tests").mkdir()
    (repo / "lib" / "draw.js").write_text("export function draw() {}\n", encoding="utf-8")
    (repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(repo), "checkout", "-b", "elf-1/draw"], check=True, capture_output=True)
    (repo / "tests" / "draw.test.js").write_text("import { draw } from '../lib/draw.js';\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add draw tests"], check=True, capture_output=True, env=env)
    sha_elf1 = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "merge", "--no-ff", "elf-1/draw", "-m", "Merge elf-1/draw"], check=True, capture_output=True, env=env)
    bundle = tmp_path / "repo.bundle"
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bundle), "--all"], check=True, capture_output=True)
    return bundle.read_bytes(), sha_elf1[:7], sha_elf1


def test_inspect_bundle_facts_and_verified_claims(tmp_path):
    bundle_bytes, short_sha, full_sha = _build_bundle(tmp_path)
    disk = MemDisk()
    job_id = "20261211-receipt-ok"
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")

    facts = inspect_bundle_facts(disk, job_id)
    assert facts.available
    assert full_sha in facts.commit_shas
    assert "main" in facts.branches and "elf-1/draw" in facts.branches
    assert {"lib/draw.js", "package.json", "tests/draw.test.js"} <= facts.head_files

    data = ReportData(
        job_id=job_id,
        meta=JobMetadata(job_id=job_id, task="Demo", created_at="now", status="done", tests_passed=True),
        summary={
            "status": "done",
            "tests_passed": True,
            "test_counts": {"passed": 12, "failed": 0, "skipped": 0, "total": 12},
            "app_url": "https://3000-demo.example.invalid",
            "commits_by_agent": {"elf-1": [f"{short_sha} add draw tests"]},
            "ownership_checks": [
                {
                    "agent": "elf-1",
                    "branch": "elf-1/draw",
                    "touched": ["tests/draw.test.js"],
                    "owned": ["tests/draw.test.js"],
                    "violations": [],
                    "clean": True,
                }
            ],
            "qa_rounds": [{"round": 1, "passed": True, "checks_run": 15, "findings": []}],
        },
        board=[
            BoardEntry(agent="elf-1", status="done", summary="draw pushed"),
            BoardEntry(agent="santa", status="done", summary="live"),
            BoardEntry(agent="qa-elf", status="done", summary="QA round 1 passed"),
        ],
        chat=[
            ChatMessage(ts_ms=1000, agent="santa", message="Plan ready: @elf-1 takes draw."),
            ChatMessage(
                ts_ms=2000,
                agent="elf-1",
                message=(
                    f"@santa pushed to elf-1/draw at {short_sha}: has lib/draw.js, package.json, tests/draw.test.js. "
                    "node --test tests/draw.test.js: 9 pass, 0 fail. (GET /, public/index.html not on my branch.)"
                ),
            ),
            ChatMessage(ts_ms=3000, agent="santa", message="The app is live at https://3000-demo.example.invalid"),
            ChatMessage(ts_ms=4000, agent="qa-elf", message="QA round 1 passed (15 checks): ok."),
        ],
        tool_logs={
            "elf-1": [LogEvent(ts_ms=1500, agent="elf-1", tool="bash", args={"command": "node --test"}, ok=True)]
        },
    )

    rep = verify_job_receipts(data, bundle_facts=facts)
    assert rep.bundle_inspected
    assert rep.total >= 10
    assert rep.contradicted == 0
    assert rep.unverifiable == 0
    # elf-1's own-branch count is backed only by a test command in its tool log, which does not record the result
    assert [c.verdict for c in rep.claims if c.kind == "tests"] == ["consistent"]
    assert rep.verified == rep.total - 1
    assert rep.chat_verdict(0) is None  # Santa's Plan ready announcement ignored
    assert rep.chat_verdict(1) == "consistent"
    assert not any(c.claim == "public/index.html" for c in rep.claims)


def test_receipts_detects_contradicted_claims_and_board_lies(tmp_path):
    bundle_bytes, _short_sha, _full_sha = _build_bundle(tmp_path)
    disk = MemDisk()
    job_id = "20261211-receipt-bad"
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")
    facts = inspect_bundle_facts(disk, job_id)

    data = ReportData(
        job_id=job_id,
        meta=JobMetadata(job_id=job_id, task="Demo", created_at="now", status="done", tests_passed=True),
        summary={
            "status": "done",
            "tests_passed": True,
            "test_counts": {"passed": 10, "failed": 0, "skipped": 0, "total": 10},
            "app_url": "https://3000-real.example.invalid",
            "commits_by_agent": {"elf-1": ["1234abc legit"]},
            "ownership_checks": [
                {
                    "agent": "elf-1",
                    "branch": "elf-1/draw",
                    "touched": ["lib/draw.js", "package.json"],
                    "owned": ["lib/draw.js"],
                    "violations": ["package.json"],
                    "clean": False,
                }
            ],
            "qa_rounds": [{"round": 1, "passed": False, "checks_run": 8, "findings": ["broken"]}],
        },
        board=[
            BoardEntry(agent="elf-1", status="done", summary="clean done"),
            BoardEntry(agent="elf-2", status="done", summary="no commits at all"),
            BoardEntry(agent="qa-elf", status="done", summary="all passed"),
        ],
        chat=[
            ChatMessage(
                ts_ms=2000,
                agent="elf-2",
                message=(
                    "@santa pushed elf-2/hallucinated at bad1234; has src/ghost.js; "
                    "passed 99 tests with 0 failures (key-secret123456)."
                ),
            ),
            ChatMessage(ts_ms=3000, agent="elf-1", message="8 pass, 0 fail on branch."),
            ChatMessage(ts_ms=4000, agent="santa", message="The app is live at https://3000-fake.example.invalid"),
            ChatMessage(ts_ms=5000, agent="qa-elf", message="QA round 1 passed (99 checks)."),
        ],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1000, agent="elf-1", tool="read_file", args={"path": "lib/draw.js"}, ok=True),
                LogEvent(ts_ms=1100, agent="elf-1", tool="bash", args={"command": "ls lib"}, ok=True),
            ]
        },
    )

    rep = verify_job_receipts(data, bundle_facts=facts)
    by_kind_verdict = {(c.agent, c.kind, c.verdict) for c in rep.claims}
    assert ("elf-2", "branch", "contradicted") in by_kind_verdict
    assert ("elf-2", "commit", "contradicted") in by_kind_verdict
    assert ("elf-2", "file", "contradicted") in by_kind_verdict
    assert ("elf-2", "tests", "contradicted") in by_kind_verdict
    assert ("elf-1", "tests", "contradicted") in by_kind_verdict  # bash calls logged, none of them a test run
    assert ("santa", "app_url", "contradicted") in by_kind_verdict
    assert ("qa-elf", "qa", "contradicted") in by_kind_verdict
    assert ("elf-1", "done", "contradicted") in by_kind_verdict  # ownership violation
    assert ("elf-2", "done", "contradicted") in by_kind_verdict  # zero commits/branches
    assert ("qa-elf", "done", "contradicted") in by_kind_verdict  # qa_rounds failed
    assert "key-secret123456" not in json.dumps(rep.to_dict())

    html = render_report_html(data)
    assert "<h2>Receipts</h2>" in html
    assert "receipt-badge" in html
    assert "contradicted" in html
    assert "key-secret123456" not in html

    md = render_report_markdown(data)
    assert "## Receipts" in md
    assert "| bad1234" not in md  # wrapped in claim column as commit bad1234
    assert "commit bad1234" in md
    assert "key-secret123456" not in md


def test_receipts_marks_claims_unverifiable_without_truth_sources():
    data = ReportData(
        job_id="20261211-unverifiable",
        chat=[
            ChatMessage(
                ts_ms=1000,
                agent="elf-1",
                message="pushed elf-1/work at abc1234, has server.js, 5 pass, 0 fail.",
            )
        ],
        board=[BoardEntry(agent="elf-1", status="done", summary="done")],
    )
    rep = verify_job_receipts(data)
    assert rep.total == 5
    assert rep.unverifiable == 5
    assert rep.verified == 0 and rep.contradicted == 0


def test_collect_report_data_and_cli_receipts_json_and_table(tmp_path, monkeypatch):
    bundle_bytes, short_sha, _full_sha = _build_bundle(tmp_path)
    disk = MemDisk()
    job_id = "20261211-cli-receipts"
    write_task(disk, job_id, "Build demo")
    write_job_meta(disk, JobMetadata(job_id=job_id, task="Build demo", created_at="now", status="done", tests_passed=True))
    write_result(
        disk,
        job_id,
        {
            "status": "done",
            "tests_passed": True,
            "test_counts": {"passed": 10, "failed": 0, "skipped": 0, "total": 10},
            "commits_by_agent": {"elf-1": [f"{short_sha} add draw tests"]},
        },
    )
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")
    update_board(disk, job_id, "elf-1", "done", "done")
    post_chat(disk, job_id, "elf-1", f"pushed elf-1/draw at {short_sha}; npm test passed 10 tests with 0 failures.\x1b]52;c;xx\x07")
    assert f"{job_prefix(job_id)}/meta.json" in disk.store

    collected = collect_report_data(disk, job_id)
    assert collected.receipts is not None and collected.receipts.contradicted == 0 and collected.receipts.verified >= 3
    # elf-1's own-branch count only agrees with Santa's final integration run: consistent, not verified
    assert [c.verdict for c in collected.receipts.claims if c.kind == "tests"] == ["consistent"]

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    runner = CliRunner()
    res_table = runner.invoke(cli.app, ["receipts", job_id])
    assert res_table.exit_code == 0, res_table.output
    assert "verified" in res_table.output and "\x1b]52" not in res_table.output

    res_json = runner.invoke(cli.app, ["receipts", job_id, "--json"])
    assert res_json.exit_code == 0, res_json.output
    parsed = json.loads(res_json.output)
    assert parsed["job_id"] == job_id
    assert parsed["bundle_inspected"] is True
    assert parsed["counts"]["verified"] >= 3 and parsed["counts"]["consistent"] >= 1


def test_receipts_verifies_all_digit_and_all_alpha_known_short_shas():
    facts = BundleFacts(
        available=True,
        commit_shas={"1234567" + "a" * 33, "abcdefa" + "0" * 33},
    )
    data = ReportData(
        job_id="20261211-all-digit-sha",
        chat=[
            ChatMessage(
                ts_ms=1000,
                agent="elf-1",
                message="pushed at 1234567 and commit abcdefa; ignore date at 20261211 and word at decafed.",
            )
        ],
    )
    rep = verify_job_receipts(data, bundle_facts=facts)
    commit_claims = {(c.claim, c.verdict) for c in rep.claims if c.kind == "commit"}
    assert commit_claims == {("commit 1234567", "verified"), ("commit abcdefa", "verified")}
    assert rep.contradicted == 0

    no_bundle_data = ReportData(
        job_id="20261211-all-digit-sha-summary",
        summary={"commits_by_agent": {"elf-1": ["7654321 init"]}},
        chat=[ChatMessage(ts_ms=1000, agent="elf-1", message="committed at 7654321, note date at 20261211.")],
    )
    rep_summary = verify_job_receipts(no_bundle_data)
    assert {(c.claim, c.verdict) for c in rep_summary.claims if c.kind == "commit"} == {
        ("commit 7654321", "verified")
    }
    assert rep_summary.contradicted == 0
