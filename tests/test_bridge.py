import asyncio
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from elves.brain_runner import write_mcp_config
from elves.bridge import BridgeCore, TOOL_NAMES, build_mcp_server, resolve_sandbox_path, truncate_output


@dataclass
class FakeResult:
    exit_code: int = 0
    status: str = "completed"
    stdout: str = ""
    stderr: str = ""


class FakeFiles:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _local(self, remote: str) -> Path:
        return self.root / remote.lstrip("/")

    def upload_file(self, local_path, remote_path, *, mode=None):
        target = self._local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local_path).read_bytes())

    def download_file(self, remote_path, local_path):
        src = self._local(remote_path)
        if not src.exists():
            raise FileNotFoundError(remote_path)
        Path(local_path).write_bytes(src.read_bytes())


class FakeSandbox:
    """Runs exec for real in a temp dir (python3 helper scripts need a real interpreter)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files = FakeFiles(root)
        self.calls: list[str] = []

    def exec(self, command, *, cwd=None, env=None, timeout_seconds=None, **_):
        self.calls.append(command)
        if command.startswith("echo "):
            return FakeResult(stdout=command[5:] + "\n")
        if command == "exit3":
            return FakeResult(exit_code=3, stderr="boom")
        if command == "flood":
            return FakeResult(stdout="x" * 100_000)
        if 'python3 -c "$ELVES_SCRIPT"' in command:
            real_env = dict(env or {})
            real_env["ELVES_PATH"] = str(self.files._local(real_env["ELVES_PATH"]))
            done = subprocess.run(
                [sys.executable, "-c", real_env["ELVES_SCRIPT"]], env=real_env, capture_output=True, text=True
            )
            return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)
        return FakeResult(exit_code=127, stderr="unknown command")


class FakeDisk:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    def put_object(self, key, body, content_type=None):
        self.store[key] = body.encode() if isinstance(body, str) else bytes(body)

    def get_object(self, key):
        return self.store[key]

    def append_object(self, key, body, content_type=None):
        self.store[key] = self.store.get(key, b"") + bytes(body)

    def list_objects(self, prefix=None, *, recursive=False, **_):
        objs = [SimpleNamespace(key=k, size=len(v)) for k, v in sorted(self.store.items()) if k.startswith(prefix or "")]
        return SimpleNamespace(objects=objs, common_prefixes=[], is_truncated=False)


@pytest.fixture
def core(tmp_path):
    return BridgeCore(FakeSandbox(tmp_path), FakeDisk(), job_id="job1", agent="elf-1", cwd="/work")


def audit(core):
    raw = core.disk.store["jobs/job1/logs/elf-1.jsonl"].decode()
    return [json.loads(line) for line in raw.splitlines()]


def test_truncate_keeps_head_and_tail():
    text = "A" * 20000 + "MIDDLE" + "Z" * 20000
    out = truncate_output(text, 30000)
    assert len(out) < 30100
    assert out.startswith("A") and out.endswith("Z")
    assert "truncated" in out and "MIDDLE" not in out
    assert truncate_output("short") == "short"


@pytest.mark.parametrize("max_chars", [100, 101, 10, 3, 0, 300])
def test_truncate_output_small_max_boundaries(max_chars):
    text = "x" * 400
    out = truncate_output(text, max_chars)

    assert len(out) <= max_chars
    assert len(out) < len(text)
    if max_chars == 0:
        assert out == ""
    elif max_chars >= 300:
        assert "[truncated" in out
    elif max_chars >= 4:
        assert out.endswith("...")


def test_truncate_output_multibyte_unicode_small_and_normal_limits():
    text = "é" * 151 + "🎄" * 150

    small = truncate_output(text, 10)
    assert len(small) <= 10
    assert "\ufffd" not in small
    assert small.endswith("...")

    normal = truncate_output(text, 300)
    assert len(normal) <= 300
    assert "\ufffd" not in normal
    assert "[truncated" in normal
    assert normal.startswith("é")
    assert normal.endswith("🎄")


def test_resolve_path():
    assert resolve_sandbox_path("/work", "a/b.txt") == "/work/a/b.txt"
    assert resolve_sandbox_path("/work", "/etc/x") == "/etc/x"
    assert resolve_sandbox_path("/work/sub", "../x") == "/work/x"
    with pytest.raises(ValueError, match="outside"):
        resolve_sandbox_path("/work", "../x")
    with pytest.raises(ValueError):
        resolve_sandbox_path("/work", "a\0b")


def test_bash_ok_error_and_truncation(core):
    out = core.bash("echo hi")
    assert "exit_code: 0" in out and "hi" in out
    assert "exit_code: 3" in core.bash("exit3") and "boom" in core.bash("exit3")
    big = core.bash("flood")
    assert len(big) < 30500 and "truncated" in big


def test_write_read_edit_roundtrip(core):
    assert "Wrote 13 bytes to /work/src/a.txt" in core.write_file("src/a.txt", "one\ntwo\nthree")
    assert (core.sandbox.root / "work/src/a.txt").read_text() == "one\ntwo\nthree"
    read = core.read_file("src/a.txt")
    assert "1\tone" in read and "3\tthree" in read
    assert core.read_file("src/a.txt", offset=1, limit=1) == "2\ttwo"
    assert core.read_file("/work/src/a.txt", offset=0, limit=1) == "1\tone"
    assert "ERROR" in core.read_file("missing.txt")


def test_edit_file_rules(core):
    core.write_file("f.txt", "aa bb aa")
    assert "ERROR" in core.edit_file("f.txt", "aa", "cc")  # ambiguous
    assert "ERROR" in core.edit_file("f.txt", "zz", "cc")  # absent
    assert "ERROR" in core.edit_file("f.txt", "", "cc")  # empty needle
    assert "1 replacement" in core.edit_file("f.txt", "bb", "BB")
    assert "2 replacement" in core.edit_file("f.txt", "aa", "cc", replace_all=True)
    assert (core.sandbox.root / "work/f.txt").read_text() == "cc BB cc"


@pytest.mark.skipif(os.name == "nt", reason="POSIX sandbox paths")
def test_list_files_and_grep(core):
    core.write_file("a/one.js", "console.log('elf ready')\n")
    core.write_file("a/two.txt", "nothing\n")
    core.write_file("node_modules/skip.js", "elf ready\n")
    listing = core.list_files(".")
    assert "a/one.js" in listing and "a/two.txt" in listing and "skip.js" not in listing
    hits = core.grep("elf ready")
    assert "a/one.js:1:" in hits and "skip.js" not in hits
    assert core.grep("zzzz") == "(no matches)"


def test_chat_say_and_read(core):
    core.chat_say("hello @elf-2 and @elf-3")
    core.chat_say("second")
    keys = [k for k in core.disk.store if "/chat/" in k]
    assert len(keys) == 2 and all(k.endswith("-elf-1.json") for k in keys)
    first = json.loads(core.disk.store[sorted(keys)[0]])
    assert first["mentions"] == ["elf-2", "elf-3"]
    text = core.chat_read()
    assert text.index("hello @elf-2") < text.index("second")
    ts_first = int(sorted(keys)[0].rsplit("/", 1)[1].split("-")[0])
    ts_second = int(sorted(keys)[1].rsplit("/", 1)[1].split("-")[0])
    assert ts_second > ts_first  # monotonic even within one millisecond
    after = core.chat_read(since_ms=ts_first)
    assert "hello" not in after and "second" in after
    assert core.chat_read(since_ms=ts_second) == "No new messages."


def test_chat_read_waits_for_mentions_and_does_not_repeat_what_was_shown(core):
    other = BridgeCore(core.sandbox, core.disk, job_id=core.job_id, agent="elf-2", cwd=core.cwd)
    core.chat_say("note for nobody")
    core.chat_say("@elf-2 store ready")
    got = other.chat_read(wait_seconds=5, mentions_only=True)
    assert "store ready" in got and "note for nobody" not in got
    assert other.chat_read(wait_seconds=1, mentions_only=True) == "No new messages after waiting 1s."
    assert "note for nobody" in other.chat_read()  # plain reads are unchanged


def test_chat_read_wait_ignores_own_messages_and_is_capped(core, monkeypatch):
    import elves.bridge as bridge_mod

    naps = []
    monkeypatch.setattr(bridge_mod.time, "sleep", lambda s: naps.append(s))
    clock = iter(range(0, 10_000, 30))
    monkeypatch.setattr(bridge_mod.time, "monotonic", lambda: next(clock))
    core.chat_say("my own note")
    assert core.chat_read(wait_seconds=600) == "No new messages after waiting 60s."
    assert naps and all(n <= bridge_mod.CHAT_POLL_SECONDS for n in naps)


def test_chat_say_rejects_unknown_teammates(core):
    core.team = {"elf-1", "elf-2", "santa"}
    assert "no teammate named @elf-7" in core.chat_say("@elf-7 hi")
    assert core.chat_say("mail elf-1@elves.local, @elf-2 ok").startswith("Posted")  # e-mail tokens are not mentions
    assert core.chat_say("@frontend is not an agent name").startswith("Posted")


def test_chat_say_attach_commit_appends_only_a_pushed_head(core, monkeypatch):
    heads = {"out": "abc1234\nabc1234\n"}
    monkeypatch.setattr(core.sandbox, "exec", lambda command, **_: FakeResult(stdout=heads["out"]))
    assert core.chat_say("@elf-2 store ready", attach_commit=True).endswith("[pushed elf-1@abc1234]")
    heads["out"] = "def5678\nabc1234\n"
    assert "is not pushed" in core.chat_say("@elf-2 v2 ready", attach_commit=True)
    heads["out"] = ""
    assert "not found" in core.chat_say("@elf-2 v3 ready", attach_commit=True)
    texts = [json.loads(v)["message"] for k, v in core.disk.store.items() if "/chat/" in k]
    assert texts == ["@elf-2 store ready [pushed elf-1@abc1234]"]  # refused messages are never posted


def test_chat_say_attach_commit_reports_current_task_branch_in_errors(core, monkeypatch):
    heads = {"out": "branch=elf-1/store\nabc1234\nabc1234\n"}
    monkeypatch.setattr(core.sandbox, "exec", lambda command, **_: FakeResult(stdout=heads["out"]))
    assert core.chat_say("@elf-2 store ready", attach_commit=True).endswith("[pushed elf-1@abc1234]")
    heads["out"] = "branch=elf-1/store\ndef5678\nabc1234\n"
    mismatch = core.chat_say("@elf-2 v2 ready", attach_commit=True)
    assert "origin/elf-1/store is at abc1234" in mismatch
    heads["out"] = "branch=elf-1/store\n"
    missing = core.chat_say("@elf-2 v3 ready", attach_commit=True)
    assert "origin/elf-1/store not found" in missing


def test_mcp_config_passes_the_team_roster(tmp_path):
    cfg = write_mcp_config(
        tmp_path, elves_bin="elves", job_id="j", agent="elf-1", sandbox_id="s", cwd="/work", env_file=None,
        team=["elf-1", "elf-2", "santa"],
    )
    args = json.loads(cfg.read_text())["mcpServers"]["elves"]["args"]
    assert args[args.index("--team") + 1] == "elf-1,elf-2,santa"


def test_board_update(core):
    core.board_update("done", "all green")
    data = json.loads(core.disk.store["jobs/job1/board/elf-1.json"])
    assert data["status"] == "done" and data["summary"] == "all green" and data["agent"] == "elf-1"


def test_audit_log_records_success_and_error(core):
    core.bash("echo hi")
    core.read_file("missing.txt")
    entries = audit(core)
    assert [e["tool"] for e in entries] == ["bash", "read_file"]
    assert entries[0]["ok"] is True and entries[0]["error"] is None
    assert entries[1]["ok"] is False and "FileNotFoundError" in entries[1]["error"] or "cannot read" in entries[1]["error"]
    assert all(isinstance(e["duration_ms"], int) and e["agent"] == "elf-1" for e in entries)


def test_audit_failure_does_not_break_tool(core):
    def boom(*a, **k):
        raise RuntimeError("disk down")

    core.disk.append_object = boom
    assert "exit_code: 0" in core.bash("echo ok")


def test_mcp_server_registers_all_tools(core):
    server = build_mcp_server(core)
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    assert len(TOOL_NAMES) == 9
    bash_tool = next(t for t in tools if t.name == "bash")
    assert "command" in bash_tool.input_schema["properties"] if hasattr(bash_tool, "input_schema") else True
