"""Regression tests for the findings in the correctness review (REPORT-correctness.md)."""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values
from rich.console import Console
from typer.testing import CliRunner

from elves import archil_client, brain_runner, cli, mock_elf, orchestrator, santa, watch
from elves.brain_runner import BrainSpec, run_brain
from elves.bridge import BridgeCore
from elves.config import Settings, load_settings
from elves.mock_elf import build_mock_plan
from elves.models import JobMetadata
from elves.orchestrator import (
    MAX_HEAL_ROUNDS,
    elf_ttl_seconds,
    run_job,
    santa_ttl_seconds,
    write_child_env_file,
)
from elves.watch import fetch_watch_snapshot, render_watch_view
from elves.workshop import update_board, write_job_meta

from fakes import FakeClient, FakeSandbox, MemDisk, ScriptedClient


def quiet() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


# ----------------------------------------------------------------------------- 1. sandbox TTLs
def test_santa_ttl_outlives_the_whole_pipeline_with_the_demo_settings():
    # demo.sh uses --keep-alive 10 with the default --timeout 1200; the old formula gave 1800 s in total.
    brain_timeout, keep_alive = 1200, 10
    plan = 2 * 600
    work = 2 * brain_timeout  # includes the zero-tool retry
    integrate = 2 * 300 + MAX_HEAL_ROUNDS * (600 + 2 * 300)
    assert santa_ttl_seconds(brain_timeout, keep_alive) >= plan + work + integrate + keep_alive * 60


def test_elf_ttl_grows_with_the_brain_timeout():
    assert elf_ttl_seconds(1200) >= 2 * 1200
    assert elf_ttl_seconds(3600) >= 2 * 3600
    assert elf_ttl_seconds(60) == 1800  # never shorter than the old fixed value


def test_run_job_creates_sandboxes_with_budgeted_ttls():
    client, disk = FakeClient(fail_on="git clone -q"), MemDisk()
    run_job(
        Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(),
        verify_url=False, brain_timeout=1800, keep_alive_minutes=10,
    )
    by_agent = {box.kwargs["labels"]["agent"]: box.kwargs["max_ttl_seconds"] for box in client.created}
    assert by_agent["santa"] == santa_ttl_seconds(1800, 10)
    assert by_agent["elf-1"] == by_agent["elf-2"] == elf_ttl_seconds(1800)
    assert orchestrator.elf_ttl_seconds(1800) >= 2 * 1800


# ----------------------------------------------------------------------------- 2. brain stdout pump
def test_brain_utf8_output_that_the_locale_codec_cannot_decode_is_not_a_timeout(tmp_path):
    # "❌" is E2 9D 8C and "🎁" ends in 0x81: both are undefined in cp1252 (the Windows locale codec).
    script = "import sys\nsys.stdout.buffer.write('tests: \\u274c 2 failed \\U0001f381\\n'.encode('utf-8'))\n"
    spec = BrainSpec(agent="elf-1", command=[sys.executable, "-c", script], cwd=str(tmp_path), timeout_seconds=20,
                     env=dict(os.environ))
    started = time.monotonic()
    result = run_brain(spec, MemDisk(), "job")
    assert not result.timed_out and result.exit_code == 0
    assert time.monotonic() - started < 10
    assert any("\u274c" in line for line in result.tail)


def test_a_crashing_stdout_reader_still_ends_the_run(monkeypatch, tmp_path):
    seen: dict = {}

    class ExplodingStdout:
        def __iter__(self):
            yield '{"type":"result","is_error":false,"result":"done"}\n'
            raise OSError("pipe broke")

    class FakePopen:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)
            self.stdout = ExplodingStdout()
            self.returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(brain_runner.subprocess, "Popen", FakePopen)
    spec = BrainSpec(agent="elf-1", command=["claude"], cwd=str(tmp_path), timeout_seconds=30, env={})
    started = time.monotonic()
    result = run_brain(spec, MemDisk(), "job")
    assert time.monotonic() - started < 5, "the reader's death must not wait for the brain timeout"
    assert not result.timed_out and result.exit_code == 0
    assert any("stdout reader failed" in line for line in result.tail)
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"


def test_santa_planning_decodes_claude_output_as_utf8(monkeypatch):
    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "\u274c"}', stderr="")

    monkeypatch.setattr(santa.subprocess, "run", fake_run)
    santa.run_claude_json("plan", "{}", "opus", 5)
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"


# ----------------------------------------------------------------------------- 3. cleanup under a second interrupt
def _interrupt(*args, **kwargs):
    raise KeyboardInterrupt()


def test_a_second_interrupt_during_the_report_still_deletes_every_sandbox(monkeypatch):
    monkeypatch.setattr(orchestrator, "run_brains_parallel", _interrupt)  # first Ctrl+C
    monkeypatch.setattr(orchestrator, "publish_report", _interrupt)  # second Ctrl+C while reporting
    client, disk = FakeClient(), MemDisk()
    result = run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(),
                     verify_url=False)
    assert result.status == "cancelled"
    assert len(client.created) == 3 and all(box.deleted for box in client.created)


def test_interrupts_are_ignored_while_sandboxes_are_deleted_and_restored_afterwards(monkeypatch):
    before_int, before_term = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    seen: list = []
    real_delete = orchestrator.safe_delete_sandbox

    def recording_delete(box, **kwargs):
        seen.append((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)))
        return real_delete(box, **kwargs)

    monkeypatch.setattr(orchestrator, "safe_delete_sandbox", recording_delete)
    monkeypatch.setattr(orchestrator, "run_brains_parallel", _interrupt)
    client, disk = FakeClient(), MemDisk()
    run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(), verify_url=False)
    assert seen and all(handlers == (signal.SIG_IGN, signal.SIG_IGN) for handlers in seen)
    assert signal.getsignal(signal.SIGINT) == before_int
    assert signal.getsignal(signal.SIGTERM) == before_term


# ----------------------------------------------------------------------------- 5. children get the resolved settings
def test_child_env_file_round_trips_through_load_settings(tmp_path, monkeypatch):
    for name in ("ARCHIL_API_KEY", "ARCHIL_REGION", "ELVES_DISK_ID"):
        monkeypatch.delenv(name, raising=False)
    tricky = r"key with 'quote' \back\slash \\double $HOME #not-a-comment"
    settings = Settings(archil_api_key=tricky, archil_region="aws-eu-west-1", elves_disk_id="dsk-123")
    path = write_child_env_file(settings, str(tmp_path))
    loaded = load_settings(path)
    assert loaded.archil_api_key == tricky
    assert loaded.archil_region == "aws-eu-west-1"
    assert loaded.elves_disk_id == "dsk-123"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_shell_only_archil_settings_reach_the_children(tmp_path, monkeypatch):
    # The key and disk exist only in the shell; the user's .env file does not exist.
    monkeypatch.setenv("ARCHIL_API_KEY", "shell-only-key")
    monkeypatch.setenv("ELVES_DISK_ID", "dsk-shell")
    user_env = tmp_path / ".env"
    seen: dict = {}

    def fake_parallel(specs, disk, job_id, cancel_event=None):
        cmd = specs[0].command
        child_env = Path(cmd[cmd.index("--env-file") + 1])
        seen["path"] = child_env
        seen["values"] = dotenv_values(child_env)  # what the child reads (its own env has no ARCHIL_*)
        seen["env"] = specs[0].env
        return {s.agent: brain_runner.BrainRunResult(agent=s.agent, exit_code=0, tool_calls=1) for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_parallel)
    run_job(load_settings(user_env), "Build a tiny Node app", elves=1, client=FakeClient(), disk=MemDisk(),
            console=quiet(), verify_url=False, env_file=user_env)
    assert seen["path"] != user_env
    assert seen["values"]["ARCHIL_API_KEY"] == "shell-only-key"
    assert seen["values"]["ELVES_DISK_ID"] == "dsk-shell"
    assert "ARCHIL_API_KEY" not in (seen["env"] or {})
    assert not seen["path"].exists(), "the private copy must be removed with the brain directory"


# ----------------------------------------------------------------------------- 8. untrusted text is never Rich markup
MARKUP = "fixed [/bold] the [red] parser [/]"


def test_watch_renders_agent_text_that_looks_like_markup():
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id="j1", task="t", created_at="2026-12-10T10:00:00+00:00", status="running"))
    update_board(disk, "j1", "elf-1", "working", summary=MARKUP)
    out = io.StringIO()
    Console(file=out, width=200, force_terminal=False, color_system=None).print(
        render_watch_view(fetch_watch_snapshot(disk, "j1"))
    )
    assert MARKUP in out.getvalue()


def test_watch_keeps_running_when_one_fetch_fails(monkeypatch):
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id="j1", task="t", created_at="2026-12-10T10:00:00+00:00", status="running"))
    real_fetch = watch.fetch_watch_snapshot
    calls = {"n": 0}

    def flaky_fetch(d, job_id):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("blip")
        return real_fetch(d, job_id)

    monkeypatch.setattr(watch, "fetch_watch_snapshot", flaky_fetch)
    watch.watch_job(disk, "j1", interval=0.01, max_seconds=0.2, console=quiet())
    assert calls["n"] > 2


def test_jobs_lists_a_task_that_looks_like_markup(tmp_path, monkeypatch):
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id="j1", task=MARKUP, created_at="2026-12-10T10:00:00+00:00"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: disk)
    monkeypatch.setenv("COLUMNS", "200")
    env_file = tmp_path / ".env"
    env_file.write_text("ARCHIL_API_KEY=k\nELVES_DISK_ID=dsk\n", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["jobs", "--env-file", str(env_file)])
    assert result.exit_code == 0, result.output
    assert MARKUP[:20] in result.output


def test_a_job_error_that_looks_like_markup_is_reported_not_raised(monkeypatch):
    def broken_create(*args, **kwargs):
        raise RuntimeError(f"quota {MARKUP}")

    monkeypatch.setattr(orchestrator, "create_elf_sandbox", broken_create)
    console = quiet()
    result = run_job(Settings(), "Build a tiny Node app", elves=1, client=FakeClient(), disk=MemDisk(),
                     console=console, verify_url=False)
    assert result.status == "failed"
    assert MARKUP in console.file.getvalue()


# ----------------------------------------------------------------------------- 10. mock elf push retry
@pytest.mark.skipif(not (shutil.which("sh") and shutil.which("git")), reason="needs sh and git")
def test_mock_push_retry_pushes_the_work_a_failed_attempt_committed(tmp_path):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "elf", "GIT_AUTHOR_EMAIL": "elf@elves.local",
        "GIT_COMMITTER_NAME": "elf", "GIT_COMMITTER_EMAIL": "elf@elves.local",
    }
    work = tmp_path / "work"
    work.mkdir()

    def sh(cmd, cwd=work):
        return subprocess.run(["sh", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True)

    assert sh("git init -q -b elf-1 && git commit -q --allow-empty -m init && git remote add origin ../remote.git")\
        .returncode == 0
    (work / "app.js").write_text("module.exports = 1;\n", encoding="utf-8")
    push = mock_elf.push_command("t1", "elf-1")
    assert sh(push).returncode != 0  # no remote yet: the commit lands, the push fails
    assert sh("git init -q --bare remote.git", cwd=tmp_path).returncode == 0
    retry = sh(push)
    assert retry.returncode == 0, retry.stderr
    assert "feat(t1)" in sh("git log --format=%s elf-1", cwd=tmp_path / "remote.git").stdout


# ----------------------------------------------------------------------------- 11. a brain is never left running
@pytest.mark.parametrize("error", [RuntimeError("disk exploded"), KeyboardInterrupt()])
def test_an_error_while_reading_a_brain_still_stops_its_process(monkeypatch, tmp_path, error):
    started: list = []
    real_popen = subprocess.Popen

    def recording_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        started.append(proc)
        return proc

    def exploding_log(*args, **kwargs):
        raise error

    monkeypatch.setattr(brain_runner.subprocess, "Popen", recording_popen)
    monkeypatch.setattr(brain_runner, "_log_stream_event", exploding_log)
    script = "import json, time\nprint(json.dumps({'type': 'assistant'}), flush=True)\ntime.sleep(60)\n"
    spec = BrainSpec(agent="santa", command=[sys.executable, "-c", script], cwd=str(tmp_path), timeout_seconds=60,
                     env=dict(os.environ))
    with pytest.raises(type(error)):
        run_brain(spec, MemDisk(), "job")
    assert started and started[0].poll() is not None, "the brain process was left running"


# ----------------------------------------------------------------------------- 15. a brain that never used a tool
def test_a_brain_that_calls_no_tool_twice_is_not_ok(tmp_path):
    spec = BrainSpec(agent="elf-1", command=[sys.executable, "-c", "print('I cannot see any tools')"],
                     cwd=str(tmp_path), timeout_seconds=30, env=dict(os.environ), retry_on_zero_tools=True)
    result = run_brain(spec, MemDisk(), "job")
    assert result.exit_code == 0 and result.retries == 1 and result.tool_calls == 0
    assert not result.ok
    assert "without calling any Elves tool" in result.error


def test_a_brain_without_the_tool_requirement_is_still_ok_without_tools(tmp_path):
    spec = BrainSpec(agent="elf-1", command=[sys.executable, "-c", "print('mock output')"], cwd=str(tmp_path),
                     timeout_seconds=30, env=dict(os.environ))
    assert run_brain(spec, MemDisk(), "job").ok


# ----------------------------------------------------------------------------- 9. conflict repair scope
def _scripted_claude_run(monkeypatch, state, elves):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator, "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: brain_runner.BrainRunResult(agent=s.agent, exit_code=0, tool_calls=3) for s in specs
        },
    )

    def fake_heal(*, prompt, **kwargs):
        state["healed"] = True
        state["heals"] = state.get("heals", 0) + 1
        state.setdefault("prompts", []).append(prompt)
        return brain_runner.BrainRunResult(agent="santa", exit_code=0, tool_calls=3)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return run_job(Settings(), "Build a tiny app", elves=elves, client=ScriptedClient(state), disk=MemDisk(),
                   console=quiet(), verify_url=False, keep_alive_minutes=0, mock=False)


def test_a_conflict_repair_with_branches_still_pending_is_told_not_to_rebuild_them(monkeypatch):
    state = {"conflict": True}  # merging origin/elf-2 conflicts; elf-3 is merged after it
    result = _scripted_claude_run(monkeypatch, state, elves=3)
    assert result.status == "done", result.error
    prompt = state["prompts"][0]
    assert "not merged yet" in prompt and "elf-3" in prompt
    assert "elf-1," not in prompt.split("not merged yet")[1]  # only the pending branches are listed


def test_a_conflict_repair_on_the_last_branch_has_no_pending_note(monkeypatch):
    state = {"conflict": True}
    result = _scripted_claude_run(monkeypatch, state, elves=2)
    assert result.status == "done", result.error
    assert "not merged yet" not in state["prompts"][0]


# ----------------------------------------------------------------------------- 6. Santa waits for the pushes
@pytest.mark.skipif(not (shutil.which("sh") and shutil.which("git")), reason="needs sh and git")
def test_santa_fetch_waits_for_an_elf_push_that_lands_late(tmp_path):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "elf", "GIT_AUTHOR_EMAIL": "elf@elves.local",
        "GIT_COMMITTER_NAME": "elf", "GIT_COMMITTER_EMAIL": "elf@elves.local",
    }

    def sh(cmd, cwd=tmp_path):
        return subprocess.run(["sh", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True)

    assert sh("git init -q --bare -b main origin.git && git clone -q origin.git seed && cd seed && "
              "git commit -q --allow-empty -m init && git push -q origin main && cd .. && "
              "git clone -q origin.git santa && git clone -q origin.git elf").returncode == 0
    late_push = threading.Timer(1.5, lambda: sh("git checkout -q -b elf-1 && git commit -q --allow-empty -m work "
                                                "&& git push -q origin elf-1", cwd=tmp_path / "elf"))
    late_push.start()
    try:
        fetched = sh(orchestrator._fetch_until_pushed_cmd(["elf-1"], tries=10, delay=1), cwd=tmp_path / "santa")
    finally:
        late_push.join()
    assert fetched.returncode == 0, fetched.stderr
    assert sh("git rev-parse --verify --quiet refs/remotes/origin/elf-1", cwd=tmp_path / "santa").returncode == 0


@pytest.mark.skipif(not (shutil.which("sh") and shutil.which("git")), reason="needs sh and git")
def test_santa_fetch_gives_up_and_leaves_the_missing_branch_to_the_did_not_push_check(tmp_path):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}

    def sh(cmd, cwd=tmp_path):
        return subprocess.run(["sh", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True)

    assert sh("git init -q --bare origin.git && git clone -q origin.git santa").returncode == 0
    started = time.monotonic()
    fetched = sh(orchestrator._fetch_until_pushed_cmd(["elf-9"], tries=2, delay=0), cwd=tmp_path / "santa")
    assert fetched.returncode == 0 and time.monotonic() - started < 30


def test_integrate_fetch_waits_for_every_elf_branch(monkeypatch):
    calls: list = []
    real_sh = orchestrator._sh

    def spy(sandbox, command, **kwargs):
        calls.append((command, kwargs))
        return real_sh(sandbox, command, **kwargs)

    monkeypatch.setattr(orchestrator, "_sh", spy)
    result = _scripted_claude_run(monkeypatch, {}, elves=2)
    assert result.status == "done", result.error
    fetches = [(c, k) for c, k in calls if k.get("what") == "santa: fetch"]
    assert fetches and "refs/remotes/origin/elf-1" in fetches[0][0] and "refs/remotes/origin/elf-2" in fetches[0][0]
    assert fetches[0][1]["timeout"] >= 60


# ----------------------------------------------------------------------------- 12. cleanup reconcile
class _SdkLikeBox:
    """Like an SDK Sandbox: no ``deleted`` flag, a ``status`` that turns "deleting" and a 409 on a second delete."""

    def __init__(self, box_id):
        self.id = box_id
        self.status = "running"
        self.deletes = 0

    def stop(self):
        pass

    def delete(self):
        self.deletes += 1
        if self.status in ("deleting", "deleted"):
            raise RuntimeError("409 Conflict: sandbox is being deleted")
        self.status = "deleting"


def test_cleanup_skips_sandboxes_that_are_already_deleting(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda s: None)
    boxes = [_SdkLikeBox(f"sbx-{i}") for i in range(3)]
    client = SimpleNamespace(sandboxes=SimpleNamespace(list=lambda labels: list(boxes)))
    deleted, remaining = archil_client.cleanup_job_sandboxes(client, "job-1")
    assert deleted == ["sbx-0", "sbx-1", "sbx-2"] and remaining == []
    assert [box.deletes for box in boxes] == [1, 1, 1]


# ----------------------------------------------------------------------------- 13. chat messages that land late
def _post(disk, ts, agent, message):
    payload = {"ts_ms": ts, "agent": agent, "message": message, "mentions": []}
    disk.put_object(f"jobs/j1/chat/{ts}-{agent}.json", json.dumps(payload), "application/json")


def test_chat_read_delivers_a_message_that_landed_after_a_newer_one_was_read():
    disk = MemDisk()
    core = BridgeCore(FakeSandbox(), disk, "j1", "elf-1")
    now = int(time.time() * 1000)
    _post(disk, now, "elf-2", "API is ready")
    assert "API is ready" in core.chat_read(since_ms=0)
    _post(disk, now - 300, "elf-3", "renamed /api/items")  # stamped earlier, its upload finished later
    late = core.chat_read(since_ms=now)
    assert "renamed /api/items" in late and "API is ready" not in late
    assert core.chat_read(since_ms=now) == "No new messages."  # delivered once
    assert "API is ready" in core.chat_read(since_ms=0)  # an explicit re-read still returns the history
