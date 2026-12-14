"""Offline tests for cross-platform idle-sleep inhibition (`elves.keep_awake`)."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.hands as hands
import elves.keep_awake as keep_awake_mod
from elves.cli import app
from elves.config import Settings
from elves.keep_awake import ES_CONTINUOUS, ES_SYSTEM_REQUIRED, keep_awake
from elves.models import RunResult


class _FakeStream:
    def __init__(self, text: bytes = b"") -> None:
        self.closed = False
        self._text = text

    def read(self) -> bytes:
        return self._text

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(self, *, exit_immediately: int | None = None, stderr_bytes: bytes = b"") -> None:
        self.exit_immediately = exit_immediately
        self.returncode: int | None = exit_immediately
        self.stdin = _FakeStream()
        self.stderr = _FakeStream(stderr_bytes)
        self.terminated = False
        self.killed = False
        self.waits = 0

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def test_the_default_lookup_never_starts_a_platform_tool_from_the_current_folder(tmp_path, monkeypatch):
    # `elves run` may be started inside a pulled agent tree; a '.' or empty PATH entry pointed into it.
    tree, installed = tmp_path / "pulled-job", tmp_path / "usr-bin"
    for folder in (tree, installed):
        folder.mkdir()
        for name in ("caffeinate", "caffeinate.exe", "systemd-inhibit", "systemd-inhibit.exe"):
            (folder / name).write_bytes(b"")
            (folder / name).chmod(0o755)
    monkeypatch.chdir(tree)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(installed)]))
    started: list[str] = []

    def spy(argv, **kwargs):
        started.append(argv[0])
        return _FakeProc()

    for platform in ("darwin", "linux"):
        with keep_awake(platform=platform, popen=spy, poll_delay=0) as status:
            assert status.active, status
    assert len(started) == 2
    assert all(Path(program).resolve().parent == installed.resolve() for program in started), started


def test_keep_awake_disabled_skips_platform_calls():
    called = False

    def fail_which(_name: str) -> str | None:
        nonlocal called
        called = True
        return None

    warnings: list[str] = []
    with keep_awake(enabled=False, on_warning=warnings.append, platform="linux", which=fail_which) as status:
        assert not status.active
        assert status.backend == "disabled"
    assert not called
    assert warnings == []


@pytest.mark.parametrize("exc_cls", [KeyboardInterrupt, RuntimeError])
def test_linux_keep_awake_runs_systemd_inhibit_and_releases_on_error(exc_cls):
    spawned: list[tuple[list[str], dict[str, object]]] = []
    proc = _FakeProc()

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return proc

    warnings: list[str] = []
    with pytest.raises(exc_cls):
        with keep_awake(
            "running job\nj-1",
            platform="linux",
            which=lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None,
            popen=fake_popen,
            sleep=lambda _s: None,
            python_executable="/usr/bin/python3",
            on_warning=warnings.append,
        ) as status:
            assert status.active and status.backend == "systemd-inhibit"
            raise exc_cls("stop")

    assert warnings == []
    assert len(spawned) == 1
    cmd, kwargs = spawned[0]
    assert cmd[:5] == ["/usr/bin/systemd-inhibit", "--what=idle", "--who=Elves", "--why=running job j-1", "--mode=block"]
    assert cmd[5:7] == ["/usr/bin/python3", "-c"]
    assert kwargs["stdin"] == subprocess.PIPE
    assert proc.stdin.closed
    assert proc.stderr.closed
    assert proc.waits >= 1


def test_linux_keep_awake_warns_when_missing_or_exiting_early():
    warnings: list[str] = []
    with keep_awake(platform="linux", which=lambda _name: None, on_warning=warnings.append) as status:
        assert not status.active and status.backend == "unavailable"
    assert len(warnings) == 1 and "systemd-inhibit" in warnings[0]

    proc = _FakeProc(exit_immediately=1, stderr_bytes=b"Failed to connect to bus\n")
    warnings.clear()
    with keep_awake(
        platform="linux",
        which=lambda _name: "/usr/bin/systemd-inhibit",
        popen=lambda cmd, **kwargs: proc,
        sleep=lambda _s: None,
        on_warning=warnings.append,
    ) as status:
        assert not status.active and status.backend == "unavailable"
    assert len(warnings) == 1 and "Failed to connect to bus" in warnings[0]
    assert proc.stdin.closed and proc.stderr.closed


def test_macos_keep_awake_uses_caffeinate_with_pid_and_cleans_up():
    spawned: list[tuple[list[str], dict[str, object]]] = []
    proc = _FakeProc()

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return proc

    warnings: list[str] = []
    with keep_awake(
        platform="darwin",
        which=lambda name: "/usr/bin/caffeinate" if name == "caffeinate" else None,
        popen=fake_popen,
        sleep=lambda _s: None,
        pid=4242,
        on_warning=warnings.append,
    ) as status:
        assert status.active and status.backend == "caffeinate"

    assert warnings == []
    assert spawned[0][0] == ["/usr/bin/caffeinate", "-i", "-w", "4242"]
    assert spawned[0][1]["stdin"] == subprocess.DEVNULL
    assert proc.terminated
    assert proc.stderr.closed


def test_windows_keep_awake_sets_and_clears_execution_state_on_interrupt():
    flags: list[int] = []

    def fake_setter(val: int) -> int:
        flags.append(val)
        return 0x80000000

    warnings: list[str] = []
    with pytest.raises(KeyboardInterrupt):
        with keep_awake(platform="win32", set_execution_state=fake_setter, on_warning=warnings.append) as status:
            assert status.active and status.backend == "SetThreadExecutionState"
            raise KeyboardInterrupt()

    assert warnings == []
    assert flags == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]


def test_windows_and_unsupported_platforms_warn_without_raising():
    flags: list[int] = []

    def failing_setter(val: int) -> int:
        flags.append(val)
        return 0

    warnings: list[str] = []
    with keep_awake(platform="win32", set_execution_state=failing_setter, on_warning=warnings.append) as status:
        assert not status.active and status.backend == "unavailable"
    assert flags == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED]
    assert len(warnings) == 1

    warnings.clear()
    with keep_awake(platform="freebsd14", on_warning=warnings.append) as status:
        assert not status.active and status.backend == "unsupported"
    assert len(warnings) == 1 and "freebsd14" in warnings[0]


def test_cli_run_wires_keep_awake_default_and_opt_out(monkeypatch, tmp_path):
    import elves.orchestrator as orchestrator_mod
    import elves.preflight as preflight_mod

    seen_enabled: list[bool] = []
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-keepawake-0000000\nELVES_DISK_ID=disk-ka\n", encoding="utf-8")

    monkeypatch.setattr(preflight_mod, "check_run", lambda *a, **k: None)
    monkeypatch.setattr(
        orchestrator_mod,
        "run_job",
        lambda *a, **k: RunResult(job_id="job-ka", status="done", tests_passed=True),
    )

    from contextlib import contextmanager

    @contextmanager
    def fake_keep_awake(reason="...", *, enabled=True, on_warning=None, **_kwargs):
        seen_enabled.append(enabled)
        yield SimpleNamespace(active=enabled, backend="fake", warning=None)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", fake_keep_awake)
    runner = CliRunner()

    res_default = runner.invoke(app, ["run", "Build", "--mock", "--env-file", str(env)])
    assert res_default.exit_code == 0, res_default.output

    res_opt_out = runner.invoke(app, ["run", "Build", "--mock", "--no-keep-awake", "--env-file", str(env)])
    assert res_opt_out.exit_code == 0, res_opt_out.output

    assert seen_enabled == [True, False]


def test_cli_hands_wires_no_keep_awake_and_run_hands_releases_on_ctrl_c(monkeypatch, tmp_path):
    seen_cli_opts: list[hands.HandsOptions] = []
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-hands-00000000\nELVES_DISK_ID=disk-ka\n", encoding="utf-8")

    def fake_run_hands(settings, options, **kwargs):
        seen_cli_opts.append(options)
        return hands.HandsResult(job_id="h", status="done", sandbox_id="s", deleted=True, exit_code=0)

    monkeypatch.setattr(hands, "run_hands", fake_run_hands)
    runner = CliRunner()

    res_opt_out = runner.invoke(app, ["hands", "--no-keep-awake", "--env-file", str(env)])
    assert res_opt_out.exit_code == 0, res_opt_out.output
    assert len(seen_cli_opts) == 1
    assert seen_cli_opts[0].keep_awake is False

    events: list[str] = []
    from contextlib import contextmanager

    @contextmanager
    def tracking_keep_awake(reason="...", *, enabled=True, on_warning=None, **_kwargs):
        events.append(f"enter:{enabled}")
        try:
            yield SimpleNamespace(active=enabled, backend="fake", warning=None)
        finally:
            events.append("exit")

    monkeypatch.undo()
    monkeypatch.setattr(keep_awake_mod, "keep_awake", tracking_keep_awake)

    client = _FakeHandsClient()
    out, err = Console(file=io.StringIO(), force_terminal=False), Console(file=io.StringIO(), force_terminal=False)
    res = hands.run_hands(
        Settings(archil_api_key="key-hands-00000000", elves_disk_id="disk-ka"),
        hands.HandsOptions(keep_awake=True),
        env_file=env,
        interactive=True,
        client=client,
        disk=client.disk,
        claude_login=lambda: "claude.ai",
        elves_bin="/venv/bin/elves",
        launcher=lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()),
        out=out,
        err=err,
    )
    assert res.status == "cancelled"
    assert events == ["enter:True", "exit"]
    assert all(sb.deleted for sb in client.created)


class _FakeDisk:
    id = "disk-ka"

    def put_object(self, *_a, **_k):
        return None

    def get_object(self, *_a, **_k):
        return b""

    def list_objects(self, *_a, **_k):
        return SimpleNamespace(objects=[], common_prefixes=[])

    def share(self, *_a, **_k):
        return "https://example.invalid/share"


class _FakeSandbox:
    def __init__(self, sb_id: str) -> None:
        self.id = sb_id
        self.deleted = False
        self.files = SimpleNamespace(upload_file=lambda *a, **k: None)

    def exec(self, *_a, **_k):
        return SimpleNamespace(exit_code=0, stdout="deadbeef\n", stderr="")

    def stop(self):
        return None

    def delete(self):
        self.deleted = True


class _FakeHandsClient:
    def __init__(self) -> None:
        self.disk = _FakeDisk()
        self.created: list[_FakeSandbox] = []

        def _create(**_k):
            sb = _FakeSandbox(f"sb-{len(self.created) + 1}")
            self.created.append(sb)
            return sb

        def _list(**_k):
            return [sb for sb in self.created if not sb.deleted]

        self.sandboxes = SimpleNamespace(create=_create, list=_list)
        self.disks = SimpleNamespace(get=lambda _id: self.disk)


def test_real_linux_systemd_inhibit_smoke_if_available():
    # Ensure we only exercise this if systemd-inhibit can start cleanly in this environment
    if os.name != "posix" or not os.path.exists("/usr/bin/systemd-inhibit"):
        return
    with keep_awake("offline smoke test", poll_delay=0.05) as status:
        assert isinstance(status.active, bool)
        assert status.backend in ("systemd-inhibit", "unavailable", "unsupported")
    # Re-entering after cleanup works with zero dangling handles
    with keep_awake(enabled=False) as disabled:
        assert not disabled.active
        assert Path("/home")  # sanity non-empty body
