import json
import re

from elves.models import BoardEntry, ChatMessage, IntegrationConfig, JobMetadata, LogEvent, TaskSpec, WorkshopPlan
from elves.report import CSS, ReportData, collect_report_data, publish_report, render_report_html
from elves.report_styles import ENHANCED_CSS, WORKSHOP_SVG
from elves.workshop import (
    append_log_event,
    post_chat,
    update_board,
    write_job_meta,
    write_plan,
    write_result,
    write_task,
)

from fakes import MemDisk

PLAN = WorkshopPlan(
    summary="Secret Santa app",
    contract="# Contract\nPOST /api/groups -> 201 {id}\n<script>alert('contract')</script>",
    tasks=[
        TaskSpec(id="api", agent="elf-1", title="API", instructions="Do the api", owns=["server.js"]),
        TaskSpec(id="ui", agent="elf-2", title="UI", instructions="Do the ui", owns=["public/"]),
    ],
)


def data(**over):
    base = dict(
        job_id="20261210-0900Z-demo",
        task="Build <b>Secret Santa</b>",
        meta=JobMetadata(job_id="20261210-0900Z-demo", task="t", created_at="2026-12-10T09:00:00+00:00", status="done",
                         mode="claude", app_url="https://app.example"),
        plan=PLAN,
        summary={
            "status": "done", "tests_passed": True, "duration_seconds": 321, "app_url": "https://app.example",
            "sandboxes_used": 4, "merge_conflicts": ["elf-2"], "heal_rounds": 1,
            "step_timings": {"init_s": 5.0, "work_s": 200.0},
            "commits_by_agent": {"elf-1": ["abc1234 feat: api"], "santa": ["def5678 Merge elf-1"]},
        },
        board=[BoardEntry(agent="elf-1", status="done", summary="api <i>done</i>"),
               BoardEntry(agent="elf-2", status="blocked", summary="waiting"),
               BoardEntry(agent="santa", status="done", summary="live")],
        chat=[
            ChatMessage(ts_ms=1_700_000_000_000, agent="santa", message="@elf-1 takes api; @elf-2 takes ui"),
            ChatMessage(ts_ms=1_700_000_001_000, agent="elf-1", message="@elf-2 the list returns {items: []} <script>x</script>"),
        ],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test"}, duration_ms=900),
                LogEvent(ts_ms=2, agent="elf-1", tool="write_file", args={"path": "server.js"}, duration_ms=300),
                LogEvent(ts_ms=3, agent="elf-1", tool="bash", args={"command": "boom"}, ok=False, error="x"),
            ]
        },
    )
    base.update(over)
    return ReportData(**base)


def test_report_is_self_contained_and_themed():
    html = render_report_html(data())
    assert html.startswith("<!doctype html>")
    assert "@media (prefers-color-scheme: dark)" in html
    assert "@media print" in html
    assert "<style>" in html and "<link" not in html and "<script" not in html.replace("&lt;script", "")
    assert not re.search(r"(src|href)=\"(https?:)?//", html)
    assert "<a href=" not in html
    assert "@import" not in html and "url(http" not in html and "cdn" not in html.lower()


def test_report_uses_enhanced_stylesheet_and_workshop_header():
    html = render_report_html(data())
    assert CSS == ENHANCED_CSS
    assert ENHANCED_CSS in html
    assert '<header class="report-header">' in html
    assert WORKSHOP_SVG in html
    assert "Santa's workshop report" in html
    assert html.count("<h1>") == 1


def test_report_sections_and_numbers():
    html = render_report_html(data())
    for needle in ("Secret Santa", "Sandboxes", ">4<", "321s", "PASS", "Merge conflicts", "Repair rounds",
                   "Board", "Chat", "What each agent did", "Plan and contract", "CONTRACT.md",
                   "abc1234 feat: api", "def5678 Merge elf-1", "npm test", "server.js", "failed", "init 5s", "work 200s",
                   "POST /api/groups"):
        assert needle in html, needle
    assert "https://app.example" in html
    assert '<a href="https://app.example"' not in html


def test_report_highlights_mentions_with_agent_colors():
    html = render_report_html(data())
    assert html.count('class="chip"') >= 3  # @elf-1, @elf-2 in two messages
    santa_hue = re.search(r'class="badge" style="--h:(\d+)">santa', html).group(1)
    elf1_hue = re.search(r'class="badge" style="--h:(\d+)">elf-1', html).group(1)
    elf2_hue = re.search(r'class="badge" style="--h:(\d+)">elf-2', html).group(1)
    assert len({santa_hue, elf1_hue, elf2_hue}) == 3


def test_report_records_plan_duration_and_attempts():
    summary = {
        "status": "done", "step_timings": {"init_s": 5.0, "plan_s": 92.4, "work_s": 140.0},
        "plan_attempts": [
            {"attempt": 1, "seconds": 40.2, "problems": ["elf-3 neither depends on nor provides"]},
            {"attempt": 2, "seconds": 48.9, "output_tokens": 2345, "num_turns": 1, "problems": []},
        ],
    }
    html = render_report_html(data(summary=summary))
    assert '<div class="k">Planning</div><div class="v">92s</div>' in html
    assert "Planning: 92s; 2 attempts: 40s, rejected; 49s, 2,345 output tokens, 1 turn" in html
    assert '<div class="k">Planning</div><div class="v">-</div>' in render_report_html(data(summary={}))


def test_report_escapes_everything():
    html = render_report_html(data(task="<script>alert(1)</script>"))
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<b>Secret" not in render_report_html(data())
    assert "<i>done</i>" not in html
    evil = data(meta=JobMetadata(job_id="j", task="t", created_at="x", app_url="javascript:alert(1)"),
                summary={"app_url": "javascript:alert(1)"})
    assert 'href="javascript:' not in render_report_html(evil)


def test_report_handles_a_nearly_empty_job():
    html = render_report_html(ReportData(job_id="j1"))
    assert "no board entries" in html and "no messages" in html and "no plan stored" in html


def test_report_includes_error_for_failed_runs():
    html = render_report_html(data(summary={"status": "failed", "error": "elves failed: elf-2 <boom>"}))
    assert "elves failed" in html and "&lt;boom&gt;" in html


def test_report_renders_zero_duration_as_zero_seconds():
    html = render_report_html(data(summary={"duration_seconds": 0}))
    assert '<div class="k">Time</div><div class="v">0s</div>' in html


def test_report_redacts_secrets_and_url_userinfo_in_every_free_text_field():
    secret = "sk-ant-api03-reportsecret"
    password = "pw12345"
    url = f"https://user:{password}@example.test/path"
    plan = WorkshopPlan(
        summary=f"plan {secret}",
        contract=f"# Contract\n{secret}\n{url}",
        tasks=[
            TaskSpec(
                id="api",
                agent="elf-1",
                title=f"title {secret}",
                instructions=f"instructions {url}",
                owns=["server.js"],
            )
        ],
        integration=IntegrationConfig(install=f"install {secret}", test=f"test {url}", start="npm start", port=3000),
    )
    report = ReportData(
        job_id="redact-html",
        task=f"task {secret}",
        plan=plan,
        summary={
            "status": "failed",
            "error": f"error {secret} {url}",
            "app_url": url,
            "commits_by_agent": {"elf-1": [f"commit {secret}"]},
        },
        board=[BoardEntry(agent="elf-1", status="done", summary=f"board {secret}")],
        chat=[ChatMessage(ts_ms=1_700_000_000_000, agent="elf-1", message=f"chat {secret} {url}")],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": f"echo {secret} {url}"}),
                LogEvent(ts_ms=2, agent="elf-1", tool="bash", args={"command": "x" * 90 + url}),
            ]
        },
    )

    html = render_report_html(report)

    assert secret not in html
    assert password not in html
    assert "https://[REDACTED]@example.test/path" in html
    assert '<div class="k">App</div><div class="v">https://[REDACTED]@example.test/path</div>' in html
    assert html.count("[REDACTED]") >= 12


def seeded_disk():
    disk = MemDisk()
    job = "20261210-0900Z-demo"
    write_task(disk, job, "Build Secret Santa")
    write_plan(disk, job, PLAN)
    write_job_meta(disk, JobMetadata(job_id=job, task="Build Secret Santa", created_at="2026-12-10T09:00:00+00:00", status="done"))
    write_result(disk, job, {"status": "done", "tests_passed": True, "duration_seconds": 12})
    post_chat(disk, job, "elf-1", "hello @elf-2")
    update_board(disk, job, "elf-1", "done", "ok")
    append_log_event(disk, job, LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "ls"}))
    return disk, job


def test_collect_and_publish_report_uploads_and_shares():
    disk, job = seeded_disk()
    collected = collect_report_data(disk, job)
    assert collected.task == "Build Secret Santa" and len(collected.chat) == 1 and collected.tool_logs["elf-1"]
    url = publish_report(disk, job)
    assert url.startswith("https://share.invalid/") and "exp=604800" in url
    key = f"jobs/{job}/result/report.html"
    assert b"hello" in disk.store[key] and b"@elf-2" in disk.store[key]
    assert json.loads(disk.store[f"jobs/{job}/meta.json"])["report_url"] == url
    assert json.loads(disk.store[f"jobs/{job}/result/summary.json"])["report_url"] == url


def test_publish_report_records_content_type():
    disk, job = seeded_disk()
    seen = {}
    original = disk.put_object

    def spy(key, body, content_type=None):
        seen[key] = content_type
        return original(key, body, content_type)

    disk.put_object = spy
    publish_report(disk, job)
    assert seen[f"jobs/{job}/result/report.html"] == "text/html; charset=utf-8"
