import io
import os
import sys
import threading
import time

import pytest
from rich.console import Console

from elves import orchestrator
from elves.archil_client import create_elf_sandbox, exec_with_retry, expose_port_url, safe_delete_sandbox
from elves.brain_runner import BrainSpec, build_claude_brain_cmd, clean_claude_env, run_brain, run_brains_parallel
from elves.config import Settings
from elves.mock_elf import build_mock_plan, files_for_task
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent
from elves.orchestrator import OrchestratorError, run_job
from elves.watch import render_watch_view
from elves.workshop import read_latest_logs

from fakes import FakeClient, FakeResult, FakeSandbox, MemDisk, ScriptedClient


# ----------------------------------------------------------------------------- mock plan
@pytest.mark.parametrize("n", [1, 2, 3, 5])
def test_mock_plan_has_disjoint_ownership_and_matching_files(n):
    plan = build_mock_plan("Build a tiny Node app", n)
    assert [t.agent for t in plan.tasks] == [f"elf-{i}" for i in range(1, n + 1)]
    owned = [f for t in plan.tasks for f in t.owns]
    assert len(owned) == len(set(owned))
    for t in plan.tasks:
        assert set(files_for_task(t.id)) == set(t.owns)
    assert plan.integration.port == 3000 and "node --test" in files_for_task("api")["package.json"]
    assert "# Contract" in plan.contract and "/api/items" in plan.contract


def test_mock_plan_mentions_every_path_the_ui_uses():
    ui = files_for_task("ui")
    assert "/api/items" in ui["public/app.js"] and "item-form" in ui["public/index.html"]


# ----------------------------------------------------------------------------- retry helpers
class FlakySandbox:
    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    def exec(self, command, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return FakeResult(stdout="fine")


def test_exec_with_retry_recovers_from_transient_errors():
    box = FlakySandbox([ConnectionError("connection_closed: Process connection closed before exit"), RuntimeError("reset by peer")])
    assert exec_with_retry(box, "x", backoff_seconds=0).stdout == "fine"
    assert box.calls == 3


def test_exec_with_retry_gives_up_and_does_not_retry_real_errors():
    box = FlakySandbox([ConnectionError("connection_closed")] * 5)
    with pytest.raises(ConnectionError):
        exec_with_retry(box, "x", retries=3, backoff_seconds=0)
    assert box.calls == 3
    box = FlakySandbox([ValueError("bad argument")])
    with pytest.raises(ValueError):
        exec_with_retry(box, "x", backoff_seconds=0)
    assert box.calls == 1


def test_exec_with_retry_does_not_retry_nonzero_exit():
    class Failing:
        calls = 0

        def exec(self, command, **kw):
            self.calls += 1
            return FakeResult(exit_code=2)

    box = Failing()
    assert exec_with_retry(box, "x", backoff_seconds=0).exit_code == 2
    assert box.calls == 1


def test_expose_port_url_adds_scheme_and_safe_delete():
    class Box:
        def expose_port(self, port):
            return f"{port}-abc.example.app"

    assert expose_port_url(Box(), 3000) == "https://3000-abc.example.app"

    class Full:
        def expose_port(self, port):
            return "http://x"

    assert expose_port_url(Full(), 1) == "http://x"
    box = FakeSandbox()
    assert safe_delete_sandbox(box) and box.stopped and box.deleted

    class Broken:
        def stop(self):
            raise RuntimeError("already stopped")

        def delete(self):
            raise RuntimeError("nope")

    assert safe_delete_sandbox(Broken()) is False


# ----------------------------------------------------------------------------- brain runner
def py(script):
    return [sys.executable, "-c", script]


STREAM_SCRIPT = (
    "import json,time\n"
    "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'mcp__elves__bash',"
    "'input':{'command':'echo key-ABCDEFGH12345'}}]}}), flush=True)\n"
    "time.sleep(1)\n"
    "print('plain line with Bearer abcdefghijkl', flush=True)\n"
    "print(json.dumps({'type':'result','is_error':False,'result':'done'}), flush=True)\n"
)


def spec(agent, script, **kw):
    return BrainSpec(agent=agent, command=py(script), cwd=os.getcwd(), env=dict(os.environ), **kw)


def test_brains_run_concurrently_and_logs_are_redacted():
    disk = MemDisk()
    start = time.monotonic()
    results = run_brains_parallel([spec("elf-1", STREAM_SCRIPT), spec("elf-2", STREAM_SCRIPT)], disk, "j1")
    elapsed = time.monotonic() - start
    # Each brain sleeps 1 s, and its duration also counts its own start-up, which a loaded Windows machine stretches
    # well past a fixed bound. One after the other they would take at least the sum; overlapped, about the longest.
    durations = [r.duration_seconds for r in results.values()]
    assert elapsed < sum(durations) - 0.25, (elapsed, durations)
    assert all(r.ok and r.tool_calls == 1 for r in results.values())
    raw = disk.store["jobs/j1/logs/elf-1.jsonl"].decode()
    assert "ABCDEFGH12345" not in raw and "bash" in raw and '"kind": "stream"' in raw
    assert read_latest_logs(disk, "j1") == {}  # stream events are not shown as tool calls


def test_brain_timeout_and_nonzero_exit():
    disk = MemDisk()
    slow = run_brain(spec("elf-1", "import time; time.sleep(30)", timeout_seconds=1), disk, "j1")
    assert slow.timed_out and not slow.ok and "timed out" in slow.error
    assert slow.duration_seconds < 10
    bad = run_brain(spec("elf-1", "import sys; print('boom key-ABCDEFGH12345'); sys.exit(3)"), disk, "j1")
    assert bad.exit_code == 3 and not bad.ok and "ABCDEFGH12345" not in bad.error


def test_brain_retries_once_when_no_tool_was_called():
    disk = MemDisk()
    res = run_brain(spec("elf-1", "print('hello')", retry_on_zero_tools=True), disk, "j1")
    assert res.retries == 1 and res.tool_calls == 0
    res = run_brain(spec("elf-1", STREAM_SCRIPT, retry_on_zero_tools=True), disk, "j1")
    assert res.retries == 0 and res.tool_calls == 1


def test_brain_cancel_event_stops_the_process():
    disk = MemDisk()
    cancel = threading.Event()
    threading.Timer(0.8, cancel.set).start()
    start = time.monotonic()
    res = run_brain(spec("elf-1", "import time; time.sleep(30)", timeout_seconds=60), disk, "j1", cancel)
    assert res.cancelled and time.monotonic() - start < 10


def test_claude_command_never_uses_bare_and_env_is_cleaned(monkeypatch):
    cmd = build_claude_brain_cmd("do it", "/tmp/x.json", "sonnet")
    assert "--bare" not in cmd and cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "mcp__elves__*" in cmd
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "y")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "z")
    env = clean_claude_env()
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        assert var not in env
    assert "PATH" in env


# ----------------------------------------------------------------------------- watch view
def render_text(snapshot, width=110):
    console = Console(file=io.StringIO(), width=width, force_terminal=False, color_system=None)
    console.print(render_watch_view(snapshot))
    return console.file.getvalue()


def test_watch_view_shows_board_chat_mentions_and_latest_tool():
    snapshot = {
        "job_id": "20261210-1000-demo",
        "task": "Build a tiny Node app",
        "meta": JobMetadata(job_id="20261210-1000-demo", task="x", created_at="t", status="working",
                            app_url="https://app.example", tests_passed=True, duration_seconds=42),
        "board": [BoardEntry(agent="elf-1", status="working", summary="api"), BoardEntry(agent="elf-2", status="done", summary="ui")],
        "chat": [ChatMessage(ts_ms=1_700_000_000_000, agent="elf-1", message="hi @elf-2 contract is fixed", mentions=["elf-2"])],
        "logs": {"elf-1": [LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "node --test"}, duration_ms=812)]},
    }
    out = render_text(snapshot)
    for expected in ("20261210-1000-demo", "Build a tiny Node app", "working", "elf-1", "elf-2", "@elf-2",
                     "$ node --test", "https://app.example", "tests=pass"):
        assert expected in out, expected


def test_watch_view_handles_empty_job():
    out = render_text({"job_id": "j", "task": "", "meta": None, "board": [], "chat": [], "logs": {}})
    assert "no messages yet" in out and "no board entries yet" in out and "unknown" in out


# ----------------------------------------------------------------------------- orchestrator (offline)
def quiet():
    return Console(file=io.StringIO(), force_terminal=False)


def test_setup_failure_deletes_every_sandbox_and_marks_job_failed():
    client, disk = FakeClient(fail_on="git clone -q"), MemDisk()
    result = run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(), verify_url=False)
    assert result.status == "failed" and "could not set up elves" in result.error
    assert len(client.created) == 3  # santa + 2 elves
    assert all(box.deleted for box in client.created)
    assert all(box.kwargs["on_timeout"] == "delete" and box.kwargs["max_ttl_seconds"] for box in client.created)
    assert all(box.kwargs["labels"]["app"] == "elves" and box.kwargs["labels"]["job"] == result.job_id for box in client.created)
    assert all(box.kwargs["vcpu_count"] == 2 and box.kwargs["mem_size_mib"] == 4096 for box in client.created)
    meta = orchestrator.write_job_meta  # job metadata ends in a terminal state on the disk
    assert b'"status": "failed"' in disk.store[f"jobs/{result.job_id}/meta.json"]


def test_ctrl_c_during_work_cleans_up_everything(monkeypatch):
    client, disk = FakeClient(), MemDisk()

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(orchestrator, "run_brains_parallel", interrupted)
    result = run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(), verify_url=False)
    assert result.status == "cancelled"
    assert len(client.created) == 3 and all(box.deleted for box in client.created)


def test_failed_elf_fails_the_job_and_cleans_up(monkeypatch):
    from elves.brain_runner import BrainRunResult

    client, disk = FakeClient(), MemDisk()
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, d, j, c=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=1, error="boom") for s in specs},
    )
    result = run_job(Settings(), "Build a tiny Node app", elves=2, client=client, disk=disk, console=quiet(), verify_url=False)
    assert result.status == "failed" and "elves failed" in result.error
    assert all(box.deleted for box in client.created)
    assert result.elf_results["elf-1"]["ok"] is False


def test_sandbox_names_satisfy_archil_rules():
    import re

    from elves.orchestrator import sandbox_name

    for job in ("20261210-0841Z-mock-report-check", "20261210-0841Z-" + "x" * 40):
        for agent in ("santa", "elf-3"):
            name = sandbox_name(job, agent)
            assert re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name), name


def test_create_elf_sandbox_mounts_only_the_job_directory():
    client, disk = FakeClient(), MemDisk()
    create_elf_sandbox(client, disk, name="box", job_id="job-1", agent="elf-1")
    mount = client.created[0].kwargs["mounts"][0]
    assert mount.path == "/workshop"
    assert mount.subdirectory == "jobs/job-1"

    create_elf_sandbox(client, disk, name="box-2", job_id="job-1", agent="elf-2", subdirectory="")
    assert client.created[1].kwargs["mounts"][0].subdirectory is None


def test_sandbox_name_preserves_unique_agent_suffixes_for_very_long_job_ids():
    from elves.orchestrator import sandbox_name

    job = "20261210-0841Z-" + "x" * 100
    names = {agent: sandbox_name(job, agent) for agent in ("santa", "elf-1", "elf-2")}
    assert len(set(names.values())) == 3
    for agent, name in names.items():
        assert len(name) <= 63
        assert name.endswith(f"-{agent}")


def test_orchestrator_passes_santa_and_elf_efforts(monkeypatch):
    seen: dict = {"plan": None, "heal": None, "elf_cmds": []}
    client, disk = ScriptedClient({"conflict": True}), MemDisk()

    def fake_plan(task, tree, n, model, **kw):
        seen["plan"] = kw.get("effort")
        return build_mock_plan(task, n)

    def fake_brains(specs, d, j, cancel=None):
        from elves.brain_runner import BrainRunResult

        seen["elf_cmds"] = [s.command for s in specs]
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    def fake_heal(**kw):
        from elves.brain_runner import BrainRunResult

        seen["heal"] = kw.get("effort")
        client.state["healed"] = True
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)

    settings = Settings(elves_santa_effort="low", elves_elf_effort="high")
    result = run_job(
        settings,
        "Build a tiny Node app",
        elves=2,
        mock=False,
        client=client,
        disk=disk,
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )
    assert result.status == "done"
    assert seen["plan"] == "low"
    assert seen["heal"] == "low"
    assert len(seen["elf_cmds"]) == 2
    for cmd in seen["elf_cmds"]:
        assert cmd[cmd.index("--effort") + 1] == "high"
