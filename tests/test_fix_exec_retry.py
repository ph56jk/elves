"""Regression tests: a command that must not run twice is not re-run after its connection dropped mid-run.

``exec_with_retry`` sent every command again after a lost Archil connection. archil 0.27 reports a websocket lost
after the start the same way as one lost before it, and the sandbox keeps running the process, so Santa's seed
commit, an elf's clone or an agent's ``git commit`` ran twice and the job failed with a misleading git error
("nothing to commit", "already exists"). Those call sites now pass ``rerun_safe=False``: only a connection that never
opened is retried there.
"""

from __future__ import annotations

import pytest

import fakes
from fakes import E2EHarness, FakeArchil, FakeResult
import elves.archil_client as archil_client
from elves import orchestrator
from elves.bridge import BridgeCore

DROP = "connection_closed: Process connection closed before exit"  # archil 0.27: the websocket closed mid-run


class _Box:
    """A sandbox whose ``exec`` raises the scripted errors in turn, then succeeds."""

    def __init__(self, errors: list[Exception]) -> None:
        self.errors = list(errors)
        self.calls = 0

    def exec(self, command, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return FakeResult(stdout="ok")


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(archil_client.time, "sleep", lambda _s: None)


def _drop_after_running(monkeypatch, matches):
    """The fake sandbox runs a matching command, then the client loses the connection before the exit (once)."""
    real_exec = fakes.ArchilSandbox.exec
    runs: list[str] = []

    def exec_then_drop(self, command, **kwargs):
        res = real_exec(self, command, **kwargs)
        if matches(self, command):
            runs.append(command)
            if len(runs) == 1:
                raise ConnectionError(DROP)
        return res

    monkeypatch.setattr(fakes.ArchilSandbox, "exec", exec_then_drop)
    return runs


# ----------------------------------------------------------------------------- exec_with_retry
@pytest.mark.parametrize(
    "error",
    [
        DROP,
        "connection_closed: Process connection failed",  # a websocket write failed while the command ran
        "Process connection closed before exit",  # the sandbox moved host while the command ran
    ],
)
def test_a_command_that_must_not_run_twice_is_not_sent_again_once_it_may_have_started(error):
    box = _Box([ConnectionError(error)])

    with pytest.raises(ConnectionError, match="Process connection"):
        archil_client.exec_with_retry(box, "git clone -q /workshop/repo.git /work", rerun_safe=False)

    assert box.calls == 1


def test_a_command_that_must_not_run_twice_is_still_retried_when_the_connection_never_opened():
    box = _Box([ConnectionError("Process connection failed after 4 attempts"), ConnectionError("Process connection failed")])

    assert archil_client.exec_with_retry(box, "git clone -q /workshop/repo.git /work", rerun_safe=False).stdout == "ok"
    assert box.calls == 3


def test_idempotent_commands_keep_the_retry_after_a_dropped_connection():
    box = _Box([ConnectionError(DROP)])

    assert archil_client.exec_with_retry(box, "git status --short").stdout == "ok"
    assert box.calls == 2


# ----------------------------------------------------------------------------- the orchestrator's call sites
@pytest.mark.parametrize(
    ("fork", "matches"),
    [
        (True, lambda box, cmd: "chore: initial commit" in cmd),
        (True, lambda box, cmd: "chore: add CONTRACT.md" in cmd),
        (False, lambda box, cmd: box.agent == "elf-1" and cmd.startswith("git clone -q")),  # create-mode elf setup
    ],
    ids=["seed-commit", "contract-commit", "elf-clone"],
)
def test_a_dropped_connection_fails_the_run_with_its_real_cause_instead_of_running_the_step_twice(
    monkeypatch, fork, matches
):
    runs = _drop_after_running(monkeypatch, matches)
    h = E2EHarness(monkeypatch, fork=fork)

    h.run()

    assert len(runs) == 1, f"the step ran {len(runs)} times; error: {h.result.error}"
    assert "closed before exit" in (h.result.error or ""), h.result.error
    h.assert_clean_exit("failed")


@pytest.mark.parametrize("drop_at", ["/workshop/repo.git", "/work"], ids=["bare-clone", "work-tree-clone"])
def test_a_repo_clone_is_not_run_twice_after_a_dropped_connection(drop_at):
    class RepoBox:
        """``git clone`` into an existing directory fails, as in git; the clone into ``drop_at`` loses its socket."""

        def __init__(self) -> None:
            self.clones: list[str] = []  # the destination of every clone sent

        def exec(self, command, **kwargs):
            if command.startswith("git clone"):
                dest = command.split()[-1]
                if dest in self.clones:
                    self.clones.append(dest)
                    return FakeResult(exit_code=128, stderr=f"fatal: destination path '{dest}' already exists\n")
                self.clones.append(dest)
                if dest == drop_at:
                    raise ConnectionError(DROP)
            if command.startswith("du -sk"):
                return FakeResult(stdout="64\t/workshop/repo.git\n")
            if "symbolic-ref" in command:
                return FakeResult(stdout="main\n")
            return FakeResult()

    box = RepoBox()

    with pytest.raises(ConnectionError, match="closed before exit"):
        orchestrator._clone_and_inspect_repo(box, "/workshop/repo.git", "https://example.invalid/app.git")

    assert box.clones.count(drop_at) == 1, box.clones


# ----------------------------------------------------------------------------- the bridge's bash tool
def test_bash_does_not_run_an_agents_command_again_after_a_dropped_connection(monkeypatch):
    world = FakeArchil(fork=False)
    box = world._register(
        name="elves-job-1-elf-1",
        labels={"app": "elves", "job": "job-1", "agent": "elf-1", "run": "r"},
        mounts=[("/workshop", "jobs/job-1")],
        kwargs={},
    )
    setup = (
        "git config --global user.name elf-1 && git config --global user.email e@x && "
        "git init -q /work && cd /work && echo a > a.txt && git add -A && git commit -qm init"
    )
    assert box.exec(setup).exit_code == 0
    assert box.exec("echo b >> a.txt", cwd="/work").exit_code == 0
    runs = _drop_after_running(monkeypatch, lambda b, cmd: "feat: b" in cmd)

    out = BridgeCore(box, world.disk, "job-1", "elf-1", "/work").bash("git commit -qam 'feat: b' && echo COMMITTED")

    assert len(runs) == 1, f"the agent's command ran {len(runs)} times:\n{out}"
    assert out.startswith("ERROR: ConnectionError") and "closed before exit" in out, out
