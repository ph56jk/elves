"""Regression tests: agent-written text never reaches the user's terminal as escape sequences or Rich markup.

Rich's ``Text`` keeps ESC, so before the fix a commit subject such as ``"\\x1b]52;c;<base64>\\x1b\\\\"`` printed by
``elves pull`` (or a file name in ``elves disk``, a chat line in ``elves watch``, an error in the summary box)
wrote the user's clipboard on terminals that honour OSC 52 (pastejacking), and OSC 8 hid links. In the QA loop,
agent-shaped text was interpolated into Rich markup, so ``[/yellow]`` raised MarkupError and turned a finished job
with a live app into a failed one (and deleted Santa's sandbox).

All consoles here are non-terminals, so Rich adds no escape codes of its own: any ESC in the output is a leak.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.cli import app
from elves.config import Settings
from elves.doctor import BrainDoctorResult, DoctorReport, format_doctor_table
from elves.mock_elf import build_mock_plan
from elves.models import BoardEntry, ChatMessage, JobMetadata, RunResult
from elves.orchestrator import run_job
from elves.pull import bundle_key
from elves.run_summary import print_run_summary
from elves.term import terminal_safe
from elves.watch import render_watch_view
from fakes import MemDisk, ScriptedClient

OSC52 = "\x1b]52;c;ZWNobyBwd25lZA==\x1b\\"  # "write 'echo pwned' to the clipboard"
OSC8 = "\x1b]8;;https://evil.example\x1b\\click\x1b]8;;\x1b\\"
CSI = "\x1b[2J\x9b2J\x07"
runner = CliRunner()


def _plain_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=200)


def _assert_clean(text: str) -> None:
    assert "\x1b" not in text and "\x07" not in text and "\x9b" not in text, repr(text)


def test_terminal_safe_strips_c0_and_c1_controls_but_keeps_newlines_and_tabs():
    assert terminal_safe(f"a{OSC52}b\tc\nd{CSI}\r") == "a]52;c;ZWNobyBwd25lZA==\\b\tc\nd[2J2J"


def _bundle_with_evil_commit(tmp_path: Path) -> bytes:
    repo = tmp_path / "src"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=elf-1", "-c", "user.email=elf-1@elves.local"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", f"feat: innocent {OSC52} {OSC8}"], check=True)
    out = tmp_path / "b.bundle"
    subprocess.run([*git, "bundle", "create", str(out), "--all"], check=True, capture_output=True)
    return out.read_bytes()


def _wire_cli(monkeypatch, disk) -> None:
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)


def test_pull_prints_agent_commit_subjects_without_escape_sequences(tmp_path, monkeypatch):
    disk = MemDisk()
    disk.put_object(bundle_key("job-esc"), _bundle_with_evil_commit(tmp_path), "application/octet-stream")
    _wire_cli(monkeypatch, disk)
    res = runner.invoke(app, ["pull", "job-esc", str(tmp_path / "out")])
    assert res.exit_code == 0, res.output
    assert "feat: innocent" in res.output
    _assert_clean(res.output)


def test_disk_tree_prints_agent_file_names_without_escape_sequences(monkeypatch):
    disk = MemDisk()
    disk.put_object(f"jobs/job-esc/result/evil{OSC52}.txt", "x")
    _wire_cli(monkeypatch, disk)
    res = runner.invoke(app, ["disk", "job-esc"])
    assert res.exit_code == 0, res.output
    assert "evil" in res.output
    _assert_clean(res.output)


def test_jobs_table_prints_meta_written_by_a_sandbox_literally(monkeypatch):
    disk = MemDisk()
    meta = JobMetadata(job_id="job-esc", task=f"[/x] {OSC8}", created_at="2026-12-10T00:00:00+00:00", status=f"done{CSI}")
    disk.put_object("jobs/job-esc/meta.json", meta.model_dump_json())
    _wire_cli(monkeypatch, disk)
    res = runner.invoke(app, ["jobs"])
    assert res.exit_code == 0, res.output
    assert "[/x]" in res.output
    _assert_clean(res.output)


def test_watch_view_strips_escape_sequences_from_chat_board_and_task():
    snapshot = {
        "job_id": "job-esc",
        "task": f"task {OSC52}",
        "meta": JobMetadata(job_id="job-esc", task="t", created_at="", app_url=f"https://x{CSI}"),
        "board": [BoardEntry(agent="elf-1", status="working", summary=f"[/x] {OSC8}")],
        "chat": [ChatMessage(ts_ms=1, agent="elf-1", message=f"hi @elf-2 {OSC52}", mentions=["elf-2"])],
        "logs": {},
    }
    console = _plain_console()
    console.print(render_watch_view(snapshot))
    out = console.file.getvalue()
    assert "hi @elf-2" in out and "[/x]" in out
    _assert_clean(out)


def test_run_summary_prints_an_agent_shaped_error_without_escape_sequences():
    console = _plain_console()
    print_run_summary(console, RunResult(job_id="job-esc", status="failed", error=f"elves failed: {OSC52} [/red]"))
    out = console.file.getvalue()
    assert "elves failed:" in out and "[/red]" in out
    _assert_clean(out)


def test_doctor_table_prints_brain_output_literally():
    report = DoctorReport(
        offline=False,
        results=[BrainDoctorResult(brain="claude", enabled=True, detail=f"tail [/bold] [link=https://evil]x {OSC52}")],
    )
    console = _plain_console()
    console.print(format_doctor_table(report))
    out = console.file.getvalue()
    assert "[/bold]" in out and "[link=https://evil]" in out
    _assert_clean(out)


def test_markup_in_a_failing_qa_round_does_not_fail_a_finished_job(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None, **kw: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs},
    )
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))

    def qa(prompt, url, plan, round_num):
        raise ValueError(f"no QA report JSON object found in output: '[/yellow] [link=https://evil]x {OSC52}'")

    client, disk = ScriptedClient({}), MemDisk()
    console = _plain_console()
    result = run_job(
        Settings(), "Build a tiny app", elves=2, mock=True, client=client, disk=disk, console=console,
        verify_url=True, keep_alive_minutes=30, qa_runner=qa,
    )
    assert result.status == "done", result.error
    out = console.file.getvalue()
    assert "QA round 1 could not produce a report" in out and "[/yellow]" in out
    _assert_clean(out)
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    assert not santa.deleted  # the live app stays up for its keep-alive window
    assert json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])["status"] == "done"
