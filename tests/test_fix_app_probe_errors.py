"""Regression tests: an app that answers HTTP 5xx on / is not reported as an app that is not listening.

The start probe counts any status below 500 as up. On a 5xx it kept probing and then gave up with "the app did
not start listening on its port" (or "the app did not restart after the QA repair"), although the app was
listening and answering a server error; the user went looking for a port or startup bug that did not exist."""

from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import run_job

from fakes import FakeResult, MemDisk, ScriptedClient, ScriptedSandbox

PORT = 3000  # build_mock_plan's integration port
QA_FAILING = {
    "passed": False,
    "checks_run": 2,
    "findings": [
        {"severity": "major", "endpoint_or_area": "GET /", "summary": "blank page", "expected": "a list", "actual": ""}
    ],
    "summary": "blank page",
}


def _run(monkeypatch, probe_reply, *, qa=False):
    """Run a job whose brains succeed; ``probe_reply(probes_so_far, heals)`` answers each app probe."""
    probes: list[str] = []
    heals: list[str] = []

    def heal(**kw):
        heals.append(kw["prompt"])
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    def brains(specs, disk, job_id, cancel=None, **kw):
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", brains)
    monkeypatch.setattr(orchestrator, "heal_with_santa", heal)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    # 25 probes one second apart: skip the waits
    monkeypatch.setattr(
        orchestrator, "time", SimpleNamespace(monotonic=time.monotonic, time=time.time, sleep=lambda _s: None)
    )
    real = ScriptedSandbox.exec

    def exec_(self, command, **kwargs):
        if "urllib.request" not in command:
            return real(self, command, **kwargs)
        self.commands.append(command)
        probes.append(command)
        return probe_reply(len(probes), len(heals))

    monkeypatch.setattr(ScriptedSandbox, "exec", exec_)
    out = io.StringIO()
    result = run_job(
        Settings(),
        "Build a tiny test app",
        elves=2,
        client=ScriptedClient({"heals": 0}),
        disk=MemDisk(),
        console=Console(file=out, width=200, force_terminal=False),
        verify_url=qa,
        keep_alive_minutes=0,
        mock=qa,
        qa_runner=(lambda prompt, url, plan, round_num: QA_FAILING) if qa else None,
    )
    return result, " ".join(out.getvalue().split()), probes


@pytest.mark.parametrize("status", ["500", "503"])
def test_an_app_answering_a_server_error_is_not_reported_as_not_listening(monkeypatch, status):
    # What the probe prints when GET / answers 5xx: urllib raises HTTPError, the probe prints its code, exit 0.
    result, _, probes = _run(monkeypatch, lambda n, heals: FakeResult(stdout=f"{status}\n"))

    assert result.status == "failed"
    assert result.error == f"OrchestratorError: the app on port {PORT} answered GET / with HTTP {status}"
    assert len(probes) == 25  # still 25 tries before giving up


def test_an_app_that_never_listens_keeps_its_message(monkeypatch):
    refused = FakeResult(exit_code=1, stderr="urllib.error.URLError: <urlopen error [Errno 111] Connection refused>")
    result, _, probes = _run(monkeypatch, lambda n, heals: refused)

    assert result.error == "OrchestratorError: the app did not start listening on its port"
    assert len(probes) == 25


def test_a_restarted_app_answering_a_server_error_is_named_after_the_qa_repair(monkeypatch):
    def probe(n, heals):  # up at SHOWTIME; after the QA repair GET / answers 500
        return FakeResult(stdout="500\n" if heals else "200\n")

    result, console, probes = _run(monkeypatch, probe, qa=True)

    assert result.status == "done", result.error  # QA problems never fail a finished job
    assert f"the app on port {PORT} answered GET / with HTTP 500 after the QA repair" in console
    assert "the app did not restart after the QA repair" not in console
    assert len(probes) == 1 + 25
