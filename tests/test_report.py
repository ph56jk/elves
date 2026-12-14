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
    assert re.findall(r'\bhref="([^"]+)"', html) == ["https://app.example"]
    assert not re.search(r'\bsrc="(https?:)?//', html)
    assert '<a class="app-btn" href="https://app.example" target="_blank" rel="noopener noreferrer">Open live app &rarr;</a>' in html
    assert "@import" not in html and "url(http" not in html and "cdn" not in html.lower()


def test_chat_timestamp_footnote_covers_jobs_over_one_hour():
    html = render_report_html(data())
    assert "Timestamps are elapsed time since the job started (+M:SS, then +H:MM:SS)." in html
    assert "Times are minutes:seconds since the job started." not in html


def test_report_uses_enhanced_stylesheet_and_workshop_header():
    html = render_report_html(data())
    assert CSS == ENHANCED_CSS
    assert ENHANCED_CSS in html
    assert '<header class="report-header">' in html
    assert WORKSHOP_SVG in html
    assert "🧝 Elves" in html
    assert "Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench." in html
    assert html.count("<h1>") == 1


def test_report_sections_and_numbers():
    html = render_report_html(data())
    for needle in ("Secret Santa", "Sandboxes", ">4<", "321s", "PASS", "Merge conflicts", "Repair rounds",
                   "Board", "Chat", "What each agent did", "Plan and contract", "CONTRACT.md",
                   "abc1234 feat: api", "def5678 Merge elf-1", "npm test", "server.js", "failed", "init 5s", "work 200s",
                   "POST /api/groups"):
        assert needle in html, needle
    assert "https://app.example" in html
    assert '<a class="app-btn" href="https://app.example" target="_blank" rel="noopener noreferrer">Open live app &rarr;</a>' in html
    assert '<span class="app-url">https://app.example</span>' in html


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
    evil_html = render_report_html(evil)
    assert 'href="javascript:' not in evil_html
    assert '<a href=' not in evil_html


def test_report_handles_a_nearly_empty_job():
    html = render_report_html(ReportData(job_id="j1"))
    assert "no board entries" in html and "no messages" in html and "no plan stored" in html


def test_report_includes_error_for_failed_runs():
    html = render_report_html(data(summary={"status": "failed", "error": "elves failed: elf-2 <boom>"}))
    assert "elves failed" in html and "&lt;boom&gt;" in html


def test_report_renders_zero_duration_as_zero_seconds():
    html = render_report_html(data(summary={"duration_seconds": 0}))
    assert '<div class="k">Time</div><div class="v">0s</div>' in html


def test_report_header_clips_the_short_task_and_shows_the_full_task_below():
    first_line = "Build a very long app " + "x" * 120
    task = first_line + "\nSecond line with <b>markup</b>"
    html = render_report_html(data(task=task))

    heading = re.search(r"<h1>(.*?)</h1>", html).group(1)
    assert len(heading) == 110
    assert heading.endswith("...")
    assert "Second line" not in heading
    assert '<h2>Task</h2><details><summary>Full task</summary><p class="full-task">' in html
    assert first_line in html
    assert "Second line with &lt;b&gt;markup&lt;/b&gt;" in html
    assert re.search(r"<title>Elves report: .{1,80}</title>", html)


def test_report_shows_one_planning_card_without_removing_total_time_or_step_details():
    report = data()
    report.summary = dict(report.summary)
    report.summary["step_timings"] = {"init_s": 5.0, "plan_s": 12.4, "work_s": 200.0}
    html = render_report_html(report)

    assert '<div class="k">Planning</div><div class="v">12s</div>' in html
    assert '<div class="k">Plan</div>' not in html  # the same number used to appear on two cards
    assert '<div class="k">Time</div><div class="v">321s</div>' in html
    assert "plan 12s" in html and "init 5s" in html and "work 200s" in html


def test_report_uses_the_archil_footer():
    assert "<footer>Built on Archil: sandboxes + shared disk + expose_port + share links</footer>" in render_report_html(data())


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
    assert 'href="https://[REDACTED]@example.test/path"' in html
    assert '<span class="app-url">https://[REDACTED]@example.test/path</span>' in html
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


def test_multibrain_model_fields_are_backward_compatible():
    entry = BoardEntry(agent="elf-1", status="done")
    meta = JobMetadata(job_id="j", task="t", created_at="now")
    old_meta = JobMetadata.model_validate({"job_id": "j", "task": "t", "created_at": "now", "status": "done"})

    assert entry.brain is None
    assert meta.team == {} and meta.contained_brains == []
    assert old_meta.team == {} and old_meta.contained_brains == []


def multimodel_report():
    report = data()
    report.meta = report.meta.model_copy(
        update={"team": {"elf-1": "claude", "elf-2": "codex"}, "contained_brains": ["codex"]}
    )
    report.summary = dict(report.summary)
    report.summary.update(
        {
            "team": {"elf-1": "claude", "elf-2": "codex"},
            "contained_brains": ["codex"],
            "elf_results": {
                "elf-1": {"brain": "claude", "ok": True, "seconds": 12.4, "tool_calls": 7},
                "elf-2": {"brain": "codex", "ok": False, "seconds": 8.1, "tool_calls": 3},
            },
            "commits_by_agent": {"elf-1": ["abc1234 feat: api"], "elf-2": ["def5678 ui", "aaabbbb fix"]},
            "qa_rounds": [
                {
                    "round": 1,
                    "status": "failed",
                    "checks": ["contract", "security"],
                    "findings": [
                        {"mention": "@elf-2", "text": "missing accessible label", "repaired": True},
                        {"agent": "elf-1", "text": "contract route mismatch", "repaired": False},
                    ],
                },
                {"passed": True, "checks_run": ["contract"], "findings": []},
            ],
        }
    )
    report.board[0].brain = "claude"
    return report


def test_report_renders_brain_tags_multi_model_table_contained_notice_and_qa_rounds():
    html = render_report_html(multimodel_report())

    assert '<span class="brain-tag">claude</span>' in html
    assert re.search(r'<span class="badge" style="--h:\d+">elf-1</span><span class="brain-tag">claude</span>', html)
    assert '<div class="notice-contained" role="note"><b>Contained mode: codex.</b>' in html
    assert "strict MCP-only isolation" in html

    assert "<h2>Multi-model team</h2>" in html
    assert "<th>Brain</th><th>Isolation</th><th>Elves</th><th>Tool calls</th><th>Elf time (sum)</th><th>Commits</th><th>Result</th>" in html
    assert "<td>isolated</td><td>elf-1</td><td>7</td><td>12s</td><td>1</td><td>passed</td>" in html
    assert "<td>contained</td><td>elf-2</td><td>3</td><td>8s</td><td>2</td><td>failed</td>" in html

    assert '<h2>QA findings &amp; repairs</h2><div class="qa-section">' in html
    assert "contract, security" in html
    assert "@elf-2" in html and "missing accessible label" in html and "(repaired)" in html
    assert "@elf-1" in html and "contract route mismatch" in html and "(not repaired)" in html
    assert '<span class="pill done">passed</span>' in html


def _contained_notice(html):
    match = re.search(r'<div class="notice-contained" role="note">(.*?)</div>', html, re.S)
    assert match, "no contained-mode notice"
    return match.group(1)


def test_contained_notice_says_a_recorded_codex_run_predates_codex_isolation():
    # v5 #2 (LEAD): Runs #8 and #10 recorded codex as contained, before 558ff5c isolated it. This version declares
    # codex isolated, so the notice of such a run must not say, in the present tense, that codex runs contained.
    notice = _contained_notice(render_report_html(multimodel_report()))
    assert notice.startswith(
        "<b>Contained mode: codex.</b> These brain kinds ran in contained mode rather than strict MCP-only isolation. "
        "In this run, codex ran without shell in a read-only sandbox and an empty working directory"
    )
    assert "The run predates codex isolation: this version of Elves runs codex isolated (MCP-only), like claude." in notice
    assert "such as codex" not in notice and "remains visible" not in notice


def test_contained_notice_of_a_brain_still_contained_today_describes_that_adapter():
    report = multimodel_report()
    report.meta = report.meta.model_copy(update={"contained_brains": ["devin"]})
    report.summary["contained_brains"] = ["devin"]
    notice = _contained_notice(render_report_html(report))
    assert "<b>Contained mode: devin.</b>" in notice
    assert (
        "Devin uses a per-invocation project directory; --sandbox covers exec-tool processes only, "
        "so file and agent tools are not disabled."
    ) in notice
    assert "such as codex" not in notice and "apply_patch" not in notice
    assert "predates" not in notice


def test_new_report_fields_are_escaped_and_redacted():
    secret = "sk-ant-api03-multimodelsecret"
    brain = "claude<script>alert(1)</script>"
    report = data()
    report.meta = report.meta.model_copy(update={"team": {"elf-1": brain}, "contained_brains": [brain]})
    report.summary = dict(report.summary)
    report.summary.update(
        {
            "elf_results": {"elf-1": {"brain": brain, "ok": True, "seconds": 1, "tool_calls": 1}},
            "qa_rounds": [
                {
                    "status": "failed",
                    "checks": [f"check {secret}"],
                    "findings": [{"mention": "elf-1", "text": f"<img src=x> {secret}", "repaired": False}],
                }
            ],
        }
    )

    html = render_report_html(report)

    assert secret not in html
    assert "[REDACTED]" in html
    assert "claude&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;img src=x&gt;" in html
    assert "<img src=x>" not in html


def test_contained_notice_renders_clean_and_dirty_post_run_dir_checks():
    clean_report = multimodel_report()
    clean_report.summary["contained_dir_checks"] = [
        {"agent": "elf-2", "brain": "codex", "clean": True, "unexpected_entries": []}
    ]
    clean_html = render_report_html(clean_report)
    assert "Post-run check: the empty working directory of each contained run was still empty afterwards (1 run(s)); only that directory is checked." in clean_html
    assert "files written on the laptop" not in clean_html  # only the empty working directory was looked at

    secret = "sk-ant-api03-dirsecret"
    dirty_report = multimodel_report()
    dirty_report.summary["contained_dir_checks"] = [
        {
            "agent": "elf-2",
            "brain": "codex",
            "clean": False,
            "unexpected_entries": ["<b>bad.txt</b>", secret],
        }
    ]
    dirty_html = render_report_html(dirty_report)
    assert "WARNING: Post-run check found unexpected host files" in dirty_html
    assert "&lt;b&gt;bad.txt&lt;/b&gt;" in dirty_html
    assert secret not in dirty_html
    assert "[REDACTED]" in dirty_html


def test_qa_elf_in_chat_is_excluded_from_elves_worker_count():
    report = data()
    report.chat = list(report.chat) + [
        ChatMessage(ts_ms=1_700_000_002_000, agent="qa-elf", message="QA round 1 passed")
    ]
    html = render_report_html(report)
    assert '<div class="k">Elves</div><div class="v">2</div>' in html


def test_repair_rounds_split_and_no_duplicate_plan_card():
    from elves.models import RunResult
    from elves.report_md import render_report_markdown
    from elves.run_summary import summary_rows

    report = data(
        summary={
            **data().summary,
            "heal_rounds": 2,
            "integration_heal_rounds": 1,
            "qa_heal_rounds": 1,
            "qa_rounds": [{"round": 1, "passed": False, "checks_run": 3, "findings": [{"owner": "elf-2", "repaired": True}]}],
        }
    )
    html = render_report_html(report)
    assert "integration 1/2 &middot; QA 1/1" in html
    assert '<div class="k">Plan</div>' not in html
    md = render_report_markdown(report)
    assert "| Repair rounds | 2 (integration 1/2 · QA 1/1) |" in md
    rows = dict(
        summary_rows(
            RunResult(
                job_id="j1",
                status="done",
                qa_rounds=[{"round": 1, "passed": True, "checks_run": 4, "findings": []}],
            )
        )
    )
    assert "QA" in rows and "round 1: passed (4 checks)" in rows["QA"]


def test_ownership_guard_branch_chips_do_not_split_mid_name():
    """Replay judge, cycle 6: 'elf-|2/children-|api' in the Ownership guard of Run #10's report."""
    import elves.snapshot as snapshot_mod

    snap = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    html = render_report_html(collect_report_data(snap.disk(), snap.job_id))
    assert '<td class="nowrap"><code>elf-2/children-api</code></td>' in html
