"""Offline tests for ``elves say`` human-in-the-loop chat, bridge priority, Santa prompts, mock ack, and UI views."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves.bridge import BridgeCore
from elves.config import Settings
from elves.mock_elf import MockElf, build_mock_plan
from elves.models import BoardEntry, ChatMessage, JobMetadata
from elves.patch_notes import render_patch_notes
from elves.receipts import verify_job_receipts
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.santa import heal_with_santa, plan_with_santa
from elves.say import MAX_SAY_CHARS, format_operator_notes_for_santa, post_human_message, sanitize_say_message
from elves.watch import fetch_watch_snapshot, render_watch_view
from elves.workshop import post_chat, read_chat, write_job_meta, write_task
from tests.fakes import MemDisk


class _StubSandbox:
    def __init__(self) -> None:
        self.id = "sb-say"
        self.files = SimpleNamespace(upload_file=lambda *_a, **_k: None)

    def exec(self, cmd: str, **_kw):
        if "cat CONTRACT.md" in cmd or "read" in cmd:
            return SimpleNamespace(exit_code=0, stdout="# Contract\n", stderr="")
        if "git add -A" in cmd or "node --test" in cmd:
            return SimpleNamespace(exit_code=0, stdout="ok\n", stderr="")
        return SimpleNamespace(exit_code=0, stdout="", stderr="")


def test_sanitize_say_message_strips_escapes_redacts_secrets_and_checks_length():
    cleaned = sanitize_say_message("  @all use sk-ant-secret00001234 carefully\x1b]52;c;abc\x07  ")
    assert "sk-ant-secret" not in cleaned
    assert "[REDACTED]" in cleaned
    assert "\x1b" not in cleaned and "\x07" not in cleaned

    with pytest.raises(ValueError, match="empty"):
        sanitize_say_message("  \x1b\x07   ")
    with pytest.raises(ValueError, match=str(MAX_SAY_CHARS)):
        sanitize_say_message("x" * (MAX_SAY_CHARS + 1))


def test_post_human_message_checks_active_status_and_sets_author_you():
    disk = MemDisk()
    with pytest.raises(ValueError, match="was not found"):
        post_human_message(disk, "20261211-missing", "hello")

    for done_status in ("done", "failed", "cancelled"):
        jid = f"20261211-{done_status}"
        write_job_meta(disk, JobMetadata(job_id=jid, task="t", created_at="now", status=done_status))
        with pytest.raises(ValueError, match="not running"):
            post_human_message(disk, jid, "@all hi")

    active_id = "20261211-active"
    write_job_meta(disk, JobMetadata(job_id=active_id, task="t", created_at="now", status="working"))
    msg = post_human_message(disk, active_id, "@elf-1 @santa focus on tests")
    assert msg.agent == "you"
    assert msg.mentions == ["elf-1", "santa"]
    stored = read_chat(disk, active_id)
    assert len(stored) == 1 and stored[0].agent == "you"


def test_bridge_chat_read_prioritizes_and_labels_human_operator_messages():
    disk = MemDisk()
    job_id = "20261211-bridge-say"
    write_job_meta(disk, JobMetadata(job_id=job_id, task="t", created_at="now", status="working"))
    core_elf1 = BridgeCore(_StubSandbox(), disk, job_id=job_id, agent="elf-1", cwd="/work")
    core_elf2 = BridgeCore(_StubSandbox(), disk, job_id=job_id, agent="elf-2", cwd="/work")

    post_chat(disk, job_id, "elf-2", "@elf-1 upstream API ready")
    post_human_message(disk, job_id, "@all keep response JSON concise")
    post_human_message(disk, job_id, "@elf-2 add rate-limit header")

    read_elf1 = core_elf1.chat_read(since_ms=0, mentions_only=True)
    lines = read_elf1.splitlines()
    assert lines[0].startswith("[") and "you [from the human operator]: @all keep response JSON concise" in lines[0]
    assert "@elf-1 upstream API ready" in lines[1]
    assert "add rate-limit header" not in read_elf1

    read_elf2 = core_elf2.chat_read(since_ms=0, mentions_only=True)
    assert "add rate-limit header" in read_elf2
    assert "keep response JSON concise" in read_elf2


def test_santa_plan_and_heal_and_mock_elf_handle_operator_messages(monkeypatch, tmp_path):
    disk = MemDisk()
    job_id = "20261211-santa-say"
    write_job_meta(disk, JobMetadata(job_id=job_id, task="t", created_at="now", status="working"))
    post_human_message(disk, job_id, "@santa add health route; token key-1234567890")
    notes = format_operator_notes_for_santa(read_chat(disk, job_id))
    assert "[from the human operator]" in notes and "key-1234567890" not in notes

    seen_prompts: list[str] = []
    valid_json = json.dumps(build_mock_plan("Tiny app", 1).model_dump())

    def fake_runner(prompt: str, _schema: str, _model: str, _timeout: int) -> str:
        seen_prompts.append(prompt)
        return valid_json

    plan_with_santa("Tiny app", "README.md", 1, "opus", runner=fake_runner, operator_notes=notes)
    assert "Human operator messages" in seen_prompts[0] and "[from the human operator]" in seen_prompts[0]

    captured_cmds: list[list[str]] = []
    monkeypatch.setattr("elves.santa.run_brain", lambda spec, *_a: (captured_cmds.append(spec.command), SimpleNamespace(ok=True))[1])
    cfg = tmp_path / "mcp.json"
    cfg.write_text("{}", encoding="utf-8")
    heal_with_santa(
        prompt="Base repair prompt",
        mcp_config=cfg,
        model="opus",
        job_id=job_id,
        disk=disk,
        cwd=str(tmp_path),
        operator_notes=notes,
    )
    assert "Human operator messages" in captured_cmds[0][captured_cmds[0].index("-p") + 1]

    class _MockCore:
        def __init__(self) -> None:
            self.posted: list[str] = []

        def board_update(self, **_kw) -> str:
            return "Board updated"

        def read_file(self, **_kw) -> str:
            return "# Contract"

        def write_file(self, **_kw) -> str:
            return "Wrote"

        def bash(self, **_kw) -> str:
            return "exit_code: 0\nok"

        def chat_read(self, **_kw) -> str:
            return "[100] you [from the human operator]: @all stay festive"

        def chat_say(self, message: str = "", **_kw) -> str:
            self.posted.append(message)
            return f"Posted: {message}"

    mc = _MockCore()
    MockElf(mc, "elf-1", "api", ["elf-2"]).run()
    assert any(m.startswith("@you elf-1 acknowledged operator message") for m in mc.posted)


def test_watch_replay_report_and_cli_say_highlight_human_without_inflating_elves(monkeypatch, tmp_path):
    disk = MemDisk()
    job_id = "20261211-ui-say"
    write_task(disk, job_id, "Build toy tracker")
    write_job_meta(disk, JobMetadata(job_id=job_id, task="Build toy tracker", created_at="now", elves_count=2, status="working"))
    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    res = CliRunner().invoke(cli.app, ["say", job_id, "@all add sparkle endpoint"])
    assert res.exit_code == 0, res.output
    assert f"Posted to {job_id} as you" in res.output

    data = ReportData(
        job_id=job_id,
        task="Build toy tracker",
        meta=read_chat(disk, job_id) and JobMetadata(job_id=job_id, task="Build toy tracker", created_at="now", elves_count=2, status="done"),
        board=[BoardEntry(agent="elf-1", status="done", summary="done")],
        chat=[ChatMessage(ts_ms=1000, agent="you", message="@all add sparkle endpoint", mentions=["all"])],
        summary={"status": "done", "commits_by_agent": {"elf-1": ["abc1234 work"]}},
    )
    html = render_report_html(data)
    assert '<div class="k">Elves</div><div class="v">1</div>' in html
    assert 'data-human="1"' in html and "you &middot; operator" in html
    assert html.count('class="msg"') == len(data.chat)

    md = render_report_markdown(data)
    assert "| Elves | 1 |" in md
    assert "you (human operator)" in md

    assert "you" not in render_patch_notes(data)
    assert verify_job_receipts(data).total == 1  # only elf-1 board done, not human message

    snap = fetch_watch_snapshot(disk, job_id)
    view = render_watch_view(snap, live=False)
    buf = io.StringIO()
    Console(file=buf, width=120, force_terminal=False).print(view)
    rendered = buf.getvalue()
    assert "YOU [operator]:" in rendered and "@all add sparkle endpoint" in rendered

    write_job_meta(disk, JobMetadata(job_id=job_id, task="Build toy tracker", created_at="now", elves_count=2, status="done"))
    done_fail = CliRunner().invoke(cli.app, ["say", job_id, "too late"])
    assert done_fail.exit_code == 1
    assert "not running" in done_fail.output
