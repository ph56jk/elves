"""Offline regression tests for orchestrator failure handling.

These tests inject failures at the Archil/git/brain seams. They never start a real brain, sandbox, or network job.
"""

from __future__ import annotations

import io
import signal
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from rich.console import Console

import elves.orchestrator as orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.models import JobMetadata, RunResult, TaskSpec, WorkshopPlan
from elves.orchestrator import OrchestratorError, SantaRestartError
from elves.qa import QAFinding, QAReport
from elves.review import ReviewFinding, ReviewResult
from fakes import FakeResult, MemDisk, ScriptedClient


def quiet_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=200)


def one_task_plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="one task",
        contract="contract",
        tasks=[TaskSpec(id="api", agent="elf-1", title="API", instructions="build it", owns=["src/api.js"])],
    )


# ----------------------------------------------------------------------------- process and HTTP failure tolerance


def test_ignore_interrupts_tolerates_platforms_without_sigterm(monkeypatch):
    monkeypatch.delattr(orchestrator.signal, "SIGTERM", raising=False)
    restore = orchestrator._ignore_interrupts()
    restore()  # no platform signal was registered, so restoration is a no-op rather than a crash


def test_ignore_interrupts_tolerates_restore_failures(monkeypatch):
    def fake_signal(_sig, handler):
        if handler is signal.SIG_IGN:
            return "previous-handler"
        raise OSError("cannot restore signal handlers in this thread")

    monkeypatch.setattr(orchestrator.signal, "signal", fake_signal)
    restore = orchestrator._ignore_interrupts()
    restore()


def test_http_check_reports_persistent_server_errors_after_retries(monkeypatch):
    calls = []

    class ServerErrorOpener:
        def open(self, url, timeout):
            calls.append((url, timeout))
            raise urllib.error.HTTPError(url, 500, "server error", {}, None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_handlers: ServerErrorOpener())
    status, body = orchestrator.http_check("http://app.invalid/", tries=2, delay=0)
    assert (status, body) == (None, "HTTP 500")
    assert len(calls) == 2


def test_http_check_reports_the_last_network_error_after_retries(monkeypatch):
    class NetworkErrorOpener:
        def open(self, _url, timeout):
            raise TimeoutError("connection stalled")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_handlers: NetworkErrorOpener())
    status, body = orchestrator.http_check("http://app.invalid/", tries=2, delay=0)
    assert status is None
    assert body == "TimeoutError: connection stalled"


def test_http_check_treats_an_unexpected_body_as_a_retryable_failure(monkeypatch):
    class UnexpectedBody:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return b"maintenance mode"

    class UnexpectedBodyOpener:
        def open(self, _url, timeout):
            return UnexpectedBody()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_handlers: UnexpectedBodyOpener())
    status, body = orchestrator.http_check("http://app.invalid/", tries=2, delay=0, expect="ready")
    assert status is None
    assert body == "unexpected body: maintenance mode"


# ----------------------------------------------------------------------------- validation and preflight errors


@pytest.mark.parametrize("bad", [True, 0, 20, "0", "many", ""])
def test_resolve_elves_rejects_counts_outside_the_supported_range(bad):
    with pytest.raises(OrchestratorError, match="invalid elf count"):
        orchestrator._resolve_elves(bad)


def test_resolve_elves_accepts_numeric_strings_used_by_programmatic_callers():
    assert orchestrator._resolve_elves("02") == 2
    assert orchestrator._resolve_elves(" auto ") == "auto"


def test_sandbox_capacity_fallback_explains_when_created_sandboxes_fill_the_limit(monkeypatch):
    monkeypatch.setattr(
        orchestrator,
        "check_sandbox_capacity",
        lambda *a, **kw: (_ for _ in ()).throw(TypeError("label-only fake cannot list")),
    )
    client = SimpleNamespace(created=[SimpleNamespace(deleted=False), SimpleNamespace(deleted=False)])
    capacity = orchestrator._sandbox_capacity(client, 2, limit=2)
    assert capacity.ok is False
    assert capacity.available == 0
    assert "active_count=2" in capacity.message and "needed=3" in capacity.message


def test_unknown_brain_errors_are_wrapped_as_orchestrator_errors(monkeypatch):
    def unknown(_name):
        raise ValueError("unknown brain 'mystery'")

    monkeypatch.setattr(orchestrator, "get_adapter", unknown)
    with pytest.raises(OrchestratorError, match="unknown brain"):
        orchestrator._brain_adapter("mystery")


def test_disabled_santa_brain_is_rejected_before_any_sandbox_is_created(monkeypatch):
    adapter = SimpleNamespace(name="claude", enabled=False, disabled_reason="disabled by policy")
    monkeypatch.setattr(orchestrator, "get_adapter", lambda _name: adapter)
    with pytest.raises(OrchestratorError, match="disabled by policy"):
        orchestrator._validate_santa_brain("claude")


def test_brain_preflight_refuses_billing_risk_before_starting_paid_work(monkeypatch):
    auth = SimpleNamespace(billing_risk=True, logged_in=True, detail="subscription required")
    adapter = SimpleNamespace(
        name="codex",
        enabled=True,
        requires_allow_contained=False,
        check_auth=lambda: auth,
    )
    monkeypatch.setattr(orchestrator, "get_adapter", lambda _name: adapter)
    with pytest.raises(OrchestratorError, match="billing risk"):
        orchestrator._preflight_brains(["codex"], allow_contained=True, mock=False)


def test_brain_preflight_rejects_disabled_brains_before_auth_checks(monkeypatch):
    def auth_must_not_run():
        raise AssertionError("disabled brains must fail before auth checks")

    adapter = SimpleNamespace(
        name="codex",
        enabled=False,
        disabled_reason="disabled by policy",
        requires_allow_contained=False,
        check_auth=auth_must_not_run,
    )
    monkeypatch.setattr(orchestrator, "get_adapter", lambda _name: adapter)
    with pytest.raises(OrchestratorError, match="Brain 'codex' is disabled"):
        orchestrator._preflight_brains(["codex"], allow_contained=True, mock=False)


# ----------------------------------------------------------------------------- best-effort cleanup and reporting


def test_invocation_cleanup_never_masks_the_original_brain_error():
    class BrokenPath:
        def is_dir(self):
            return False

        def unlink(self, missing_ok=False):
            raise PermissionError("the brain directory is already being removed")

    orchestrator._cleanup_invocation_paths([BrokenPath()])


def test_contained_directory_warning_survives_a_chat_write_failure(tmp_path, monkeypatch):
    work = tmp_path / "codex-empty"
    work.mkdir()
    (work / "unexpected.txt").write_text("host write", encoding="utf-8")
    console = quiet_console()
    run = SimpleNamespace(console=console, disk=MemDisk(), job_id="j")
    monkeypatch.setattr(orchestrator, "post_chat", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("disk down")))

    checks = []
    orchestrator._verify_contained_empty_dirs(run, [{"agent": "elf-1", "brain": "codex", "cwd": str(work)}], checks)

    assert checks[0]["clean"] is False
    assert "Post-run check failed for elf-1" in console.file.getvalue()


def test_export_bundle_exec_failure_warns_but_never_fails_the_job(monkeypatch):
    console = quiet_console()
    run = SimpleNamespace(santa=object(), console=console, repo_url=None)  # a fresh run, not --repo
    result = RunResult(job_id="j", status="done")
    monkeypatch.setattr(
        orchestrator,
        "exec_with_retry",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("bundle backend exploded")),
    )

    orchestrator._export_bundle(run, result)

    assert result.bundle_key is None
    assert "Could not export the git bundle" in console.file.getvalue()
    assert "bundle backend exploded" in console.file.getvalue()


def test_export_bundle_reports_git_errors_without_failing_the_job(monkeypatch):
    console = quiet_console()
    run = SimpleNamespace(santa=object(), console=console, repo_url=None)  # a fresh run, not --repo
    result = RunResult(job_id="j", status="done")
    monkeypatch.setattr(
        orchestrator,
        "exec_with_retry",
        lambda *a, **kw: FakeResult(exit_code=128, stderr="fatal: bad object HEAD"),
    )

    orchestrator._export_bundle(run, result)

    assert result.bundle_key is None
    assert "fatal: bad object HEAD" in console.file.getvalue()


def test_dashboard_disconnect_failures_do_not_stop_the_dashboard_server():
    class Proc:
        def __init__(self):
            self.disconnect_attempted = False

        def disconnect(self):
            self.disconnect_attempted = True
            raise RuntimeError("detach unsupported")

    class Santa:
        def __init__(self):
            self.proc = Proc()

        def run(self, *_args, **_kwargs):
            return self.proc

    santa = Santa()
    orchestrator._start_dashboard_server(SimpleNamespace(santa=santa, job_id="j"))
    assert santa.proc.disconnect_attempted is True


def test_failure_bundle_export_errors_are_best_effort(monkeypatch):
    run = SimpleNamespace(santa=object(), console=quiet_console(), repo_url=None)  # a fresh run, not --repo
    result = RunResult(job_id="j", status="failed")
    monkeypatch.setattr(
        orchestrator,
        "exec_with_retry",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("sandbox already gone")),
    )

    orchestrator._export_bundle_on_failure(run, result)

    assert result.bundle_key is None


def test_restart_santa_wraps_start_failures_in_a_specific_error():
    class StartFails:
        def start(self, wait=True):
            raise RuntimeError("start exploded")

    with pytest.raises(SantaRestartError, match="did not restart"):
        orchestrator._restart_santa(SimpleNamespace(santa=StartFails()), restart_dashboard=False)


def test_fork_sweep_warns_when_leftover_sandboxes_cannot_be_listed(monkeypatch):
    console = quiet_console()
    run = SimpleNamespace(
        client=object(),
        santa=SimpleNamespace(id="sbx-santa"),
        job_id="j",
        token="run-token",
        console=console,
    )
    monkeypatch.setattr(
        orchestrator,
        "cleanup_job_sandboxes",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("listing unavailable")),
    )

    orchestrator._sweep_unreported_forks(run)

    assert "Could not delete leftover forked sandbox(es)" in console.file.getvalue()
    assert "listing unavailable" not in console.file.getvalue()  # the warning carries only the exception type


def test_operator_notes_are_empty_when_chat_cannot_be_read(monkeypatch):
    monkeypatch.setattr(
        orchestrator,
        "read_chat",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("corrupt chat object")),
    )
    assert orchestrator._safe_operator_notes(MemDisk(), "j") == ""


# ----------------------------------------------------------------------------- merge error paths


def test_ownership_warning_failure_does_not_block_the_merge_audit(monkeypatch):
    run = SimpleNamespace(santa=object(), disk=MemDisk(), job_id="j")
    result = RunResult(job_id="j", status="working")
    plan = one_task_plan()
    monkeypatch.setattr(orchestrator, "exec_with_retry", lambda *a, **kw: FakeResult(stdout="outside.js\n"))
    monkeypatch.setattr(orchestrator, "post_chat", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("disk down")))

    orchestrator._record_ownership_check(run, result, plan, "main", "elf-1", "elf-1/api", "api", set())

    assert result.ownership_checks[0]["clean"] is False
    assert result.ownership_checks[0]["violations"] == ["outside.js"]


def merge_run(console: Console | None = None) -> SimpleNamespace:
    return SimpleNamespace(santa=object(), disk=MemDisk(), job_id="j", console=console or quiet_console())


def test_intermediate_merge_fails_clearly_when_an_elf_never_pushed(monkeypatch):
    monkeypatch.setattr(orchestrator, "_remote_branch_exists", lambda _santa, _branch: False)
    result = RunResult(job_id="j", status="working")

    with pytest.raises(OrchestratorError, match="did not push origin/elf-1/api"):
        orchestrator._merge_intermediate_branches(
            merge_run(), result, "main", [("elf-1", "elf-1/api", "api")], set(), plan=None
        )


def test_intermediate_merge_aborts_and_reports_a_failed_merge(monkeypatch):
    monkeypatch.setattr(orchestrator, "_remote_branch_exists", lambda _santa, _branch: True)
    monkeypatch.setattr(orchestrator, "_git_commits", lambda *a, **kw: [])
    commands = []

    def fake_exec(_sandbox, command, **_kwargs):
        commands.append(command)
        if command.startswith("git merge --no-ff"):
            return FakeResult(exit_code=1, stderr="merge conflict")
        if command == "git merge --abort":
            return FakeResult()
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    result = RunResult(job_id="j", status="working")

    with pytest.raises(OrchestratorError, match="merge of elf-1/api failed before a dependent wave"):
        orchestrator._merge_intermediate_branches(
            merge_run(), result, "main", [("elf-1", "elf-1/api", "api")], set(), plan=None
        )
    assert "git merge --abort" in commands


def test_intermediate_merge_rejects_a_result_that_is_not_clean_ancestry(monkeypatch):
    monkeypatch.setattr(orchestrator, "_remote_branch_exists", lambda _santa, _branch: True)
    monkeypatch.setattr(orchestrator, "_git_commits", lambda *a, **kw: [])

    def fake_exec(_sandbox, command, **_kwargs):
        if command.startswith("git merge --no-ff"):
            return FakeResult()
        if "git status --porcelain" in command or command.startswith("git merge-base"):
            return FakeResult(exit_code=1)
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    result = RunResult(job_id="j", status="working")

    with pytest.raises(OrchestratorError, match="clean ancestry-verified"):
        orchestrator._merge_intermediate_branches(
            merge_run(), result, "main", [("elf-1", "elf-1/api", "api")], set(), plan=None
        )


# ----------------------------------------------------------------------------- review failure handling


def review_run() -> SimpleNamespace:
    return SimpleNamespace(
        settings=Settings(),
        cancel=threading.Event(),
        elves={"elf-1": SimpleNamespace(id="sbx-elf-1")},
        disk=MemDisk(),
        job_id="j",
        console=quiet_console(),
        santa=SimpleNamespace(id="sbx-santa"),
        usage={},  # no sandbox usage recorded: the review phase has no TTL to extend
    )


def invoke_wave_review(tmp_path, run, result, review_runner, revision_runner=None):
    plan = one_task_plan()
    orchestrator._run_wave_reviews(
        run,
        plan,
        result,
        "Build the app",
        [("elf-1", "elf-1/api", "api")],
        {"api": plan.tasks[0]},
        agent_brains={"elf-1": "claude", "elf-2": "codex"},
        available_brains=["claude", "codex"],
        brain_dir=str(tmp_path),
        brain_timeout=10,
        env_file=None,
        review_runner=review_runner,
        revision_runner=revision_runner,
    )


def test_failed_reviewer_brain_is_recorded_as_skipped_without_blocking_the_wave(tmp_path):
    run = review_run()
    result = RunResult(job_id="j", status="working")
    failed = BrainRunResult(agent="reviewer", exit_code=2, error="reviewer exploded")

    invoke_wave_review(tmp_path, run, result, review_runner=lambda **_kw: failed)

    entry = result.reviews[0]
    assert entry["verdict"] == "skipped"
    assert entry["skipped_reason"] == "reviewer exploded"
    assert "Review skipped for elf-1/api" in run.console.file.getvalue()


def test_review_skip_chat_failure_does_not_hide_the_review_result(tmp_path, monkeypatch):
    run = review_run()
    result = RunResult(job_id="j", status="working")

    def broken_review(**_kw):
        raise TimeoutError("review timed out")

    monkeypatch.setattr(orchestrator, "post_chat", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("disk down")))
    invoke_wave_review(tmp_path, run, result, review_runner=broken_review)

    assert result.reviews[0]["verdict"] == "skipped"
    assert "review timed out" in result.reviews[0]["skipped_reason"]


def test_revision_crash_is_a_warning_and_the_wave_continues(tmp_path):
    run = review_run()
    result = RunResult(job_id="j", status="working")
    finding = ReviewFinding(file="src/api.js", line=4, severity="high", summary="Validate the request body")

    def review_runner(**_kw):
        return ReviewResult(verdict="request_changes", findings=[finding])

    def broken_revision(**_kw):
        raise RuntimeError("author brain exploded")

    invoke_wave_review(tmp_path, run, result, review_runner=review_runner, revision_runner=broken_revision)

    entry = result.reviews[0]
    assert entry["verdict"] == "request_changes"
    assert entry["revised"] is False
    assert entry["revision_reason"] == "author brain exploded"
    assert "Revision failed for elf-1/api: author brain exploded" in run.console.file.getvalue()


# ----------------------------------------------------------------------------- scheduler, integration, and QA failures


def test_execute_task_waves_wraps_scheduler_validation_errors():
    tasks = [
        TaskSpec(id="a", agent="elf-1", title="A", instructions="", depends_on=["b"]),
        TaskSpec(id="b", agent="elf-1", title="B", instructions="", depends_on=["a"]),
    ]
    plan = WorkshopPlan(summary="cyclic", contract="contract", tasks=tasks)
    meta = JobMetadata(job_id="j", task="task", created_at="now")

    with pytest.raises(OrchestratorError, match="dependency cycle"):
        orchestrator._execute_task_waves(
            SimpleNamespace(),
            plan,
            RunResult(job_id="j", status="working"),
            "task",
            elves_count=1,
            agent_brains={"elf-1": "claude"},
            meta=meta,
            main_branch="main",
            mock=True,
            brain_dir="unused",
            brain_timeout=1,
            env_file=None,
        )


def integrate_run() -> SimpleNamespace:
    return SimpleNamespace(
        santa=object(),
        disk=MemDisk(),
        job_id="j",
        console=quiet_console(),
        cancel=threading.Event(),
        stage=lambda _text: None,
    )


def prepare_integrate(monkeypatch):
    monkeypatch.setattr(orchestrator, "_git_commits", lambda *a, **kw: [])
    monkeypatch.setattr(orchestrator, "_record_ownership_check", lambda *a, **kw: None)


def test_integrate_fails_clearly_when_a_completed_branch_is_missing(monkeypatch):
    prepare_integrate(monkeypatch)

    def fake_exec(_sandbox, command, **_kwargs):
        if "git rev-parse --verify" in command:
            return FakeResult(exit_code=1, stderr="missing ref")
        return FakeResult()

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    with pytest.raises(OrchestratorError, match="did not push origin/elf-1/api"):
        orchestrator._integrate(
            integrate_run(),
            one_task_plan(),
            RunResult(job_id="j", status="working"),
            main_branch="main",
            mock=True,
            brain_dir="unused",
            env_file=None,
            completed_branches=[("elf-1", "elf-1/api", "api")],
        )


def test_integrate_reports_merge_failure_when_git_leaves_no_conflict_to_repair(monkeypatch):
    prepare_integrate(monkeypatch)

    def fake_exec(_sandbox, command, **_kwargs):
        if "git rev-parse --verify" in command:
            return FakeResult(stdout="abc1234\n")
        if command.startswith("git merge --no-ff"):
            return FakeResult(exit_code=1, stderr="merge backend failed")
        if "MERGE_HEAD" in command:
            return FakeResult(exit_code=1)
        if "--diff-filter=U" in command:
            return FakeResult(stdout="")
        return FakeResult()

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    result = RunResult(job_id="j", status="working")
    with pytest.raises(OrchestratorError, match="merge of elf-1/api failed: merge backend failed"):
        orchestrator._integrate(
            integrate_run(),
            one_task_plan(),
            result,
            main_branch="main",
            mock=False,
            brain_dir="unused",
            env_file=None,
            completed_branches=[("elf-1", "elf-1/api", "api")],
        )
    assert result.merge_conflicts == ["elf-1"]


def live_qa_run() -> SimpleNamespace:
    return SimpleNamespace(settings=Settings(), santa=SimpleNamespace(id="sbx-santa"), job_id="j", disk=MemDisk())


def test_live_qa_wraps_process_start_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "write_mcp_config", lambda *_args, **_kw: tmp_path / "mcp.json")

    def cannot_start(*_args, **_kwargs):
        raise OSError("claude executable missing")

    monkeypatch.setattr(orchestrator.subprocess, "run", cannot_start)
    with pytest.raises(OrchestratorError, match="QA elf could not run"):
        orchestrator._run_live_qa(live_qa_run(), "check the app", brain_dir=str(tmp_path), env_file=None)


def test_live_qa_reports_a_nonzero_exit_without_structured_output(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "write_mcp_config", lambda *_args, **_kw: tmp_path / "mcp.json")
    monkeypatch.setattr(
        orchestrator.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=2, stdout="", stderr="schema validation failed"),
    )
    with pytest.raises(OrchestratorError, match="QA elf exited 2: schema validation failed"):
        orchestrator._run_live_qa(live_qa_run(), "check the app", brain_dir=str(tmp_path), env_file=None)


class AppProc:
    def __init__(self, *, kill_error: bool = False) -> None:
        self.kill_error = kill_error
        self.killed = False

    def kill(self):
        self.killed = True
        if self.kill_error:
            raise RuntimeError("process already exited")


class QaSanta:
    id = "sbx-santa"

    def __init__(self) -> None:
        self.processes = []

    def run(self, command, **_kwargs):
        proc = AppProc()
        self.processes.append((command, proc))
        return proc


def qa_harness(tmp_path):
    console = quiet_console()
    santa = QaSanta()
    run = SimpleNamespace(
        settings=Settings(),
        santa=santa,
        disk=MemDisk(),
        job_id="j",
        cancel=threading.Event(),
        stage=lambda _text: None,
    )
    plan = one_task_plan()
    result = RunResult(job_id="j", status="working", app_url="http://app.invalid")
    meta = JobMetadata(job_id="j", task="task", created_at="now")
    finding = QAFinding(
        severity="major",
        endpoint_or_area="/",
        summary="page is broken",
        expected="200",
        actual="500",
        owner_agent="elf-1",
    )
    report = QAReport(passed=False, checks_run=3, findings=[finding], summary="found a problem")

    def invoke(app_proc=None, verify_url=False):
        rounds = []
        returned = orchestrator._run_qa_loop(
            run,
            plan,
            result,
            meta,
            qa_rounds_data=rounds,
            qa_runner=lambda *_args: report,
            brain_dir=str(tmp_path),
            env_file=None,
            app_proc=app_proc or AppProc(),
            port=3000,
            main_branch="main",
            verify_url=verify_url,
            console=console,
        )
        return rounds, returned

    return run, console, santa, result, invoke


def test_qa_repair_that_leaves_tests_red_stops_cleanly(tmp_path, monkeypatch):
    _run, console, _santa, result, invoke = qa_harness(tmp_path)
    monkeypatch.setattr(
        orchestrator,
        "_call_heal_with_santa",
        lambda **_kw: BrainRunResult(agent="santa", exit_code=0),
    )

    def failing_tests(_sandbox, command, **_kwargs):
        if command == "npm test":
            return FakeResult(exit_code=1, stderr="still red")
        return FakeResult()

    monkeypatch.setattr(orchestrator, "exec_with_retry", failing_tests)
    rounds, _returned = invoke()

    assert len(rounds) == 1
    assert result.qa_heal_rounds == 1
    assert "the integration tests failed after the QA repair" in console.file.getvalue()


def test_qa_repair_crash_is_reported_as_a_clean_warning(tmp_path, monkeypatch):
    _run, console, _santa, _result, invoke = qa_harness(tmp_path)

    def broken_heal(**_kw):
        raise RuntimeError("repair brain exploded")

    monkeypatch.setattr(orchestrator, "_call_heal_with_santa", broken_heal)
    rounds, _returned = invoke()

    assert len(rounds) == 1
    assert "QA repair round failed cleanly" in console.file.getvalue()
    assert "repair brain exploded" in console.file.getvalue()


def test_qa_app_restart_failures_are_warnings_not_job_failures(tmp_path, monkeypatch):
    _run, console, santa, _result, invoke = qa_harness(tmp_path)
    monkeypatch.setattr(
        orchestrator,
        "_call_heal_with_santa",
        lambda **_kw: BrainRunResult(agent="santa", exit_code=0),
    )

    def fake_exec(_sandbox, command, **_kwargs):
        if "fuser -k" in command:
            raise RuntimeError("fuser unavailable")
        return FakeResult()

    monkeypatch.setattr(orchestrator, "exec_with_retry", fake_exec)
    monkeypatch.setattr(orchestrator, "_export_bundle", lambda *a, **kw: None)
    monkeypatch.setattr(orchestrator, "_wait_for_app", lambda *_args: (False, None))
    rounds, _returned = invoke(app_proc=AppProc(kill_error=True))

    assert len(rounds) == 1
    assert len(santa.processes) == 1  # the restart was attempted before the warning
    assert "the app did not restart after the QA repair" in console.file.getvalue()


def test_qa_repair_warns_when_the_repaired_url_never_answers(tmp_path, monkeypatch):
    _run, console, _santa, result, invoke = qa_harness(tmp_path)
    monkeypatch.setattr(
        orchestrator,
        "_call_heal_with_santa",
        lambda **_kw: BrainRunResult(agent="santa", exit_code=0),
    )
    monkeypatch.setattr(orchestrator, "exec_with_retry", lambda *a, **kw: FakeResult())
    monkeypatch.setattr(orchestrator, "_export_bundle", lambda *a, **kw: None)
    monkeypatch.setattr(orchestrator, "_wait_for_app", lambda *_args: (True, None))
    monkeypatch.setattr(orchestrator, "expose_port_url", lambda *_args: "http://repaired.invalid")
    monkeypatch.setattr(orchestrator, "http_check", lambda *_args, **_kw: (None, "connection refused"))

    rounds, _returned = invoke(verify_url=True)

    assert len(rounds) == 2  # the unverified repair is retried by the second and final QA round
    assert result.app_url == "http://repaired.invalid"
    assert "repaired app URL is not reachable: connection refused" in console.file.getvalue()


# ----------------------------------------------------------------------------- run_job validation failures


def planned_job(monkeypatch, plan: WorkshopPlan, **overrides):
    """Run far enough to hit post-plan validation, with every paid brain seam disabled."""

    def brains_must_not_start(*_args, **_kwargs):
        raise AssertionError("validation must fail before any elf brain starts")

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(orchestrator, "run_brains_parallel", brains_must_not_start)
    monkeypatch.setattr(orchestrator, "heal_with_santa", brains_must_not_start)
    client = ScriptedClient({})
    options = dict(
        elves="auto",
        mock=False,
        client=client,
        disk=MemDisk(),
        console=quiet_console(),
        verify_url=False,
        keep_alive_minutes=0,
    )
    options.update(overrides)
    return orchestrator.run_job(Settings(), "Build a tiny app", **options), client


def plan_for_agents(*agents: str) -> WorkshopPlan:
    return WorkshopPlan(
        summary="planner validation",
        contract="contract",
        tasks=[
            TaskSpec(id=f"task-{index}", agent=agent, title=f"Task {index}", instructions="build it", owns=[])
            for index, agent in enumerate(agents, start=1)
        ],
    )


def test_run_job_fails_cleanly_when_the_planner_chooses_too_many_elves(monkeypatch):
    agents = [f"elf-{index}" for index in range(1, 21)]
    result, client = planned_job(monkeypatch, plan_for_agents(*agents))

    assert result.status == "failed"
    assert "Santa planned 20 elves; use 1..19" in result.error
    assert len(client.created) == 1  # only Santa was created before validation failed
    assert all(box.deleted for box in client.created)


def test_run_job_rechecks_capacity_after_creating_santa(monkeypatch):
    result, client = planned_job(monkeypatch, plan_for_agents("elf-1", "elf-2"), sandbox_limit=2)

    assert result.status == "failed"
    assert "Sandbox capacity is insufficient after creating Santa" in result.error
    assert len(client.created) == 1
    assert all(box.deleted for box in client.created)


def test_run_job_rejects_plans_outside_the_configured_team(monkeypatch):
    result, client = planned_job(monkeypatch, plan_for_agents("elf-2"), elves=1)

    assert result.status == "failed"
    assert "plan uses elf slots outside the configured team: elf-2" in result.error
    assert len(client.created) == 1
    assert all(box.deleted for box in client.created)


def test_run_job_rejects_an_invalid_repo_url_before_touching_archil():
    with pytest.raises(OrchestratorError, match="--repo URL"):
        orchestrator.run_job(Settings(), "Build a tiny app", repo_url="https://example.invalid/has space")


def test_run_job_rejects_an_invalid_team_spec_before_touching_archil():
    with pytest.raises(OrchestratorError, match="team specification"):
        orchestrator.run_job(Settings(), "Build a tiny app", team="")
