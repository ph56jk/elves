"""The Santa orchestrator: INIT -> PLAN -> SPAWN -> WORK -> INTEGRATE -> SHOWTIME -> CLEANUP.

Every sandbox created here is tracked and removed in a ``finally`` block (and Archil TTLs are a second safety net).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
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
from typing import Any, Callable

from rich.console import Console
from rich.text import Text

from .archil_client import (
    cleanup_job_sandboxes,
    create_client,
    create_elf_sandbox,
    exec_with_retry,
    expose_port_url,
    open_workshop_disk,
    redact_secrets,
    redact_url_userinfo,
    safe_delete_sandbox,
)
from .bridge import BridgeCore
from .brain_runner import (
    BrainRunResult,
    BrainSpec,
    build_claude_brain_cmd,
    claude_login_method,
    clean_claude_env,
    run_brains_parallel,
    write_mcp_config,
)
from .config import Settings
from .mock_elf import build_mock_plan
from .models import JobMetadata, RunResult, WorkshopPlan
from .report import publish_report
from .santa import PlanningError, heal_with_santa, plan_with_santa, render_prompt, run_claude_json  # noqa: F401
from .workshop import (
    unique_job_id,
    post_chat,
    read_result,
    repo_path_in_sandbox,
    update_board,
    write_job_meta,
    write_plan,
    write_result,
    write_task,
)

MOUNT = "/workshop"
WORK = "/work"
MAX_HEAL_ROUNDS = 2

# Time budgets of the phases a sandbox must outlive (they mirror the timeouts used below and in santa.py).
PLAN_BUDGET_S = 2 * 600  # plan_with_santa: two attempts of 600 s
INSTALL_TEST_BUDGET_S = 2 * 300  # one install + one test run
REPAIR_BRAIN_S = 600  # one Santa repair brain
SLACK_S = 900  # init, spawn, merges, showtime probes and the public URL check


def elf_ttl_seconds(brain_timeout: int) -> int:
    """Elf sandbox lifetime: two brain attempts (the zero-tool retry) plus setup slack."""
    return max(1800, 2 * max(0, brain_timeout) + 600)


def santa_ttl_seconds(brain_timeout: int, keep_alive_minutes: int) -> int:
    """Santa's safety-net lifetime: the whole pipeline plus the keep-alive window.

    ``set_timeout`` shortens it once the app is live and ``finally`` deletes Santa on failure, so a generous
    value only matters if the CLI itself dies.
    """
    pipeline = (
        PLAN_BUDGET_S
        + 2 * max(0, brain_timeout)
        + INSTALL_TEST_BUDGET_S
        + MAX_HEAL_ROUNDS * (REPAIR_BRAIN_S + INSTALL_TEST_BUDGET_S)
        + SLACK_S
    )
    return pipeline + max(0, keep_alive_minutes) * 60


def _raise_interrupt(*_: Any) -> None:
    raise KeyboardInterrupt()


def _ignore_interrupts() -> Callable[[], None]:
    """Ignore SIGINT and SIGTERM (main thread only); returns a function that restores the previous handlers."""
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)}

    def restore() -> None:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)

    return restore


class OrchestratorError(RuntimeError):
    """A step of the job failed; the message says which and why."""


def _dotenv_quote(value: str) -> str:
    """Single-quote ``value`` for python-dotenv (inside single quotes it only unescapes ``\\\\`` and ``\\'``)."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def write_child_env_file(settings: Settings, directory: str) -> Path:
    """Write the Archil settings this run resolved to a private file for the bridge and mock-elf children.

    Children get a scrubbed environment without ARCHIL_*, and the user's ``.env`` alone misses values that only
    exist in the shell (``load_settings`` lets the process environment win). The brains run with ``--tools ""``,
    so only the bridge and mock children read this file; ``run_job`` removes it with the brain directory.
    """
    values = {
        "ARCHIL_API_KEY": settings.archil_api_key,
        "ARCHIL_REGION": settings.archil_region,
        "ELVES_DISK_ID": settings.elves_disk_id,
    }
    path = Path(directory) / "child.env"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(f"{name}={_dotenv_quote(value)}\n" for name, value in values.items() if value)
    return path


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
            if exc.code < 500:  # the server answered (an API-only app may 404 on '/')
                return exc.code, ""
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


def sandbox_name(job_id: str, agent: str) -> str:
    """Archil names: 1-63 chars, lowercase letters, digits and hyphens, starting and ending alphanumeric."""
    name = re.sub(r"[^a-z0-9-]+", "-", f"elves-{job_id}-{agent}".lower())
    return name[:63].strip("-")


def _make_elf(run: _Run, agent: str, main_branch: str, repo: str, ttl: int = 1800) -> None:
    box = create_elf_sandbox(
        run.client, run.disk, name=sandbox_name(run.job_id, agent), job_id=run.job_id, agent=agent, max_ttl_seconds=ttl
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


def _git_commits(sandbox: Any, rev_range: str) -> list[str]:
    res = exec_with_retry(sandbox, f"git log --format='%h %s' {rev_range}", cwd=WORK, timeout_seconds=60)
    return [line.strip() for line in res.stdout.splitlines() if line.strip()] if res.exit_code == 0 else []


def _elf_specs(
    run: _Run,
    plan: WorkshopPlan,
    task: str,
    *,
    mock: bool,
    brain_dir: str,
    brain_timeout: int,
    env_file: Path | None,
) -> list[BrainSpec]:
    specs = []
    elves_bin = str(Path(sys.executable).parent / "elves")
    for t in plan.tasks:
        others = [o.agent for o in plan.tasks if o.agent != t.agent]
        sandbox_id = run.elves[t.agent].id
        if mock:
            cmd = [
                sys.executable, "-m", "elves.mock_elf", "--job", run.job_id, "--agent", t.agent,
                "--sandbox", sandbox_id, "--task-id", t.id, "--cwd", WORK, "--peers", ",".join(others),
            ]
            if env_file:
                cmd += ["--env-file", str(env_file)]
            specs.append(
                BrainSpec(agent=t.agent, command=cmd, cwd=brain_dir, timeout_seconds=brain_timeout, env=clean_claude_env())
            )
            continue
        cfg = write_mcp_config(
            Path(brain_dir), elves_bin=elves_bin, job_id=run.job_id, agent=t.agent, sandbox_id=sandbox_id,
            cwd=WORK, env_file=str(env_file) if env_file else None,
        )
        prompt = render_prompt(
            "elf_work.md",
            agent=t.agent,
            branch=t.agent,
            task_title=t.title,
            task_instructions=t.instructions,
            job_task=task,
            contract=plan.contract,
            owned_files="\n".join(f"- {o}" for o in t.owns),
            peers=", ".join(others) or "none",
            minutes=max(1, brain_timeout // 60),
        )
        specs.append(
            BrainSpec(
                agent=t.agent,
                command=build_claude_brain_cmd(prompt, cfg, run.settings.elves_model),
                cwd=brain_dir,
                timeout_seconds=brain_timeout,
                env=clean_claude_env(),
                retry_on_zero_tools=True,
            )
        )
    return specs


def _fetch_until_pushed_cmd(agents: list[str], tries: int = 30, delay: int = 2) -> str:
    """Fetch until every elf branch is visible to Santa (pushes land on the shared disk from other sandboxes).

    Exits with the last fetch's status, so a broken remote still fails; a branch that never shows up is reported
    by the per-branch check that follows ("did not push").
    """
    refs = " ".join(shlex.quote(f"refs/remotes/origin/{agent}") for agent in agents)
    return (
        f"for i in $(seq 1 {tries}); do "
        "if git fetch -q origin; then missing=0; "
        f'for r in {refs}; do git rev-parse --verify --quiet "$r" >/dev/null || missing=1; done; '
        '[ "$missing" = 0 ] && exit 0; fi; '
        f"sleep {delay}; done; git fetch -q origin"
    )


def _pending_merge_scope(pending: list[str]) -> str:
    """Tell a conflict-repair round that later branches are still unmerged, so it does not rebuild their work."""
    if not pending:
        return ""
    return (
        "Scope of this round: resolve and commit this merge only. These branches are not merged yet and are "
        f"merged after you: {', '.join(pending)}. Their files are missing on purpose: do not write or stub their "
        "code. If the install or the tests fail only because that work is missing, leave it; the orchestrator "
        "installs and tests again once every branch is merged."
    )


def _integrate(
    run: _Run,
    plan: WorkshopPlan,
    result: RunResult,
    *,
    main_branch: str,
    mock: bool,
    brain_dir: str,
    env_file: Path | None,
) -> None:
    """Merge every elf branch into main, then install and test; Santa repairs problems (max 2 rounds)."""
    santa = run.santa
    elves_bin = str(Path(sys.executable).parent / "elves")

    def heal(kind: str, details: str, scope: str = "") -> None:
        result.heal_rounds += 1
        run.stage(f"Santa repair round {result.heal_rounds}/{MAX_HEAL_ROUNDS}: {kind}")
        cfg = write_mcp_config(
            Path(brain_dir), elves_bin=elves_bin, job_id=run.job_id, agent="santa", sandbox_id=santa.id,
            cwd=WORK, env_file=str(env_file) if env_file else None,
        )
        prompt = render_prompt(
            "santa_integrate.md",
            round_num=result.heal_rounds,
            max_rounds=MAX_HEAL_ROUNDS,
            failure_kind=kind,
            details=redact_secrets(details)[-3000:] + (f"\n\n{scope}" if scope else ""),
            contract=plan.contract,
            install_cmd=plan.integration.install,
            test_cmd=plan.integration.test,
        )
        post_chat(run.disk, run.job_id, "santa", f"Repair round {result.heal_rounds}: {kind}")
        brain = heal_with_santa(
            prompt=prompt,
            mcp_config=cfg,
            model=run.settings.elves_santa_model,
            job_id=run.job_id,
            disk=run.disk,
            cwd=brain_dir,
            timeout_seconds=600,
            cancel_event=run.cancel,
        )
        if not brain.ok:
            raise OrchestratorError(f"Santa's repair round {result.heal_rounds} failed: {brain.error}")

    _sh(santa, _fetch_until_pushed_cmd([t.agent for t in plan.tasks]), cwd=WORK, timeout=150, what="santa: fetch")
    for t in plan.tasks:
        result.commits_by_agent[t.agent] = _git_commits(santa, f"origin/{shlex.quote(main_branch)}..origin/{shlex.quote(t.agent)}")
    for index, t in enumerate(plan.tasks):
        branch_ref = f"origin/{t.agent}"
        remote_ref = f"refs/remotes/{branch_ref}"
        branch = exec_with_retry(
            santa, f"git rev-parse --verify --quiet {shlex.quote(remote_ref)}", cwd=WORK, timeout_seconds=60
        )
        if branch.exit_code != 0:
            raise OrchestratorError(f"{t.agent} did not push {branch_ref}; nothing to merge")
        message = f"Merge {t.agent} ({t.id})"
        merge_cmd = f"git merge --no-ff -q -m {shlex.quote(message)} {shlex.quote(branch_ref)}"
        merged = exec_with_retry(santa, merge_cmd, cwd=WORK, timeout_seconds=120)
        if merged.exit_code != 0:
            result.merge_conflicts.append(t.agent)
            detail = (merged.stdout + merged.stderr)[-1500:]
            if mock or result.heal_rounds >= MAX_HEAL_ROUNDS:
                exec_with_retry(santa, "git merge --abort", cwd=WORK, timeout_seconds=60)
                raise OrchestratorError(f"merge of {t.agent} failed: {detail}")
            merge_in_progress = (
                exec_with_retry(santa, "test -f .git/MERGE_HEAD", cwd=WORK, timeout_seconds=60).exit_code == 0
            )
            unmerged = exec_with_retry(
                santa, "git diff --name-only --diff-filter=U", cwd=WORK, timeout_seconds=60
            ).stdout.strip()
            if not merge_in_progress and not unmerged:
                raise OrchestratorError(f"merge of {t.agent} failed: {detail}")
            status = exec_with_retry(santa, "git status --short", cwd=WORK, timeout_seconds=60).stdout
            heal(
                f"merging origin/{t.agent} into {main_branch} produced conflicts",
                f"{detail}\n\n{status}",
                _pending_merge_scope([o.agent for o in plan.tasks[index + 1:]]),
            )
            left = exec_with_retry(santa, "git diff --name-only --diff-filter=U", cwd=WORK, timeout_seconds=60).stdout.strip()
            if not left:  # resolved but maybe not committed yet
                exec_with_retry(santa, "test -f .git/MERGE_HEAD && git commit -q --no-edit || true", cwd=WORK, timeout_seconds=60)
                left = exec_with_retry(santa, "git diff --name-only --diff-filter=U", cwd=WORK, timeout_seconds=60).stdout.strip()
            if left:
                exec_with_retry(santa, "git merge --abort", cwd=WORK, timeout_seconds=60)
                raise OrchestratorError(f"Santa could not resolve the conflicts in: {left}")
        clean = exec_with_retry(santa, 'test -z "$(git status --porcelain)"', cwd=WORK, timeout_seconds=60)
        if clean.exit_code != 0:
            raise OrchestratorError(f"merge of {t.agent} left Santa's worktree dirty")
        ancestor = exec_with_retry(
            santa, f"git merge-base --is-ancestor {shlex.quote(branch_ref)} HEAD", cwd=WORK, timeout_seconds=60
        )
        if ancestor.exit_code != 0:
            raise OrchestratorError(f"merge of {t.agent} did not make {branch_ref} an ancestor of HEAD")
        result.merged_branches.append(t.agent)

    while True:
        install = exec_with_retry(santa, plan.integration.install, cwd=WORK, timeout_seconds=300)
        tested = (
            exec_with_retry(santa, plan.integration.test, cwd=WORK, timeout_seconds=300) if install.exit_code == 0 else install
        )
        output = redact_secrets((tested.stdout or "") + (tested.stderr or ""))[-3000:]
        result.tests_passed = install.exit_code == 0 and tested.exit_code == 0
        result.test_output = output
        if result.tests_passed:
            break
        if mock or result.heal_rounds >= MAX_HEAL_ROUNDS:
            raise OrchestratorError("integration tests failed:\n" + output[-800:])
        what = "install failed" if install.exit_code != 0 else "tests failed"
        heal(f"{what} after merging all branches", output)
    result.commits_by_agent["santa"] = _git_commits(
        santa, f"--committer=santa origin/{shlex.quote(main_branch)}..HEAD"
    )  # Santa's merges and repairs only (the elves' own commits are listed under their names)
    _sh(santa, f"git push -q origin {shlex.quote(main_branch)}", cwd=WORK, what="santa: push main")


def run_job(
    settings: Settings,
    task: str,
    *,
    elves: int = 2,
    repo_url: str | None = None,
    mock: bool = True,
    keep_alive_minutes: int = 30,
    brain_timeout: int = 1200,
    env_file: Path | None = None,  # kept for callers; children now get write_child_env_file(settings) instead
    console: Console | None = None,
    client: Any = None,
    disk: Any = None,
    verify_url: bool = True,
) -> RunResult:
    console = console or Console()
    elves = max(1, elves)
    if not mock:  # fail fast, before any sandbox exists: Elves must use the logged-in Claude subscription only
        method = claude_login_method()
        if method != "claude.ai":
            raise OrchestratorError(
                "Claude Code is not logged in with a claude.ai account"
                + (f" (auth method: {method})" if method else "")
                + ". Run `claude` once and log in. Elves never uses API keys or tokens."
            )
    client = client or create_client(settings)
    disk = disk or open_workshop_disk(settings)
    started = time.monotonic()
    job_id = unique_job_id(disk, task)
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
    remaining_sandbox_ids: list[str] = []
    brain_dir = tempfile.mkdtemp(prefix="elves-brains-")
    mark = {"t": time.monotonic()}

    def lap(name: str) -> None:
        now = time.monotonic()
        result.step_timings[name] = round(now - mark["t"], 1)
        mark["t"] = now

    def set_status(status: str) -> None:
        meta.status = status
        meta.duration_seconds = round(time.monotonic() - started, 1)
        try:
            write_job_meta(disk, meta)
        except Exception:
            pass

    def summary_dict() -> dict[str, Any]:
        return {
            "status": result.status,
            "error": result.error,
            "app_url": result.app_url,
            "tests_passed": result.tests_passed,
            "merged_branches": result.merged_branches,
            "merge_conflicts": result.merge_conflicts,
            "heal_rounds": result.heal_rounds,
            "sandboxes_used": result.sandboxes_used,
            "commits_by_agent": result.commits_by_agent,
            "step_timings": result.step_timings,
            "duration_seconds": round(time.monotonic() - started, 1),
            "keep_alive_minutes": keep_alive_minutes,
            "elf_results": result.elf_results,
            "remaining_sandboxes": remaining_sandbox_ids,
        }

    previous_term = None
    in_main = threading.current_thread() is threading.main_thread()
    if in_main:
        previous_term = signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        # 1. INIT JOB
        run.stage(f"Job [bold]{job_id}[/bold] ({'mock' if mock else 'Claude'}): creating Santa's sandbox")
        write_task(disk, job_id, task)
        set_status("starting")
        # The children (bridge, mock elf) read the settings this process resolved, not just the user's .env file.
        child_env_file = write_child_env_file(settings, brain_dir)
        ttl = santa_ttl_seconds(brain_timeout, keep_alive_minutes)
        run.santa = create_elf_sandbox(
            client, disk, name=sandbox_name(job_id, "santa"), job_id=job_id, agent="santa", max_ttl_seconds=ttl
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
            scrubbed_url = redact_url_userinfo(repo_url)
            if scrubbed_url != repo_url:
                _sh(
                    run.santa,
                    f"git --git-dir={shlex.quote(repo)} remote set-url origin {shlex.quote(scrubbed_url)}",
                    what="scrub --repo URL",
                )
            main_branch = _sh(
                run.santa, f"git --git-dir={shlex.quote(repo)} symbolic-ref --short HEAD", what="detect main branch"
            ).strip() or "main"
            _sh(run.santa, f"git clone -q {shlex.quote(repo)} {WORK}", timeout=300, what="santa: clone")
            repo_tree = _sh(run.santa, "git ls-files | head -200", cwd=WORK, what="list repo files").strip()
        else:
            main_branch = "main"
            _sh(run.santa, f"git init -q --bare -b main {shlex.quote(repo)}", what="init bare repo")
            _sh(run.santa, f"git init -q -b main {WORK}", what="santa: init work tree")
            santa_core.write_file("README.md", f"# {task}\n\nBuilt by Santa's elves.\n")
            santa_core.write_file(".gitignore", "node_modules/\n.env\n")
            _sh(
                run.santa,
                f"git add -A && git commit -q -m 'chore: initial commit' && git remote add origin {shlex.quote(repo)} "
                f"&& git push -q origin main",
                cwd=WORK,
                what="santa: seed repo",
            )
            repo_tree = "README.md\n.gitignore"
        lap("init_s")

        # 2. PLAN
        set_status("planning")
        if mock:
            run.stage("Planning (mock plan)")
            plan: WorkshopPlan = build_mock_plan(task, elves)
        else:
            run.stage(f"Santa is planning with Claude ({settings.elves_santa_model})")
            plan = plan_with_santa(task, repo_tree, elves, settings.elves_santa_model)
        result.sandboxes_used = 1 + len(plan.tasks)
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
        lap("plan_s")

        # 3. SPAWN (parallel)
        set_status("spawning")
        run.stage(f"Spawning {len(plan.tasks)} elf sandbox(es) in parallel")
        with ThreadPoolExecutor(max_workers=len(plan.tasks)) as pool:
            elf_ttl = elf_ttl_seconds(brain_timeout)
            futures = [pool.submit(_make_elf, run, t.agent, main_branch, repo, elf_ttl) for t in plan.tasks]
            errors: list[str] = []
            for fut in futures:
                try:
                    fut.result()
                except Exception as exc:
                    errors.append(f"{type(exc).__name__}: {exc}")
        if errors:
            raise OrchestratorError("could not set up elves: " + " | ".join(errors))
        lap("spawn_s")

        # 4. WORK
        set_status("working")
        run.stage("Elves are working" + ("" if mock else f" (Claude {settings.elves_model})"))
        specs = _elf_specs(
            run, plan, task, mock=mock, brain_dir=brain_dir, brain_timeout=brain_timeout, env_file=child_env_file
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
        lap("work_s")

        # 5. INTEGRATE
        set_status("integrating")
        run.stage("Santa is merging the elf branches")
        _integrate(
            run, plan, result, main_branch=main_branch, mock=mock, brain_dir=brain_dir, env_file=child_env_file
        )
        meta.tests_passed = result.tests_passed
        post_chat(
            disk,
            job_id,
            "santa",
            f"Merged {', '.join('@' + a for a in result.merged_branches)}"
            + (f" (conflicts in {', '.join(result.merge_conflicts)}, repaired)" if result.merge_conflicts else "")
            + f". Tests {'PASSED' if result.tests_passed else 'FAILED'}.",
        )
        lap("integrate_s")

        # 6. SHOWTIME
        set_status("showtime")
        run.stage("Starting the app")
        app_proc = run.santa.run(plan.integration.start, cwd=WORK)
        port = plan.integration.port
        probe = (
            "python3 -c \"import urllib.request,urllib.error\n"
            "try:\n print(urllib.request.urlopen('http://127.0.0.1:%d/',timeout=3).status)\n"
            "except urllib.error.HTTPError as e:\n print(e.code)\"" % port
        )
        up = False
        for _ in range(25):
            probe_res = exec_with_retry(run.santa, probe, timeout_seconds=15)
            out = probe_res.stdout.strip()
            if probe_res.exit_code == 0 and out.isdigit() and int(out) < 500:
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
            status, body = http_check(url)
            if status is None:
                raise OrchestratorError(f"public URL {url} not reachable: {body}")
        post_chat(disk, job_id, "santa", f"The app is live at {url}")
        update_board(disk, job_id, "santa", "done", f"app live at {url}")
        result.status = "done"
        set_status("done")
        keep_santa = keep_alive_minutes > 0
        lap("showtime_s")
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
        console.print(Text(f"Job failed: {result.error}", style="red"))  # the error may contain "[...]"
        return result
    finally:
        run.cancel.set()
        try:
            write_result(disk, job_id, summary_dict())
            set_status(result.status)
            report_started = time.monotonic()
            result.report_url = publish_report(disk, job_id)
            result.step_timings["report_s"] = round(time.monotonic() - report_started, 1)
            meta.report_url = result.report_url
        except KeyboardInterrupt:  # a second Ctrl+C / SIGTERM skips the report, never the sandbox cleanup
            console.print("[yellow]Report skipped; deleting sandboxes...[/yellow]")
        except Exception as exc:  # the report is a bonus: never block cleanup
            console.print(f"[yellow]could not publish the report: {type(exc).__name__}: {exc}[/yellow]")
        deleted: list[str] = []
        restore_signals = _ignore_interrupts() if in_main else None
        try:  # paid sandboxes: finish deleting them even if the user presses Ctrl+C again
            deleted = run.delete_elves()
            if run.santa is not None and not keep_santa:
                safe_delete_sandbox(run.santa)
            keep_ids = {run.santa.id} if keep_santa and run.santa is not None else set()
            try:
                _, remaining = cleanup_job_sandboxes(client, job_id, keep_ids=keep_ids)
                remaining_sandbox_ids[:] = remaining
            except Exception as exc:
                console.print(f"[yellow]could not reconcile sandboxes for cleanup: {type(exc).__name__}: {exc}[/yellow]")
        finally:
            if restore_signals is not None:
                restore_signals()
        if remaining_sandbox_ids:
            console.print(
                "[yellow]Could not delete sandbox(es) "
                + ", ".join(remaining_sandbox_ids)
                + "; their Archil TTLs still apply.[/yellow]"
            )
        result.duration_seconds = round(time.monotonic() - started, 1)
        result.step_timings["total_s"] = result.duration_seconds
        try:
            write_result(disk, job_id, {**(read_result(disk, job_id) or {}), **summary_dict()})
            set_status(result.status)
        except Exception:
            pass
        shutil.rmtree(brain_dir, ignore_errors=True)
        if result.status == "done":
            console.print("[bold green]Done.[/bold green]")
            console.print(f"[bold green]App:[/bold green]    {result.app_url}", soft_wrap=True)
            if result.report_url:
                console.print(f"[bold cyan]Report:[/bold cyan] {result.report_url}", soft_wrap=True)
            console.print(
                f"Santa's sandbox stays up for about {keep_alive_minutes} min, then Archil deletes it."
                if keep_santa
                else "Santa's sandbox was deleted."
            )
        elif result.report_url:
            console.print(f"Report: {result.report_url}", soft_wrap=True)
        console.print(f"Cleaned up {len(deleted)} elf sandbox(es){'' if keep_santa else ' and Santa'}.")
        if in_main and previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
