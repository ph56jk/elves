"""Offline tests for Archil visibility (#7: sandbox IDs, elves ps, elves disk) and ownership guard (#9)."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.cli import app
from elves.config import Settings
from elves.models import BoardEntry, IntegrationConfig, JobMetadata, SandboxUsage, TaskSpec, WorkshopPlan
from elves.orchestrator import run_job
from elves.ownership import evaluate_ownership, path_matches_owned
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.watch import render_watch_view
from elves.workshop import render_disk_tree
from fakes import FakeResult, MemDisk, ScriptedClient

runner = CliRunner()


def test_ownership_guard_matches_exact_paths_prefixes_and_detects_violations():
    assert path_matches_owned("./public/app.js", ["public/"]) is True
    assert path_matches_owned("src/routes/users.js", ["src/routes/users.js"]) is True
    assert path_matches_owned("src/routes/users.js", ["src/routes2"]) is False

    clean = evaluate_ownership("elf-1", "elf-1", ["./src/api.js", "tests/api.test.js"], ["src/api.js", "tests/api.test.js"])
    assert clean["clean"] is True
    assert clean["violations"] == []

    dirty = evaluate_ownership("elf-2", "elf-2", ["public/index.html", "package.json"], ["public/"])
    assert dirty["clean"] is False
    assert dirty["violations"] == ["package.json"]


def test_integrate_records_ownership_checks_and_reports_render_results(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )
    client = ScriptedClient(
        {
            "diff_files_by_ref": {
                "origin/elf-1": "server.js\ntests/api.test.js\n",
                "origin/elf-2": "public/index.html\nserver.js\n",
            }
        }
    )
    disk = MemDisk()
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False,
        keep_alive_minutes=0,
        mock=True,
    )
    assert result.status == "done", result.error
    by_agent = {item["agent"]: item for item in result.ownership_checks}
    assert by_agent["elf-1"]["clean"] is True
    assert by_agent["elf-2"]["clean"] is False
    assert by_agent["elf-2"]["violations"] == ["server.js"]

    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert len(summary["ownership_checks"]) == 2
    html = disk.store[f"jobs/{result.job_id}/result/report.html"].decode("utf-8")
    assert "Ownership guard" in html
    assert "all owned" in html
    assert "out-of-scope: server.js" in html

    data = ReportData(
        job_id=result.job_id,
        meta=JobMetadata(
            job_id=result.job_id,
            task="t",
            created_at="now",
            sandboxes=[SandboxUsage(agent="elf-1", sandbox_id="sbx-1234567890abcd", started_ms=10, ended_ms=20)],
        ),
        board=[BoardEntry(agent="elf-1", status="done", summary="api")],
        summary=summary,
    )
    rendered_html = render_report_html(data)
    rendered_md = render_report_markdown(data)
    assert "sbx-1234…abcd" in rendered_html
    assert "sbx-1234…abcd (done)" in rendered_md
    assert "violations: server.js" in rendered_md


def test_watch_shows_short_sandbox_ids_and_live_done_state():
    snap = {
        "job_id": "job-sbx",
        "task": "Build it",
        "meta": JobMetadata(
            job_id="job-sbx",
            task="Build it",
            created_at="now",
            status="working",
            sandboxes=[
                SandboxUsage(agent="santa", sandbox_id="01a2600f-aaaa-bbbb", started_ms=1, ended_ms=None),
                SandboxUsage(agent="elf-1", sandbox_id="01a2600f-cccc-dddd", started_ms=1, ended_ms=5),
            ],
        ),
        "board": [
            BoardEntry(agent="santa", status="working", summary="waiting"),
            BoardEntry(agent="elf-1", status="done", summary="api"),
        ],
        "chat": [],
        "logs": {},
    }
    console = Console(file=io.StringIO(), force_terminal=False, width=160, color_system=None)
    console.print(render_watch_view(snap))
    out = console.file.getvalue()
    # long time-ordered ids share their first characters: the short form keeps the prefix and the unique tail
    assert "01a2600f…bbbb (live)" in out
    assert "01a2600f…dddd (done)" in out


def test_render_disk_tree_and_cli_ps_and_disk_commands(monkeypatch):
    disk = MemDisk()
    disk.put_object("jobs/j1/task.md", "# Task\n", "text/markdown")
    disk.put_object("jobs/j1/plan.json", "{}", "application/json")
    disk.put_object("jobs/j1/repo.git/objects/aa/bb", b"gitdata", "application/octet-stream")
    disk.put_object("jobs/j1/repo.git/HEAD", "ref: refs/heads/main\n", "text/plain")
    disk.put_object("jobs/j1/chat/100-santa.json", "{}", "application/json")
    disk.put_object("jobs/j1/result/report.html", "<html></html>", "text/html")

    tree = render_disk_tree(disk, "j1")
    assert "repo.git/ (2 git object(s)" in tree
    assert "100-santa.json" in tree
    assert "report.html" in tree

    fake_boxes = [
        SimpleNamespace(
            id="sbx-111",
            name="elves-j1-santa",
            status="running",
            max_ttl_seconds=1800,
            labels={"app": "elves", "job": "j1", "agent": "santa"},
        )
    ]
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "create_client", lambda _s: object())
    monkeypatch.setattr(archil_client, "list_elves_sandboxes", lambda _c, job_id=None: fake_boxes)
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    ps_res = runner.invoke(app, ["ps", "--job", "j1"])
    assert ps_res.exit_code == 0, ps_res.output
    assert "elves-j1-santa" in ps_res.output and "sbx-111" in ps_res.output

    disk_res = runner.invoke(app, ["disk", "j1"])
    assert disk_res.exit_code == 0, disk_res.output
    assert "repo.git/ (2 git object(s)" in disk_res.output


def test_ownership_guard_checks_wave1_before_intermediate_merge(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(
        orchestrator,
        "build_mock_plan",
        lambda _task, _elves: WorkshopPlan(
            summary="two wave plan",
            contract="# Contract\n",
            tasks=[
                TaskSpec(
                    id="core",
                    agent="elf-1",
                    title="Core",
                    instructions="Build core",
                    owns=["package.json", "lib/core.js"],
                    depends_on=[],
                ),
                TaskSpec(
                    id="api",
                    agent="elf-2",
                    title="API",
                    instructions="Build api",
                    owns=["server.js"],
                    depends_on=["core"],
                ),
            ],
            integration=IntegrationConfig(install="npm install", test="npm test", start="npm start", port=3000),
        ),
    )
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )

    merged_core = False
    orig_exec = orchestrator.exec_with_retry

    def fake_exec(box, command, **kwargs):
        nonlocal merged_core
        if "git merge --no-ff" in command and "origin/elf-1/core" in command:
            merged_core = True
        if command.startswith("git diff --name-only"):
            if "origin/elf-1/core" in command:
                return FakeResult(stdout="" if merged_core else "package.json\nlib/core.js\n")
            if "origin/elf-2/api" in command:
                return FakeResult(stdout="server.js\n")
        return orig_exec(box, command, **kwargs)

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    client = ScriptedClient({})
    disk = MemDisk()
    result = run_job(
        Settings(),
        "Build a two-wave app",
        elves=2,
        client=client,
        disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False,
        keep_alive_minutes=0,
        mock=True,
    )
    assert result.status == "done", result.error
    assert len(result.ownership_checks) == 2
    by_branch = {item["branch"]: item for item in result.ownership_checks}
    assert by_branch["elf-1/core"]["touched"] == ["lib/core.js", "package.json"]
    assert by_branch["elf-1/core"]["clean"] is True
    assert by_branch["elf-2/api"]["touched"] == ["server.js"]
    assert by_branch["elf-2/api"]["clean"] is True
