"""The Santa orchestrator: INIT -> PLAN -> SPAWN -> WORK -> INTEGRATE -> SHOWTIME -> CLEANUP.

Every sandbox created here is tracked and removed in a ``finally`` block (and Archil TTLs are a second safety net).
"""

from __future__ import annotations

import shlex
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel

from .archil_client import (
    create_client,
    create_elf_sandbox,
    exec_with_retry,
    expose_port_url,
    open_workshop_disk,
    redact_secrets,
    safe_delete_sandbox,
)
from .bridge import BridgeCore
from .brain_runner import BrainRunResult, BrainSpec, clean_claude_env, run_brains_parallel
from .config import Settings
from .mock_elf import build_mock_plan
from .models import JobMetadata, RunResult, WorkshopPlan
from .workshop import (
    make_job_id,
    post_chat,
    repo_path_in_sandbox,
    update_board,
    write_job_meta,
    write_plan,
    write_result,
    write_task,
)

MOUNT = "/workshop"
WORK = "/work"


def _raise_interrupt(*_: Any) -> None:
    raise KeyboardInterrupt()


class OrchestratorError(RuntimeError):
    """A step of the job failed; the message says which and why."""


def _sh(sandbox: Any, command: str, *, cwd: str | None = None, timeout: int = 120, what: str = "") -> str:
    res = exec_with_retry(sandbox, command, cwd=cwd, timeout_seconds=timeout)
    if res.exit_code != 0:
        detail = redact_secrets((res.stderr or res.stdout or "").strip())[:600]
        raise OrchestratorError(f"{what or command[:70]} failed (exit {res.exit_code}): {detail}")
    return res.stdout


def http_check(url: str, tries: int = 6, delay: float = 2.0, expect: str | None = None) -> tuple[int | None, str]:
    """GET ``url`` with retries; returns ``(status, body_or_error)``."""
    last = ""
    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                body = resp.read(4000).decode("utf-8", "replace")
                if expect is None or expect in body:
                    return resp.status, body
                last = f"unexpected body: {body[:100]}"
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(delay)
    return None, last


class _Run:
    """State of one job run (so ``finally`` can clean up whatever got created)."""

    def __init__(self, settings: Settings, client: Any, disk: Any, job_id: str, console: Console) -> None:
        self.settings = settings
        self.client = client
        self.disk = disk
        self.job_id = job_id
        self.console = console
        self.santa: Any = None
        self.elves: dict[str, Any] = {}
        self._lock = threading.Lock()
        self.cancel = threading.Event()

    def track_elf(self, agent: str, sandbox: Any) -> None:
        with self._lock:
            self.elves[agent] = sandbox

    def stage(self, text: str) -> None:
        self.console.print(f"[bold cyan]>>[/bold cyan] {text}")

    def delete_elves(self) -> list[str]:
        with self._lock:
            boxes = list(self.elves.items())
            self.elves = {}
        if not boxes:
            return []
        with ThreadPoolExecutor(max_workers=len(boxes)) as pool:
            done = list(pool.map(lambda item: (item[0], safe_delete_sandbox(item[1])), boxes))
        return [agent for agent, ok in done if ok]


def _make_elf(run: _Run, agent: str, main_branch: str, repo: str) -> None:
    box = create_elf_sandbox(
        run.client, run.disk, name=f"elves-{run.job_id}-{agent}"[:60], job_id=run.job_id, agent=agent, max_ttl_seconds=1800
    )
    run.track_elf(agent, box)
    _sh(
        box,
        f"git config --global --add safe.directory '*' && git config --global user.name {shlex.quote(agent)} "
        f"&& git config --global user.email {shlex.quote(agent + '@elves.local')}",
        what=f"{agent}: git config",
    )
    # The repo is written by Santa's sandbox; the shared disk may need a moment to show it here.
    wait = (
        f"for i in $(seq 1 40); do git --git-dir={shlex.quote(repo)} show {shlex.quote(main_branch + ':CONTRACT.md')} "
        f">/dev/null 2>&1 && exit 0; sleep 1; done; echo 'repo or CONTRACT.md not visible' >&2; exit 1"
    )
    _sh(box, wait, timeout=90, what=f"{agent}: wait for repo")
    _sh(
        box,
        f"git clone -q {shlex.quote(repo)} {WORK} && cd {WORK} && git checkout -q {shlex.quote(main_branch)} "
        f"&& git checkout -q -b {shlex.quote(agent)}",
        timeout=120,
        what=f"{agent}: clone",
    )


def run_job(
    settings: Settings,
    task: str,
    *,
    elves: int = 2,
    repo_url: str | None = None,
    mock: bool = True,
    keep_alive_minutes: int = 30,
    brain_timeout: int = 1200,
    env_file: Path | None = None,
    console: Console | None = None,
    client: Any = None,
    disk: Any = None,
    verify_url: bool = True,
) -> RunResult:
    console = console or Console()
    if not mock:
        raise OrchestratorError("Claude-powered elves arrive in phase 3. Use --mock for now.")
    elves = max(1, elves)
    client = client or create_client(settings)
    disk = disk or open_workshop_disk(settings)
    started = time.monotonic()
    job_id = make_job_id(task)
    run = _Run(settings, client, disk, job_id, console)
    meta = JobMetadata(
        job_id=job_id,
        task=task,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        mode="mock" if mock else "claude",
        elves_count=elves,
    )
    result = RunResult(job_id=job_id, status="running")
    repo = repo_path_in_sandbox(job_id, MOUNT)
    keep_santa = False

    def set_status(status: str) -> None:
        meta.status = status
        meta.duration_seconds = round(time.monotonic() - started, 1)
        try:
            write_job_meta(disk, meta)
        except Exception:
            pass

    previous_term = None
    in_main = threading.current_thread() is threading.main_thread()
    if in_main:
        previous_term = signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        # 1. INIT JOB
        run.stage(f"Job [bold]{job_id}[/bold]: creating Santa's sandbox")
        write_task(disk, job_id, task)
        set_status("starting")
        ttl = max(1800, (keep_alive_minutes + 20) * 60)
        run.santa = create_elf_sandbox(
            client, disk, name=f"elves-{job_id}-santa"[:60], job_id=job_id, agent="santa", max_ttl_seconds=ttl
        )
        meta.santa_sandbox_id = run.santa.id
        result.santa_sandbox_id = run.santa.id
        set_status("starting")
        santa_core = BridgeCore(run.santa, disk, job_id, "santa", WORK)
        _sh(
            run.santa,
            "git config --global --add safe.directory '*' && git config --global user.name santa "
            "&& git config --global user.email santa@elves.local && git config --global init.defaultBranch main "
            f"&& mkdir -p {MOUNT}/jobs/{job_id}",
            what="santa: git config",
        )
        if repo_url:
            _sh(run.santa, f"git clone -q --bare {shlex.quote(repo_url)} {shlex.quote(repo)}", timeout=300, what="clone --repo")
            main_branch = _sh(
                run.santa, f"git --git-dir={shlex.quote(repo)} symbolic-ref --short HEAD", what="detect main branch"
            ).strip() or "main"
            _sh(run.santa, f"git clone -q {shlex.quote(repo)} {WORK}", timeout=300, what="santa: clone")
        else:
            main_branch = "main"
            _sh(run.santa, f"git init -q --bare -b main {shlex.quote(repo)}", what="init bare repo")
            _sh(run.santa, f"git init -q -b main {WORK}", what="santa: init work tree")
            santa_core.write_file("README.md", f"# {task}\n\nBuilt by Santa's elves.\n")
            _sh(
                run.santa,
                f"git add -A && git commit -q -m 'chore: initial commit' && git remote add origin {shlex.quote(repo)} "
                f"&& git push -q origin main",
                cwd=WORK,
                what="santa: seed repo",
            )

        # 2. PLAN
        set_status("planning")
        run.stage("Planning (mock plan)")
        plan: WorkshopPlan = build_mock_plan(task, elves)
        write_plan(disk, job_id, plan)
        santa_core.write_file("CONTRACT.md", plan.contract)
        _sh(
            run.santa,
            f"git add CONTRACT.md && git commit -q -m 'chore: add CONTRACT.md' && git push -q origin {shlex.quote(main_branch)}",
            cwd=WORK,
            what="santa: commit CONTRACT.md",
        )
        post_chat(
            disk,
            job_id,
            "santa",
            "Plan ready: "
            + "; ".join(f"@{t.agent} takes '{t.title}'" for t in plan.tasks)
            + ". Read CONTRACT.md and own only your files.",
        )
        update_board(disk, job_id, "santa", "planning", "plan written")
        for t in plan.tasks:
            update_board(disk, job_id, t.agent, "queued", t.title, task_id=t.id, title=t.title)
        update_board(disk, job_id, "santa", "working", "waiting for the elves")

        # 3. SPAWN (parallel)
        set_status("spawning")
        run.stage(f"Spawning {len(plan.tasks)} elf sandbox(es) in parallel")
        with ThreadPoolExecutor(max_workers=len(plan.tasks)) as pool:
            futures = [pool.submit(_make_elf, run, t.agent, main_branch, repo) for t in plan.tasks]
            errors: list[str] = []
            for fut in futures:
                try:
                    fut.result()
                except Exception as exc:
                    errors.append(f"{type(exc).__name__}: {exc}")
        if errors:
            raise OrchestratorError("could not set up elves: " + " | ".join(errors))

        # 4. WORK
        set_status("working")
        run.stage("Elves are working")
        brain_dir = tempfile.mkdtemp(prefix="elves-brains-")
        specs = []
        for t in plan.tasks:
            others = [o.agent for o in plan.tasks if o.agent != t.agent]
            cmd = [
                sys.executable, "-m", "elves.mock_elf", "--job", job_id, "--agent", t.agent,
                "--sandbox", run.elves[t.agent].id, "--task-id", t.id, "--cwd", WORK, "--peers", ",".join(others),
            ]
            if env_file:
                cmd += ["--env-file", str(env_file)]
            specs.append(
                BrainSpec(agent=t.agent, command=cmd, cwd=brain_dir, timeout_seconds=brain_timeout, env=clean_claude_env())
            )
        brain_results: dict[str, BrainRunResult] = run_brains_parallel(specs, disk, job_id, run.cancel)
        for agent, br in brain_results.items():
            result.elf_results[agent] = {
                "ok": br.ok,
                "exit_code": br.exit_code,
                "seconds": br.duration_seconds,
                "tool_calls": br.tool_calls,
                "retries": br.retries,
                "error": br.error,
            }
            if not br.ok:
                update_board(disk, job_id, agent, "failed", br.error or "failed")
        failed = [a for a, br in brain_results.items() if not br.ok]
        if failed:
            raise OrchestratorError("elves failed: " + "; ".join(f"{a}: {brain_results[a].error}" for a in failed))

        # 5. INTEGRATE
        set_status("integrating")
        run.stage("Santa is merging the elf branches")
        _sh(run.santa, "git fetch -q origin", cwd=WORK, what="santa: fetch")
        for t in plan.tasks:
            _sh(
                run.santa,
                f"git merge --no-ff -q -m 'Merge {t.agent} ({t.id})' origin/{shlex.quote(t.agent)}",
                cwd=WORK,
                what=f"santa: merge {t.agent}",
            )
            result.merged_branches.append(t.agent)
        _sh(run.santa, f"git push -q origin {shlex.quote(main_branch)}", cwd=WORK, what="santa: push main")
        _sh(run.santa, plan.integration.install, cwd=WORK, timeout=300, what="install")
        tested = exec_with_retry(run.santa, plan.integration.test, cwd=WORK, timeout_seconds=300)
        result.tests_passed = tested.exit_code == 0
        result.test_output = redact_secrets((tested.stdout or "") + (tested.stderr or ""))[-3000:]
        meta.tests_passed = result.tests_passed
        post_chat(
            disk,
            job_id,
            "santa",
            f"Merged {', '.join('@' + a for a in result.merged_branches)}. Tests {'PASSED' if result.tests_passed else 'FAILED'}.",
        )
        if not result.tests_passed:
            raise OrchestratorError("integration tests failed:\n" + result.test_output[-800:])

        # 6. SHOWTIME
        set_status("showtime")
        run.stage("Starting the app")
        app_proc = run.santa.run(plan.integration.start, cwd=WORK)
        port = plan.integration.port
        probe = (
            f"python3 -c \"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:{port}/api/health',"
            f"timeout=3).status)\""
        )
        up = False
        for _ in range(20):
            probe_res = exec_with_retry(run.santa, probe, timeout_seconds=15)
            if probe_res.exit_code == 0 and probe_res.stdout.strip() == "200":
                up = True
                break
            time.sleep(1)
        if not up:
            raise OrchestratorError("the app did not start listening on its port")
        if keep_alive_minutes > 0:
            try:
                run.santa.set_timeout(keep_alive_minutes * 60)
            except Exception as exc:
                console.print(f"[yellow]could not shorten Santa's timeout: {exc}[/yellow]")
            try:
                app_proc.disconnect()
            except Exception:
                pass
        url = expose_port_url(run.santa, port)
        result.app_url = url
        meta.app_url = url
        if verify_url:
            status, body = http_check(url.rstrip("/") + "/api/health", expect="ok")
            if status != 200:
                raise OrchestratorError(f"public URL {url} not reachable: {body}")
        post_chat(disk, job_id, "santa", f"The app is live at {url}")
        update_board(disk, job_id, "santa", "done", f"app live at {url}")
        result.status = "done"
        set_status("done")
        keep_santa = keep_alive_minutes > 0
        write_result(
            disk,
            job_id,
            {
                "status": "done",
                "app_url": url,
                "tests_passed": result.tests_passed,
                "merged_branches": result.merged_branches,
                "duration_seconds": round(time.monotonic() - started, 1),
                "keep_alive_minutes": keep_alive_minutes,
            },
        )
        console.print(
            Panel(
                f"[bold green]{url}[/bold green]\n"
                + (f"Santa's sandbox stays up for about {keep_alive_minutes} min, then Archil deletes it."
                   if keep_santa else "Santa's sandbox is being deleted."),
                title="App is live",
            )
        )
        return result
    except KeyboardInterrupt:
        run.cancel.set()
        result.status = "cancelled"
        result.error = "cancelled by user"
        console.print("[yellow]Cancelled. Cleaning up sandboxes...[/yellow]")
        return result
    except Exception as exc:
        result.status = "failed"
        result.error = redact_secrets(f"{type(exc).__name__}: {exc}")
        console.print(f"[red]Job failed: {result.error}[/red]")
        return result
    finally:
        run.cancel.set()
        if result.status != "done":
            try:
                write_result(disk, job_id, {"status": result.status, "error": result.error})
            except Exception:
                pass
            set_status(result.status)
        deleted = run.delete_elves()
        if run.santa is not None and not keep_santa:
            safe_delete_sandbox(run.santa)
        result.duration_seconds = round(time.monotonic() - started, 1)
        if result.status == "done":
            set_status("done")
        console.print(f"Cleaned up {len(deleted)} elf sandbox(es){'' if keep_santa else ' and Santa'}.")
        if in_main and previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
