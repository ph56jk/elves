"""Peer-review tests for the bridge, Archil helpers, brain runner and config handling.

The bridge path, symlink, missing-root and audit-byte regressions from the review are fixed and covered
as normal tests, together with the auth-probe, invalid-UTF8 and temporary-file regression tests.
"""

import json
import os
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from elves import archil_client, brain_runner
from elves.archil_client import exec_with_retry
from elves.brain_runner import BrainRunResult, BrainSpec, clean_claude_env, claude_login_method, run_brain, run_brains_parallel
from elves.bridge import BridgeCore, resolve_sandbox_path
from elves.config import update_env_disk_id

from fakes import FakeResult, FakeSandbox, MemDisk


class ReviewFiles:
    """Local filesystem stand-in for ``sandbox.files``; remote paths are rooted under tmp_path."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def local(self, remote: str) -> Path:
        return self.root / remote.lstrip("/")

    def upload_file(self, local_path, remote_path, *, mode=None):
        target = self.local(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(local_path).read_bytes())

    def download_file(self, remote_path, local_path):
        source = self.local(remote_path)
        if not source.exists():
            raise FileNotFoundError(remote_path)
        Path(local_path).write_bytes(source.read_bytes())


class ReviewSandbox(FakeSandbox):
    """Fake sandbox that can also execute the bridge's Python helper scripts locally."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.files = ReviewFiles(root)

    def exec(self, command, **kwargs):
        self.commands.append(command)
        if command == "raise-secret":
            raise RuntimeError("failed with key-ABCDEFGH12345")
        if 'python3 -c "$ELVES_SCRIPT"' in command:
            env = dict(kwargs.get("env") or {})
            if "os.path.islink" in env["ELVES_SCRIPT"]:
                parts = [part for part in env["ELVES_PATH"].split("/") if part]
                links = []
                for index, _part in enumerate(parts):
                    current = "/" + "/".join(parts[: index + 1])
                    local_current = self.files.local(current)
                    if local_current.is_symlink():
                        links.append({"index": index, "target": os.readlink(local_current)})
                return FakeResult(stdout=json.dumps(links) + "\n")
            env["ELVES_PATH"] = str(self.files.local(env["ELVES_PATH"]))
            done = subprocess.run(
                [sys.executable, "-c", env["ELVES_SCRIPT"]], env=env, capture_output=True, text=True
            )
            return FakeResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)
        return FakeResult(stdout="ok\n")


@pytest.fixture
def bridge(tmp_path):
    return BridgeCore(ReviewSandbox(tmp_path), MemDisk(), job_id="review-job", agent="elf-review", cwd="/work")


def audit_entries(core):
    raw = core.disk.store["jobs/review-job/logs/elf-review.jsonl"].decode()
    return [json.loads(line) for line in raw.splitlines()]


# ----------------------------------------------------------------------------- brain environment / auth probes
def test_clean_claude_env_strips_exact_credentials_without_mutating_the_input():
    base = {
        "ANTHROPIC_API_KEY": "secret-a",
        "CLAUDE_CODE_OAUTH_TOKEN": "secret-b",
        "ANTHROPIC_AUTH_TOKEN": "secret-c",
        "ANTHROPIC_API_KEY_EXTRA": "drop-me",
        "PATH": "/bin",
        "XDG_CONFIG_HOME": "/tmp/xdg",
    }
    cleaned = clean_claude_env(base)
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        assert var not in cleaned
        assert base[var].startswith("secret-")
    assert "ANTHROPIC_API_KEY_EXTRA" not in cleaned
    assert cleaned == {"PATH": "/bin", "XDG_CONFIG_HOME": "/tmp/xdg"}


def test_claude_login_method_raises_for_non_json_output(monkeypatch):
    # Not a logged-out status: None would be reported as "not logged in" (tests/test_fix_claude_auth_probe.py).
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout="not json", stderr="")

    monkeypatch.setattr(
        brain_runner,
        "subprocess",
        SimpleNamespace(run=fake_run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError),
    )
    with pytest.raises(brain_runner.ClaudeAuthProbeError, match="exited 1 without a JSON status: not json"):
        claude_login_method()


@pytest.mark.parametrize("stdout", ["[]", '["loggedIn"]', '"loggedIn"', "null", "42"])
def test_claude_login_method_returns_none_for_valid_non_object_json(monkeypatch, stdout):
    def fake_run(*args, **kwargs):
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(
        brain_runner,
        "subprocess",
        SimpleNamespace(run=fake_run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError),
    )
    assert claude_login_method() is None


def test_brain_output_with_invalid_utf8_does_not_turn_into_a_timeout(tmp_path):
    # a bad byte between valid lines; the last line is UTF-8 that a locale codec (cp1252) would mangle
    script = "import os\nos.write(1, b'before\\n\\xff\\xfe\\nafter \\xe2\\x9c\\x93\\n')\n"
    spec = BrainSpec(
        agent="elf-review",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=10,  # the bug turned EOF into a timeout; a generous budget keeps slow CI honest
        env={},
    )
    result = run_brain(spec, MemDisk(), "review-job")
    assert not result.timed_out
    assert result.exit_code == 0
    assert result.duration_seconds < 10
    assert result.tail == ["before", "��", "after ✓"]


@dataclass
class ParsedToolEvent:
    kind: str
    name: str
    args: dict[str, object]


def test_stall_timeout_terminates_a_brain_without_tool_calls(tmp_path):
    script = "import time\ntime.sleep(10)\n"
    spec = BrainSpec(
        agent="elf-review",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=10,
        env={},
        brain_kind="mock",
        stall_timeout_seconds=0.2,
    )

    result = run_brain(spec, MemDisk(), "review-job")

    assert result.stalled
    assert not result.ok
    assert result.brain_kind == "mock"
    assert result.error == "stalled: no tool calls for 0.2s"
    assert result.duration_seconds < 5


def test_default_rate_limit_detection_marks_zero_exit_output_as_not_ok(tmp_path):
    script = "print('Error 429: usage limit reached')\n"
    spec = BrainSpec(
        agent="elf-review",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=5,
        env={},
    )

    result = run_brain(spec, MemDisk(), "review-job")

    assert result.exit_code == 0
    assert result.rate_limited
    assert result.rate_limit_reason == "Error 429: usage limit reached"
    assert not result.ok


def test_custom_rate_limit_detector_receives_tail_and_exit_code(tmp_path):
    script = "import sys\nprint('provider overloaded')\nsys.exit(2)\n"

    def detect(text, exit_code):
        assert "provider overloaded" in text
        assert exit_code == 2
        return "custom quota signal"

    spec = BrainSpec(
        agent="elf-review",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=5,
        env={},
        detect_rate_limit=detect,
    )

    result = run_brain(spec, MemDisk(), "review-job")

    assert result.rate_limited
    assert result.rate_limit_reason == "custom quota signal"
    assert not result.ok


def test_custom_parse_event_accepts_dataclass_and_dict_events(tmp_path):
    script = "print('tool one')\nprint('tool two')\nprint('finished')\n"

    def parse(line):
        if line == "tool one":
            return [ParsedToolEvent(kind="tool_call", name="bash", args={"command": "ls"})]
        if line == "tool two":
            return [{"kind": "tool_use", "name": "write_file", "args": {"path": "app.js"}}]
        if line == "finished":
            return [{"kind": "result", "result": "done", "ok": True}]
        return []

    disk = MemDisk()
    spec = BrainSpec(
        agent="elf-review",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=5,
        env={},
        parse_event=parse,
    )

    result = run_brain(spec, disk, "review-job")

    assert result.tool_calls == 2
    raw = disk.store["jobs/review-job/logs/elf-review.jsonl"].decode()
    assert '"tool": "bash"' in raw
    assert '"tool": "write_file"' in raw
    assert '"tool": "result"' in raw


def test_run_brains_parallel_honors_max_concurrent(tmp_path):
    script = "import time\ntime.sleep(0.5)\n"
    specs = [
        BrainSpec(
            agent=f"elf-{index}",
            command=[sys.executable, "-c", script],
            cwd=str(tmp_path),
            timeout_seconds=5,
            env={},
        )
        for index in range(4)
    ]

    start = time.monotonic()
    results = run_brains_parallel(specs, MemDisk(), "review-job", max_concurrent=2)
    elapsed = time.monotonic() - start

    assert len(results) == 4
    assert all(result.ok for result in results.values())
    assert elapsed >= 0.9


def test_run_brains_parallel_joins_thread_interrupted_during_start(monkeypatch, tmp_path):
    cancel_event = threading.Event()
    started_names: list[str] = []
    elf3_thread: threading.Thread | None = None
    orig_start = threading.Thread.start

    def flaky_start(self: threading.Thread) -> None:
        nonlocal elf3_thread
        if self.name == "elves-brain-elf-3":
            elf3_thread = self
            orig_start(self)
            raise KeyboardInterrupt()
        orig_start(self)

    def fake_run_brain(spec: BrainSpec, disk, job_id: str, cancel: threading.Event | None = None) -> BrainRunResult:
        started_names.append(spec.agent)
        return BrainRunResult(agent=spec.agent, exit_code=0, cancelled=bool(cancel and cancel.is_set()))

    monkeypatch.setattr(threading.Thread, "start", flaky_start)
    monkeypatch.setattr(brain_runner, "run_brain", fake_run_brain)

    specs = [
        BrainSpec(agent=f"elf-{i}", command=[sys.executable, "-c", "pass"], cwd=str(tmp_path), env={})
        for i in (1, 2, 3)
    ]
    with pytest.raises(KeyboardInterrupt):
        run_brains_parallel(specs, MemDisk(), "j-start-interrupt", cancel_event=cancel_event)

    assert cancel_event.is_set()
    assert elf3_thread is not None and not elf3_thread.is_alive()
    assert started_names == []


def test_run_brains_parallel_drains_running_brain_before_cleanup_unwinds(monkeypatch, tmp_path):
    import _thread

    cancel_event = threading.Event()
    elf3_entered = threading.Event()
    cleaned_up = threading.Event()
    post_cleanup_running: list[str] = []

    def fake_run_brain(spec: BrainSpec, disk, job_id: str, cancel: threading.Event | None = None) -> BrainRunResult:
        if spec.agent == "elf-3":
            elf3_entered.set()
            _thread.interrupt_main()
            if cancel is not None:
                cancel.wait(timeout=2.0)
            time.sleep(0.02)
            if cleaned_up.is_set():
                post_cleanup_running.append(spec.agent)
            return BrainRunResult(agent=spec.agent, cancelled=True, error="cancelled")
        if cancel is not None:
            cancel.wait(timeout=2.0)
        return BrainRunResult(agent=spec.agent, cancelled=True, error="cancelled")

    monkeypatch.setattr(brain_runner, "run_brain", fake_run_brain)
    specs = [
        BrainSpec(agent=f"elf-{i}", command=[sys.executable, "-c", "pass"], cwd=str(tmp_path), env={})
        for i in (1, 2, 3)
    ]
    with pytest.raises(KeyboardInterrupt):
        try:
            run_brains_parallel(specs, MemDisk(), "j-drain", cancel_event=cancel_event)
        except KeyboardInterrupt:
            cleaned_up.set()
            raise

    assert elf3_entered.is_set()
    assert post_cleanup_running == []
    assert not any(t.name.startswith("elves-brain-") and t.is_alive() for t in threading.enumerate())


# ----------------------------------------------------------------------------- bridge audit and paths
def test_bridge_audit_redacts_secret_shaped_commands_and_errors(bridge):
    secret = "key-ABCDEFGH12345"
    bridge.bash(f"echo {secret}")
    bridge.bash("raise-secret")

    raw = bridge.disk.store["jobs/review-job/logs/elf-review.jsonl"].decode()
    entries = audit_entries(bridge)
    assert secret not in raw
    assert "[REDACTED]" in raw
    assert entries[0]["ok"] is True
    assert entries[1]["ok"] is False and "[REDACTED]" in entries[1]["error"]


def test_write_file_audit_reports_utf8_bytes_not_characters(bridge):
    assert "Wrote 2 bytes" in bridge.write_file("unicode.txt", "é")
    entry = next(e for e in audit_entries(bridge) if e["tool"] == "write_file")
    assert entry["args"]["bytes"] == 2


def test_resolve_sandbox_path_normalizes_inside_cwd_and_rejects_nul():
    assert resolve_sandbox_path("/work", "./a//b.txt") == "/work/a/b.txt"
    assert resolve_sandbox_path("/work", "sub/../a.txt") == "/work/a.txt"
    assert resolve_sandbox_path("/work/deep", "../src/app.js") == "/work/src/app.js"
    assert resolve_sandbox_path("/work", "/workshop/jobs/job/repo.git") == "/workshop/jobs/job/repo.git"
    assert resolve_sandbox_path("/work", "/work/src/app.js") == "/work/src/app.js"
    with pytest.raises(ValueError, match="NUL"):
        resolve_sandbox_path("/work", "bad\0name")


def test_resolve_sandbox_path_rejects_dotdot_escape_from_cwd():
    with pytest.raises(ValueError, match="outside"):
        resolve_sandbox_path("/work", "../secret.txt")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks require elevated privilege on Windows")
def test_read_file_rejects_symlink_that_escapes_the_working_tree(bridge, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside secretless data", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "linked.txt").symlink_to(outside)

    assert bridge.read_file("linked.txt").startswith("ERROR:")



@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks require elevated privilege on Windows")
def test_read_file_allows_a_symlink_that_stays_inside_the_working_tree(bridge, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "real.txt").write_text("inside data", encoding="utf-8")
    (work / "inside-link.txt").symlink_to("real.txt")

    read = bridge.read_file("inside-link.txt")

    assert not read.startswith("ERROR:")
    assert "inside data" in read


def test_list_files_reports_a_missing_path_as_an_error(bridge):
    assert bridge.list_files("missing").startswith("ERROR:")


# ----------------------------------------------------------------------------- retry behavior
class FlakyReviewSandbox(FakeSandbox):
    def __init__(self, errors) -> None:
        super().__init__()
        self.errors = list(errors)

    def exec(self, command, **kwargs):
        self.commands.append(command)
        if self.errors:
            raise self.errors.pop(0)
        return FakeResult(stdout="recovered\n")


def test_exec_with_retry_uses_exponential_backoff_and_stops_at_the_attempt_limit(monkeypatch):
    sleeps = []
    monkeypatch.setattr(archil_client, "time", SimpleNamespace(sleep=sleeps.append))
    box = FlakyReviewSandbox([ConnectionError("connection_closed"), TimeoutError("connection reset")])

    result = exec_with_retry(box, "work", retries=4, backoff_seconds=0.25)

    assert result.stdout == "recovered\n"
    assert len(box.commands) == 3
    assert sleeps == [0.25, 0.5]

    sleeps.clear()
    box = FlakyReviewSandbox([ConnectionError("connection_closed")] * 3)
    with pytest.raises(ConnectionError):
        exec_with_retry(box, "work", retries=2, backoff_seconds=0.25)
    assert len(box.commands) == 2
    assert sleeps == [0.25]


# ----------------------------------------------------------------------------- .env updates
@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not enforced on Windows")
def test_update_env_disk_id_creates_a_private_file_with_exact_contents(tmp_path):
    path = tmp_path / ".env"
    update_env_disk_id(path, "dsk-new")
    assert path.read_bytes() == b"ELVES_DISK_ID=dsk-new\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not enforced on Windows")
def test_update_env_disk_id_preserves_mode_and_unrelated_bytes(tmp_path):
    path = tmp_path / ".env"
    original = "# café\r\nA=1\r\nELVES_DISK_ID=old\r\nTRAILING=no-newline".encode()
    path.write_bytes(original)
    path.chmod(0o640)

    update_env_disk_id(path, "dsk-unicode-é")

    data = path.read_bytes()
    assert data.startswith("# café\r\nA=1\r\nELVES_DISK_ID=dsk-unicode-é\r\n".encode())
    assert data.endswith("TRAILING=no-newline".encode())
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks require elevated privilege on Windows")
def test_update_env_disk_id_never_writes_through_a_preexisting_tmp_symlink(tmp_path):
    env_path = tmp_path / ".env"
    victim = tmp_path / "victim.txt"
    env_path.write_bytes(b"A=1\n")
    victim.write_bytes(b"keep me\n")
    (tmp_path / ".env.tmp").symlink_to(victim)

    try:
        update_env_disk_id(env_path, "dsk-new")
    except OSError:
        pass  # refusing the pre-existing temporary path is also safe

    assert victim.read_bytes() == b"keep me\n"


def test_healthy_stream_json_with_429_numbers_is_not_flagged_rate_limited(tmp_path):
    script = (
        "import json\n"
        "print(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed'}}))\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'uuid': 'u-429', 'output_tokens': 429}))\n"
    )
    spec = BrainSpec(
        agent="elf-1",
        command=[sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout_seconds=5,
        env={},
    )

    result = run_brain(spec, MemDisk(), "clean-429-job")

    assert result.exit_code == 0
    assert result.rate_limited is False
    assert result.ok is True


def test_update_env_disk_id_never_reuses_a_preexisting_tmp_file(tmp_path):
    # the same flaw as the symlink case, but runnable without symlink privileges (e.g. on Windows)
    env_path = tmp_path / ".env"
    other = tmp_path / ".env.tmp"
    env_path.write_bytes(b"A=1\n")
    other.write_bytes(b"someone else's file\n")

    update_env_disk_id(env_path, "dsk-new")

    assert env_path.read_bytes() == b"A=1\nELVES_DISK_ID=dsk-new\n"
    assert other.read_bytes() == b"someone else's file\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env", ".env.tmp"]


def test_update_env_disk_id_leaves_no_temporary_file_and_the_old_env_when_the_swap_fails(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_bytes(b"A=1\n")

    def refuse(_src, _dst):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        update_env_disk_id(env_path, "dsk-new")

    assert env_path.read_bytes() == b"A=1\n"
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


def test_run_brains_parallel_preserves_spec_order_regardless_of_completion_order(monkeypatch, tmp_path):
    finished_others = threading.Event()
    finished_count = 0
    count_lock = threading.Lock()
    completion_order: list[str] = []

    def staggered_run_brain(spec: BrainSpec, disk, job_id: str, cancel: threading.Event | None = None) -> BrainRunResult:
        nonlocal finished_count
        if spec.agent == "elf-1":
            assert finished_others.wait(timeout=2.0), "other elves did not finish in time"
        else:
            with count_lock:
                completion_order.append(spec.agent)
                finished_count += 1
                if finished_count == 2:
                    finished_others.set()
            return BrainRunResult(agent=spec.agent, exit_code=0, tool_calls=1)
        with count_lock:
            completion_order.append(spec.agent)
        return BrainRunResult(agent=spec.agent, exit_code=0, tool_calls=1)

    monkeypatch.setattr(brain_runner, "run_brain", staggered_run_brain)
    specs = [
        BrainSpec(agent=name, command=[sys.executable, "-c", "pass"], cwd=str(tmp_path), env={})
        for name in ("elf-1", "elf-2", "elf-3")
    ]

    results = run_brains_parallel(specs, MemDisk(), "order-job")

    assert completion_order[-1] == "elf-1"
    assert list(results) == ["elf-1", "elf-2", "elf-3"]
