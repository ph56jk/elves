import re
from datetime import datetime, timezone

from elves.models import BoardEntry, ChatMessage, IntegrationConfig, JobMetadata, LogEvent, SandboxUsage, TaskSpec, WorkshopPlan
from elves.report import ReportData
from elves.report_md import render_report_markdown

PLAN = WorkshopPlan(
    summary="Secret Santa app",
    contract="# Contract\nPOST /api/groups -> 201 {id}\nRun `npm test` before committing.",
    tasks=[
        TaskSpec(id="api", agent="elf-1", title="API", instructions="Do the api", owns=["server.js"]),
        TaskSpec(id="ui", agent="elf-2", title="UI", instructions="Do the ui", owns=["public/"]),
    ],
)

SECTIONS = (
    "## Stats", "## Step timings", "## Board", "## Chat timeline", "## What each agent did", "## Plan and contract"
)


def data(**over):
    base = dict(
        job_id="20261210-0900Z-demo",
        task="Build Secret Santa",
        meta=JobMetadata(
            job_id="20261210-0900Z-demo",
            task="Build Secret Santa",
            created_at="2026-12-10T09:00:00+00:00",
            status="done",
            mode="claude",
            app_url="https://app.example",
        ),
        plan=PLAN,
        summary={
            "status": "done",
            "tests_passed": True,
            "duration_seconds": 321,
            "app_url": "https://app.example",
            "sandboxes_used": 4,
            "merge_conflicts": ["elf-2"],
            "heal_rounds": 1,
            "step_timings": {"init_s": 5.0, "plan_s": 12.0, "work_s": 200.0},
            "commits_by_agent": {"elf-1": ["abc1234 feat: api"], "santa": ["def5678 Merge elf-1"]},
        },
        board=[
            BoardEntry(agent="elf-1", status="done", summary="api done"),
            BoardEntry(agent="elf-2", status="blocked", summary="waiting"),
            BoardEntry(agent="santa", status="done", summary="live"),
        ],
        chat=[
            ChatMessage(ts_ms=1_700_000_000_000, agent="santa", message="@elf-1 takes api; @elf-2 takes ui"),
            ChatMessage(ts_ms=1_700_000_001_000, agent="elf-1", message="@elf-2 the list is ready"),
        ],
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test"}, duration_ms=900),
                LogEvent(ts_ms=2, agent="elf-1", tool="write_file", args={"path": "server.js"}, duration_ms=300),
                LogEvent(ts_ms=3, agent="elf-1", tool="edit_file", args={"path": "server.js"}, duration_ms=250),
                LogEvent(ts_ms=4, agent="elf-1", tool="read_file", args={"path": "server.js"}, duration_ms=100),
                LogEvent(ts_ms=5, agent="elf-1", tool="grep", args={"pattern": "route"}, duration_ms=80),
                LogEvent(ts_ms=6, agent="elf-1", tool="list_files", args={"path": "."}, duration_ms=40),
                LogEvent(ts_ms=7, agent="elf-1", tool="bash", args={"command": "boom"}, ok=False),
            ]
        },
    )
    base.update(over)
    return ReportData(**base)


def test_empty_job_has_sections_stats_and_placeholders():
    md = render_report_markdown(ReportData(job_id="j1"))

    assert md.startswith("# j1\n")
    for heading in SECTIONS:
        assert heading in md
    assert "| Status | unknown |" in md
    assert "| Elves | 0 |" in md
    assert "| Time | - |" in md
    assert "| Tests | - |" in md
    assert "| Merge conflicts | 0 |" in md
    assert "| Repair rounds | 0 |" in md
    assert "| App URL |" not in md
    assert "no step timings recorded" in md
    assert "no board entries" in md
    assert "no messages" in md
    assert "no notable agent activity" in md
    assert "no plan stored" in md
    assert md.endswith("\n")


def test_full_job_renders_stats_timings_board_chat_agents_plan_and_contract():
    md = render_report_markdown(data())

    assert md.startswith("# Build Secret Santa\n")
    assert "Job 20261210-0900Z-demo · mode claude · 2026-12-10T09:00:00+00:00" in md
    for row in (
        "| Status | done |",
        "| Elves | 2 |",
        "| Sandboxes | 4 |",
        "| Time | 321s |",
        "| Plan | 12s |",
        "| Tests | PASS |",
        "| Merge conflicts | 1 |",
        "| Repair rounds | 1 |",
        "| App URL | https://app.example |",
    ):
        assert row in md, row

    assert "init 5s" in md
    assert "plan 12s" in md
    assert "work 200s" in md
    assert "| elf-1 | done | api done | server.js |" in md
    assert "| elf-2 | blocked | waiting | public/ |" in md

    first_stamp = datetime.fromtimestamp(1_700_000_000_000 / 1000, tz=timezone.utc).strftime("%H:%M:%S")
    second_stamp = datetime.fromtimestamp(1_700_000_001_000 / 1000, tz=timezone.utc).strftime("%H:%M:%S")
    assert f"| {first_stamp} | santa | @elf-1 takes api; @elf-2 takes ui |" in md
    assert f"| {second_stamp} | elf-1 | @elf-2 the list is ready |" in md

    assert "### elf-1" in md
    assert "### santa" in md
    assert "- abc1234 feat: api" in md
    assert "- def5678 Merge elf-1" in md
    for row in (
        "| bash | npm test | 900 | ok |",
        "| write_file | server.js | 300 | ok |",
        "| edit_file | server.js | 250 | ok |",
        "| read_file | server.js | 100 | ok |",
        "| grep | route | 80 | ok |",
        "| bash | boom | 0 | failed |",
    ):
        assert row in md, row
    assert "list_files" not in md

    assert "| elf-1 | API | Do the api | server.js |" in md
    assert "| elf-2 | UI | Do the ui | public/ |" in md
    assert "| npm install | npm test | npm start | 3000 |" in md
    assert "### CONTRACT.md" in md
    assert "# Contract\nPOST /api/groups -> 201 {id}\nRun `npm test` before committing." in md

    section_positions = [md.index(heading) for heading in SECTIONS]
    assert section_positions == sorted(section_positions)


def test_table_cells_escape_pipes_backticks_and_newlines_and_keep_mentions_plain():
    tricky_plan = WorkshopPlan(
        summary="Plan summary",
        contract="# Contract",
        tasks=[
            TaskSpec(
                id="api",
                agent="elf-1",
                title="API | service",
                instructions="use pipes | carefully\nthen deploy",
                owns=["server.js", "api|routes.js"],
            )
        ],
    )
    report = ReportData(
        job_id="escape",
        task="Escape tricky text",
        plan=tricky_plan,
        board=[BoardEntry(agent="elf-1", status="done", summary="api | done\nsecond line")],
        chat=[
            ChatMessage(
                ts_ms=1_700_000_000_000,
                agent="santa",
                message="@elf-1 run `npm test | deploy`\nthen | tell @elf-2",
            )
        ],
    )

    md = render_report_markdown(report)
    chat_row = next(line for line in md.splitlines() if "@elf-1 run" in line)

    assert "@elf-1" in chat_row and "@elf-2" in chat_row
    assert "<span" not in md and "chip" not in md
    assert "\\`npm test \\| deploy\\`<br>then \\| tell @elf-2" in chat_row
    assert "api \\| done<br>second line" in md
    assert "API \\| service" in md
    assert "use pipes \\| carefully<br>then deploy" in md
    assert "server.js, api\\|routes.js" in md
    for line in md.splitlines():
        if "api \\| done" in line or "@elf-1 run" in line:
            assert line.startswith("| ") and line.endswith(" |")


def test_markdown_report_records_plan_duration():
    summary = {"step_timings": {"plan_s": 61.0}, "plan_attempts": [{"attempt": 1, "seconds": 58.0, "problems": []}]}
    md = render_report_markdown(data(summary=summary))
    assert "| Planning | 61s; 1 attempt: 58s |" in md
    assert "| Planning | - |" in render_report_markdown(data(summary={}))


def test_app_url_row_is_present_only_for_http_urls():
    for url in (None, "", "javascript:alert(1)", "ftp://files.example"):
        summary = {"status": "done"}
        if url is not None:
            summary["app_url"] = url
        md = render_report_markdown(data(meta=None, summary=summary))
        assert "| App URL |" not in md, url

    for url in ("http://localhost:3000", "https://app.example"):
        md = render_report_markdown(data(meta=None, summary={"status": "done", "app_url": url}))
        assert f"| App URL | {url} |" in md


def test_tool_calls_are_limited_to_forty_and_non_notable_tools_are_omitted():
    events = [
        LogEvent(ts_ms=i, agent="elf-1", tool="bash", args={"command": f"cmd-{i}"}, duration_ms=i)
        for i in range(45)
    ]
    events.extend(
        [
            LogEvent(ts_ms=100, agent="elf-1", tool="list_files", args={"path": "."}),
            LogEvent(ts_ms=101, agent="elf-1", tool="chat_say", args={"message": "hello"}),
        ]
    )

    md = render_report_markdown(data(tool_logs={"elf-1": events}))
    command_rows = [line for line in md.splitlines() if line.startswith("| bash | cmd-")]

    assert len(command_rows) == 40
    assert "| bash | cmd-0 | 0 | ok |" in md
    assert "| bash | cmd-39 | 39 | ok |" in md
    assert "| bash | cmd-40 |" not in md
    assert "5 more notable tool calls not shown" in md
    assert "list_files" not in md
    assert "chat_say" not in md


def test_tool_argument_preview_is_single_line_and_capped():
    command = "echo start\n" + "x" * 180
    report = data(tool_logs={"elf-1": [LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": command})]})

    md = render_report_markdown(report)
    row = next(line for line in md.splitlines() if line.startswith("| bash | echo start"))
    preview = row.split("|")[2].strip()

    assert "\n" not in preview
    assert len(preview) == 110
    assert preview.startswith("echo start ")


def test_contract_fence_is_longer_than_any_backtick_run_inside_the_contract():
    contract = "Before `tick`\n```python\nprint('x')\n```\nAfter ```` run"
    longest_run = max(len(match.group(0)) for match in re.finditer(r"`+", contract))
    plan = WorkshopPlan(summary="Nested fences", contract=contract, tasks=[])

    md = render_report_markdown(data(plan=plan))
    fence = "`" * (longest_run + 1)

    assert len(fence) > longest_run
    assert f"{fence}\n{contract}\n{fence}" in md


def test_error_is_included_in_a_safe_fenced_block():
    md = render_report_markdown(data(summary={"status": "failed", "error": "boom ```\noh no"}))

    assert "## Error" in md
    assert "````\nboom ```\noh no\n````" in md


def test_markdown_redacts_secrets_and_url_userinfo_in_every_free_text_field():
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
        job_id="redact-markdown",
        task=f"task {secret}",
        plan=plan,
        summary={
            "status": "failed",
            "error": f"error {secret} {url}",
            "app_url": url,
            "step_timings": {f"init {secret}_s": 1.0},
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

    md = render_report_markdown(report)

    assert secret not in md
    assert password not in md
    assert "https://[REDACTED]@example.test/path" in md
    assert "| App URL | https://\\[REDACTED\\]@example.test/path |" in md
    assert md.count("REDACTED") >= 12


def multimodel_data():
    report = data()
    report.meta = report.meta.model_copy(
        update={"team": {"elf-1": "claude", "elf-2": "codex"}, "contained_brains": ["codex"]}
    )
    report.summary = dict(report.summary)
    report.summary.update(
        {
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
                }
            ],
        }
    )
    report.board[0].brain = "claude"
    return report


def test_markdown_renders_multi_model_contained_notice_brain_labels_and_qa_findings():
    md = render_report_markdown(multimodel_data())

    assert "> **Contained mode: codex.** These brain kinds ran in contained mode rather than strict MCP-only isolation." in md
    assert "## Multi-model team" in md
    assert "| Brain | Isolation | Elves | Tool calls | Elf time (sum) | Commits | Result |" in md
    assert "| claude | isolated | elf-1 | 7 | 12s | 1 | passed |" in md
    assert "| codex | contained | elf-2 | 3 | 8s | 2 | failed |" in md
    assert "| elf-1 \\[claude\\] | done | api done | server.js |" in md
    assert "### elf-1 \\[claude\\]" in md

    assert "## QA findings & repairs" in md
    assert "| Round | Status | Checks run | Findings |" in md
    assert "| 1 | failed | contract, security | @elf-2 missing accessible label (repaired)<br>@elf-1 contract route mismatch (not repaired) |" in md


def test_markdown_contained_notice_says_a_recorded_codex_run_predates_codex_isolation():
    # v5 #2 (LEAD): the recorded run is described in the past tense, and this version runs codex isolated.
    md = render_report_markdown(multimodel_data())
    notice = next(line for line in md.split("\n") if line.startswith("> **Contained mode: codex.**"))
    assert "In this run, codex ran without shell in a read-only sandbox and an empty working directory" in notice
    assert "The run predates codex isolation: this version of Elves runs codex isolated (MCP-only), like claude." in notice
    assert "such as codex" not in notice


def test_markdown_escapes_and_redacts_multi_model_and_qa_fields():
    secret = "sk-ant-api03-markdownmultimodel"
    report = data()
    brain = "claude<script>alert(1)</script>"
    report.meta = report.meta.model_copy(update={"team": {"elf-1": brain}, "contained_brains": [brain]})
    report.summary = dict(report.summary)
    report.summary["elf_results"] = {"elf-1": {"brain": brain, "ok": True, "seconds": 1, "tool_calls": 1}}
    report.summary["qa_rounds"] = [
        {
            "status": "failed",
            "checks": [f"check {secret}"],
            "findings": [{"mention": "elf-1", "text": f"<b>bad</b> {secret}", "repaired": False}],
        }
    ]

    md = render_report_markdown(report)

    assert secret not in md
    assert "\\[REDACTED\\]" in md
    assert "claude\\<script\\>alert(1)\\</script\\>" in md
    assert "\\<b\\>bad\\</b\\>" in md


def test_markdown_contained_notice_renders_clean_and_dirty_post_run_dir_checks():
    clean_report = multimodel_data()
    clean_report.summary["contained_dir_checks"] = [
        {"agent": "elf-2", "brain": "codex", "clean": True, "unexpected_entries": []}
    ]
    clean_md = render_report_markdown(clean_report)
    assert "Post-run check: the empty working directory of each contained run was still empty afterwards (1 run(s)); only that directory is checked." in clean_md
    assert "files written on the laptop" not in clean_md  # only the empty working directory was looked at

    secret = "sk-ant-api03-mddirsecret"
    dirty_report = multimodel_data()
    dirty_report.summary["contained_dir_checks"] = [
        {
            "agent": "elf-2",
            "brain": "codex",
            "clean": False,
            "unexpected_entries": ["<bad.txt>", secret],
        }
    ]
    dirty_md = render_report_markdown(dirty_report)
    assert "WARNING: Post-run check found unexpected host files" in dirty_md
    assert "\\<bad.txt\\>" in dirty_md
    assert secret not in dirty_md
    assert "\\[REDACTED\\]" in dirty_md


def test_markdown_sorts_archil_sandboxes_table_by_agent_order():
    report = data()
    report.meta = report.meta.model_copy(
        update={
            "sandboxes": [
                SandboxUsage(agent="elf-10", sandbox_id="sbx-10-123456", started_ms=400, ended_ms=500),
                SandboxUsage(agent="elf-2", sandbox_id="sbx-2-123456", started_ms=300, ended_ms=400),
                SandboxUsage(agent="santa", sandbox_id="sbx-s-123456", started_ms=100, ended_ms=600),
                SandboxUsage(agent="elf-1", sandbox_id="sbx-1-123456", started_ms=200, ended_ms=350),
            ]
        }
    )

    md = render_report_markdown(report)
    section = md.split("## Archil sandboxes", 1)[1].split("## ", 1)[0]
    agents_in_order = [
        line.split("|")[1].strip()
        for line in section.splitlines()
        if line.startswith("| ") and not line.startswith("| Agent ") and not line.startswith("| ---")
    ]
    assert agents_in_order == ["santa", "elf-1", "elf-2", "elf-10"]


def test_markdown_chat_times_are_utc_like_the_html_report_and_the_replay():
    """Numbers judge, cycle 6: the Markdown report printed the job start in UTC but every chat row in the recording
    laptop's clock (UTC+7), so Santa's plan seemed to arrive 7 hours after the job started."""
    import elves.snapshot as snapshot_mod
    from elves.report import collect_report_data

    snap = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    data = collect_report_data(snap.disk(), snap.job_id)
    md = render_report_markdown(data)
    first = data.chat[0]
    stamp = datetime.fromtimestamp(first.ts_ms / 1000, tz=timezone.utc).strftime("%H:%M:%S")
    assert stamp == "16:23:32" and "| Time (UTC) | Agent | Message |" in md
    assert f"| {stamp} | santa | Plan ready:" in md
