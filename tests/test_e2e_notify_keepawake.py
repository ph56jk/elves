"""`elves run --notify ...` and keep-awake end to end, offline, through the real CLI.

typer's ``CliRunner`` drives the real ``elves run`` command; it calls the real ``run_job`` on ``FakeArchil`` with
scripted ``FakeClaude`` brains (``tests/fakes.py``: ``E2EHarness``). Three more fakes sit at the laptop's edges:

* ``KeepAwakeSpy`` runs the REAL ``keep_awake`` context manager with a fake platform backend: ``FakeInhibitor``
  objects instead of ``systemd-inhibit`` / ``caffeinate`` processes, or a recording ``SetThreadExecutionState``.
  Nothing ever inhibits this machine's sleep. ``spy.held`` says whether the lock is held at this very moment.
* ``FakeNotifyHTTP`` makes ``elves.notify`` post every alert to an in-memory ``httpx.MockTransport`` handler and
  refuses any real ``httpx`` request, so no test can reach ntfy.sh, Telegram or anything else.
* ``FailingStdout`` is a stdout whose writes fail, through the real Rich console: once its reader has left (a pager
  quit, a ``head -n`` that ended inside the summary) as on Linux and macOS (BrokenPipeError) or on Windows (OSError
  EINVAL, also unbuffered), or under ``> run.log`` on a full disk (OSError ENOSPC) or a file Windows cannot write
  (OSError EINVAL, like a closed pipe's: ``os.fstat`` tells a pipe from a file).

Ctrl+C is pressed deterministically: from a brain thread (``WishListScenario`` ``ctrl_c`` faults), from a
``FakeArchil.on(...)`` hook, or by a patched step that raises ``KeyboardInterrupt``; never by timing.
"""

from __future__ import annotations

import errno
import io
import json
import os
import signal
import stat
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from elves.keep_awake import ES_CONTINUOUS, ES_SYSTEM_REQUIRED
from elves.notify import TELEGRAM_CHAT_ID_ENV, TELEGRAM_TOKEN_ENV
from fakes import E2EHarness

_HTTPX_CLIENT = httpx.Client  # the real class, taken before any test patches httpx

ENV_TEXT = "ARCHIL_API_KEY=key-e2e-cli-00000000\nELVES_DISK_ID=disk-e2e\n"
TOPIC = "elves-e2e-x7Qp2"
TG_TOKEN = "123456789:AAFakeTelegramBotToken_SecretPart0000"
TG_SECRET = TG_TOKEN.split(":", 1)[1]
TG_CHAT = "-1001234567"
TG_ENV = f"{TELEGRAM_TOKEN_ENV}={TG_TOKEN}\n{TELEGRAM_CHAT_ID_ENV}={TG_CHAT}\n"


@pytest.fixture(autouse=True)
def _no_telegram_credentials_in_the_shell(monkeypatch):
    """Telegram credentials in the developer's shell would override the test's own ``.env``."""
    monkeypatch.delenv(TELEGRAM_TOKEN_ENV, raising=False)
    monkeypatch.delenv(TELEGRAM_CHAT_ID_ENV, raising=False)


# ===================================================================================================== the fakes
class _Pipe:
    """``stdin`` / ``stderr`` of a ``FakeInhibitor``."""

    def __init__(self, spy: KeepAwakeSpy, name: str, data: bytes = b"") -> None:
        self.spy, self.name, self.data, self.closed = spy, name, data, False

    def read(self) -> bytes:
        return self.data

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.spy.events.append(f"{self.name}-closed")


class FakeInhibitor:
    """What ``Popen`` returns for systemd-inhibit / caffeinate under ``KeepAwakeSpy``: never a real process."""

    def __init__(self, spy: KeepAwakeSpy, cmd, *, exit_at_once: int | None = None, stderr: bytes = b"") -> None:
        self.spy, self.cmd = spy, list(cmd)
        self.returncode = exit_at_once
        self.stdin = _Pipe(spy, "stdin")
        self.stderr = _Pipe(spy, "stderr", stderr)
        self.wait_hook = None  # called at the start of every wait(), e.g. to press Ctrl+C there

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.spy.events.append("terminate")
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.spy.events.append("kill")
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout=None):
        if self.wait_hook is not None:
            self.wait_hook(self)
        if self.returncode is None and self.stdin.closed and self.spy.platform == "linux":
            self.returncode = 0  # the stdin holder saw EOF and exited, and systemd-inhibit with it
        if self.returncode is None:
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return self.returncode

    def die(self, code: int = -2) -> None:
        """Killed from outside, e.g. by the terminal's SIGINT to the whole foreground process group."""
        self.spy.events.append("died")
        if self.returncode is None:
            self.returncode = code


class KeepAwakeSpy:
    """Patches ``elves.keep_awake.keep_awake`` (``elves run`` imports it at call time): the real context manager runs
    with a fake backend for ``platform`` ("linux", "darwin" or "win32"). ``events`` logs every backend call in order.
    """

    def __init__(self, monkeypatch, platform: str = "linux", *, exit_at_once: int | None = None,
                 stderr: bytes = b"", missing: bool = False, sleep=None) -> None:
        import elves.keep_awake as keep_awake_mod

        self.platform = platform
        self.events: list[str] = []
        self.procs: list[FakeInhibitor] = []
        self.flags: list[int] = []
        self.entered = 0
        real_keep_awake = keep_awake_mod.keep_awake

        def which(name: str) -> str | None:
            self.events.append(f"which {name}")
            return None if missing else f"/usr/bin/{name}"

        def popen(cmd, **_kwargs) -> FakeInhibitor:
            proc = FakeInhibitor(self, cmd, exit_at_once=exit_at_once, stderr=stderr)
            self.procs.append(proc)
            self.events.append(f"spawn {cmd[0]}")
            return proc

        def set_execution_state(flags: int) -> int:
            self.flags.append(flags)
            self.events.append("set-required" if flags & ES_SYSTEM_REQUIRED else "set-continuous")
            return ES_CONTINUOUS  # the previous state: accepted

        def keep_awake(reason: str = "Elves run in progress", *, enabled: bool = True, on_warning=None, **_kwargs):
            self.entered += 1
            self.events.append(f"enter enabled={enabled}")
            return real_keep_awake(
                reason, enabled=enabled, on_warning=on_warning, platform=platform, which=which, popen=popen,
                sleep=sleep or (lambda _seconds: None), set_execution_state=set_execution_state,
                python_executable="/usr/bin/python3", pid=4242,
            )

        monkeypatch.setattr(keep_awake_mod, "keep_awake", keep_awake)

    @property
    def held(self) -> bool:
        """Is sleep inhibited right now?"""
        if self.platform == "win32":
            return bool(self.flags) and bool(self.flags[-1] & ES_SYSTEM_REQUIRED)
        return any(p.returncode is None and not p.stdin.closed for p in self.procs)

    @property
    def backend_calls(self) -> list[str]:
        return [e for e in self.events if not e.startswith("enter ")]


class FakeNotifyHTTP:
    """``elves.notify`` posts every alert to ``handler(request)`` through an ``httpx.MockTransport``; ``requests``
    records them. Any other ``httpx`` request of the test is refused and recorded in ``blocked``."""

    def __init__(self, monkeypatch, handler=None, *, on_request=None) -> None:
        import elves.notify as notify_mod

        self.requests: list[httpx.Request] = []
        self.client_kwargs: list[dict] = []
        self.blocked: list[str] = []
        self.handler = handler or (lambda request: httpx.Response(200, json={"id": "fake-ntfy"}))
        self.on_request = on_request

        def client(*args, **kwargs):
            self.client_kwargs.append(dict(kwargs))
            kwargs["transport"] = httpx.MockTransport(self._handle)
            return _HTTPX_CLIENT(*args, **kwargs)

        fake_httpx = SimpleNamespace(Client=client, HTTPError=httpx.HTTPError, BaseTransport=httpx.BaseTransport)
        monkeypatch.setattr(notify_mod, "httpx", fake_httpx)

        def no_network(_transport, request):
            self.blocked.append(str(request.url))
            raise AssertionError(f"real network request to {request.url}")

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.on_request is not None:
            self.on_request(request)
        return self.handler(request)

    def body(self, index: int = 0) -> str:
        return self.requests[index].content.decode("utf-8")


@pytest.fixture(autouse=True)
def _drop_unwritten_console_output():
    """A test whose stdout fails leaves what Rich could not write in ``elves.cli.console``'s buffer, and Rich writes it
    again on its next print: drop it, so that the next test's output starts clean."""
    yield
    import elves.cli

    del elves.cli.console._buffer[:]


class FailingStdout(io.TextIOBase):
    """A stdout that fails (its pipe's reader left, its disk is full): every write raises ``error``, and so does every
    flush unless ``unbuffered`` (which drops what it could not write, so there is nothing left to flush), until os.dup2
    points its descriptor at the null device (what Rich and elves.cli._stdout_gone do); from then on writes are
    discarded, as by the null device. ``os.fstat`` of its descriptor shows ``kind`` ("pipe" or "file"), and the null
    device once it is there. ``swap_in()`` makes it the stdout that ``elves.cli.console`` writes to."""

    FD = 2**20  # never a real descriptor: an os.dup2 onto it, or an os.fstat of it, is intercepted

    def __init__(self, monkeypatch, error: OSError, *, unbuffered: bool = False, kind: str = "pipe") -> None:
        super().__init__()
        self.error, self.unbuffered, self.on_devnull, self.refused = error, unbuffered, False, 0
        self.mode = {"pipe": stat.S_IFIFO, "file": stat.S_IFREG}[kind]
        real_dup2, real_fstat = os.dup2, os.fstat

        def fstat(fd: int) -> os.stat_result:
            if fd != self.FD:
                return real_fstat(fd)
            return os.stat_result(((stat.S_IFCHR if self.on_devnull else self.mode) | 0o666,) + (0,) * 9)

        monkeypatch.setattr(os, "fstat", fstat)

        def dup2(fd: int, fd2: int, inheritable: bool = True) -> int:
            if fd2 != self.FD:
                return real_dup2(fd, fd2, inheritable)
            self.on_devnull = True
            return fd2

        monkeypatch.setattr(os, "dup2", dup2)

    def swap_in(self) -> None:
        self.runner_stdout = sys.stdout  # keep CliRunner's stdout alive: a dropped TextIOWrapper closes its buffer
        sys.stdout = self  # CliRunner puts its own stdout back afterwards

    def fileno(self) -> int:
        return self.FD

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if not self.on_devnull:
            self.refused += 1
            raise self.error
        return len(text)

    def flush(self) -> None:
        if not self.on_devnull and not self.unbuffered:
            raise self.error


def cli_run(monkeypatch, tmp_path, h: E2EHarness, *args: str, task: str | None = None, env_extra: str = "",
            keep_alive: str = "0"):
    """``elves run`` through ``CliRunner`` on the E2E harness (the patches of
    ``tests/test_e2e_run.py::test_elves_run_cli_end_to_end``). ``run_job``'s result lands on ``h``, so
    ``h.assert_clean_exit`` works afterwards; ``h.run_job_calls`` counts the calls."""
    import elves.orchestrator
    import elves.preflight
    from elves.cli import app

    monkeypatch.setattr(elves.orchestrator, "create_client", lambda settings: h.world)
    monkeypatch.setattr(elves.orchestrator, "open_workshop_disk", lambda settings: h.world.disk)
    monkeypatch.setattr(elves.preflight, "bridge_command", lambda: "elves")
    real_run_job = elves.orchestrator.run_job
    h.run_job_calls = 0

    def run_job(*a, **kw):
        h.run_job_calls += 1
        h.signals_before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
        h.result = real_run_job(*a, **kw)
        h.job_id = h.result.job_id
        return h.result

    monkeypatch.setattr(elves.orchestrator, "run_job", run_job)  # `elves run` imports it at call time
    env = tmp_path / ".env"
    env.write_text(ENV_TEXT + env_extra, encoding="utf-8")
    argv = ["run", task or h.TASK, "--keep-alive", keep_alive, "--timeout", "300", "--env-file", str(env), *args]
    return CliRunner().invoke(app, argv, catch_exceptions=False)


def job_sandboxes(h: E2EHarness) -> list:
    """The sandboxes the run created (the harness' bystander from another job left out)."""
    return [b for b in h.world.boxes if not getattr(b, "bystander", False)]


# ============================================================================================ the fakes themselves
def test_the_fakes_keep_the_os_and_the_network_out_of_reach(monkeypatch):
    import elves.keep_awake as keep_awake_mod
    from elves.models import RunResult
    from elves.notify import parse_notify_target, send_notification

    spy = KeepAwakeSpy(monkeypatch, "linux")
    with keep_awake_mod.keep_awake("self-test") as status:
        assert status.active and status.backend == "systemd-inhibit" and spy.held
    assert not spy.held
    assert spy.events == ["enter enabled=True", "which systemd-inhibit", "spawn /usr/bin/systemd-inhibit",
                          "stdin-closed", "stderr-closed"]

    http = FakeNotifyHTTP(monkeypatch)
    send_notification(parse_notify_target(f"ntfy:{TOPIC}"), RunResult(job_id="j", status="done"))
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    with pytest.raises(AssertionError, match="real network request"):
        httpx.get("https://example.invalid/never")
    assert http.blocked == ["https://example.invalid/never"]


# ========================================================================= Ctrl+C during the failure-bundle export
CRASH_TWICE = {("elf-2", 1): "crash", ("elf-2", 2): "crash"}


def _ctrl_c_on_the_failure_bundle_export(h: E2EHarness) -> None:
    h.world.on("exec", "ctrl_c", when=lambda e: "git bundle create" in e.command)


def test_ctrl_c_during_the_failure_bundle_export_still_returns_the_failed_run(monkeypatch):
    """The job has already failed when run_job exports what the elves committed (an exec of up to 45 s). A Ctrl+C
    there must only skip that best-effort export: run_job turns every Ctrl+C into a finished, cleaned-up run."""
    h = E2EHarness(monkeypatch, faults=CRASH_TWICE)
    _ctrl_c_on_the_failure_bundle_export(h)
    h.run()
    summary = h.assert_clean_exit("failed")
    assert h.world.fired, "the injected Ctrl+C never fired"
    assert "elves failed: elf-2 (api): exit code 139" in summary["error"]  # the real reason, not "cancelled"
    assert h.result.bundle_key is None
    assert "Bundle export skipped" in h.console_text()


def test_cli_ctrl_c_during_the_failure_bundle_export_still_prints_the_summary_and_sends_the_alert(monkeypatch,
                                                                                                tmp_path):
    h = E2EHarness(monkeypatch, faults=CRASH_TWICE)
    _ctrl_c_on_the_failure_bundle_export(h)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 1, out.output
    h.assert_clean_exit("failed")
    assert h.world.fired and not ka.held
    assert f"Elves run summary: {h.job_id}" in out.stdout
    assert len(http.requests) == 1 and http.requests[0].headers["Title"] == f"Elves failed: {h.job_id}"
    assert "Traceback" not in out.output


# ============================================================== keep-awake warnings are printed literally
@pytest.mark.parametrize(
    "stderr",
    [b"Failed to inhibit: Access denied [/org/freedesktop/login1]", b"Failed to inhibit: [bold]policy[/bold] says no"],
    ids=["closing-tag", "markup-pair"],
)
def test_a_keep_awake_warning_prints_the_inhibitors_error_literally(monkeypatch, tmp_path, stderr):
    """The warning quotes the inhibitor's own stderr. Parsed as Rich markup, a '[/...]' raised MarkupError, which
    keep_awake swallows (the user never learned that sleep was not inhibited), and '[bold]...' was eaten."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "linux", exit_at_once=1, stderr=stderr)
    out = cli_run(monkeypatch, tmp_path, h)
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    expected = f"Warning: systemd-inhibit could not hold idle lock: {stderr.decode()}; continuing anyway."
    assert expected in out.stderr, out.stderr
    assert out.stderr.count("Warning:") == 1 and "Warning" not in out.stdout
    assert not ka.held


# ============================================================ Ctrl+C in keep-awake's start-up poll releases it
def _interrupt(*_args, **_kwargs):
    raise KeyboardInterrupt()


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_ctrl_c_in_the_keep_awake_start_up_poll_releases_the_inhibitor(monkeypatch, platform):
    """keep_awake spawns the inhibitor, then sleeps 20 ms to see whether it exits at once. A Ctrl+C in that window
    must not leave it running (docs/PLATFORMS.md: "always releasing cleanly on exit or Ctrl+C")."""
    import elves.keep_awake as keep_awake_mod

    spy = KeepAwakeSpy(monkeypatch, platform, sleep=_interrupt)
    with pytest.raises(KeyboardInterrupt):
        with keep_awake_mod.keep_awake("unit"):
            pytest.fail("the body must not run")
    assert len(spy.procs) == 1 and not spy.held, spy.events
    assert {"stdin-closed", "stderr-closed"} <= set(spy.events)


def test_ctrl_c_in_the_keep_awake_start_up_poll_releases_a_real_child():
    """The same with a real, harmless child in place of systemd-inhibit (a Python stdin holder: it inhibits
    nothing). Once keep_awake has raised, the child's stdin is closed, so it exits; nothing waits for GC."""
    import sys

    from elves.keep_awake import keep_awake

    children: list[subprocess.Popen] = []

    def popen(cmd, **kwargs):
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], **kwargs)
        children.append(child)
        return child

    try:
        with pytest.raises(KeyboardInterrupt):
            with keep_awake("unit", platform="linux", which=lambda name: f"/usr/bin/{name}", popen=popen,
                            sleep=_interrupt, python_executable=sys.executable):
                pytest.fail("the body must not run")
        (child,) = children
        assert child.stdin.closed and child.stderr.closed, "keep_awake left its inhibitor running with stdin open"
        assert child.wait(timeout=30) is not None  # EOF on stdin: the holder has exited, or does so now
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(30)
            for stream in (child.stdin, child.stderr):
                stream.close()


def test_cli_ctrl_c_in_the_keep_awake_start_up_poll_exits_130_with_nothing_held(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch)
    ka = KeepAwakeSpy(monkeypatch, "linux", sleep=_interrupt)
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 130 and "Traceback" not in out.output, out.output
    assert h.run_job_calls == 0 and job_sandboxes(h) == [] and not http.requests
    assert len(ka.procs) == 1 and not ka.held, ka.events


# ================================================================ local checks come before the GitHub issue fetch
ISSUE_URL = "https://github.com/o/r/issues/1"


def _run_with_issue(monkeypatch, tmp_path, *args: str, env_text: str = ENV_TEXT):
    """`elves run --issue URL ...` with fetch_github_issue recording its calls (and failing: no GitHub here)."""
    import elves.issue_loader
    from elves.cli import app

    fetched: list[str] = []

    def fetch_github_issue(url):
        fetched.append(url)
        raise elves.issue_loader.IssueLoadError("offline test: GitHub is not reachable")

    monkeypatch.setattr(elves.issue_loader, "fetch_github_issue", fetch_github_issue)  # imported at call time
    env = tmp_path / ".env"
    env.write_text(env_text, encoding="utf-8")
    out = CliRunner().invoke(app, ["run", "--issue", ISSUE_URL, "--env-file", str(env), *args], catch_exceptions=False)
    return out, fetched


@pytest.mark.parametrize(
    "args, env_text, message",
    [
        (["--notify", "bogus"], ENV_TEXT, "Invalid --notify target"),
        (["--elves", "99"], ENV_TEXT, "--elves must be between 1 and"),
        (["--notify", "telegram"], ENV_TEXT, "Telegram notification requires"),
        ([], "ARCHIL_API_KEY=key-e2e-cli-00000000\n", "ELVES_DISK_ID is not set"),
    ],
    ids=["notify-typo", "elves-out-of-range", "telegram-without-credentials", "env-without-disk"],
)
def test_local_checks_fail_before_the_issue_is_fetched(monkeypatch, tmp_path, args, env_text, message):
    """`--issue` costs a GitHub API call (unauthenticated and rate limited, or slow when offline): a typo in another
    option or a broken .env must be reported first, and without any network request."""
    monkeypatch.delenv("ELVES_DISK_ID", raising=False)
    http = FakeNotifyHTTP(monkeypatch)
    out, fetched = _run_with_issue(monkeypatch, tmp_path, *args, env_text=env_text)
    assert out.exit_code == 1, out.output
    assert message in out.stderr, out.stderr
    assert fetched == [], f"GitHub was asked for {fetched} before the local checks failed"
    assert not http.blocked


def test_the_issue_is_fetched_once_the_local_checks_pass(monkeypatch, tmp_path):
    http = FakeNotifyHTTP(monkeypatch)
    out, fetched = _run_with_issue(monkeypatch, tmp_path, "--elves", "2", "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 1, out.output
    assert "offline test: GitHub is not reachable" in out.stderr, out.stderr
    assert fetched == [ISSUE_URL] and not http.requests and not http.blocked


# ========================================== the summary and the alert go out while sleep is still inhibited
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_the_summary_and_the_alert_go_out_before_keep_awake_is_released(monkeypatch, tmp_path, platform):
    """--notify is for runs nobody watches: sleep must still be inhibited when the summary is printed and the alert
    is POSTed, or an idle laptop may suspend before the one network call the user is waiting for."""
    import elves.run_summary

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, platform)
    moments: list[tuple[str, bool]] = []
    real_print_run_summary = elves.run_summary.print_run_summary

    def print_run_summary(*args, **kwargs):
        moments.append(("summary", ka.held))
        return real_print_run_summary(*args, **kwargs)

    monkeypatch.setattr(elves.run_summary, "print_run_summary", print_run_summary)  # imported at call time
    http = FakeNotifyHTTP(monkeypatch, on_request=lambda request: moments.append(("alert", ka.held)))
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    assert moments == [("summary", True), ("alert", True)], f"(step, keep-awake held): {moments}"
    assert len(http.requests) == 1 and not ka.held  # released once both are out


# ============================================== Ctrl+C on a hung alert skips it and keeps the run's exit status
@pytest.mark.parametrize("faults, status, exit_code", [({}, "done", 0), (CRASH_TWICE, "failed", 1)],
                         ids=["done", "failed"])
def test_ctrl_c_on_a_hung_alert_skips_it_and_keeps_the_exit_status(monkeypatch, tmp_path, faults, status, exit_code):
    """The alert is best effort: delivery errors only warn and never change the exit status. Ctrl+C is the only way
    to skip a hung ntfy/Telegram request, and must not turn a finished `done` run into a silent exit 130."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False, faults=faults)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch, _interrupt)  # the user presses Ctrl+C while the POST hangs
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit(status)
    assert out.exit_code == exit_code, out.output
    assert len(http.requests) == 1
    assert f"Warning: ntfy:{TOPIC} notification skipped (interrupted)." in out.stderr, out.stderr
    assert "Sent completion alert" not in out.output and "Traceback" not in out.output
    assert not ka.held


# ============================================================================ scenarios: one alert per finished run


def _lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if not line.startswith("Duration: ")]  # the run's own time


def test_a_done_run_sends_exactly_one_alert_with_its_links_and_exits_0(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch)
    ka = KeepAwakeSpy(monkeypatch, "linux")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    assert h.run_job_calls == 1
    (request,) = http.requests
    assert request.method == "POST" and str(request.url) == f"https://ntfy.sh/{TOPIC}"
    assert http.client_kwargs[0]["follow_redirects"] is False and http.client_kwargs[0]["timeout"] == 10.0
    assert request.headers["Title"] == f"Elves done: {h.job_id}"
    assert request.headers["Priority"] == "default" and request.headers["Tags"] == "white_check_mark"
    assert request.headers["Click"] == h.result.report_url
    lines = _lines(http.body())
    assert lines[0] == "Status: done (4 passed, 0 failed, 0 skipped)"
    # --keep-alive 0: Santa (the only thing serving the app) is gone by now. Whether the alert marks the App link
    # offline is notify.py's formatting, owned elsewhere; only the link itself is pinned here.
    assert lines[1].startswith(f"App: {h.result.app_url}")
    assert lines[2:] == [f"Report: {h.result.report_url}", f"Pull: uv run elves pull {h.job_id}"]
    assert f"Sent completion alert via ntfy:{TOPIC}." in out.stdout
    assert out.stderr == "", out.stderr
    # One systemd-inhibit, held for the whole run and released at the end.
    (proc,) = ka.procs
    assert proc.cmd[:5] == ["/usr/bin/systemd-inhibit", "--what=idle", "--who=Elves",
                            "--why=Elves run waiting on agents and Archil sandboxes", "--mode=block"]
    assert not ka.held and ka.events[-2:] == ["stdin-closed", "stderr-closed"]
    assert not http.blocked


def test_a_failed_run_sends_one_failure_alert_and_exits_1(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch, faults={("santa", 1): "fail"})  # Santa gives up on the merge-conflict repair
    ka = KeepAwakeSpy(monkeypatch, "darwin")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 1, out.output
    summary = h.assert_clean_exit("failed")
    assert "Santa's repair round 1 failed" in summary["error"]
    (request,) = http.requests
    assert request.headers["Title"] == f"Elves failed: {h.job_id}"
    assert request.headers["Priority"] == "high" and request.headers["Tags"] == "x"
    assert request.headers["Click"] == h.result.report_url
    lines = _lines(http.body())
    assert lines[0].startswith("Status: failed") and f"Report: {h.result.report_url}" in lines
    (error_line,) = [line for line in lines if line.startswith("Error: ")]
    assert "Santa's repair round 1 failed" in error_line and len(error_line) <= len("Error: ") + 200
    assert f"Sent completion alert via ntfy:{TOPIC}." in out.stdout
    (proc,) = ka.procs
    assert proc.cmd == ["/usr/bin/caffeinate", "-i", "-w", "4242"]
    assert "terminate" in ka.events and not ka.held


def test_a_cancelled_run_sends_one_cancelled_alert_exits_1_and_releases_keep_awake(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "ctrl_c"})  # Ctrl+C from elf-1's brain thread
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 1, out.output  # docs/CLI.md: status 1 unless the job ends done
    summary = h.assert_clean_exit("cancelled")
    assert summary["error"] == "cancelled by user"
    assert "Cancelled. Deleting the sandboxes of job" in out.stdout and "Traceback" not in out.output
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held
    (request,) = http.requests
    assert request.headers["Title"] == f"Elves cancelled: {h.job_id}"
    assert request.headers["Priority"] == "high" and request.headers["Tags"] == "x"
    lines = _lines(http.body())
    assert lines[0] == "Status: cancelled" and lines[-1] == "Error: cancelled by user", lines


# ======================================================== scenarios: a failed delivery never changes the exit code
def _timeout(request):
    raise httpx.ReadTimeout("timed out", request=request)


@pytest.mark.parametrize(
    "handler, reason",
    [
        (lambda request: httpx.Response(503, text="busy"), "ntfy returned HTTP 503: busy"),
        (_timeout, "ntfy request failed: timed out"),
        (lambda request: httpx.Response(302, headers={"Location": "https://evil.invalid/"}), "ntfy returned HTTP 302"),
    ],
    ids=["http-503", "timeout", "redirect"],
)
def test_a_failed_ntfy_delivery_warns_on_stderr_and_the_run_still_exits_0(monkeypatch, tmp_path, handler, reason):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch, handler)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    assert len(http.requests) == 1  # never retried, a redirect never followed
    assert f"Warning: could not send ntfy:{TOPIC} notification ({reason}" in out.stderr, out.stderr
    assert "Sent completion alert" not in out.output and "Traceback" not in out.output
    assert not ka.held


def test_a_failed_telegram_delivery_never_prints_the_token_and_the_run_still_exits_1(monkeypatch, tmp_path):
    def handler(request):  # an upstream that echoes the full URL (bot token included) in its error body
        return httpx.Response(500, text=f"upstream failed on {request.url} token={TG_TOKEN}")

    h = E2EHarness(monkeypatch, faults=CRASH_TWICE)
    KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch, handler)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", "telegram", env_extra=TG_ENV)
    assert out.exit_code == 1, out.output
    h.assert_clean_exit("failed")
    (request,) = http.requests
    assert str(request.url) == f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = json.loads(request.content)
    assert payload["chat_id"] == TG_CHAT and payload["disable_web_page_preview"] is True
    assert payload["text"].startswith(f"Elves failed: {h.job_id}\n\nStatus: failed")
    assert "Warning: could not send telegram notification (Telegram returned HTTP 500" in out.stderr, out.stderr
    assert TG_SECRET not in out.output and "[REDACTED]" in out.stderr
    # Nothing on the shared disk (which every sandbox of the job can read) carries the token either.
    assert not [key for key, value in h.world.disk.store.items() if TG_SECRET.encode() in value]


def test_a_telegram_token_in_the_shell_reaches_the_alert_but_never_a_brain(monkeypatch, tmp_path):
    monkeypatch.setenv(TELEGRAM_TOKEN_ENV, TG_TOKEN)
    monkeypatch.setenv(TELEGRAM_CHAT_ID_ENV, TG_CHAT)
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    KeepAwakeSpy(monkeypatch, "win32")
    envs: list[dict] = []
    for name in ("Popen", "run"):  # every brain, planner and QA call goes through FakeClaude
        real = getattr(h.claude, name)

        def recording(argv, _real=real, **kwargs):
            envs.append(dict(kwargs.get("env") or {}))
            return _real(argv, **kwargs)

        monkeypatch.setattr(h.claude, name, recording)
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", "telegram")
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    (request,) = http.requests
    assert str(request.url) == f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    assert "Sent completion alert via telegram." in out.stdout and TG_SECRET not in out.output
    assert envs and not [env for env in envs if any("TELEGRAM" in key for key in env) or TG_SECRET in json.dumps(env)]


@pytest.mark.parametrize(
    "env_extra, missing",
    [
        ("", [TELEGRAM_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV]),
        (f"{TELEGRAM_CHAT_ID_ENV}={TG_CHAT}\n", [TELEGRAM_TOKEN_ENV]),
        (f"{TELEGRAM_TOKEN_ENV}={TG_TOKEN}\n", [TELEGRAM_CHAT_ID_ENV]),
    ],
    ids=["none", "chat-id-only", "token-only"],
)
def test_telegram_without_credentials_fails_before_any_sandbox_or_keep_awake(monkeypatch, tmp_path, env_extra,
                                                                             missing):
    h = E2EHarness(monkeypatch)
    ka = KeepAwakeSpy(monkeypatch, "linux")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", "telegram", env_extra=env_extra)
    assert out.exit_code == 1, out.output
    assert f"Telegram notification requires {' and '.join(missing)}" in out.stderr, out.stderr
    assert TG_SECRET not in out.output and TG_CHAT not in out.output
    assert h.run_job_calls == 0 and job_sandboxes(h) == [] and not h.world.disk.store
    assert ka.entered == 0 and not http.requests and not h.claude.calls


# =================================================================== scenarios: Ctrl+C outside run_job
@pytest.mark.parametrize("where", ["load_settings", "check_run", "telegram_credentials"])
def test_ctrl_c_before_the_job_exits_130_with_no_side_effects(monkeypatch, tmp_path, where):
    import elves.cli
    import elves.notify
    import elves.preflight

    h = E2EHarness(monkeypatch)
    ka = KeepAwakeSpy(monkeypatch, "linux")
    http = FakeNotifyHTTP(monkeypatch)
    module, name = {"load_settings": (elves.cli, "load_settings"), "check_run": (elves.preflight, "check_run"),
                    "telegram_credentials": (elves.notify, "resolve_telegram_credentials")}[where]
    monkeypatch.setattr(module, name, _interrupt)
    notify = "telegram" if where == "telegram_credentials" else f"ntfy:{TOPIC}"
    out = cli_run(monkeypatch, tmp_path, h, "--notify", notify, env_extra=TG_ENV)
    assert out.exit_code == 130, out.output  # typer's exit status for an interrupted command
    assert "Traceback" not in out.output
    assert h.run_job_calls == 0 and job_sandboxes(h) == [] and ka.entered == 0 and not http.requests


def test_ctrl_c_during_the_summary_exits_130_with_keep_awake_released_and_no_alert(monkeypatch, tmp_path):
    """The run is over and cleaned up; the summary is local printing, so a Ctrl+C there interrupts the command
    (unlike one that skips a hung alert): exit 130, no alert, sleep inhibition released."""
    import elves.run_summary

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    real_print_run_summary = elves.run_summary.print_run_summary

    def summary_then_ctrl_c(*args, **kwargs):
        real_print_run_summary(*args, **kwargs)
        raise KeyboardInterrupt()

    monkeypatch.setattr(elves.run_summary, "print_run_summary", summary_then_ctrl_c)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert out.exit_code == 130 and "Traceback" not in out.output, out.output
    assert f"Elves run summary: {h.job_id}" in out.stdout
    assert not http.requests
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


CLOSED_PIPES = [
    pytest.param(BrokenPipeError(errno.EPIPE, "Broken pipe"), False, id="broken-pipe-rich-exits"),
    pytest.param(OSError(errno.EINVAL, "Invalid argument"), False, id="windows-einval"),
    pytest.param(OSError(errno.EINVAL, "Invalid argument"), True, id="windows-einval-unbuffered"),
]


@pytest.mark.parametrize(("error", "unbuffered"), CLOSED_PIPES)
def test_a_closed_stdout_pipe_after_the_run_still_sends_the_alert_and_exits_1(monkeypatch, tmp_path, error,
                                                                             unbuffered):
    """The reader of `elves run --notify ...` leaves as the summary prints (a pager quit, a `head -n` that ends inside
    the summary). A closed pipe raises BrokenPipeError on Linux and macOS (Rich then mutes its console, points stdout
    at the null device and raises SystemExit(1)) and OSError EINVAL on Windows (which Rich lets through; with
    PYTHONUNBUFFERED a flush then succeeds, so only the error tells). The run is done either way: no friendly network
    error with its "try again" (a paid rerun), no traceback, the --notify alert still goes out, sleep inhibition is
    released, and the command exits 1, as `elves demo | head` does."""
    import elves.cli
    import elves.run_summary

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    pipe = FailingStdout(monkeypatch, error, unbuffered=unbuffered)
    monkeypatch.setattr(elves.cli.console, "quiet", elves.cli.console.quiet)  # Rich mutes the module's console
    real_print_run_summary = elves.run_summary.print_run_summary

    def summary_into_a_closed_pipe(*args, **kwargs):
        pipe.swap_in()
        real_print_run_summary(*args, **kwargs)

    monkeypatch.setattr(elves.run_summary, "print_run_summary", summary_into_a_closed_pipe)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert pipe.refused and pipe.on_devnull  # the summary hit the closed pipe, then stdout went to the null device
    assert out.exit_code == 1, out.output
    assert "try again" not in out.output and "Traceback" not in out.output, out.output
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


def test_a_summary_bug_is_a_warning_and_the_run_keeps_its_exit_status(monkeypatch, tmp_path):
    """The run is done; printing its summary fails for another reason (a bug). That is no Archil or brain failure: no
    "try again", the --notify alert still goes out, a warning names the error, and the run's exit status (0) stands."""
    import elves.run_summary

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)

    def summary_bug(*_args, **_kwargs):
        raise ValueError("a summary bug")

    monkeypatch.setattr(elves.run_summary, "print_run_summary", summary_bug)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert out.exit_code == 0 and "try again" not in out.output, out.output
    assert "Warning: could not print the run summary (ValueError: a summary bug); the run itself finished: done." \
        in " ".join(out.stderr.split()), out.stderr
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


@pytest.mark.parametrize(("error", "unbuffered"), CLOSED_PIPES)
def test_a_reader_that_leaves_while_the_alert_goes_out_gets_no_traceback_and_exit_1(monkeypatch, tmp_path, error,
                                                                                  unbuffered):
    """The summary prints; the reader leaves while the --notify alert goes out, so the "Sent completion alert" line
    meets the closed pipe. Like a closed pipe in the summary: no traceback (on Windows an unhandled EINVAL also failed
    Python's final flush of stdout, exit 120), sleep inhibition released, exit 1."""
    import elves.cli
    import elves.notify

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    pipe = FailingStdout(monkeypatch, error, unbuffered=unbuffered)
    monkeypatch.setattr(elves.cli.console, "quiet", elves.cli.console.quiet)  # Rich mutes the module's console
    real_send_notification = elves.notify.send_notification

    def send_then_the_reader_leaves(*args, **kwargs):
        real_send_notification(*args, **kwargs)
        pipe.swap_in()

    monkeypatch.setattr(elves.notify, "send_notification", send_then_the_reader_leaves)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert pipe.refused and pipe.on_devnull
    assert out.exit_code == 1, out.output
    assert "Elves run summary" in out.stdout and "Traceback" not in out.output, out.output
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


def test_a_summary_stdout_cannot_encode_is_a_warning_and_the_alert_is_confirmed_on_stderr(monkeypatch, tmp_path):
    """A write to stdout fails with an error that is no closed pipe, and stdout still flushes: a strict cp1252 stdout,
    swapped in as the summary prints, that cannot encode the repair brain's "✓" in the failed run's error row, so the
    real Rich console raises UnicodeEncodeError. (The real CLI's callback makes a non-UTF stdout replace what it cannot
    encode, ``_tolerate_unencodable_output``: this error stands in for one it cannot prevent.) Rich keeps what it could
    not write and writes it again on its next print, so the "Sent completion alert" line goes to stderr, a warning
    names the error, and the run's own exit status (1, failed) stands."""
    import elves.run_summary

    h = E2EHarness(monkeypatch, faults={("santa", 1): "fail"}, fail_text="I could not repair this ✓")
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    cp1252 = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    real_print_run_summary = elves.run_summary.print_run_summary

    def summary_into_a_cp1252_file(*args, **kwargs):
        cp1252.runner_stdout = sys.stdout  # keep CliRunner's stdout alive: a dropped TextIOWrapper closes its buffer
        sys.stdout = cp1252  # CliRunner puts its own stdout back afterwards
        real_print_run_summary(*args, **kwargs)

    monkeypatch.setattr(elves.run_summary, "print_run_summary", summary_into_a_cp1252_file)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    summary = h.assert_clean_exit("failed")
    assert "I could not repair this ✓" in summary["error"]
    assert out.exit_code == 1 and "Traceback" not in out.output, out.output
    cp1252.flush()
    assert "Elves run summary" in cp1252.buffer.getvalue().decode("cp1252")  # the rows before the error row
    stderr = " ".join(out.stderr.split())
    assert f"Sent completion alert via ntfy:{TOPIC}." in stderr, out.stderr
    assert "Warning: could not print the run summary (UnicodeEncodeError: " in stderr, out.stderr
    assert "the run itself finished: failed." in stderr, out.stderr
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


@pytest.mark.parametrize(("error", "unbuffered"), [
    pytest.param(OSError(errno.ENOSPC, "No space left on device"), False, id="disk-full"),
    pytest.param(OSError(errno.ENOSPC, "No space left on device"), True, id="disk-full-unbuffered"),
    pytest.param(OSError(errno.EIO, "I/O error"), False, id="io-error"),
    pytest.param(OSError(errno.EINVAL, "Invalid argument"), False, id="windows-einval-on-a-file"),
    pytest.param(OSError(errno.EINVAL, "Invalid argument"), True, id="windows-einval-on-a-file-unbuffered"),
])
def test_a_stdout_that_fails_under_the_summary_is_a_warning_and_the_run_keeps_its_exit_status(monkeypatch, tmp_path,
                                                                                               error, unbuffered):
    """`elves run --notify ... > run.log`, and the disk fills, the device fails, or Windows refuses the write with
    EINVAL (the error of a closed pipe too, but this stdout is a file) as the summary prints. Its reader has not left:
    a warning on stderr names the error, the alert is confirmed there, and the run's own exit status (0, done) stands.
    A buffered stdout goes to the null device, so Python's final flush neither fails nor exits 120; an unbuffered one
    has nothing left to flush."""
    import elves.cli
    import elves.run_summary

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "win32")
    http = FakeNotifyHTTP(monkeypatch)
    stdout = FailingStdout(monkeypatch, error, unbuffered=unbuffered, kind="file")
    monkeypatch.setattr(elves.cli.console, "quiet", elves.cli.console.quiet)  # muted once stdout fails
    real_print_run_summary = elves.run_summary.print_run_summary

    def summary_onto_a_failing_stdout(*args, **kwargs):
        stdout.swap_in()
        real_print_run_summary(*args, **kwargs)

    monkeypatch.setattr(elves.run_summary, "print_run_summary", summary_onto_a_failing_stdout)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert stdout.refused and stdout.on_devnull is not unbuffered
    assert out.exit_code == 0 and "Traceback" not in out.output, out.output
    stderr = " ".join(out.stderr.split())
    assert f"Warning: could not print the run summary (OSError: {error}); the run itself finished: done." in stderr, \
        out.stderr
    assert f"Sent completion alert via ntfy:{TOPIC}." in stderr, out.stderr
    assert [str(r.url) for r in http.requests] == [f"https://ntfy.sh/{TOPIC}"]
    assert ka.events == ["enter enabled=True", "set-required", "set-continuous"] and not ka.held


def test_ctrl_c_while_keep_awake_is_released_comes_after_the_summary_and_the_alert(monkeypatch, tmp_path):
    """Releasing systemd-inhibit waits up to 0.3 s (+1 s +1 s). A Ctrl+C there ends the command with 130, but the
    summary and the alert are already out and the inhibitor's stdin is closed (nothing stays held)."""
    import elves.keep_awake as keep_awake_mod

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "linux")
    http = FakeNotifyHTTP(monkeypatch)
    real_release_process = keep_awake_mod._release_process

    def release_with_ctrl_c(proc, **kwargs):
        def ctrl_c(p):
            p.wait_hook = None
            raise KeyboardInterrupt()

        proc.wait_hook = ctrl_c
        return real_release_process(proc, **kwargs)

    monkeypatch.setattr(keep_awake_mod, "_release_process", release_with_ctrl_c)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    h.assert_clean_exit("done")
    assert out.exit_code == 130 and "Traceback" not in out.output, out.output
    assert f"Elves run summary: {h.job_id}" in out.stdout and len(http.requests) == 1
    assert not ka.held and {"stdin-closed", "stderr-closed"} <= set(ka.events)


# ================================================== scenarios: the inhibitor dies of the user's own Ctrl+C
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_an_inhibitor_killed_by_the_same_ctrl_c_does_not_disturb_the_exit(monkeypatch, tmp_path, platform):
    """In a terminal, Ctrl+C sends SIGINT to the whole foreground process group: systemd-inhibit / caffeinate die
    of it at the same moment as the run is cancelled. Releasing an already dead inhibitor must be quiet."""
    import fakes

    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "ctrl_c"})
    ka = KeepAwakeSpy(monkeypatch, platform)
    http = FakeNotifyHTTP(monkeypatch)
    real_interrupt_main = fakes._thread.interrupt_main

    def ctrl_c_to_the_process_group(*args):
        for proc in ka.procs:
            proc.die(-2)
        real_interrupt_main(*args)

    monkeypatch.setattr(fakes._thread, "interrupt_main", ctrl_c_to_the_process_group)
    out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 1, out.output
    h.assert_clean_exit("cancelled")
    assert "Traceback" not in out.output and "Warning" not in out.stderr, out.stderr
    assert "died" in ka.events and "terminate" not in ka.events and "kill" not in ka.events
    assert {"stdin-closed", "stderr-closed"} <= set(ka.events) and not ka.held
    (request,) = http.requests
    assert request.headers["Title"] == f"Elves cancelled: {h.job_id}"


def test_a_real_inhibitor_child_killed_by_the_same_ctrl_c_is_reaped_quietly(monkeypatch, tmp_path):
    """The same with a REAL child process standing in for systemd-inhibit (a Python stdin holder: it inhibits
    nothing): the Ctrl+C kills it, then the real release closes the pipes of a dead process and reaps it."""
    import sys

    import elves.keep_awake as keep_awake_mod
    import fakes

    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "ctrl_c"})
    children: list[subprocess.Popen] = []
    real_keep_awake = keep_awake_mod.keep_awake

    def popen(cmd, **kwargs):
        assert cmd[0] == "/usr/bin/systemd-inhibit" and kwargs["stdin"] == subprocess.PIPE
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], **kwargs)
        children.append(child)
        return child

    def keep_awake_with_a_real_child(reason="Elves run in progress", *, enabled=True, on_warning=None, **_kwargs):
        return real_keep_awake(reason, enabled=enabled, on_warning=on_warning, platform="linux",
                               which=lambda name: f"/usr/bin/{name}", popen=popen, python_executable=sys.executable)

    monkeypatch.setattr(keep_awake_mod, "keep_awake", keep_awake_with_a_real_child)
    http = FakeNotifyHTTP(monkeypatch)
    real_interrupt_main = fakes._thread.interrupt_main

    def ctrl_c_to_the_process_group(*args):
        for child in children:
            child.kill()
        real_interrupt_main(*args)

    monkeypatch.setattr(fakes._thread, "interrupt_main", ctrl_c_to_the_process_group)
    try:
        out = cli_run(monkeypatch, tmp_path, h, "--notify", f"ntfy:{TOPIC}")
        assert out.exit_code == 1, out.output
        h.assert_clean_exit("cancelled")
        assert "Traceback" not in out.output and "Warning" not in out.stderr, out.stderr
        (child,) = children
        assert child.returncode is not None  # reaped: no zombie
        assert child.stdin.closed and child.stderr.closed
        assert len(http.requests) == 1
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(30)


# ================================================================== scenarios: keep-awake off, or unavailable
def test_no_keep_awake_never_touches_the_backend(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "linux")
    http = FakeNotifyHTTP(monkeypatch)
    out = cli_run(monkeypatch, tmp_path, h, "--no-keep-awake", "--notify", f"ntfy:{TOPIC}")
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    assert ka.events == ["enter enabled=False"] and ka.backend_calls == [] and not ka.procs and not ka.flags
    assert out.stderr == "" and len(http.requests) == 1


def test_a_missing_inhibitor_warns_once_on_stderr_and_the_run_goes_on(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    ka = KeepAwakeSpy(monkeypatch, "linux", missing=True)
    out = cli_run(monkeypatch, tmp_path, h)
    assert out.exit_code == 0, out.output
    h.assert_clean_exit("done")
    assert ka.events == ["enter enabled=True", "which systemd-inhibit"]
    assert out.stderr.count("Warning:") == 1
    assert "Warning: systemd-inhibit was not found; the laptop may sleep during this run." in out.stderr
    assert "Warning" not in out.stdout
