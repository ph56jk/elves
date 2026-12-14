"""The Santa orchestrator: INIT -> PLAN -> SPAWN -> WORK -> INTEGRATE -> SHOWTIME -> CLEANUP.

Every sandbox created here is tracked and removed in a ``finally`` block (and Archil TTLs are a second safety net).
"""

from __future__ import annotations

import inspect
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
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
from rich.markup import escape
from rich.text import Text

from .archil_client import (
    DEFAULT_MEM_MIB,
    DEFAULT_VCPU,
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
from .brain_runner import (
    BrainRunResult,
    BrainSpec,
    claude_login_method,
    clean_claude_env,
    run_brain,
    run_brains_parallel,
    run_cancel_safe,
    write_mcp_config,
)
from .brains import get_adapter, parse_team_spec
from .brains.base import spawn_argv
from .bridge import BridgeCore
from .capacity import (
    ARCHIL_DEFAULT_SANDBOX_LIMIT,
    MAX_ELVES,
    SandboxCapacity,
    check_brain_concurrency,
    check_sandbox_capacity,
)
from .config import Settings
from .cost import GIB_HOUR_USD, VCPU_HOUR_USD, estimate_cost
from .live import (
    DASHBOARD_PORT,
    WRITE_INTERVAL_SECONDS,
    LiveDashboard,
    dashboard_url,
    result_dir_in_sandbox,
    serve_command,
)
from .mock_elf import build_mock_plan
from .models import BoardEntry, JobMetadata, RunResult, SandboxUsage, TaskSpec, WorkshopPlan
from .ownership import evaluate_ownership
from .preflight import (
    bridge_command,
    claude_auth_problem,
    claude_notices,
    guard_cleanup_from_ctrl_c,
)
from .pull import bundle_key, bundle_path_in_sandbox
from .qa import (
    MAX_QA_ROUNDS,
    QA_FIX_UNVERIFIED,
    QA_REPORT_JSON_SCHEMA,
    QAReport,
    attribute_findings,
    format_qa_chat_message,
    parse_qa_report,
    render_qa_prompt,
)
from .repo_inspect import (
    MANIFEST_CANDIDATES,
    MAX_REPO_SIZE_MB,
    SHALLOW_CLONE_DEPTH,
    detect_repo_profile,
    format_repo_context,
    validate_repo_url,
)
from .report import publish_report
from .report_visuals import agent_sort_key, format_test_counts, parse_test_counts
from .review import (
    DEFAULT_REVIEW_TIMEOUT_SECONDS,
    ReviewParseError,
    ReviewResult,
    format_review_findings_prompt,
    parse_review_output,
    pick_reviewer,
)
from .run_progress import (
    heartbeat,
    print_detail,
    print_phase,
    print_step,
    print_warning,
    route_library_logs,
    wave_finished_text,
    wave_started_text,
)
from .santa import (  # noqa: F401
    PlanningError,
    heal_with_santa,
    plan_with_santa,
    render_prompt,
    run_claude_json,
)
from .say import format_operator_notes_for_santa
from .scheduler import TaskQueue, WaveItem, brain_batches, sort_topologically
from .term import safe_text
from .watch_format import BAD_STYLE, MUTED_STYLE, OK_STYLE, WARN_STYLE, dag_levels
from .workshop import (
    post_chat,
    read_chat,
    read_result,
    repo_path_in_sandbox,
    unique_job_id,
    update_board,
    write_job_meta,
    write_plan,
    write_result,
    write_task,
)

MOUNT = "/workshop"
WORK = "/work"
MAX_HEAL_ROUNDS = 2
MAX_FREE_RERUNS = 2  # times a task re-runs, uncharged, because it merged a same-wave attempt that is not merged
ELF_TTL_SECONDS = 1800
PLAN_HEARTBEAT_SECONDS = 15.0

# Time budgets of the phases a sandbox must outlive (they mirror the timeouts used below and in santa.py).
PLAN_BUDGET_S = 2 * 600  # plan_with_santa: two attempts of 600 s
INSTALL_TEST_BUDGET_S = 2 * 300  # one install + one test run
REPAIR_BRAIN_S = 600  # one Santa repair brain
SLACK_S = 900  # init, spawn, merges, showtime probes and the public URL check
WAVE_SLACK_S = 300  # resetting a reused sandbox, fetching and merging one wave's branches
REVIEW_FETCH_TIMEOUT_S = 180  # Santa's wait for a revision's push to show on its mount (_fetch_until_ref_cmd)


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
    """Ignore SIGINT, SIGTERM and SIGHUP (main thread only); returns a function that restores the previous handlers."""
    previous: dict[int, Any] = {}
    # A hangup can come twice (the shell and the kernel both send one): neither may cut the sandbox deletion short.
    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)):
        if sig is None:
            continue
        try:
            previous[sig] = signal.signal(sig, signal.SIG_IGN)
        except (ValueError, OSError, AttributeError):
            pass

    def restore() -> None:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler if handler is not None else signal.SIG_DFL)
            except (ValueError, OSError, AttributeError):
                pass

    return restore


class OrchestratorError(RuntimeError):
    """A step of the job failed; the message says which and why."""


class SantaRestartError(OrchestratorError):
    """Santa's sandbox did not come back after the fork spawn; the job cannot continue without it."""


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


def _sh(
    sandbox: Any, command: str, *, cwd: str | None = None, timeout: int = 120, what: str = "", rerun_safe: bool = True
) -> str:
    res = exec_with_retry(sandbox, command, cwd=cwd, timeout_seconds=timeout, rerun_safe=rerun_safe)
    if res.exit_code != 0:
        detail = redact_secrets((res.stderr or res.stdout or "").strip())[:600]
        raise OrchestratorError(f"{what or command[:70]} failed (exit {res.exit_code}): {detail}")
    return res.stdout


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The app is agent-written: a redirect must not send the laptop's request to localhost or the LAN."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises HTTPError with the 3xx code: the app answered, which is all we check


def http_check(url: str, tries: int = 6, delay: float = 2.0, expect: str | None = None) -> tuple[int | None, str]:
    """GET ``url`` with retries, never following redirects; returns ``(status, body_or_error)``."""
    last = ""
    for _ in range(tries):
        try:
            with urllib.request.build_opener(_NoRedirect).open(url, timeout=15) as resp:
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
        self.repo_url: str | None = None  # --repo as given (credentials included): kept in memory only
        self.elves: dict[str, Any] = {}
        self.usage: dict[str, SandboxUsage] = {}
        self._lock = threading.Lock()
        self.cancel = threading.Event()
        # Labels every sandbox of this process, so the final cleanup never touches another run's sandboxes.
        self.token = secrets.token_hex(4)
        self.started = time.monotonic()

    def record_start(self, agent: str, sandbox: Any, started_ms: int, max_ttl_seconds: int) -> None:
        """Remember when a sandbox was requested (billing starts there) for the cost estimate."""
        with self._lock:
            self.usage[agent] = SandboxUsage(
                agent=agent,
                sandbox_id=str(getattr(sandbox, "id", "") or ""),
                vcpu=DEFAULT_VCPU,
                mem_mib=DEFAULT_MEM_MIB,
                started_ms=started_ms,
                max_ttl_seconds=max_ttl_seconds,
            )

    def record_end(self, agent: str, *, keep_alive_seconds: int = 0) -> None:
        with self._lock:
            usage = self.usage.get(agent)
            if usage is not None and usage.ended_ms is None:
                self.usage[agent] = usage.model_copy(
                    update={"ended_ms": _now_ms(), "keep_alive_seconds": max(0, keep_alive_seconds)}
                )

    def usage_list(self) -> list[SandboxUsage]:
        """Santa first, then elves in numeric order (elf-2 before elf-10), then everyone else."""
        with self._lock:
            return sorted(self.usage.values(), key=lambda u: agent_sort_key(u.agent))

    def track_elf(self, agent: str, sandbox: Any, started_ms: int | None = None, max_ttl_seconds: int = 1800) -> None:
        with self._lock:
            self.elves[agent] = sandbox
        self.record_start(agent, sandbox, _now_ms() if started_ms is None else started_ms, max_ttl_seconds)

    def stage(self, text: str) -> None:
        print_step(self.console, text)

    def phase(self, name: str) -> None:
        print_phase(self.console, name, time.monotonic() - self.started)

    def delete_elves(self) -> list[str]:
        with self._lock:
            boxes = sorted(self.elves.items(), key=lambda item: agent_sort_key(item[0]))
            self.elves = {}
        if not boxes:
            return []
        with ThreadPoolExecutor(max_workers=len(boxes)) as pool:
            done = list(pool.map(lambda item: (item[0], safe_delete_sandbox(item[1])), boxes))
        deleted = [agent for agent, ok in done if ok]
        for agent in deleted:
            self.record_end(agent)
        return deleted


def _now_ms() -> int:
    return int(time.time() * 1000)


def _name_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def sandbox_name(job_id: str, agent: str) -> str:
    """Archil-safe sandbox name that always keeps the agent suffix visible."""
    job_slug = _name_slug(job_id)
    agent_slug = _name_slug(agent)
    suffix = f"-{agent_slug}" if agent_slug else ""
    base = f"elves-{job_slug}" if job_slug else "elves"
    prefix = base[: max(1, 63 - len(suffix))].strip("-") or "elves"
    return f"{prefix}{suffix}".strip("-")


def _update_board(
    disk: Any,
    job_id: str,
    agent: str,
    status: str,
    summary: str = "",
    task_id: str | None = None,
    title: str | None = None,
    brain: str | None = None,
) -> BoardEntry:
    """Write board state, including brain kind even when using the older workshop helper shape."""
    if brain is None:
        return update_board(disk, job_id, agent, status, summary, task_id=task_id, title=title)
    entry = BoardEntry(
        agent=agent,
        status=status,
        summary=summary,
        updated_ms=int(time.time() * 1000),
        task_id=task_id,
        title=title,
        brain=brain,
    )
    disk.put_object(
        f"jobs/{job_id}/board/{agent}.json",
        json.dumps(entry.model_dump(), ensure_ascii=False, indent=2),
        "application/json",
    )
    return entry


def _sandbox_capacity(client: Any, requested_elves: int, *, limit: int) -> SandboxCapacity:
    """Capacity preflight tolerant of label-only fake ``sandboxes.list`` callables."""
    try:
        return check_sandbox_capacity(client, requested_elves, limit=limit)
    except TypeError:
        sandboxes = getattr(client, "created", []) or []
        active_count = sum(1 for sandbox in sandboxes if not getattr(sandbox, "deleted", False))
        needed = max(1, requested_elves) + 1
        available = max(0, limit - active_count)
        ok = needed <= available
        message = ""
        if not ok:
            message = (
                "Sandbox capacity is insufficient: "
                f"active_count={active_count}, needed={needed}, limit={limit}, available={available}. "
                "Run `elves cleanup` or lower --elves/--team."
            )
        return SandboxCapacity(
            active_count=active_count,
            requested_sandboxes=needed,
            limit=limit,
            available=available,
            ok=ok,
            message=message,
        )


def _resolve_elves(elves: int | str) -> int | str:
    """Validate ``--elves`` as either 1..MAX_ELVES or the literal ``auto``."""
    if isinstance(elves, bool):
        raise OrchestratorError(f"invalid elf count {elves!r}; use 1..{MAX_ELVES} or 'auto'")
    if isinstance(elves, int):
        if 1 <= elves <= MAX_ELVES:
            return elves
        raise OrchestratorError(f"invalid elf count {elves}; use 1..{MAX_ELVES} or 'auto'")
    if isinstance(elves, str):
        value = elves.strip().lower()
        if value == "auto":
            return "auto"
        if value:
            try:
                parsed = int(value, 10)
            except ValueError:
                parsed = 0
            if 1 <= parsed <= MAX_ELVES:
                return parsed
    raise OrchestratorError(f"invalid elf count {elves!r}; use 1..{MAX_ELVES} or 'auto'")


def _brain_adapter(name: str) -> Any:
    try:
        return get_adapter(name)
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from exc


def _validate_santa_brain(santa_brain: str) -> Any:
    adapter = _brain_adapter(santa_brain)
    if not adapter.enabled:
        raise OrchestratorError(f"Brain {adapter.name!r} is disabled: {adapter.disabled_reason or 'disabled by policy'}")
    if adapter.name != "claude":
        raise OrchestratorError("Only 'claude' is supported as Santa planner brain right now.")
    return adapter


def _preflight_brains(brain_names: list[str], *, allow_contained: bool, mock: bool) -> list[str]:
    """Validate enabled/contained policy and local auth for every unique brain kind."""
    adapters = []
    for name in dict.fromkeys(brain_names):
        adapter = _brain_adapter(name)
        if not adapter.enabled:
            raise OrchestratorError(f"Brain {adapter.name!r} is disabled: {adapter.disabled_reason or 'disabled by policy'}")
        adapters.append(adapter)
    contained = sorted({adapter.name for adapter in adapters if adapter.requires_allow_contained})
    if contained and not allow_contained:
        raise OrchestratorError(
            f"Contained brain(s) {contained} require --allow-contained after verifying `elves doctor`."
        )
    if mock:
        return contained
    for adapter in adapters:
        if adapter.name == "claude":
            method = claude_login_method()
            if method != "claude.ai":
                raise OrchestratorError(claude_auth_problem(method))
            continue
        auth = adapter.check_auth()
        if auth.billing_risk:
            raise OrchestratorError(f"Refusing brain {adapter.name!r} with billing risk: {auth.detail}")
        if not auth.logged_in:
            if "not installed" in auth.detail.lower():
                raise OrchestratorError(auth.detail)
            raise OrchestratorError(f"Brain {adapter.name!r} is not logged in: {auth.detail}")
    return contained


def _call_run_brains_parallel(
    specs: list[BrainSpec],
    disk: Any,
    job_id: str,
    cancel_event: threading.Event,
    max_concurrent: int | None,
) -> dict[str, BrainRunResult]:
    """Call the current or an older monkeypatched ``run_brains_parallel`` implementation."""
    try:
        parameters = inspect.signature(run_brains_parallel).parameters.values()
        accepts_max = any(
            parameter.name == "max_concurrent" or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        accepts_max = False
    if accepts_max:
        return run_brains_parallel(specs, disk, job_id, cancel_event, max_concurrent=max_concurrent)
    return run_brains_parallel(specs, disk, job_id, cancel_event)


def _cleanup_invocation_paths(paths: list[Path]) -> None:
    for path in paths:
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except Exception:
            pass


def _verify_contained_empty_dirs(
    run: _Run,
    targets: list[dict[str, str]],
    checks: list[dict[str, Any]] | None,
) -> None:
    """Confirm empty working dirs used by contained brains stayed clean before deleting them."""
    if not targets or checks is None:
        return
    for target in targets:
        slot = target["agent"]
        brain_kind = target["brain"]
        cwd_path = Path(target["cwd"])
        if cwd_path.is_dir() and not cwd_path.is_symlink():
            entries = sorted(entry.name for entry in cwd_path.iterdir())
        else:  # removed or swapped for a file/link: that is a host write too, never a clean run
            entries = ["<working directory missing or replaced>"]
        checks.append(
            {
                "agent": slot,
                "brain": brain_kind,
                "clean": len(entries) == 0,
                "unexpected_entries": entries,
            }
        )
        if entries:
            warning = (
                f"Post-run check failed for {slot} ({brain_kind}): "
                f"empty working directory contains {len(entries)} unexpected item(s): "
                + ", ".join(entries[:10])
            )
            run.console.print(safe_text(warning, style="red"), soft_wrap=True)  # file names the brain created
            try:
                post_chat(run.disk, run.job_id, "santa", f"WARNING: {warning}")
            except Exception:
                pass


def _record_brain_result(
    result: RunResult,
    agent: str,
    brain: BrainRunResult,
    brain_kind: str,
    *,
    task_id: str | None = None,
    attempt: int | None = None,
    branch: str | None = None,
    failure: str | None = None,
) -> None:
    """Accumulate repeated task attempts on one elf slot while keeping report-required keys.

    The top-level keys describe the slot's latest attempt; ``tasks`` keeps every attempt (task, attempt,
    branch, brain, outcome), so a slot whose attempt failed and was retried elsewhere is not misread.
    ``failure`` is the attempt's failure reason when the orchestrator rejected it although the brain itself
    exited cleanly (it did not push its branch, for example).
    """
    previous = result.elf_results.get(agent) or {}
    attempt_ok = brain.ok and failure is None
    error = brain.error if not brain.ok else failure
    tasks = [dict(item) for item in previous.get("tasks") or [] if isinstance(item, dict)]
    if task_id is not None:
        tasks.append(
            {
                "task": task_id,
                "attempt": attempt or 1,
                "branch": branch,
                "brain": brain_kind,
                "ok": attempt_ok,
                "error": error,
            }
        )

    def number(key: str) -> float:
        value = previous.get(key, 0)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

    result.elf_results[agent] = {
        "ok": attempt_ok,
        "exit_code": brain.exit_code,
        "seconds": round(number("seconds") + brain.duration_seconds, 2),
        "tool_calls": int(number("tool_calls")) + brain.tool_calls,
        "retries": int(number("retries")) + brain.retries,
        "error": error,
        "brain": brain_kind,
        "brain_kind": brain_kind,
        "stalled": bool(previous.get("stalled")) or brain.stalled,
        "rate_limited": bool(previous.get("rate_limited")) or brain.rate_limited,
        "rate_limit_reason": brain.rate_limit_reason or previous.get("rate_limit_reason"),
        "attempts": int(number("attempts")) + 1,
        "tasks": tasks,
    }


def _record_attempt_not_merged(result: RunResult, agent: str, branch: str, reason: str) -> None:
    """Santa turned down ``agent``'s attempt that pushed ``branch`` although its brain exited cleanly: the summary and
    the report show that attempt (recorded just before) as failed, with the reason."""
    entry = result.elf_results.get(agent)
    if not entry:
        return
    tasks = entry.get("tasks") or []
    if tasks and isinstance(tasks[-1], dict) and tasks[-1].get("branch") == branch:
        tasks[-1]["ok"] = False
        tasks[-1]["error"] = reason
    entry["ok"] = False
    entry["error"] = reason


def _remote_branch_exists(santa: Any, branch: str) -> bool:
    return _remote_branch_head(santa, branch) is not None


def _remote_branch_head(santa: Any, branch: str) -> str | None:
    """Santa's ``origin/<branch>`` commit (None when Santa has no such branch)."""
    remote_ref = f"refs/remotes/origin/{branch}"
    res = exec_with_retry(
        santa, f"git rev-parse --verify --quiet {shlex.quote(remote_ref)}", cwd=WORK, timeout_seconds=60
    )
    return res.stdout.strip() if res.exit_code == 0 else None


def _pushed_head(run: Any, branch: str, sandbox: Any) -> str:
    """``<branch>`` in the shared repo as ``sandbox``'s own mount shows it ("" if unknown). In the author's sandbox
    that is what the author last pushed, at once and whatever push form or clone pushed it (a push to another
    spelling of the repo's path or URL, or from another clone, leaves the author's ``refs/remotes/origin/<branch>``
    where it was). Another sandbox's mount, Santa's too, can show that push a moment later."""
    shared_repo = shlex.quote(repo_path_in_sandbox(run.job_id, MOUNT))
    ref = shlex.quote(f"refs/heads/{branch}")
    try:
        res = exec_with_retry(
            sandbox, f"git --git-dir={shared_repo} rev-parse --verify --quiet {ref}", timeout_seconds=60
        )
    except Exception:
        return ""
    return res.stdout.strip() if res.exit_code == 0 else ""


def _holds_commit(santa: Any, head: str, commit: str) -> bool:
    """Whether Santa's commit ``head`` is ``commit`` or builds on it."""
    res = exec_with_retry(
        santa, f"git merge-base --is-ancestor {shlex.quote(commit)} {shlex.quote(head)}", cwd=WORK, timeout_seconds=60
    )
    return res.exit_code == 0


def _branches_holding(
    santa: Any,
    branch: str,
    candidates: list[str],
    main_branch: str,
    keep: dict[str, list[str]] | None = None,
) -> list[str]:
    """The ``candidates`` (branches of attempts that are not merged) whose own commits pushed ``branch`` holds.

    The commits two branches share are their merge bases and everything under them. A shared commit is the
    candidate's own work unless main or a branch in ``keep[candidate]`` also has it: the branches that will be
    merged, and those of the tasks the candidate builds on (it merged their work, it did not write it). So ``branch``
    holds a candidate's own commits exactly when one of their merge bases (``--all``: there can be several) is on none
    of those refs. A candidate that builds on ``branch``'s own task lists ``branch`` among those refs: what they
    share came from ``branch`` (an upstream that merged its dependent's work is the one shape this does not catch).
    A candidate that was never pushed has nothing to hold. When the check itself fails, every candidate counts as
    held: Santa would rather run a task again than merge a failed attempt.
    """
    if not candidates:
        return []
    tip = shlex.quote(f"refs/remotes/origin/{branch}")
    blocks = []
    for name in candidates:
        ref = shlex.quote(f"refs/remotes/origin/{name}")
        kept = dict.fromkeys([main_branch, *(keep or {}).get(name, [])])
        refs = " ".join(shlex.quote(f"refs/remotes/origin/{other}") for other in kept)
        blocks.append(
            f"if git rev-parse --verify --quiet {ref} >/dev/null; then "
            f'bases="$(git merge-base --all {ref} {tip})"; held=""; if [ -z "$bases" ]; then held=1; fi; '
            f'for base in $bases; do kept=""; for k in {refs}; do '
            'if git merge-base --is-ancestor "$base" "$k" 2>/dev/null; then kept=1; fi; done; '
            'if [ -z "$kept" ]; then held=1; fi; done; '
            f'if [ -n "$held" ]; then echo {shlex.quote(name)}; fi; fi'
        )
    res = exec_with_retry(santa, "; ".join(blocks), cwd=WORK, timeout_seconds=60)
    if res.exit_code != 0:
        return list(candidates)
    held = set((res.stdout or "").split())
    return [name for name in candidates if name in held]


def _settle_held_attempts(
    santa: Any,
    queue: TaskQueue,
    candidates: list[dict[str, Any]],
    main_branch: str,
) -> dict[str, list[str]]:
    """``task id -> held branches`` for each of the wave's brain-successful attempts that Santa must not merge.

    ``candidates`` come in topological order and are checked one by one against every branch that will not be
    merged (``_branches_holding``): attempts that failed, that an earlier wave discarded, or that were set aside
    here. A candidate not checked yet is not settled and is left out; one checked earlier and accepted will be
    merged, so a commit it shares is not a failed teammate's own. Setting a candidate aside discards its branch,
    which a candidate accepted earlier may hold (cycle-9 code judge: a merged an early commit of c, and c was set
    aside only after a had been checked and merged), so the check runs again, on the candidates still accepted, until
    a pass sets nothing more aside; one whose check would be the same as in the last pass keeps its answer. A wave
    that sets nothing aside takes one pass, with the arguments of the one-by-one check this replaces.
    """
    set_aside: dict[str, list[str]] = {}
    last_check: dict[str, tuple[list[str], dict[str, list[str]]]] = {}
    while True:
        accepted: list[str] = []
        newly_set_aside = False
        for item in candidates:
            task_id = item["task"].id
            if task_id in set_aside:
                continue
            discarded = [
                name
                for name, owner in queue.branch_owners.items()
                if owner != task_id
                and name != queue.completed_branches.get(owner)
                # still running and not set aside: accepted above, or not settled yet
                and not (owner in queue.running and owner not in set_aside and queue.running[owner].branch == name)
            ]
            # A commit the candidate shares with a branch that will be merged, or with its own upstreams' branches
            # (it merged their work), is not the candidate's own: siblings that merged the same done upstream, or a
            # retry that resumed its own attempt, hold nothing of a failed teammate.
            will_merge = list(queue.completed_branches.values()) + accepted
            keep = {
                name: will_merge
                + [other for other, owner in queue.branch_owners.items() if owner in queue.upstream(queue.branch_owners[name])]
                for name in discarded
            }
            if last_check.get(task_id) == (discarded, keep):  # it passed this very check in the last pass
                accepted.append(item["branch"])
                continue
            last_check[task_id] = (discarded, keep)
            held = _branches_holding(santa, item["branch"], discarded, main_branch, keep)
            if held:
                set_aside[task_id] = held
                newly_set_aside = True
            else:
                accepted.append(item["branch"])
        if not newly_set_aside:
            return set_aside


def _prepare_slot_for_branch(
    run: _Run,
    slot: str,
    branch: str,
    main_branch: str,
    *,
    already_used: bool,
    expected_main_sha: str = "",
) -> None:
    """Reset a reused or task-branch sandbox checkout; initial legacy ``elf-N`` checkouts are untouched.

    A reused sandbox may hold whatever a failed, stalled or killed brain left behind: uncommitted edits,
    untracked files in the way of the new base, or a half-done merge or rebase. All of it is discarded first,
    otherwise ``git checkout`` refuses and the whole run would fail on a retry it could have done. Ignored
    files (``node_modules``) stay, as a cache. Deleting the bare ``elf-N`` branch is safe because the scheduler
    never hands out ``elf-N/...`` while a completed task owns ``elf-N`` (``TaskQueue.allocate_branch``).
    """
    if not already_used and branch == slot:
        return
    box = run.elves[slot]
    discard = (
        # A git command killed mid-way (a hook that hung until the bash timeout, a stalled brain's commit) leaves its
        # lock, and every git command below would refuse to run: the job would end instead of this retry.
        "rm -f .git/index.lock .git/HEAD.lock .git/ORIG_HEAD.lock .git/config.lock .git/packed-refs.lock && "
        "(git merge --abort >/dev/null 2>&1 || true) && (git rebase --abort >/dev/null 2>&1 || true) "
        "&& (git cherry-pick --abort >/dev/null 2>&1 || true) && git reset -q --hard && git clean -fdq && "
    )
    clear_conflict = ""
    if branch.startswith(f"{slot}/"):
        q_slot = shlex.quote(slot)
        clear_conflict = (
            f"git checkout -q --detach origin/{shlex.quote(main_branch)} "
            f"&& (git branch -D {q_slot} >/dev/null 2>&1 || true) "
            f"&& (git push -q origin --delete {q_slot} >/dev/null 2>&1 || true) && "
        )
    if expected_main_sha:
        sync = (
            f"for i in $(seq 1 30); do git fetch -q --prune origin && "
            f"git merge-base --is-ancestor {shlex.quote(expected_main_sha)} origin/{shlex.quote(main_branch)} "
            f">/dev/null 2>&1 && exit 0; sleep 1; done; exit 1"
        )
        _sh(box, sync, cwd=WORK, timeout=90, what=f"{slot}: wait for wave merge")
    _sh(
        box,
        f"{discard}{clear_conflict}git fetch -q --prune origin "
        f"&& git checkout -q -f -B {shlex.quote(branch)} origin/{shlex.quote(main_branch)} "
        "&& git clean -fd",
        cwd=WORK,
        timeout=120,
        what=f"{slot}: reset for {branch}",
    )


def _extend_wave_ttls(run: _Run, slots: list[str], batches: int, brain_timeout: int) -> None:
    """Before a wave, make sure the ``slots`` sandboxes (and Santa, who merges after it) outlive it. Best-effort.

    The caller passes every elf slot, also those that sit this wave out: they may get a later task, and an
    idle sandbox whose TTL ran out is deleted by Archil before then.
    Elf TTLs are sized at creation for one round of brains (``elf_ttl_seconds``), but a DAG runs several
    waves on the same sandboxes, and a wave wider than ``ELVES_MAX_BRAINS`` runs its brains in ``batches``.
    A TTL is only ever raised, to the time already spent plus this wave's worst case (plus, for Santa, the
    integration and repair budget after the work), so the value is enough whether Archil counts
    ``set_timeout`` from now or from creation. The cost estimate's TTL cap follows the new value.
    """
    now = _now_ms()
    wave_s = max(1, batches) * 2 * max(0, brain_timeout)
    after_work_s = INSTALL_TEST_BUDGET_S + MAX_HEAL_ROUNDS * (REPAIR_BRAIN_S + INSTALL_TEST_BUDGET_S) + SLACK_S
    targets = [(slot, run.elves.get(slot), wave_s + WAVE_SLACK_S) for slot in slots]
    targets.append(("santa", run.santa, wave_s + after_work_s))
    for agent, box, needed_s in targets:
        usage = run.usage.get(agent)
        setter = getattr(box, "set_timeout", None)
        if usage is None or not callable(setter):
            continue
        elapsed_s = max(0, (now - usage.started_ms) // 1000)
        total_s = int(elapsed_s + needed_s)
        if usage.max_ttl_seconds is not None and total_s <= usage.max_ttl_seconds:
            continue
        try:
            setter(total_s)
        except Exception as exc:
            run.console.print(
                Text(f"could not extend {agent}'s sandbox TTL: {type(exc).__name__}: {exc}", style="yellow"),
                soft_wrap=True,
            )
            continue
        with run._lock:
            run.usage[agent] = usage.model_copy(update={"max_ttl_seconds": total_s})


def _make_elf(run: _Run, agent: str, main_branch: str, repo: str, ttl: int = ELF_TTL_SECONDS) -> None:
    if run.cancel.is_set():
        return
    requested_ms = _now_ms()
    box = create_elf_sandbox(
        run.client,
        run.disk,
        name=sandbox_name(run.job_id, agent),
        job_id=run.job_id,
        agent=agent,
        max_ttl_seconds=ttl,
        extra_labels={"run": run.token},
    )
    run.track_elf(agent, box, started_ms=requested_ms, max_ttl_seconds=ttl)
    if run.cancel.is_set():  # Ctrl+C while the sandbox was starting: leave it for the cleanup
        return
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
    if run.cancel.is_set():
        return
    _sh(box, wait, timeout=90, what=f"{agent}: wait for repo")
    if run.cancel.is_set():
        return
    _sh(
        box,
        f"git clone -q {shlex.quote(repo)} {WORK} && cd {WORK} && git checkout -q {shlex.quote(main_branch)} "
        f"&& git checkout -q -b {shlex.quote(agent)}",
        timeout=120,
        what=f"{agent}: clone",
        rerun_safe=False,  # a second clone into /work fails with "already exists"
    )


def _start_plan_heartbeat(disk: Any, job_id: str, *, interval: float = PLAN_HEARTBEAT_SECONDS) -> Callable[[], None]:
    """Periodically update Santa's board row with elapsed planning seconds so watch/dashboard never look frozen."""
    stop = threading.Event()
    started = time.monotonic()

    def _tick() -> None:
        wait_interval = max(0.02, float(interval))
        while not stop.wait(wait_interval):
            elapsed = max(1, int(time.monotonic() - started))
            try:
                update_board(disk, job_id, "santa", "planning", f"planning... {elapsed}s elapsed")
            except Exception:
                pass

    thread = threading.Thread(target=_tick, name=f"elves-plan-hb-{job_id}", daemon=True)
    thread.start()

    def _stop() -> None:
        stop.set()
        if thread is not threading.current_thread():
            thread.join(timeout=5)

    return _stop


def _supports_fork_spawn(sandbox: Any) -> bool:
    return all(callable(getattr(sandbox, attr, None)) for attr in ("fork", "stop", "start"))


def _bound_fork_lifetime(box: Any, slot: str, elf_ttl: int) -> None:
    """Give a forked elf an elf's TTL and make sure Archil deletes it when that TTL ends, or refuse the fork.

    ``fork()`` takes no TTL or ``on_timeout``: the child starts from Santa's settings, and Santa's TTL covers the whole
    pipeline plus ``--keep-alive`` (hours). That TTL is the backstop when the CLI dies, so a failed ``set_timeout`` or
    a fork that would be paused rather than deleted must not go unnoticed: raising makes ``run_job`` delete the forks
    and create fresh elf sandboxes, which always get ``on_timeout="delete"``.
    """
    box.set_timeout(elf_ttl)
    action = getattr(box, "on_timeout", None)
    if isinstance(action, str) and action != "delete":
        raise OrchestratorError(
            f"{slot}: the forked sandbox has on_timeout={action!r}; Elves needs 'delete' so a leaked fork ends with its TTL"
        )


def _fork_one_elf(run: _Run, slot: str, elf_ttl: int) -> None:
    if run.cancel.is_set():
        return
    requested_ms = _now_ms()
    try:
        box = run.santa.fork(
            name=sandbox_name(run.job_id, slot),
            # Explicit labels replace Santa's (a fork keeps its parent's labels otherwise).
            labels={"app": "elves", "job": run.job_id, "agent": slot, "run": run.token},
            wait=True,
        )
    except Exception as exc:
        # SandboxStartError: the child exists but never reached "running"; it carries the child as ``latest``, the
        # SDK's internal async object (synchronicity translates return values, not exception attributes), whose stop()
        # and delete() only create coroutines. Record its usage (the cost estimate keeps the row unless a fresh elf
        # takes the slot) and call nothing on it: the run-token sweep before the fallback (or the final cleanup)
        # deletes it through the blocking client.
        child = getattr(exc, "latest", None)
        if getattr(child, "id", None):
            run.record_start(slot, child, requested_ms, elf_ttl)
        raise
    run.track_elf(slot, box, started_ms=requested_ms, max_ttl_seconds=elf_ttl)
    if run.cancel.is_set():
        return
    if getattr(box, "status", "running") == "stopped" and callable(getattr(box, "start", None)):
        box.start(wait=True)
    _bound_fork_lifetime(box, slot, elf_ttl)
    _sh(
        box,
        "git config --global --add safe.directory '*' "
        f"&& git config --global user.name {shlex.quote(slot)} "
        f"&& git config --global user.email {shlex.quote(slot + '@elves.local')} "
        f"&& git checkout -q -B {shlex.quote(slot)}",
        cwd=WORK,
        timeout=90,
        what=f"{slot}: fork git setup",
    )


def _complete_repo_history(run: _Run, result: RunResult, console: Console, *, timeout: int) -> None:
    """Fetch the history a shallow ``--repo`` clone left out into Santa's checkout, before it is bundled.

    A bundle of shallow history names parents it does not contain, so ``git clone`` of it (``elves pull``, the
    receipts) fails ("remote did not send all necessary objects"). The rest comes from the URL as given, passed in
    the environment rather than the command. Never a URL with credentials: by now the elves' install and test
    commands have run in Santa's sandbox (on the QA re-export their app still runs there), so whatever they left
    running could read the token; such a URL is cloned in full instead (``_clone_and_inspect_repo``). A no-op once
    the checkout is complete and for fresh runs; the shared ``repo.git`` stays shallow; never fails the job.
    """
    if not run.repo_url or not (result.repo_info or {}).get("shallow"):
        return
    if redact_url_userinfo(run.repo_url) != run.repo_url:
        console.print(
            safe_text(
                f"The --repo URL carries credentials, which Elves does not send into a sandbox once agent code ran "
                f"there: the git bundle keeps only the last {SHALLOW_CLONE_DEPTH} commits, so `elves pull` cannot "
                "clone it; continuing.",
                style="yellow",
            ),
            soft_wrap=True,
        )
        return
    command = (
        'if [ "$(git rev-parse --is-shallow-repository)" = true ]; then '
        'git fetch -q --unshallow -- "$ELVES_REPO_URL"; fi && [ "$(git rev-parse --is-shallow-repository)" = false ]'
    )
    try:
        res = exec_with_retry(
            run.santa, command, cwd=WORK, env={"ELVES_REPO_URL": run.repo_url}, timeout_seconds=timeout
        )
        if res.exit_code == 0:
            return
        problem = redact_secrets((res.stderr or res.stdout or "").strip())[:200] or f"exit {res.exit_code}"
    except Exception as exc:
        problem = f"{type(exc).__name__}: {redact_secrets(str(exc))[:200]}"
    console.print(
        safe_text(
            f"Could not fetch the full --repo history for the git bundle ({problem}); with only the last "
            f"{SHALLOW_CLONE_DEPTH} commits, `elves pull` cannot clone it; continuing.",
            style="yellow",
        ),
        soft_wrap=True,
    )


def _export_bundle(run: _Run, result: RunResult, console: Console | None = None, *, when: str = "") -> None:
    """Snapshot Santa's repository (every ref) as a git bundle for ``elves pull``; never fails the job.

    The bundle goes to ``export/``, not ``result/``: the live dashboard serves ``result/`` on a public port, and the
    bundle carries the whole history (of a private ``--repo`` too).
    """
    bundle_path = bundle_path_in_sandbox(MOUNT)
    export_dir = bundle_path.rsplit("/", 1)[0]
    out_console = console or run.console
    _complete_repo_history(run, result, out_console, timeout=300)
    problem = ""
    try:
        res = exec_with_retry(
            run.santa,
            f"mkdir -p {shlex.quote(export_dir)} && git bundle create {shlex.quote(bundle_path)} --all",
            cwd=WORK,
            timeout_seconds=120,
        )
        if res.exit_code == 0:
            result.bundle_key = bundle_key(run.job_id)
            return
        problem = redact_secrets((res.stderr or res.stdout or "").strip())[:200] or f"exit {res.exit_code}"
    except Exception as exc:
        problem = f"{type(exc).__name__}: {redact_secrets(str(exc))[:200]}"
    stale = " (`elves pull` would return the code from before it)" if result.bundle_key else ""
    out_console.print(
        safe_text(f"Could not export the git bundle{when} ({problem}){stale}; continuing.", style="yellow"),
        soft_wrap=True,
    )


def _export_bundle_on_failure(run: _Run, result: RunResult) -> None:
    """Best-effort bundle export on failure so ``elves pull`` can retrieve whatever commits exist."""
    if run.santa is None or result.bundle_key is not None:
        return
    _complete_repo_history(run, result, run.console, timeout=120)
    bundle_path = bundle_path_in_sandbox(MOUNT)
    export_dir = bundle_path.rsplit("/", 1)[0]
    cmd = (
        "test -d .git && git rev-parse --verify HEAD >/dev/null 2>&1 "
        "&& (git fetch -q origin >/dev/null 2>&1 || true) "
        f"&& mkdir -p {shlex.quote(export_dir)} "
        f"&& git bundle create {shlex.quote(bundle_path)} --all"
    )
    try:
        res = exec_with_retry(run.santa, cmd, cwd=WORK, timeout_seconds=45)
        if res.exit_code == 0:
            result.bundle_key = bundle_key(run.job_id)
    except Exception:
        pass


def _start_dashboard_server(run: _Run) -> None:
    server = run.santa.run(serve_command(run.job_id, mount=MOUNT), cwd=result_dir_in_sandbox(run.job_id, MOUNT))
    try:
        server.disconnect()  # keep serving after this process lets go (same as the app in SHOWTIME)
    except Exception:
        pass


def _current_status(sandbox: Any) -> str | None:
    """The status Archil reports now (an SDK handle's ``status`` is stale after stop/start); ``None`` if unknown."""
    try:
        refresh = getattr(sandbox, "refresh", None)
        return getattr(refresh() if callable(refresh) else sandbox, "status", None)
    except Exception:
        return None


# Santa's restart after the fork: the elves exist and cannot merge without him, so a start Archil refuses for lack of
# capacity gets this long on top of the SDK's own throttle wait (max_throttle_wait, 10 s by default) before the job fails.
SANTA_RESTART_CAPACITY_WAIT_S = 180.0
_CAPACITY_CODES = frozenset({"no_capacity", "runtime_retryable"})


def _is_capacity_refusal(exc: BaseException) -> bool:
    """The SDK's own throttle rule (``is_throttled``): HTTP 429, or 503 with ``no_capacity``/``runtime_retryable``."""
    status = getattr(exc, "status", None)
    return status == 429 or (status == 503 and getattr(exc, "code", None) in _CAPACITY_CODES)


def _restart_santa(
    run: _Run,
    *,
    restart_dashboard: bool,
    capacity_wait_s: float = SANTA_RESTART_CAPACITY_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    deadline = clock() + capacity_wait_s
    delay = 5.0
    while True:
        try:
            run.santa.start(wait=True)
            break
        except Exception as exc:
            cancel = getattr(run, "cancel", None)
            cancelled = cancel is not None and cancel.is_set()
            if _is_capacity_refusal(exc) and not cancelled and clock() + delay <= deadline:
                console = getattr(run, "console", None)
                if console is not None:
                    print_warning(console, f"Archil has no capacity to restart Santa yet; trying again in {delay:.0f}s")
                sleep(delay)
                delay = min(delay * 2, 30.0)
                continue
            raise SantaRestartError(
                f"Santa's sandbox did not restart after forking the elves ({type(exc).__name__}: "
                f"{redact_secrets(str(exc))[:200]}); stopping before the elves start work"
            ) from exc
    if restart_dashboard:
        try:
            _start_dashboard_server(run)
        except Exception:
            pass


def _sweep_unreported_forks(run: _Run) -> None:
    """Before the fallback: delete this run's sandboxes other than Santa that ``run.elves`` never saw.

    A fork request is never resent once it may have been applied, so a timeout can leave a child that exists on Archil
    but was never returned. Left alone it holds capacity and the elf's sandbox name until the final cleanup. The child
    of a fork that never started (``SandboxStartError``, see _fork_one_elf) is deleted here too. Usage rows of the
    sandboxes it deletes end now, as in the final cleanup.
    """
    try:
        deleted, remaining = cleanup_job_sandboxes(
            run.client, run.job_id, keep_ids={run.santa.id}, rounds=2, backoff_seconds=0.5, run_token=run.token
        )
    except Exception as exc:
        remaining = [f"(could not list them: {type(exc).__name__})"]
    else:
        for usage in run.usage_list():
            if usage.sandbox_id in deleted:
                run.record_end(usage.agent)
    if remaining:
        run.console.print(
            Text(
                "Could not delete leftover forked sandbox(es) " + ", ".join(remaining) + "; the final cleanup retries.",
                style="yellow",
            ),
            soft_wrap=True,
        )


def _run_parallel_setup(
    slots: list[str],
    setup_fn: Callable[[str], None],
    cancel_event: threading.Event,
    *,
    name_prefix: str,
    on_cancel: Callable[[], None],
) -> list[str]:
    """Run ``setup_fn(slot)`` concurrently with cancel-safe thread draining; returns error strings in ``slots`` order."""
    errors_by_slot: dict[str, str] = {}
    errors_lock = threading.Lock()

    def wrapped(slot: str) -> None:
        try:
            setup_fn(slot)
        except Exception as exc:
            with errors_lock:
                errors_by_slot[slot] = f"{type(exc).__name__}: {exc}"

    run_cancel_safe(
        slots,
        wrapped,
        cancel_event,
        name_fn=lambda slot: f"{name_prefix}-{slot}",
        on_cancel=on_cancel,
    )
    return [errors_by_slot[slot] for slot in slots if slot in errors_by_slot]


def _spawn_elves_via_fork(
    run: _Run,
    slot_names: list[str],
    elf_ttl: int,
    *,
    restart_dashboard: bool,
) -> float:
    """Stop Santa once, fork all elves in parallel from Santa's workspace, then restart Santa.

    Raises ``SantaRestartError`` (no fallback possible) when Santa does not come back, and anything else when a fork
    failed (the caller deletes the forks and falls back to fresh sandboxes).
    """
    started = time.monotonic()
    try:
        run.santa.stop(wait=True)
    except Exception:
        # stop() can raise after Archil accepted the stop (a status poll that ran out of retries, or a resent POST
        # that was refused). Never let the caller fall back with Santa down: the elves would work for nothing.
        if _current_status(run.santa) != "running":
            _restart_santa(run, restart_dashboard=restart_dashboard)  # SantaRestartError if Santa cannot come back
        raise
    try:
        errors = _run_parallel_setup(
            slot_names,
            lambda slot: _fork_one_elf(run, slot, elf_ttl),
            run.cancel,
            name_prefix="elves-fork",
            on_cancel=lambda: run.console.print(
                f"[{WARN_STYLE}]Stopping: waiting for the forked elf sandboxes to finish so they can be deleted...[/]"
            ),
        )
        if errors:
            raise OrchestratorError("fork spawn failed: " + " | ".join(errors))
    finally:
        if not run.cancel.is_set():  # on Ctrl+C Santa stays stopped: the cleanup deletes it
            _restart_santa(run, restart_dashboard=restart_dashboard)
    return time.monotonic() - started


def _start_dashboard(run: _Run, *, interval: float) -> tuple[LiveDashboard | None, str | None]:
    """Start the live dashboard: keep ``live.html`` fresh on the disk and serve it from Santa's sandbox.

    Best effort: if anything fails the job carries on without a dashboard.
    """
    live = LiveDashboard(run.disk, run.job_id, interval=interval)
    try:
        live.start()
        _start_dashboard_server(run)
        return live, dashboard_url(expose_port_url(run.santa, DASHBOARD_PORT))
    except BaseException as exc:
        live.stop()  # the writer thread already runs: stop it on Ctrl+C / SIGTERM too
        if not isinstance(exc, Exception):
            raise
        run.console.print(
            Text(
                f"live dashboard unavailable ({type(exc).__name__}: {redact_secrets(str(exc))[:200]}); "
                "the job continues without it",
                style=WARN_STYLE,
            ),
            soft_wrap=True,
        )
        return None, None


def _git_commits(sandbox: Any, rev_range: str) -> list[str]:
    res = exec_with_retry(sandbox, f"git log --format='%h %s' {rev_range}", cwd=WORK, timeout_seconds=60)
    # One commit per "\n": a subject may hold \r, \x0b or \u2028, and splitlines() would turn its tail into a fake
    # "<sha> <subject>" entry, whose leading SHA receipts then count as a recorded commit.
    return [line.strip() for line in res.stdout.split("\n") if line.strip()] if res.exit_code == 0 else []


def _team_lines(plan: WorkshopPlan, me: str) -> str:
    """One line per elf for the elf prompt: role, owned files, what it hands over and whose code it runs."""
    by_id = {task.id: task.agent for task in plan.tasks}
    lines = []
    for o in plan.tasks:
        line = f"- {o.agent}{' (you)' if o.agent == me else ''}: {o.title}. Owns {', '.join(o.owns)}."
        if o.provides.strip():
            line += f" Hands over: {o.provides.strip().rstrip('.')}."
        dep_agents = list(dict.fromkeys(by_id[dep] for dep in o.depends_on if dep in by_id))
        if dep_agents:
            line += f" Runs code from: {', '.join(dep_agents)}."
        lines.append(line)
    return "\n".join(lines)


def _ownership_lines(plan: WorkshopPlan) -> str:
    """Who owns what, for Santa's repair prompt (so it @mentions the real owner of a file it fixed)."""
    return "\n".join(f"- {t.agent}: {', '.join(t.owns)}" for t in plan.tasks) + "\n- santa: CONTRACT.md"


def _team_roster(plan: WorkshopPlan) -> list[str]:
    """Every agent name a bridge may @mention in this job."""
    return [*dict.fromkeys(t.agent for t in plan.tasks), "santa"]


_MANIFEST_READ_SCRIPT = """
import json, os
out = {}
for name in json.loads(os.environ["ELVES_MANIFESTS"]):
    if os.path.isfile(name):
        try:
            with open(name, "r", encoding="utf-8", errors="replace") as fh:
                out[name] = fh.read(65536)
        except OSError:
            pass
print(json.dumps(out))
"""


def _clone_and_inspect_repo(
    sandbox: Any,
    repo: str,
    repo_url: str,
    *,
    max_mb: int = MAX_REPO_SIZE_MB,
    depth: int = SHALLOW_CLONE_DEPTH,
) -> tuple[str, str, dict[str, Any]]:
    """Bare-clone ``repo_url`` (shallow first), enforce size limit, checkout WORK, and profile the repo.

    A URL with credentials is cloned in full: this clone, before any agent code runs in the sandbox, is then the only
    time the token enters one. A shallow clone would need it again to complete the history for the git bundle
    (``_complete_repo_history``), after the elves' code ran in Santa's sandbox.
    """
    shallow = False
    if redact_url_userinfo(repo_url) == repo_url:
        shallow_cmd = (
            f"git clone -q --bare --depth {depth} --no-single-branch -- "
            f"{shlex.quote(repo_url)} {shlex.quote(repo)}"
        )
        res = exec_with_retry(sandbox, shallow_cmd, timeout_seconds=300, rerun_safe=False)  # twice: "already exists"
        shallow = res.exit_code == 0
    if not shallow:
        _sh(
            sandbox,
            f"git clone -q --bare -- {shlex.quote(repo_url)} {shlex.quote(repo)}",
            timeout=300,
            what="clone --repo" if redact_url_userinfo(repo_url) == repo_url else (
                "clone --repo (a URL with credentials is cloned with its full history, within 300 s)"
            ),
            rerun_safe=False,
        )
        shallow = False

    scrubbed_url = redact_url_userinfo(repo_url)
    if scrubbed_url != repo_url:
        _sh(
            sandbox,
            f"git --git-dir={shlex.quote(repo)} remote set-url origin {shlex.quote(scrubbed_url)}",
            what="scrub --repo URL",
        )

    size_kb = 0
    du_res = exec_with_retry(sandbox, f"du -sk {shlex.quote(repo)}", timeout_seconds=60)
    if du_res.exit_code == 0:
        first_tok = (du_res.stdout or "").split()[:1]
        if first_tok and first_tok[0].isdigit():
            size_kb = int(first_tok[0])
            if size_kb > max_mb * 1024:
                full = "; a URL with credentials is cloned with its full history" if scrubbed_url != repo_url else ""
                raise OrchestratorError(
                    f"Repository exceeds the {max_mb} MB limit ({size_kb // 1024} MB cloned{full})."
                )

    sym = exec_with_retry(sandbox, f"git --git-dir={shlex.quote(repo)} symbolic-ref --short HEAD", timeout_seconds=30)
    head = sym.stdout.strip() if sym.exit_code == 0 else ""
    # HEAD may be detached, or name a branch that does not exist (a server where only other branches were pushed:
    # its clone checks out nothing). Build on HEAD's branch only if it exists, else on main, master or the first
    # branch. The format is quoted: an unquoted `%(...)` is a shell syntax error.
    refs = _sh(
        sandbox,
        f"git --git-dir={shlex.quote(repo)} for-each-ref {shlex.quote('--format=%(refname)')} refs/heads/",
        timeout=30,
        what="list --repo branches",
    )
    branches = [line.strip().removeprefix("refs/heads/") for line in refs.splitlines() if line.strip()]
    if head and head != "HEAD" and (head in branches or not branches):  # (an empty repository has no branches)
        main_branch = head
    elif "main" in branches:
        main_branch = "main"
    elif "master" in branches:
        main_branch = "master"
    elif branches:
        main_branch = branches[0]
    else:
        main_branch = "main"

    _sh(sandbox, f"git clone -q {shlex.quote(repo)} {WORK}", timeout=300, what="santa: clone", rerun_safe=False)
    if main_branch != head:  # the clone checked out HEAD (a detached commit, or nothing): build on the branch
        _sh(
            sandbox,
            f"git checkout -q {shlex.quote(main_branch)}",
            cwd=WORK,
            timeout=60,
            what=f"santa: check out --repo branch {main_branch}",
        )

    files_raw = _sh(sandbox, "git ls-files", cwd=WORK, what="list repo files").strip()
    files = [line for line in files_raw.splitlines() if line.strip()]
    manifests: dict[str, str] = {}
    try:
        m_res = exec_with_retry(
            sandbox,
            'python3 -c "$ELVES_SCRIPT"',
            cwd=WORK,
            env={"ELVES_SCRIPT": _MANIFEST_READ_SCRIPT, "ELVES_MANIFESTS": json.dumps(list(MANIFEST_CANDIDATES))},
            timeout_seconds=30,
        )
        if m_res.exit_code == 0 and m_res.stdout.strip().startswith("{"):
            parsed = json.loads(m_res.stdout.strip())
            if isinstance(parsed, dict):
                manifests = {str(k): str(v) for k, v in parsed.items()}
    except Exception:
        manifests = {}

    profile = detect_repo_profile(
        files,
        manifests=manifests,
        url=repo_url,
        default_branch=main_branch,
        shallow=shallow,
        size_kb=size_kb,
    )
    repo_tree = format_repo_context(profile, "\n".join(files[:200]))
    return main_branch, repo_tree, profile.to_dict()


def _safe_operator_notes(disk: Any, job_id: str) -> str:
    try:
        return format_operator_notes_for_santa(read_chat(disk, job_id))
    except Exception:
        return ""


def _call_plan_with_santa(
    task: str,
    repo_tree: str,
    elves_count: int | str,
    model: str,
    *,
    effort: str | None = None,
    on_attempt: Callable[[dict[str, Any]], None] | None = None,
    require_handoff: bool = False,
    require_package_json: bool | None = True,
    operator_notes: str = "",
) -> WorkshopPlan:
    """Call the current or a monkeypatched ``plan_with_santa`` safely."""
    kwargs: dict[str, Any] = {}
    try:
        parameters = inspect.signature(plan_with_santa).parameters.values()
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters)
        names = {p.name for p in parameters}
    except (TypeError, ValueError):
        has_var_kw, names = False, set()
    if has_var_kw or "effort" in names:
        kwargs["effort"] = effort
    if has_var_kw or "on_attempt" in names:
        kwargs["on_attempt"] = on_attempt
    if has_var_kw or "require_handoff" in names:
        kwargs["require_handoff"] = require_handoff
    if has_var_kw or "require_package_json" in names:
        kwargs["require_package_json"] = require_package_json
    if operator_notes and (has_var_kw or "operator_notes" in names):
        kwargs["operator_notes"] = operator_notes
    return plan_with_santa(task, repo_tree, elves_count, model, **kwargs)


def _call_heal_with_santa(*, operator_notes: str = "", **kwargs: Any) -> BrainRunResult:
    try:
        parameters = inspect.signature(heal_with_santa).parameters.values()
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters)
        names = {p.name for p in parameters}
    except (TypeError, ValueError):
        has_var_kw, names = False, set()
    if operator_notes and (has_var_kw or "operator_notes" in names):
        kwargs["operator_notes"] = operator_notes
    return heal_with_santa(**kwargs)


def _build_task_spec(
    run: _Run,
    plan: WorkshopPlan,
    task_spec: TaskSpec,
    job_task: str,
    *,
    slot: str,
    branch: str,
    brain_kind: str,
    attempt: int,
    mock: bool,
    brain_dir: str,
    brain_timeout: int,
    env_file: Path | None,
    previous_failure: str | None = None,
    wave_by_task_id: dict[str, WaveItem] | None = None,
    completed_task_ids: set[str] | None = None,
    discarded_branches: list[str] | None = None,
) -> tuple[BrainSpec, list[Path]]:
    """Build one wave-specific brain invocation and return its temporary cleanup paths.

    ``discarded_branches`` are the upstream tasks' earlier attempts that are not merged: the elf is told never to
    merge them (a READY for one may still be in the chat).
    """
    elves_bin = bridge_command() or str(Path(sys.executable).parent / "elves")
    box = run.elves[slot]
    peer_agents = []
    for other in plan.tasks:
        if other.agent != slot and other.agent not in peer_agents:
            peer_agents.append(other.agent)
    if mock:
        cmd = [
            sys.executable, "-m", "elves.mock_elf", "--job", run.job_id, "--agent", slot,
            "--sandbox", box.id, "--task-id", task_spec.id, "--cwd", WORK, "--peers", ",".join(peer_agents),
        ]
        if env_file:
            cmd += ["--env-file", str(env_file)]
        return (
            BrainSpec(
                agent=slot,
                command=cmd,
                cwd=brain_dir,
                timeout_seconds=brain_timeout,
                env=clean_claude_env(),
                brain_kind=brain_kind,
                stall_timeout_seconds=getattr(run.settings, "elves_stall_timeout_seconds", 300),
            ),
            [],
        )

    instructions = task_spec.instructions
    in_wave = wave_by_task_id or {}
    done_deps = completed_task_ids or set()
    by_id = {o.id: o for o in plan.tasks}
    merged_deps = [dep for dep in task_spec.depends_on if dep in done_deps]
    same_wave_deps = [
        in_wave[dep]
        for dep in task_spec.depends_on
        if dep in in_wave and in_wave[dep].slot != slot
    ]
    if merged_deps:
        instructions += "\n\nPrerequisite tasks already completed and merged into /work: " + ", ".join(merged_deps) + "."
    if same_wave_deps:
        instructions += (
            "\n\nUpstream teammates running in parallel in this wave (write your files against CONTRACT.md first, "
            "then merge their branch once their readiness @mention arrives): "
            + ", ".join(f"@{w.slot} (task {w.task.id}, branch `{w.branch}`)" for w in same_wave_deps)
            + "."
        )
    if discarded_branches:
        instructions += (
            "\n\nNever merge " + ", ".join(f"`{name}`" for name in discarded_branches) + ": those attempts of your "
            "upstream failed and are not merged, though a READY for them may still be in the chat. Santa does not "
            "merge a branch that holds their commits."
        )
    if attempt > 1:
        why = f" The previous attempt failed: {redact_secrets(previous_failure)[:300]}." if previous_failure else ""
        instructions = (
            f"This is retry attempt {attempt} for task {task_spec.id}.{why} Your checkout is a fresh branch from "
            "the current main, so none of that attempt's work is in it: read CONTRACT.md, check `git log` and "
            "`git status`, then do the whole task.\n\n" + instructions
        )
    peers = "\n".join(
        f"- {o.agent}: {o.title} (owns: {', '.join(o.owns)})" for o in plan.tasks if o.agent != slot
    ) or "none"
    upstream_notes: list[str] = []
    for dep in task_spec.depends_on:
        if dep in in_wave and in_wave[dep].slot != slot:
            w = in_wave[dep]
            note = f"{w.slot} (in this wave, branch {w.branch})"
        elif dep in by_id and by_id[dep].agent != slot:
            note = f"{by_id[dep].agent} (already merged into /work)"
        else:
            continue
        if note not in upstream_notes:
            upstream_notes.append(note)
    downstream_notes: list[str] = []
    for o in plan.tasks:
        if task_spec.id not in o.depends_on:
            continue
        if o.id in in_wave and in_wave[o.id].slot != slot:
            note = f"{in_wave[o.id].slot} (in this wave)"
        elif o.agent != slot:
            note = f"{o.agent} (later wave)"
        else:
            continue
        if note not in downstream_notes:
            downstream_notes.append(note)
    prompt = render_prompt(
        "elf_work.md",
        agent=slot,
        branch=branch,
        task_title=task_spec.title,
        task_instructions=instructions,
        job_task=job_task,
        contract=plan.contract,
        owned_files="\n".join(f"- {o}" for o in task_spec.owns),
        peers=peers,
        minutes=max(1, brain_timeout // 60),
        team=_team_lines(plan, slot),
        upstream=", ".join(upstream_notes) or "none",
        downstream=", ".join(downstream_notes) or "none",
        provides=task_spec.provides.strip() or "nothing (no teammate runs your code)",
    )
    adapter = _brain_adapter(brain_kind)
    model = getattr(run.settings, "elves_model", None) if brain_kind == "claude" else None
    invocation = adapter.prepare_invocation(
        prompt,
        workdir=Path(brain_dir),
        elves_bin=elves_bin,
        job_id=run.job_id,
        agent=slot,
        sandbox_id=box.id,
        sandbox_cwd=WORK,
        env_file=str(env_file.resolve()) if env_file else None,
        model=model,
        effort=getattr(run.settings, "elves_elf_effort", None),
        team=_team_roster(plan),
    )
    return (
        BrainSpec(
            agent=slot,
            command=invocation.command,
            cwd=invocation.cwd,
            timeout_seconds=brain_timeout,
            env=invocation.env,
            retry_on_zero_tools=(brain_kind == "claude"),
            brain_kind=brain_kind,
            stall_timeout_seconds=getattr(run.settings, "elves_stall_timeout_seconds", 300),
            parse_event=adapter.parse_event,
            detect_rate_limit=adapter.detect_rate_limit,
        ),
        list(invocation.cleanup_paths),
    )


def _owns_for_task(plan: WorkshopPlan, agent: str, branch_name: str, task_id: str) -> list[str]:
    if branch_name != agent:
        for task in plan.tasks:
            if task.id == task_id:
                return list(task.owns)
    owns: list[str] = []
    for task in plan.tasks:
        if task.agent == agent:
            for path in task.owns:
                if path not in owns:
                    owns.append(path)
    return owns


def _record_ownership_check(
    run: _Run,
    result: RunResult,
    plan: WorkshopPlan,
    main_branch: str,
    agent: str,
    branch_name: str,
    task_id: str,
    checked_branches: set[str],
) -> None:
    """Compare files touched on ``branch_name`` against planned ``owns`` before it merges."""
    if branch_name in checked_branches:
        return
    checked_branches.add(branch_name)
    branch_ref = f"origin/{branch_name}"
    diff_res = exec_with_retry(
        run.santa,
        f"git diff --name-only $(git merge-base HEAD {shlex.quote(branch_ref)} "
        f"|| echo {shlex.quote('origin/' + main_branch)})..{shlex.quote(branch_ref)}",
        cwd=WORK,
        timeout_seconds=60,
    )
    touched = diff_res.stdout.splitlines() if diff_res.exit_code == 0 else []
    check = evaluate_ownership(agent, branch_name, touched, _owns_for_task(plan, agent, branch_name, task_id))
    result.ownership_checks.append(check)
    if not check["clean"]:
        try:
            post_chat(
                run.disk,
                run.job_id,
                "santa",
                f"Ownership check: @{agent} ({branch_name}) touched outside owns: "
                + ", ".join(check["violations"][:8]),
            )
        except Exception:
            pass


def _merge_intermediate_branches(
    run: _Run,
    result: RunResult,
    main_branch: str,
    branches: list[tuple[str, str, str]],
    already_merged: set[str],
    *,
    plan: WorkshopPlan | None = None,
) -> str:
    """Merge every branch this wave completed (a pending task depends on at least one), then push main."""
    merged_any = False
    checked_branches = {
        str(item.get("branch") or "")
        for item in result.ownership_checks
        if isinstance(item, dict) and item.get("branch")
    }
    ordered_branches = sort_topologically(plan.tasks, branches, lambda item: item[2]) if plan is not None else branches
    for slot, branch, task_id in ordered_branches:
        if branch in already_merged:
            continue
        branch_ref = f"origin/{branch}"
        if not _remote_branch_exists(run.santa, branch):
            raise OrchestratorError(f"{slot} did not push {branch_ref}; nothing to merge")
        if plan is not None:
            _record_ownership_check(run, result, plan, main_branch, slot, branch, task_id, checked_branches)
        commits = _git_commits(
            run.santa,
            f"--no-merges --author={shlex.quote(slot + '@elves.local')} HEAD..{shlex.quote(branch_ref)}",
        )
        if commits:
            existing = result.commits_by_agent.setdefault(slot, [])
            for commit in commits:
                if commit not in existing:
                    existing.append(commit)
        message = f"Merge {branch} ({task_id})"
        merged = exec_with_retry(
            run.santa,
            f"git merge --no-ff -q -m {shlex.quote(message)} {shlex.quote(branch_ref)}",
            cwd=WORK,
            timeout_seconds=120,
        )
        if merged.exit_code != 0:
            exec_with_retry(run.santa, "git merge --abort", cwd=WORK, timeout_seconds=60)
            detail = (merged.stdout + merged.stderr)[-800:]
            raise OrchestratorError(f"merge of {branch} failed before a dependent wave: {detail}")
        clean = exec_with_retry(run.santa, 'test -z "$(git status --porcelain)"', cwd=WORK, timeout_seconds=60)
        ancestor = exec_with_retry(
            run.santa, f"git merge-base --is-ancestor {shlex.quote(branch_ref)} HEAD", cwd=WORK, timeout_seconds=60
        )
        if clean.exit_code != 0 or ancestor.exit_code != 0:
            raise OrchestratorError(f"merge of {branch} did not leave a clean ancestry-verified main branch")
        merge_commits = _git_commits(run.santa, "--committer=santa HEAD~1..HEAD")
        if merge_commits:
            santa_commits = result.commits_by_agent.setdefault("santa", [])
            for commit in merge_commits:
                if commit not in santa_commits:
                    santa_commits.append(commit)
        already_merged.add(branch)
        merged_any = True
    if not merged_any:
        return ""
    _sh(run.santa, f"git push -q origin {shlex.quote(main_branch)}", cwd=WORK, what="santa: push merged wave")
    head = exec_with_retry(run.santa, "git rev-parse HEAD", cwd=WORK, timeout_seconds=30)
    sha = head.stdout.strip()
    return sha if head.exit_code == 0 and re.fullmatch(r"[0-9a-f]{7,40}", sha) else ""


def _publish_wave(run: _Run, meta: JobMetadata, queue: TaskQueue, wave: int) -> dict[str, Any]:
    """Record scheduler progress in meta.json (``elves watch`` draws the DAG from it). Best effort."""
    summary = queue.summary()
    meta.wave = wave
    meta.task_states = {
        task_id: state
        for state in ("pending", "running", "completed", "failed", "blocked")
        for task_id in summary[f"{state}_tasks"]
    }
    meta.sandboxes = run.usage_list()
    try:
        write_job_meta(run.disk, meta)
    except Exception:
        pass
    return summary


def _run_wave_reviews(
    run: _Run,
    plan: WorkshopPlan,
    result: RunResult,
    job_task: str,
    wave_completed: list[tuple[str, str, str]],
    task_by_id: dict[str, TaskSpec],
    *,
    agent_brains: dict[str, str],
    available_brains: list[str],
    brain_dir: str,
    brain_timeout: int,
    env_file: Path | None,
    review_timeout: int = DEFAULT_REVIEW_TIMEOUT_SECONDS,
    review_runner: Any = None,
    revision_runner: Any = None,
) -> None:
    """Run opt-in cross-brain read-only branch reviews after a wave completes (best-effort, single revision max)."""
    elves_bin = bridge_command() or str(Path(sys.executable).parent / "elves")
    roster = _team_roster(plan)
    env_path_str = str(env_file.resolve()) if env_file else None
    stall_timeout = getattr(run.settings, "elves_stall_timeout_seconds", 300)

    def keep_cancelled_revision(entry: dict[str, Any], started: float) -> None:
        """Ctrl+C in the revision round: the review itself finished, so its verdict and findings stay recorded."""
        entry.update(revised=False, revision_cancelled=True, duration_s=round(time.monotonic() - started, 1))
        result.reviews.append(entry)

    def origin_head(branch: str) -> str:
        """Santa's ``origin/<branch>``: what its merge will take ("" if unknown)."""
        ref = shlex.quote(f"refs/remotes/origin/{branch}")
        try:
            res = exec_with_retry(run.santa, f"git rev-parse --verify --quiet {ref}", cwd=WORK, timeout_seconds=60)
        except Exception:
            return ""
        return res.stdout.strip() if res.exit_code == 0 else ""

    # The reviews (and any revision) run after the wave, one branch at a time, on the authors' sandboxes, but the
    # TTLs raised before the wave covered only its brains: keep every elf sandbox and Santa alive for the whole
    # review phase (per branch: the review, one revision brain and Santa's wait for its push). _extend_wave_ttls
    # budgets two runs of its brain timeout per batch, so it gets half the phase.
    per_branch_s = max(0, review_timeout) + max(0, brain_timeout) + REVIEW_FETCH_TIMEOUT_S
    review_phase_s = len(wave_completed) * per_branch_s
    _extend_wave_ttls(run, list(run.elves), 1, (review_phase_s + 1) // 2)

    for slot, branch, task_id in wave_completed:
        if run.cancel.is_set():
            raise KeyboardInterrupt()
        task_spec = task_by_id[task_id]
        author_brain = agent_brains.get(slot, "claude")
        reviewer_agent, reviewer_brain = pick_reviewer(slot, author_brain, agent_brains, available_brains)
        started = time.monotonic()
        entry: dict[str, Any] = {
            "agent": slot,
            "author_brain": author_brain,
            "branch": branch,
            "task_id": task_id,
            "reviewer": reviewer_agent,
            "reviewer_brain": reviewer_brain,
            "verdict": "skipped",
            "findings": [],
            "revised": False,
            "duration_s": 0.0,
        }
        try:
            if review_runner is not None:
                raw = review_runner(
                    slot=slot,
                    branch=branch,
                    task=task_spec,
                    author_brain=author_brain,
                    reviewer=reviewer_agent,
                    reviewer_brain=reviewer_brain,
                    sandbox=run.elves[slot],
                    disk=run.disk,
                    cancel=run.cancel,
                )
                if run.cancel.is_set():
                    raise KeyboardInterrupt()
                if isinstance(raw, ReviewResult):
                    review_res = raw
                elif isinstance(raw, BrainRunResult):
                    if raw.cancelled:
                        raise KeyboardInterrupt()
                    if not raw.ok:
                        raise RuntimeError(raw.error or f"reviewer exited with code {raw.exit_code}")
                    review_res = parse_review_output(raw.output)
                else:
                    review_res = parse_review_output(str(raw))
            else:
                adapter = _brain_adapter(reviewer_brain)
                prompt = render_prompt(
                    "elf_review.md",
                    agent=reviewer_agent,
                    author=slot,
                    branch=branch,
                    task_title=task_spec.title,
                    job_task=job_task,
                    contract=plan.contract,
                    owned_files="\n".join(f"- {o}" for o in task_spec.owns) or "- (none)",
                )
                model = getattr(run.settings, "elves_model", None) if reviewer_brain == "claude" else None
                invocation = adapter.prepare_invocation(
                    prompt,
                    workdir=Path(brain_dir),
                    elves_bin=elves_bin,
                    job_id=run.job_id,
                    agent=reviewer_agent,
                    sandbox_id=run.elves[slot].id,
                    sandbox_cwd=WORK,
                    env_file=env_path_str,
                    model=model,
                    effort=getattr(run.settings, "elves_elf_effort", None),
                    team=roster,
                    read_only=True,
                )
                spec = BrainSpec(
                    agent=reviewer_agent,
                    command=invocation.command,
                    cwd=invocation.cwd,
                    timeout_seconds=review_timeout,
                    env=invocation.env,
                    retry_on_zero_tools=False,
                    brain_kind=reviewer_brain,
                    stall_timeout_seconds=stall_timeout,
                    parse_event=adapter.parse_event,
                    detect_rate_limit=adapter.detect_rate_limit,
                )
                try:
                    brain_res = run_brain(spec, run.disk, run.job_id, run.cancel)
                finally:
                    _cleanup_invocation_paths(list(invocation.cleanup_paths))
                if brain_res.cancelled or run.cancel.is_set():
                    raise KeyboardInterrupt()
                if not brain_res.ok:
                    raise RuntimeError(brain_res.error or f"reviewer exited with code {brain_res.exit_code}")
                if brain_res.tool_calls == 0:  # it read nothing, so its verdict reviews nothing
                    raise RuntimeError(
                        "reviewer finished without calling any Elves tool (did the read-only MCP bridge start?)"
                    )
                review_res = parse_review_output(brain_res.output)
        except KeyboardInterrupt:
            raise
        except (ReviewParseError, Exception) as exc:
            if run.cancel.is_set():
                raise KeyboardInterrupt() from None
            reason = redact_secrets(str(exc))[:200] or type(exc).__name__
            entry["duration_s"] = round(time.monotonic() - started, 1)
            entry["skipped_reason"] = reason
            result.reviews.append(entry)
            print_warning(run.console, f"Review skipped for {branch} ({reviewer_brain}): {reason}")
            try:
                post_chat(run.disk, run.job_id, "santa", f"Review skipped for {branch} ({reviewer_brain}): {reason}")
            except Exception:
                pass
            continue

        entry["verdict"] = review_res.verdict
        entry["findings"] = [f.to_dict() for f in review_res.findings]
        if review_res.verdict == "approve":
            entry["duration_s"] = round(time.monotonic() - started, 1)
            result.reviews.append(entry)
            print_detail(run.console, f"review ({reviewer_brain}): approved {branch}", style=OK_STYLE)
            try:  # best effort: the review is recorded already
                post_chat(run.disk, run.job_id, "santa", f"Review ({reviewer_brain}) approved {branch}.")
            except Exception:
                pass
            continue

        top_notes = "; ".join(f.summary for f in review_res.findings[:3]) or "requested changes"
        failure: Exception | None = None
        try:  # from here on a Ctrl+C keeps the finished review (keep_cancelled_revision)
            try:  # best effort, like the post below: a console error must not cost the revision
                print_detail(run.console, f"review ({reviewer_brain}): requested changes on {branch}", style=WARN_STYLE)
            except Exception:
                pass
            try:  # best effort: the revision brain gets the findings in its prompt
                post_chat(
                    run.disk,
                    run.job_id,
                    "santa",
                    f"@{slot} review ({reviewer_brain}) requested changes on {branch}: "
                    f"{redact_secrets(top_notes)[:220]}",
                )
            except Exception:
                pass
            # Before the revision: what Santa's merge would take, and the branch as the author's own mount shows it.
            # The author's before and after tell what the revision pushed, even when Santa's view of it lags behind.
            head_before = origin_head(branch)
            author_before = _pushed_head(run, branch, run.elves[slot])
            if revision_runner is not None:
                rev_res = revision_runner(
                    slot=slot,
                    branch=branch,
                    task=task_spec,
                    findings=review_res.findings,
                    sandbox=run.elves[slot],
                    disk=run.disk,
                    cancel=run.cancel,
                )
                if run.cancel.is_set():
                    raise KeyboardInterrupt()
                rev_ok = not isinstance(rev_res, BrainRunResult) or (rev_res.ok and not rev_res.cancelled)
                rev_error = rev_res.error if isinstance(rev_res, BrainRunResult) else None
                if isinstance(rev_res, BrainRunResult) and rev_res.cancelled:
                    raise KeyboardInterrupt()
            else:
                author_adapter = _brain_adapter(author_brain)
                rev_prompt = format_review_findings_prompt(
                    branch, reviewer_agent, reviewer_brain, review_res.findings, task_spec.owns
                )
                author_model = getattr(run.settings, "elves_model", None) if author_brain == "claude" else None
                rev_inv = author_adapter.prepare_invocation(
                    rev_prompt,
                    workdir=Path(brain_dir),
                    elves_bin=elves_bin,
                    job_id=run.job_id,
                    agent=slot,
                    sandbox_id=run.elves[slot].id,
                    sandbox_cwd=WORK,
                    env_file=env_path_str,
                    model=author_model,
                    effort=getattr(run.settings, "elves_elf_effort", None),
                    team=roster,
                    read_only=False,
                )
                rev_spec = BrainSpec(
                    agent=slot,
                    command=rev_inv.command,
                    cwd=rev_inv.cwd,
                    timeout_seconds=brain_timeout,
                    env=rev_inv.env,
                    retry_on_zero_tools=(author_brain == "claude"),
                    brain_kind=author_brain,
                    stall_timeout_seconds=stall_timeout,
                    parse_event=author_adapter.parse_event,
                    detect_rate_limit=author_adapter.detect_rate_limit,
                )
                try:
                    rev_brain = run_brain(rev_spec, run.disk, run.job_id, run.cancel)
                finally:
                    _cleanup_invocation_paths(list(rev_inv.cleanup_paths))
                if rev_brain.cancelled or run.cancel.is_set():
                    raise KeyboardInterrupt()
                rev_ok = rev_brain.ok
                rev_error = rev_brain.error
            if not rev_ok:
                raise RuntimeError(rev_error or "the revision brain failed")
            author_after = _pushed_head(run, branch, run.elves[slot])
            pushed = bool(author_before) and bool(author_after) and author_after != author_before
            # A push from the author's sandbox can show on Santa's mount a moment later (see _fetch_until_pushed_cmd):
            # after a push, fetch until Santa sees the pushed commit.
            if pushed:
                fetch, fetch_timeout = _fetch_until_ref_cmd(branch, author_after), REVIEW_FETCH_TIMEOUT_S
            else:
                fetch, fetch_timeout = f"git fetch -q origin {shlex.quote(branch)}", 60
            seen = False
            try:
                _sh(run.santa, fetch, cwd=WORK, timeout=fetch_timeout, what="review fetch")
                seen = pushed  # _fetch_until_ref_cmd exits 0 only once Santa's origin/<branch> is the pushed commit
            except Exception:
                pass
            head_after = origin_head(branch)
            if pushed:
                entry["revised"] = seen or head_after == author_after
                if not entry["revised"]:
                    shows = f"still shows {head_after[:7]}" if head_after else "could not be read"
                    entry["revision_reason"] = (
                        f"the revision pushed {author_after[:7]}, but Santa's origin/{branch} {shows} after the wait "
                        "(the merge may still take it)"
                    )
            elif author_before and author_after:
                entry["revised"] = False
                entry["revision_reason"] = f"the revision pushed no new commit to origin/{branch}"
            else:  # the author's view is unknown: Santa's own decides; unknown, or the author's known head, is none
                entry["revised"] = bool(head_before) and bool(head_after) and head_after not in (head_before, author_before)
                if not entry["revised"]:
                    entry["revision_reason"] = (
                        f"could not read {branch} in the shared repo from {slot}'s sandbox to check whether the revision "
                        "pushed"
                    )
        except KeyboardInterrupt:
            keep_cancelled_revision(entry, started)
            raise
        except Exception as exc:
            if run.cancel.is_set():
                keep_cancelled_revision(entry, started)
                raise KeyboardInterrupt() from None
            failure = exc  # redacted and said once the review is recorded: a Ctrl+C from here on keeps it
            entry["revision_reason"] = type(exc).__name__  # until then (nothing to redact in a type's name)
        entry["duration_s"] = round(time.monotonic() - started, 1)
        result.reviews.append(entry)
        if failure is not None:  # the warning invites a Ctrl+C, which keeps the recorded review
            revision_failed = redact_secrets(str(failure))[:200] or type(failure).__name__
            entry["revision_reason"] = revision_failed
            print_warning(run.console, f"Revision failed for {branch}: {revision_failed}")
            try:
                post_chat(
                    run.disk,
                    run.job_id,
                    "santa",
                    f"@{slot} your revision of {branch} failed: {revision_failed}. Santa merges the branch as it stands.",
                )
            except Exception:
                pass
        # The revision brain's own board_update drops the task from the row: show the finished task again. Best
        # effort, after the review is recorded, so neither a failed write nor a Ctrl+C here loses the review.
        try:
            _update_board(
                run.disk,
                run.job_id,
                slot,
                "done",
                f"{task_id} committed and pushed",
                task_id=task_id,
                title=task_spec.title,
                brain=author_brain,
            )
        except Exception:
            pass


def _execute_task_waves(
    run: _Run,
    plan: WorkshopPlan,
    result: RunResult,
    job_task: str,
    *,
    elves_count: int,
    agent_brains: dict[str, str],
    meta: JobMetadata,
    main_branch: str,
    mock: bool,
    brain_dir: str,
    brain_timeout: int,
    env_file: Path | None,
    contained_dir_checks: list[dict[str, Any]] | None = None,
    soft_cross_elf: bool = True,
    enable_review: bool = False,
    review_timeout: int = DEFAULT_REVIEW_TIMEOUT_SECONDS,
    review_runner: Any = None,
    revision_runner: Any = None,
) -> tuple[list[tuple[str, str, str]], set[str]]:
    """Run the validated task DAG in dependency waves over a fixed pool of elf sandboxes."""
    try:
        queue = TaskQueue(plan.tasks, soft_cross_elf=soft_cross_elf)
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from exc

    slots = [f"elf-{index}" for index in range(1, elves_count + 1)]
    available_brains = list(dict.fromkeys(agent_brains.values())) or ["claude"]
    simple_first_wave = len(plan.tasks) == elves_count and not any(task.depends_on for task in plan.tasks)
    completed: list[tuple[str, str, str]] = []
    premerged: set[str] = set()
    used_slots: set[str] = set()
    expected_main_sha = ""
    task_by_id = {task.id: task for task in plan.tasks}
    max_brains = getattr(run.settings, "elves_max_brains", 8)
    wave_num = 0

    while not queue.is_finished():
        wave = queue.assign_wave(slots, agent_brains, available_brains, legacy_branches=simple_first_wave)
        if not wave:
            raise OrchestratorError("task scheduler made no progress: pending tasks have incomplete dependencies")
        # Every slot, not only this wave's: one that sits this wave out may get a later task, retry or spill, and
        # Archil deletes a sandbox once its TTL is up.
        _extend_wave_ttls(run, slots, brain_batches(len(wave), max_brains), brain_timeout)

        assignments: list[dict[str, Any]] = []
        cleanup_paths: list[Path] = []
        contained_targets: list[dict[str, str]] = []
        specs: list[BrainSpec] = []
        wave_by_task_id = {item.task.id: item for item in wave}
        completed_task_ids = set(queue.completed)
        for item in wave:
            task_spec, slot, branch, brain_kind, attempt = (
                item.task, item.slot, item.branch, item.brain_kind, item.attempt
            )
            if item.failover_from is not None:
                agent_brains[slot] = brain_kind
                meta.team[slot] = brain_kind
                try:
                    write_job_meta(run.disk, meta)
                except Exception:
                    pass
                post_chat(
                    run.disk,
                    run.job_id,
                    "santa",
                    f"@{slot} switched from {item.failover_from} to {brain_kind} for {task_spec.id} "
                    f"(attempt {attempt}): {queue.failure_reasons[task_spec.id][-1]}",
                )
            _prepare_slot_for_branch(
                run,
                slot,
                branch,
                main_branch,
                already_used=slot in used_slots,
                expected_main_sha=expected_main_sha,
            )
            used_slots.add(slot)
            spec, cleanup = _build_task_spec(
                run,
                plan,
                task_spec,
                job_task,
                slot=slot,
                branch=branch,
                brain_kind=brain_kind,
                attempt=attempt,
                mock=mock,
                brain_dir=brain_dir,
                brain_timeout=brain_timeout,
                env_file=env_file,
                previous_failure=queue.failure_reasons[task_spec.id][-1] if attempt > 1 else None,
                wave_by_task_id=wave_by_task_id,
                completed_task_ids=completed_task_ids,
                discarded_branches=[
                    name
                    for name, owner in queue.branch_owners.items()
                    if owner in task_spec.depends_on
                    and name != queue.completed_branches.get(owner)
                    and not (owner in queue.running and queue.running[owner].branch == name)
                ],
            )
            cleanup_paths.extend(cleanup)
            specs.append(spec)
            if not mock and _brain_adapter(brain_kind).requires_allow_contained:
                contained_targets.append({"agent": slot, "brain": brain_kind, "cwd": spec.cwd})
            assignments.append(
                {"task": task_spec, "slot": slot, "branch": branch, "brain": brain_kind, "attempt": attempt}
            )

        if not assignments:
            raise OrchestratorError("task scheduler could not assign any ready task to an elf sandbox")
        wave_num += 1
        wave_started = time.monotonic()
        progress = _publish_wave(run, meta, queue, wave_num)
        print_detail(run.console, wave_started_text(wave_num, assignments, int(progress["pending"])))

        try:
            brain_results = _call_run_brains_parallel(specs, run.disk, run.job_id, run.cancel, max_brains)
        finally:
            try:
                _verify_contained_empty_dirs(run, contained_targets, contained_dir_checks)
            finally:
                _cleanup_invocation_paths(cleanup_paths)

        if any(brain.cancelled for brain in brain_results.values()):
            raise KeyboardInterrupt()

        ok_items = [item for item in assignments if (br := brain_results.get(item["slot"])) is not None and br.ok]
        ok_branches = [item["branch"] for item in ok_items]
        # What each elf pushed last, read on its own mount (which shows its push at once). Santa's mount can show the
        # final push a moment later than the READY handoff push before it: merging then would drop the final commit.
        last_pushes = {item["branch"]: _pushed_head(run, item["branch"], run.elves[item["slot"]]) for item in ok_items}
        _sh(
            run.santa,
            _fetch_until_pushed_cmd(ok_branches, heads=last_pushes) if ok_branches else "git fetch -q --prune origin",
            cwd=WORK,
            timeout=150,
            what="santa: fetch elf branches",
        )
        wave_completed: list[tuple[str, str, str]] = []
        wave_retried: list[str] = []
        wave_blocked: list[str] = []
        final_failures: list[str] = []
        outcomes: list[tuple[dict[str, Any], str | None]] = []
        for item in assignments:
            task_spec = item["task"]
            slot = item["slot"]
            branch = item["branch"]
            brain_kind = item["brain"]
            brain = brain_results.get(slot) or BrainRunResult(agent=slot, exit_code=-1, error="brain result missing")

            failure_reason = None
            if not brain.ok:
                failure_reason = brain.error or (
                    "stalled" if brain.stalled else "rate limited" if brain.rate_limited else f"exit code {brain.exit_code}"
                )
            elif (seen := _remote_branch_head(run.santa, branch)) is None:
                failure_reason = f"{slot} did not push origin/{branch}; nothing to merge"
            elif (last := last_pushes.get(branch)) and seen and seen != last and not _holds_commit(run.santa, seen, last):
                failure_reason = (
                    f"{slot}'s last push to {branch} ({last[:7]}) never reached Santa: after the wait Santa's "
                    f"origin/{branch} still shows {seen[:7]}, and merging that would drop the last push"
                )
            _record_brain_result(
                result,
                slot,
                brain,
                brain_kind,
                task_id=task_spec.id,
                attempt=item["attempt"],
                branch=branch,
                failure=failure_reason,
            )
            outcomes.append((item, failure_reason))

        # A wave lists tasks in topological order, so each upstream's outcome is settled before its dependents' are:
        # a final failure has already blocked them, and a retried or set-aside attempt is known to be discarded.
        wave_branch = {item["task"].id: item["branch"] for item in assignments}
        held_by_task: dict[str, list[str]] | None = None
        # Failures settle first (a stable sort keeps each group in topological order): a teammate that is not an
        # upstream may have merged one (devin10-fuzz-say's soft-handoff harness, seed 9: t0 merged a same-wave
        # attempt that failed after it). The successes are then judged together (_settle_held_attempts).
        for item, failure_reason in sorted(outcomes, key=lambda pair: pair[1] is None):
            task_spec = item["task"]
            slot = item["slot"]
            branch = item["branch"]
            brain_kind = item["brain"]
            if task_spec.id not in queue.running:
                if task_spec.id in queue.blocked:
                    wave_blocked.append(task_spec.id)
                    if failure_reason is None:  # its brain exited cleanly, but Santa does not merge a blocked task
                        _record_attempt_not_merged(
                            result, slot, branch, f"not merged: {task_spec.id} is {queue.blocked[task_spec.id]}"
                        )
                    _update_board(
                        run.disk,
                        run.job_id,
                        slot,
                        "blocked",
                        queue.blocked[task_spec.id],
                        task_id=task_spec.id,
                        title=task_spec.title,
                        brain=brain_kind,
                    )
                continue

            if failure_reason is None:
                # Soft handoffs let a task merge a teammate's branch before that attempt is known to succeed. Santa
                # never merges a branch that holds commits of another task's attempt that is not merged (it failed,
                # or was set aside here). One merged in this wave, after its READY, is nobody's mistake: the task
                # runs again on top of the upstream's retry, without using up its own retry. A branch discarded in
                # an earlier wave should never have been merged, so holding one fails this attempt.
                if held_by_task is None:  # the wave's failures have all settled: judge its successes together
                    held_by_task = _settle_held_attempts(
                        run.santa,
                        queue,
                        [other for other, reason in outcomes if reason is None and other["task"].id in queue.running],
                        main_branch,
                    )
                held = held_by_task.get(task_spec.id, [])
                owners = list(dict.fromkeys(queue.branch_owners[name] for name in held))
                if held and all(wave_branch.get(queue.branch_owners[name]) == name for name in held) and (
                    queue.reruns[task_spec.id] < MAX_FREE_RERUNS
                ):
                    wave_retried.append(task_spec.id)
                    queue.requeue(
                        task_spec.id,
                        f"its branch {branch} held commits of {', '.join(held)} ({', '.join(owners)} in the same "
                        "wave, not merged), so Santa did not merge it",
                    )
                    _record_attempt_not_merged(
                        result,
                        slot,
                        branch,
                        f"not merged: {branch} holds commits of {', '.join(held)}, which will not be merged; "
                        f"{task_spec.id} runs again on top of {', '.join(owners)}",
                    )
                    post_chat(
                        run.disk,
                        run.job_id,
                        "santa",
                        f"@{slot} I am not merging {task_spec.id} yet: {branch} holds commits of {', '.join(held)}, "
                        f"which will not be merged. It runs again on top of {', '.join(owners)}.",
                    )
                    _update_board(
                        run.disk,
                        run.job_id,
                        slot,
                        "queued",
                        f"re-running {task_spec.id} after {', '.join(owners)}",
                        task_id=task_spec.id,
                        title=task_spec.title,
                        brain=brain_kind,
                    )
                    continue
                if held:
                    failure_reason = (
                        f"{branch} holds commits of {', '.join(held)}, which will not be merged "
                        f"({', '.join(owners)}): Santa never merges those"
                    )
                    _record_attempt_not_merged(result, slot, branch, failure_reason)

            if failure_reason is None:
                queue.mark_done(task_spec.id)
                completed.append((slot, branch, task_spec.id))
                wave_completed.append((slot, branch, task_spec.id))
                _update_board(
                    run.disk,
                    run.job_id,
                    slot,
                    "done",
                    f"{task_spec.id} committed and pushed",
                    task_id=task_spec.id,
                    title=task_spec.title,
                    brain=brain_kind,
                )
                continue

            requeued = queue.mark_failed(task_spec.id, failure_reason, retryable=True, max_attempts=2)
            if requeued:
                wave_retried.append(task_spec.id)
                # The retry's slot and brain are chosen when the next wave is assigned (assign_wave), which
                # never reuses a brain kind that already failed this task while another kind is enabled.
                next_brain = queue.pick_failover_brain(task_spec.id, available_brains) or brain_kind
                post_chat(
                    run.disk,
                    run.job_id,
                    "santa",
                    f"@{slot} failed {task_spec.id} on {brain_kind}: {failure_reason}. Retrying it with {next_brain}.",
                )
                _update_board(
                    run.disk,
                    run.job_id,
                    slot,
                    "queued",
                    f"retrying {task_spec.id} with {next_brain}",
                    task_id=task_spec.id,
                    title=task_spec.title,
                    brain=next_brain,
                )
            else:
                final_failures.append(f"{slot} ({task_spec.id}): {failure_reason}")
                _update_board(
                    run.disk,
                    run.job_id,
                    slot,
                    "failed",
                    failure_reason,
                    task_id=task_spec.id,
                    title=task_spec.title,
                    brain=brain_kind,
                )

        progress = _publish_wave(run, meta, queue, wave_num)
        print_detail(
            run.console,
            wave_finished_text(
                wave_num,
                time.monotonic() - wave_started,
                pushed=len(wave_completed),
                retrying=len(wave_retried),
                failed=len(final_failures),
                blocked=len(wave_blocked),
                done=int(progress["completed"]),
                total=int(progress["total"]),
            ),
        )
        if final_failures:
            # Continue no further (and merge nothing more: the run fails, so a merge would only waste time
            # and could hide this error behind a merge error). Dependents are already blocked by the queue.
            raise OrchestratorError("elves failed: " + "; ".join(final_failures))
        if enable_review and wave_completed and mock:
            # Mock elves write canned files: there is no brain to review, and a reviewer would be a real CLI.
            print_warning(run.console, "--review is ignored with --mock: no reviewer brain runs in a mock run.")
            enable_review = False
        if enable_review and wave_completed:
            _run_wave_reviews(
                run,
                plan,
                result,
                job_task,
                wave_completed,
                task_by_id,
                agent_brains=agent_brains,
                available_brains=available_brains,
                brain_dir=brain_dir,
                brain_timeout=brain_timeout,
                env_file=env_file,
                review_timeout=review_timeout,
                review_runner=review_runner,
                revision_runner=revision_runner,
            )
        completed_ids = {task_id for _, _, task_id in wave_completed}
        feeds_pending = any(
            dependency in completed_ids
            for task_id in queue.pending
            for dependency in task_by_id[task_id].depends_on
        )
        if wave_completed and queue.pending and feeds_pending:
            pushed_sha = _merge_intermediate_branches(run, result, main_branch, wave_completed, premerged, plan=plan)
            if pushed_sha:
                expected_main_sha = pushed_sha

    if queue.failed or queue.blocked:
        details = [f"{task_id}: {reason}" for task_id, reason in sorted(queue.failed.items())]
        details.extend(f"{task_id}: {reason}" for task_id, reason in sorted(queue.blocked.items()))
        raise OrchestratorError("elves failed: " + "; ".join(details))
    return completed, premerged


def _fetch_until_ref_cmd(branch: str, sha: str, tries: int = 30, delay: int = 2) -> str:
    """Fetch ``branch`` until Santa's ``origin/<branch>`` is ``sha``, a commit another sandbox has pushed: like
    _fetch_until_pushed_cmd, for one branch and one commit. Exits 1 if it never shows."""
    ref = shlex.quote(f"refs/remotes/origin/{branch}")
    return (
        f"for i in $(seq 1 {tries}); do "
        f"git fetch -q origin {shlex.quote(branch)}; "
        f'[ "$(git rev-parse --verify --quiet {ref})" = {shlex.quote(sha)} ] && exit 0; '
        f"sleep {delay}; done; exit 1"
    )


def _fetch_until_pushed_cmd(
    agents: list[str], tries: int = 30, delay: int = 2, heads: dict[str, str] | None = None
) -> str:
    """Fetch until every elf branch is visible to Santa (pushes land on the shared disk from other sandboxes) and, for
    a branch with a commit in ``heads`` (what its elf pushed last), holds that commit: a push can show on Santa's
    mount a moment after the elf's own (see _fetch_until_ref_cmd), while an earlier push of the branch already shows.

    Exits with the last fetch's status, so a broken remote still fails; a branch that never shows up, or never shows
    its last push, is reported by the per-branch check that follows.
    """
    heads = heads or {}
    refs = " ".join(shlex.quote(f"refs/remotes/origin/{agent}") for agent in agents if not heads.get(agent))
    shown = f'for r in {refs}; do git show-ref --verify --quiet "$r" >/dev/null || missing=1; done; ' if refs else ""
    held = "".join(
        f"git merge-base --is-ancestor {shlex.quote(heads[agent])} {shlex.quote(f'refs/remotes/origin/{agent}')} "
        ">/dev/null 2>&1 || missing=1; "
        for agent in agents
        if heads.get(agent)
    )
    return (
        f"for i in $(seq 1 {tries}); do "
        "if git fetch -q --prune origin; then missing=0; "
        f"{shown}{held}"
        '[ "$missing" = 0 ] && exit 0; fi; '
        f"sleep {delay}; done; git fetch -q --prune origin"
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


# Archil stops an install or test command still running at its timeout_seconds (300 s in the loops below): the
# result's status is "timed_out" and its exit code may be None, so its output can end in passing tests.
_TIMED_OUT_NOTE = (
    "The command was stopped after 300 s because it had not exited, even if its output looks like a success: "
    "something it starts (a server, timer or watcher) probably keeps it running. Make it finish on its own."
)


def _integration_failure(install: Any, tested: Any) -> str:
    """Name the integration step that failed: "install failed", "tests failed" or "<step> timed out (...)"."""
    step, res = ("install", install) if install.exit_code != 0 else ("tests", tested)
    if getattr(res, "status", None) == "timed_out":
        return f"{step} timed out (still running after 300 s)"
    return f"{step} failed"


def _record_test_run(result: RunResult, install: Any, tested: Any) -> None:
    """Record one install-and-test run of Santa's tree as the job's test result (``tested`` is ``install`` when the
    install failed). The counts describe this run only: an unparseable rerun must not keep a failing run's numbers."""
    result.tests_passed = install.exit_code == 0 and tested.exit_code == 0
    result.test_output = redact_secrets((tested.stdout or "") + (tested.stderr or ""))[-3000:]
    result.test_counts = parse_test_counts((tested.stdout or "") + "\n" + (tested.stderr or ""))


# Step 4 of santa_integrate.md, run once more by the orchestrator: what the install and tests passed on is what ships.
_COMMIT_TESTED_TREE = 'git add -A && (git diff --cached --quiet || git commit -qm "fix: commit the repair Santa tested")'


def _ship_tested_tree(santa: Any, merged_branches: list[str]) -> str | None:
    """After a repair round whose install and tests passed: make main hold that tree, or return why it cannot.

    The tests run on Santa's working tree, but only commits ship (the push, the bundle ``elves pull`` reads), so a
    repair the brain left uncommitted (its bash chain cut by a timeout, a refused hook, a brain that stopped early)
    is committed here, as the prompt's last step would have. A repair may also back out a merge (``git reset --hard
    HEAD~1``) that the merge loop already checked: every branch recorded as merged must still be in HEAD.
    """
    committed = exec_with_retry(santa, _COMMIT_TESTED_TREE, cwd=WORK, timeout_seconds=60)
    if committed.exit_code != 0:
        detail = redact_secrets((committed.stdout or "") + (committed.stderr or "")).strip()[-300:]
        return f"Santa's tested repair could not be committed: {detail or 'git commit failed'}"
    if not merged_branches:
        return None
    check = exec_with_retry(
        santa,
        " ".join(
            f"git merge-base --is-ancestor {shlex.quote('origin/' + branch)} HEAD || echo {shlex.quote(branch)};"
            for branch in merged_branches
        ),
        cwd=WORK,
        timeout_seconds=60,
    )
    if check.exit_code != 0:
        return "could not check that Santa's repair kept every merged branch in main"
    printed = {line.strip() for line in (check.stdout or "").splitlines()}
    missing = [branch for branch in merged_branches if branch in printed]  # the names echoed, nothing else
    if missing:
        return f"Santa's repair took merged branch(es) out of main: {', '.join(missing)}"
    return None


def _integrate(
    run: _Run,
    plan: WorkshopPlan,
    result: RunResult,
    *,
    main_branch: str,
    mock: bool,
    brain_dir: str,
    env_file: Path | None,
    completed_branches: list[tuple[str, str, str]] | None = None,
    premerged_branches: set[str] | None = None,
) -> None:
    """Merge every completed elf branch into main, then install and test; Santa repairs problems."""
    santa = run.santa
    elves_bin = bridge_command() or str(Path(sys.executable).parent / "elves")

    def heal(kind: str, details: str, scope: str = "") -> None:
        result.integration_heal_rounds += 1
        result.heal_rounds += 1
        run.stage(f"Santa repair round {result.integration_heal_rounds}/{MAX_HEAL_ROUNDS}: {kind}")
        cfg = write_mcp_config(
            Path(brain_dir), elves_bin=elves_bin, job_id=run.job_id, agent="santa", sandbox_id=santa.id,
            cwd=WORK, env_file=str(env_file) if env_file else None, team=_team_roster(plan),
        )
        prompt = render_prompt(
            "santa_integrate.md",
            round_num=result.integration_heal_rounds,
            max_rounds=MAX_HEAL_ROUNDS,
            failure_kind=kind,
            details=redact_secrets(details)[-3000:] + (f"\n\n{scope}" if scope else ""),
            contract=plan.contract,
            install_cmd=plan.integration.install,
            test_cmd=plan.integration.test,
            ownership=_ownership_lines(plan),
        )
        post_chat(run.disk, run.job_id, "santa", f"Repair round {result.integration_heal_rounds}: {kind}")
        brain = _call_heal_with_santa(
            prompt=prompt,
            mcp_config=cfg,
            model=run.settings.elves_santa_model,
            job_id=run.job_id,
            disk=run.disk,
            cwd=brain_dir,
            timeout_seconds=600,
            cancel_event=run.cancel,
            effort=getattr(run.settings, "elves_santa_effort", None),
            operator_notes=_safe_operator_notes(run.disk, run.job_id),
        )
        if not brain.ok:
            raise OrchestratorError(f"Santa's repair round {result.integration_heal_rounds} failed: {brain.error}")

    items = completed_branches if completed_branches is not None else [(t.agent, t.agent, t.id) for t in plan.tasks]
    premerged = set(premerged_branches or ())
    seen_merges: set[str] = set()
    merge_items: list[tuple[str, str, str]] = []
    for agent, branch_name, task_id in items:
        if branch_name in seen_merges:
            continue
        seen_merges.add(branch_name)
        merge_items.append((agent, branch_name, task_id))
    merge_items = sort_topologically(plan.tasks, merge_items, lambda item: item[2])

    fetch_branches = [branch_name for _, branch_name, _ in merge_items] or [t.agent for t in plan.tasks]
    _sh(santa, _fetch_until_pushed_cmd(fetch_branches), cwd=WORK, timeout=150, what="santa: fetch")

    for agent, branch_name, _task_id in items:
        commits = _git_commits(
            santa,
            f"--no-merges --author={shlex.quote(agent + '@elves.local')} "
            f"origin/{shlex.quote(main_branch)}..origin/{shlex.quote(branch_name)}",
        )
        existing = result.commits_by_agent.setdefault(agent, [])
        for commit in commits:
            if commit not in existing:
                existing.append(commit)

    checked_branches = {
        str(item.get("branch") or "")
        for item in result.ownership_checks
        if isinstance(item, dict) and item.get("branch")
    }

    for index, (agent, branch_name, task_id) in enumerate(merge_items):
        branch_ref = f"origin/{branch_name}"
        remote_ref = f"refs/remotes/{branch_ref}"
        branch = exec_with_retry(
            santa, f"git rev-parse --verify --quiet {shlex.quote(remote_ref)}", cwd=WORK, timeout_seconds=60
        )
        if branch.exit_code != 0:
            raise OrchestratorError(f"{agent} did not push {branch_ref}; nothing to merge")
        _record_ownership_check(run, result, plan, main_branch, agent, branch_name, task_id, checked_branches)
        if branch_name in premerged:
            already = exec_with_retry(
                santa, f"git merge-base --is-ancestor {shlex.quote(branch_ref)} HEAD", cwd=WORK, timeout_seconds=60
            )
            if already.exit_code == 0:
                if branch_name not in result.merged_branches:
                    result.merged_branches.append(branch_name)
                continue
        message = f"Merge {branch_name} ({task_id})"
        merge_cmd = f"git merge --no-ff -q -m {shlex.quote(message)} {shlex.quote(branch_ref)}"
        merged = exec_with_retry(santa, merge_cmd, cwd=WORK, timeout_seconds=120)
        if merged.exit_code != 0:
            result.merge_conflicts.append(agent)
            detail = (merged.stdout + merged.stderr)[-1500:]
            if mock or result.integration_heal_rounds >= MAX_HEAL_ROUNDS:
                exec_with_retry(santa, "git merge --abort", cwd=WORK, timeout_seconds=60)
                raise OrchestratorError(f"merge of {branch_name} failed: {detail}")
            merge_in_progress = (
                exec_with_retry(santa, "test -f .git/MERGE_HEAD", cwd=WORK, timeout_seconds=60).exit_code == 0
            )
            unmerged = exec_with_retry(
                santa, "git diff --name-only --diff-filter=U", cwd=WORK, timeout_seconds=60
            ).stdout.strip()
            if not merge_in_progress and not unmerged:
                raise OrchestratorError(f"merge of {branch_name} failed: {detail}")
            status = exec_with_retry(santa, "git status --short", cwd=WORK, timeout_seconds=60).stdout
            heal(
                f"merging {branch_ref} into {main_branch} produced conflicts",
                f"{detail}\n\n{status}",
                _pending_merge_scope([b for _, b, _ in merge_items[index + 1 :]]),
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
            raise OrchestratorError(f"merge of {branch_name} left Santa's worktree dirty")
        ancestor = exec_with_retry(
            santa, f"git merge-base --is-ancestor {shlex.quote(branch_ref)} HEAD", cwd=WORK, timeout_seconds=60
        )
        if ancestor.exit_code != 0:
            raise OrchestratorError(f"merge of {branch_name} did not make {branch_ref} an ancestor of HEAD")
        if branch_name not in result.merged_branches:
            result.merged_branches.append(branch_name)

    repaired = False
    while True:
        install = exec_with_retry(santa, plan.integration.install, cwd=WORK, timeout_seconds=300)
        tested = (
            exec_with_retry(santa, plan.integration.test, cwd=WORK, timeout_seconds=300) if install.exit_code == 0 else install
        )
        _record_test_run(result, install, tested)
        output = result.test_output
        if result.tests_passed:
            break
        what = _integration_failure(install, tested)
        if mock or result.integration_heal_rounds >= MAX_HEAL_ROUNDS:
            raise OrchestratorError(f"integration {what}:\n" + output[-800:])
        heal(f"{what} after merging all branches", output, _TIMED_OUT_NOTE if "timed out" in what else "")
        repaired = True
    if repaired:
        problem = _ship_tested_tree(santa, result.merged_branches)
        if problem:
            raise OrchestratorError(problem)
    # Santa's merges and repairs only (the elves' own commits are listed under their names). Merges of
    # earlier waves were already pushed, so they are not in this range: keep them, oldest first.
    santa_commits = result.commits_by_agent.setdefault("santa", [])
    for commit in reversed(_git_commits(santa, f"--committer=santa origin/{shlex.quote(main_branch)}..HEAD")):
        if commit not in santa_commits:
            santa_commits.append(commit)
    graph_res = exec_with_retry(
        santa, "git log --graph --oneline --decorate -n 30", cwd=WORK, timeout_seconds=60
    )
    if graph_res.exit_code == 0 and graph_res.stdout.strip():
        result.merge_graph = redact_secrets(graph_res.stdout.strip())
    _sh(santa, f"git push -q origin {shlex.quote(main_branch)}", cwd=WORK, what="santa: push main")


def _wait_for_app(santa: Any, port: int) -> tuple[bool, int | None]:
    """Probe ``/`` until it answers below 500: ``(up, the last 5xx status seen)``.

    An app that answers a server error is listening, so its callers must not report it as not listening.
    """
    probe = (
        "python3 -c \"import urllib.request,urllib.error\n"
        "try:\n print(urllib.request.urlopen('http://127.0.0.1:%d/',timeout=3).status)\n"
        "except urllib.error.HTTPError as e:\n print(e.code)\"" % port
    )
    server_error = None
    for _ in range(25):
        probe_res = exec_with_retry(santa, probe, timeout_seconds=15)
        out = probe_res.stdout.strip()
        if probe_res.exit_code == 0 and out.isdigit() and int(out) < 500:
            return True, None
        if probe_res.exit_code == 0 and out.isdigit():
            server_error = int(out)
        time.sleep(1)
    return False, server_error


def _run_live_qa(
    run: _Run,
    qa_prompt: str,
    *,
    brain_dir: str,
    env_file: Path | None,
) -> QAReport:
    """Run the real Claude QA elf with structured output (only used for live, non-mock runs)."""
    elves_bin = bridge_command() or str(Path(sys.executable).parent / "elves")
    resolved_env_file = str(Path(env_file).resolve()) if env_file else None
    cfg = write_mcp_config(
        Path(brain_dir),
        elves_bin=elves_bin,
        job_id=run.job_id,
        agent="qa-elf",
        sandbox_id=run.santa.id,
        cwd=WORK,
        env_file=resolved_env_file,
    )
    command = [
        "claude",
        "-p",
        qa_prompt,
        "--tools",
        "",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(QA_REPORT_JSON_SCHEMA),
        "--mcp-config",
        str(cfg),
        "--strict-mcp-config",
        "--allowedTools",
        "mcp__elves__*",
        "--model",
        run.settings.elves_model,
    ]
    effort = getattr(run.settings, "elves_elf_effort", None)
    if effort:
        command += ["--effort", effort]
    try:
        done = subprocess.run(
            spawn_argv(command),  # a bare `claude` is not found on Windows, an npm shim would cut the prompt
            cwd=brain_dir,
            env=clean_claude_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            # Claude writes UTF-8 whatever the locale (cp1252 on Windows would choke on bytes such as 0x9D in U+274C).
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:  # its str() repeats the whole command line (QA prompt, JSON schema)
        raise OrchestratorError(f"QA elf took longer than {exc.timeout:g}s to report") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise OrchestratorError(f"QA elf could not run: {exc}") from exc
    if done.returncode != 0 and not done.stdout.strip():
        raise OrchestratorError(f"QA elf exited {done.returncode}: {done.stderr.strip()[:300]}")
    return parse_qa_report(done.stdout)


def _qa_report(
    run: _Run,
    qa_prompt: str,
    plan: WorkshopPlan,
    round_num: int,
    *,
    qa_runner: Any,
    brain_dir: str,
    env_file: Path | None,
    app_url: str,
) -> QAReport:
    if qa_runner is None:
        return _run_live_qa(run, qa_prompt, brain_dir=brain_dir, env_file=env_file)
    raw = qa_runner(qa_prompt, app_url, plan, round_num)
    if isinstance(raw, QAReport):
        return raw
    if isinstance(raw, dict):
        return QAReport.model_validate(raw)
    return parse_qa_report(str(raw))


def _run_qa_loop(
    run: _Run,
    plan: WorkshopPlan,
    result: RunResult,
    meta: JobMetadata,
    *,
    qa_rounds_data: list[dict[str, Any]],
    qa_runner: Any,
    brain_dir: str,
    env_file: Path | None,
    app_proc: Any,
    port: int,
    main_branch: str,
    verify_url: bool,
    console: Console,
) -> Any:
    """Run structured QA rounds and best-effort Santa repairs without ever failing the completed job.

    At most ``MAX_QA_ROUNDS`` QA runs and ``MAX_QA_ROUNDS - 1`` repairs (one between two QA runs), whatever
    the reports say. A finding counts as ``repaired`` only once a later QA round passes; a fix that was
    deployed but not re-verified is reported as such.
    """
    elves_bin = bridge_command() or str(Path(sys.executable).parent / "elves")
    qa_repairs = 0
    for round_num in range(1, MAX_QA_ROUNDS + 1):
        run.stage(f"QA elf round {round_num}/{MAX_QA_ROUNDS}: verifying {result.app_url}")
        try:
            qa_prompt = render_qa_prompt(result.app_url or "", plan, round_num, MAX_QA_ROUNDS)
            report = _qa_report(
                run,
                qa_prompt,
                plan,
                round_num,
                qa_runner=qa_runner,
                brain_dir=brain_dir,
                env_file=env_file,
                app_url=result.app_url or "",
            )
            attributed = attribute_findings(report, plan)
        except Exception as exc:
            # QA output is shaped by the agent-built app: print it literally (no markup, no escape sequences).
            print_warning(
                console,
                f"QA round {round_num} could not produce a report: {type(exc).__name__}: {redact_secrets(str(exc))}",
            )
            break

        if attributed.passed and qa_rounds_data:
            for finding in qa_rounds_data[-1]["findings"]:  # the fix deployed after that round is now verified
                if finding["repaired"] == QA_FIX_UNVERIFIED:
                    finding["repaired"] = True
        try:
            post_chat(run.disk, run.job_id, "qa-elf", format_qa_chat_message(attributed, round_num))
        except Exception:
            pass  # an announcement only: qa_rounds records the round and the repair prompt gets the details
        entry = {
            "round": round_num,
            "passed": attributed.passed,
            "status": "passed" if attributed.passed else "failed",
            "checks_run": attributed.checks_run,
            "findings": [
                {
                    "owner": finding.owner_agent,
                    "severity": finding.severity,
                    "summary": finding.summary,
                    "repaired": False,
                }
                for finding in attributed.findings
            ],
        }
        qa_rounds_data.append(entry)
        if attributed.passed:
            break
        if round_num >= MAX_QA_ROUNDS:
            break

        details = format_qa_chat_message(attributed, round_num)
        try:
            result.qa_heal_rounds += 1
            result.heal_rounds += 1  # total Santa repair rounds; the prompt numbers the QA repairs on their own
            qa_repairs += 1
            cfg = write_mcp_config(
                Path(brain_dir),
                elves_bin=elves_bin,
                job_id=run.job_id,
                agent="santa",
                sandbox_id=run.santa.id,
                cwd=WORK,
                env_file=str(env_file) if env_file else None,
                team=_team_roster(plan),
            )
            prompt = render_prompt(
                "santa_integrate.md",
                round_num=qa_repairs,
                max_rounds=MAX_QA_ROUNDS - 1,
                failure_kind="QA findings in the running app",
                details=details[-3000:],
                contract=plan.contract,
                install_cmd=plan.integration.install,
                test_cmd=plan.integration.test,
                ownership=_ownership_lines(plan),
            )
            repair = _call_heal_with_santa(
                prompt=prompt,
                mcp_config=cfg,
                model=run.settings.elves_santa_model,
                job_id=run.job_id,
                disk=run.disk,
                cwd=brain_dir,
                timeout_seconds=600,
                cancel_event=run.cancel,
                effort=getattr(run.settings, "elves_santa_effort", None),
                operator_notes=_safe_operator_notes(run.disk, run.job_id),
            )
            if not repair.ok:
                print_warning(console, f"QA repair failed: {repair.error}")
                break
            install = exec_with_retry(run.santa, plan.integration.install, cwd=WORK, timeout_seconds=300)
            tested = (
                exec_with_retry(run.santa, plan.integration.test, cwd=WORK, timeout_seconds=300)
                if install.exit_code == 0
                else install
            )
            if install.exit_code != 0 or tested.exit_code != 0:
                print_warning(console, f"the integration {_integration_failure(install, tested)} after the QA repair")
                break
            problem = _ship_tested_tree(run.santa, result.merged_branches)
            if problem:
                print_warning(console, f"{problem}; the QA repair is not shipped")
                break
            _sh(run.santa, f"git push -q origin {shlex.quote(main_branch)}", cwd=WORK, what="santa: push QA repair")
            _record_test_run(result, install, tested)  # main now ships the repaired tree: its run is the job's
            _export_bundle(run, result, console, when=" after the QA repairs")  # `elves pull` gets repaired code
            try:
                app_proc.kill()
            except Exception:
                pass
            try:
                exec_with_retry(
                    run.santa,
                    f"fuser -k {port}/tcp 2>/dev/null || pkill -f 'node' 2>/dev/null || true",
                    cwd=WORK,
                    timeout_seconds=30,
                )
            except Exception:
                pass
            app_proc = run.santa.run(plan.integration.start, cwd=WORK)
            up, server_error = _wait_for_app(run.santa, port)
            if not up:
                print_warning(
                    console,
                    f"the app on port {port} answered GET / with HTTP {server_error} after the QA repair"
                    if server_error
                    else "the app did not restart after the QA repair",
                )
                break
            url = expose_port_url(run.santa, port)
            result.app_url = url
            meta.app_url = url
            reachable = True
            if verify_url:
                status, body = http_check(url, tries=2, delay=0.5)
                reachable = status is not None
                if not reachable:
                    print_warning(console, f"repaired app URL is not reachable: {redact_secrets(body)}")
            if reachable:
                for finding in entry["findings"]:
                    finding["repaired"] = QA_FIX_UNVERIFIED  # True once the next QA round passes
        except Exception as exc:
            print_warning(
                console, f"QA repair round failed cleanly: {type(exc).__name__}: {redact_secrets(str(exc))}"
            )
            break
    return app_proc


def run_job(
    settings: Settings,
    task: str,
    *,
    elves: int | str = 2,
    team: str | None = None,
    santa_brain: str = "claude",
    allow_contained: bool = False,
    enable_qa: bool = True,
    repo_url: str | None = None,
    mock: bool = True,
    keep_alive_minutes: int = 30,
    brain_timeout: int = 1200,
    env_file: Path | None = None,  # kept for callers; children now get write_child_env_file(settings) instead
    console: Console | None = None,
    client: Any = None,
    disk: Any = None,
    verify_url: bool = True,
    qa_runner: Any = None,
    sandbox_limit: int = ARCHIL_DEFAULT_SANDBOX_LIMIT,
    live_interval: float = WRITE_INTERVAL_SECONDS,
    soft_cross_elf: bool = True,
    source_issue: dict[str, Any] | None = None,
    enable_review: bool = False,
    review_timeout: int = DEFAULT_REVIEW_TIMEOUT_SECONDS,
    review_runner: Any = None,
    revision_runner: Any = None,
) -> RunResult:
    console = console or Console()
    if repo_url is not None:
        try:
            repo_url = validate_repo_url(repo_url)
        except ValueError as exc:
            raise OrchestratorError(str(exc)) from exc
    resolved_elves = _resolve_elves(elves)
    santa_adapter = _validate_santa_brain(santa_brain)
    parsed_team: list[str] | None = None
    if team is not None:
        try:
            parsed_team = parse_team_spec(team, max_elves=MAX_ELVES)
        except ValueError as exc:
            raise OrchestratorError(str(exc)) from exc

    elves_count: int | None
    if parsed_team is not None:
        if resolved_elves == "auto":
            elves_count = len(parsed_team)
        elif len(parsed_team) != resolved_elves:
            raise OrchestratorError(
                f"team specification implies {len(parsed_team)} elves but --elves is {resolved_elves}"
            )
        else:
            elves_count = len(parsed_team)
    elif resolved_elves == "auto":
        elves_count = None
    else:
        elves_count = int(resolved_elves)

    agent_brains: dict[str, str] = {}
    if elves_count is not None:
        if parsed_team is not None:
            agent_brains = {f"elf-{i}": brain for i, brain in enumerate(parsed_team, start=1)}
        else:
            agent_brains = {f"elf-{i}": "claude" for i in range(1, elves_count + 1)}
    preflight_brains = [santa_adapter.name] + (list(agent_brains.values()) if agent_brains else ["claude"])
    contained_brains = _preflight_brains(preflight_brains, allow_contained=allow_contained, mock=mock)
    if not mock and "claude" in preflight_brains:
        for notice in claude_notices():
            console.print(Text(notice, style="dim"), soft_wrap=True)
    client = client or create_client(settings)
    disk = disk or open_workshop_disk(settings)
    initial_capacity = _sandbox_capacity(client, elves_count or 1, limit=sandbox_limit)
    if not initial_capacity.ok:
        raise OrchestratorError(initial_capacity.message)
    started = time.monotonic()
    job_id = unique_job_id(disk, task)
    run = _Run(settings, client, disk, job_id, console)
    meta = JobMetadata(
        job_id=job_id,
        task=task,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        mode="mock" if mock else "claude",
        elves_count=elves_count or 1,
        team=dict(agent_brains),
        contained_brains=list(contained_brains),
        source_issue=source_issue,
    )
    result = RunResult(job_id=job_id, status="running", source_issue=source_issue)
    repo = repo_path_in_sandbox(job_id, MOUNT)
    live: LiveDashboard | None = None
    keep_santa = False
    remaining_sandbox_ids: list[str] = []
    qa_rounds_data: list[dict[str, Any]] = result.qa_rounds  # the summary box reads them from the result
    contained_dir_checks: list[dict[str, Any]] = []
    brain_dir = tempfile.mkdtemp(prefix="elves-brains-")
    mark = {"t": time.monotonic()}

    def lap(name: str) -> None:
        now = time.monotonic()
        result.step_timings[name] = round(now - mark["t"], 1)
        mark["t"] = now

    def set_status(status: str) -> None:
        meta.status = status
        meta.duration_seconds = round(time.monotonic() - started, 1)
        meta.sandboxes = run.usage_list()
        try:
            write_job_meta(disk, meta)
        except Exception:
            pass

    def record_cost() -> None:
        result.sandbox_usage = run.usage_list()
        estimate = estimate_cost(result.sandbox_usage)
        if estimate is not None:
            result.cost_usd = round(estimate.usd, 6)
            result.keep_alive_cost_usd = round(estimate.keep_alive_usd, 6)
            result.sandbox_minutes = round(estimate.sandbox_minutes, 2)

    def summary_dict() -> dict[str, Any]:
        return {
            "status": result.status,
            "error": result.error,
            "app_url": result.app_url,
            "tests_passed": result.tests_passed,
            "merged_branches": result.merged_branches,
            "merge_conflicts": result.merge_conflicts,
            "heal_rounds": result.heal_rounds,
            "integration_heal_rounds": result.integration_heal_rounds,
            "qa_heal_rounds": result.qa_heal_rounds,
            "sandboxes_used": result.sandboxes_used,
            "spawn_mode": result.spawn_mode,
            "bundle_key": result.bundle_key,
            "ownership_checks": result.ownership_checks,
            "test_counts": result.test_counts,
            "merge_graph": result.merge_graph,
            "commits_by_agent": result.commits_by_agent,
            "step_timings": result.step_timings,
            "duration_seconds": round(time.monotonic() - started, 1),
            "keep_alive_minutes": keep_alive_minutes,
            "elf_results": result.elf_results,
            "plan_attempts": result.plan_attempts,
            "remaining_sandboxes": remaining_sandbox_ids,
            "team": dict(meta.team),
            "contained_brains": list(meta.contained_brains),
            "contained_dir_checks": contained_dir_checks,
            "contained_dir_clean": (
                all(item["clean"] for item in contained_dir_checks) if contained_dir_checks else None
            ),
            "repo_info": result.repo_info,
            "source_issue": result.source_issue,
            "qa_rounds": qa_rounds_data,
            **({"reviews": result.reviews} if result.reviews else {}),
            "cost_estimate": {
                "usd": result.cost_usd,
                "keep_alive_usd": result.keep_alive_cost_usd,
                "sandbox_minutes": result.sandbox_minutes,
                "vcpu_hour_usd": VCPU_HOUR_USD,
                "gib_hour_usd": GIB_HOUR_USD,
                "note": "estimate: sandbox minutes x vCPU and GiB hourly rates, not a bill",
            },
        }

    restore_logs = route_library_logs(console)
    previous_term = None
    sigterm = getattr(signal, "SIGTERM", None)
    in_main = threading.current_thread() is threading.main_thread()
    if in_main and sigterm is not None:
        try:
            previous_term = signal.signal(sigterm, _raise_interrupt)
        except (ValueError, OSError, AttributeError):
            previous_term = None
    # A closed terminal or a dropped SSH session (SIGHUP) would otherwise kill the CLI before any cleanup, leaving the
    # sandboxes billing and child.env on disk. Under nohup (SIG_IGN) a hangup stays ignored.
    previous_hup = None
    sighup = getattr(signal, "SIGHUP", None)
    if in_main and sighup is not None:
        try:
            if signal.getsignal(sighup) is not signal.SIG_IGN:
                previous_hup = signal.signal(sighup, _raise_interrupt)
        except (ValueError, OSError, AttributeError):
            previous_hup = None
    try:
        # 1. INIT JOB
        run.phase("INIT")
        run.stage(f"Job [bold]{job_id}[/bold] ({'mock' if mock else 'Claude'}): creating Santa's sandbox")
        print_detail(console, f"follow along in another terminal: uv run elves watch {job_id}", style=MUTED_STYLE)
        write_task(disk, job_id, task)
        set_status("starting")
        # The children (bridge, mock elf) read the settings this process resolved, not just the user's .env file.
        child_env_file = write_child_env_file(settings, brain_dir)
        ttl = santa_ttl_seconds(brain_timeout, keep_alive_minutes)
        santa_requested_ms = _now_ms()
        run.santa = create_elf_sandbox(
            client,
            disk,
            name=sandbox_name(job_id, "santa"),
            job_id=job_id,
            agent="santa",
            max_ttl_seconds=ttl,
            extra_labels={"run": run.token},
        )
        run.record_start("santa", run.santa, santa_requested_ms, ttl)
        meta.santa_sandbox_id = run.santa.id
        result.santa_sandbox_id = run.santa.id
        set_status("starting")
        santa_core = BridgeCore(run.santa, disk, job_id, "santa", WORK)
        _sh(
            run.santa,
            "git config --global --add safe.directory '*' && git config --global user.name santa "
            "&& git config --global user.email santa@elves.local && git config --global init.defaultBranch main "
            f"&& mkdir -p {shlex.quote(result_dir_in_sandbox(job_id, MOUNT))}",
            what="santa: git config",
        )
        live, dashboard = _start_dashboard(run, interval=live_interval)
        if dashboard:
            result.dashboard_url = meta.dashboard_url = dashboard
            set_status("starting")
            run.stage(f"Live dashboard: [bold]{escape(dashboard)}[/bold]")
        if repo_url:
            run.repo_url = repo_url  # the bundle export may need the rest of a shallow clone's history
            main_branch, repo_tree, repo_info = _clone_and_inspect_repo(run.santa, repo, repo_url)
            meta.repo_info = result.repo_info = repo_info
            set_status("starting")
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
                rerun_safe=False,  # run twice, it fails with "nothing to commit"
            )
            repo_tree = "README.md\n.gitignore"
        lap("init_s")

        # 2. PLAN
        run.phase("PLAN")
        set_status("planning")
        planner_count: int | str = elves_count if elves_count is not None else "auto"
        if mock:
            console.print(
                Text(
                    "Note: --mock ignores your task text and builds the fixed demo wish-list app on real Archil sandboxes.",
                    style=WARN_STYLE,
                ),
                soft_wrap=True,
            )
            run.stage("Planning (mock plan)")
            plan: WorkshopPlan = build_mock_plan(task, elves_count or 2)
        else:
            santa_effort = getattr(settings, "elves_santa_effort", "medium")
            run.stage(
                f"Santa is planning with Claude ({settings.elves_santa_model}, effort {santa_effort})"
            )

            def record_attempt(stats: dict[str, Any]) -> None:
                result.plan_attempts.append(stats)
                tokens = stats.get("output_tokens")
                run.stage(
                    f"Plan attempt {stats['attempt']}: {stats['seconds']:.0f}s"
                    + (f", {tokens} output tokens" if tokens is not None else "")
                    + (" (rejected, asking again)" if stats["problems"] else "")
                )
                if stats.get("problems"):
                    reasons = "; ".join(str(problem) for problem in stats["problems"][:3])
                    try:
                        post_chat(
                            disk,
                            job_id,
                            "santa",
                            f"Plan attempt {stats['attempt']} rejected ({stats['seconds']:.0f}s): "
                            f"{reasons}. Replanning...",
                        )
                    except Exception:
                        pass

            try:
                update_board(disk, job_id, "santa", "planning", "planning... 0s elapsed")
            except Exception:
                pass
            stop_heartbeat = _start_plan_heartbeat(disk, job_id, interval=PLAN_HEARTBEAT_SECONDS)
            try:
                with heartbeat(console, "Santa is planning"):
                    plan = _call_plan_with_santa(
                        task,
                        repo_tree,
                        planner_count,
                        settings.elves_santa_model,
                        effort=santa_effort,
                        on_attempt=record_attempt,
                        require_handoff=True,
                        require_package_json=(False if repo_url else True),
                        operator_notes=_safe_operator_notes(disk, job_id),
                    )
            finally:
                stop_heartbeat()

        if elves_count is None:
            elves_count = len({t.agent for t in plan.tasks})
            if not 1 <= elves_count <= MAX_ELVES:
                raise OrchestratorError(f"Santa planned {elves_count} elves; use 1..{MAX_ELVES}")
            capacity_after_santa = _sandbox_capacity(client, elves_count, limit=sandbox_limit)
            if elves_count > capacity_after_santa.available:
                raise OrchestratorError(
                    "Sandbox capacity is insufficient after creating Santa: "
                    f"needed elf sandboxes={elves_count}, available={capacity_after_santa.available}, "
                    f"limit={sandbox_limit}. Run `elves cleanup` or lower --elves/--team."
                )
            agent_brains = {f"elf-{i}": "claude" for i in range(1, elves_count + 1)}

        missing_slots = sorted({t.agent for t in plan.tasks if t.agent not in agent_brains})
        if missing_slots:
            raise OrchestratorError("plan uses elf slots outside the configured team: " + ", ".join(missing_slots))
        meta.elves_count = elves_count
        meta.team = dict(agent_brains)
        meta.contained_brains = list(contained_brains)
        set_status("planning")
        for warning in check_brain_concurrency(elves_count, getattr(settings, "elves_max_brains", 8)):
            print_warning(console, warning)
        depth = len(dag_levels(plan.tasks))
        print_detail(
            console,
            f"plan: {len(plan.tasks)} task{'s' if len(plan.tasks) != 1 else ''} for {elves_count} "
            f"el{'ves' if elves_count != 1 else 'f'}, {depth} dependency level{'s' if depth != 1 else ''}: "
            + " ".join(plan.summary.split())[:160],
        )

        result.sandboxes_used = 1 + elves_count
        write_plan(disk, job_id, plan)
        santa_core.write_file("CONTRACT.md", plan.contract)
        add_contract = "git add -f CONTRACT.md" if repo_url else "git add CONTRACT.md"  # --repo: may be gitignored
        _sh(
            run.santa,
            f"{add_contract} && git commit -q -m 'chore: add CONTRACT.md' && git push -q origin {shlex.quote(main_branch)}",
            cwd=WORK,
            what="santa: commit CONTRACT.md",
            rerun_safe=False,
        )
        by_id = {t.id: t for t in plan.tasks}
        handoffs = list(
            dict.fromkeys(
                f"@{by_id[dep].agent} -> @{t.agent}"
                for t in plan.tasks
                for dep in t.depends_on
                if dep in by_id and by_id[dep].agent != t.agent
            )
        )
        # Announcements only (each elf gets its task in its prompt; nothing reads these back): a failed disk write
        # must not fail the job right after Santa's planning call.
        try:
            post_chat(
                disk,
                job_id,
                "santa",
                "Plan ready: "
                + "; ".join(f"@{t.agent} takes '{t.title}'" for t in plan.tasks)
                + (f". Handoffs: {', '.join(handoffs)}" if handoffs else "")
                + ". Read CONTRACT.md and own only your files.",
            )
        except Exception:
            pass
        try:
            update_board(disk, job_id, "santa", "planning", "plan written")
            for t in plan.tasks:
                _update_board(
                    disk,
                    job_id,
                    t.agent,
                    "queued",
                    t.title,
                    task_id=t.id,
                    title=t.title,
                    brain=agent_brains.get(t.agent),
                )
            update_board(disk, job_id, "santa", "working", "waiting for the elves")
        except Exception:
            pass
        lap("plan_s")

        # 3. SPAWN (parallel): prefer Santa fork when supported, else fall back to fresh sandboxes.
        run.phase("SPAWN")
        set_status("spawning")
        slot_names = list(agent_brains)
        elf_ttl = elf_ttl_seconds(brain_timeout)
        spawned_via_fork = False
        if _supports_fork_spawn(run.santa):
            run.stage(f"Forking Santa into {len(slot_names)} elf sandbox(es) in parallel")
            try:
                fork_s = _spawn_elves_via_fork(run, slot_names, elf_ttl, restart_dashboard=dashboard is not None)
            except Exception as exc:
                if isinstance(exc, SantaRestartError) or run.cancel.is_set():
                    raise
                console.print(
                    safe_text(
                        f"Fork spawn unavailable ({type(exc).__name__}: {redact_secrets(str(exc))[:160]}); "
                        "falling back to fresh sandboxes.",
                        style=WARN_STYLE,
                    ),
                    soft_wrap=True,
                )
                run.delete_elves()
                _sweep_unreported_forks(run)
            else:  # only a failed spawn falls back: the forks are healthy from here on
                spawned_via_fork = True
                result.spawn_mode = "fork"
                print_detail(
                    console,
                    f"forked Santa into {len(slot_names)} elf sandbox(es) in {fork_s:.1f}s",
                    style=OK_STYLE,
                )
                try:
                    post_chat(
                        disk,
                        job_id,
                        "santa",
                        f"Forked myself into {' '.join('@' + s for s in slot_names)} in {fork_s:.1f}s",
                    )
                except Exception:
                    pass  # an announcement only
        if not spawned_via_fork:
            result.spawn_mode = "create"
            run.stage(f"Spawning {len(slot_names)} elf sandbox(es) in parallel")
            errors = _run_parallel_setup(
                slot_names,
                lambda slot: _make_elf(run, slot, main_branch, repo, elf_ttl),
                run.cancel,
                name_prefix="elves-create",
                on_cancel=lambda: console.print(
                    f"[{WARN_STYLE}]Stopping: waiting for the elf sandboxes being set up right now, so they can be "
                    "deleted...[/]"
                ),
            )
            if errors:
                raise OrchestratorError("could not set up elves: " + " | ".join(errors))
        lap("spawn_s")

        # 4. WORK (dependency-aware waves)
        run.phase("WORK")
        set_status("working")
        counts: dict[str, int] = {}
        for brain_name in agent_brains.values():
            counts[brain_name] = counts.get(brain_name, 0) + 1
        team_label = ", ".join(f"{name}:{count}" for name, count in counts.items())
        if mock:
            detail = ""
        elif set(counts) == {"claude"}:
            detail = f" (Claude {settings.elves_model})"
        else:
            detail = f" ({team_label})"
        run.stage("Elves are working" + detail)
        completed_branches, premerged_branches = _execute_task_waves(
            run,
            plan,
            result,
            task,
            elves_count=elves_count,
            agent_brains=agent_brains,
            meta=meta,
            main_branch=main_branch,
            mock=mock,
            brain_dir=brain_dir,
            brain_timeout=brain_timeout,
            env_file=child_env_file,
            contained_dir_checks=contained_dir_checks,
            soft_cross_elf=soft_cross_elf,
            enable_review=enable_review,
            review_timeout=review_timeout,
            review_runner=review_runner,
            revision_runner=revision_runner,
        )
        lap("work_s")

        # 5. INTEGRATE
        run.phase("INTEGRATE")
        set_status("integrating")
        run.stage("Santa is merging the elf branches")
        try:
            _integrate(
                run,
                plan,
                result,
                main_branch=main_branch,
                mock=mock,
                brain_dir=brain_dir,
                env_file=child_env_file,
                completed_branches=completed_branches,
                premerged_branches=premerged_branches,
            )
        finally:  # failed tests are a result too: `elves watch` must not show "not run" beside summary.json's false
            meta.tests_passed = result.tests_passed
        counts_text = format_test_counts(result.test_counts)
        print_detail(
            console,
            f"merged {len(result.merged_branches)} branch{'es' if len(result.merged_branches) != 1 else ''}; tests "
            + ("passed" if result.tests_passed else "FAILED")
            + (f" ({counts_text})" if counts_text else ""),
            style=OK_STYLE if result.tests_passed else BAD_STYLE,
        )
        try:  # the merges are pushed and tested: a failed write of this announcement must not fail the job
            post_chat(
                disk,
                job_id,
                "santa",
                f"Merged {', '.join('@' + a for a in result.merged_branches)}"
                + (f" (conflicts in {', '.join(result.merge_conflicts)}, repaired)" if result.merge_conflicts else "")
                + f". Tests {'PASSED' if result.tests_passed else 'FAILED'}.",
            )
        except Exception:
            pass  # an announcement only
        _export_bundle(run, result, console)
        lap("integrate_s")

        # 6. SHOWTIME
        run.phase("SHOWTIME & QA")
        set_status("showtime")
        run.stage("Starting the app")
        app_proc = run.santa.run(plan.integration.start, cwd=WORK)
        port = plan.integration.port
        up, server_error = _wait_for_app(run.santa, port)
        if not up:
            raise OrchestratorError(
                f"the app on port {port} answered GET / with HTTP {server_error}"
                if server_error
                else "the app did not start listening on its port"
            )
        url = expose_port_url(run.santa, port)
        result.app_url = url
        meta.app_url = url
        if verify_url:
            status, body = http_check(url)
            if status is None:
                raise OrchestratorError(f"public URL {url} not reachable: {body}")
        # The app is verified live: a failed disk write of these announcements must not fail the job and delete it.
        try:
            post_chat(disk, job_id, "santa", f"The app is live at {url}")
        except Exception:
            pass  # an announcement only
        print_detail(console, f"app is live: {url}", style=OK_STYLE)
        try:
            update_board(disk, job_id, "santa", "done", f"app live at {url}")
        except Exception:
            pass  # an announcement only
        if enable_qa and verify_url and result.app_url and (not mock or qa_runner is not None):
            app_proc = _run_qa_loop(
                run,
                plan,
                result,
                meta,
                qa_rounds_data=qa_rounds_data,
                qa_runner=qa_runner,
                brain_dir=brain_dir,
                env_file=child_env_file,
                app_proc=app_proc,
                port=port,
                main_branch=main_branch,
                verify_url=verify_url,
                console=console,
            )
        if keep_alive_minutes > 0:
            try:
                run.santa.set_timeout(keep_alive_minutes * 60)
            except Exception as exc:
                print_warning(console, f"could not shorten Santa's timeout: {exc}")
            try:
                app_proc.disconnect()
            except Exception:
                pass
        result.status = "done"
        set_status("done")
        keep_santa = keep_alive_minutes > 0
        lap("showtime_s")
        return result
    except KeyboardInterrupt:
        run.cancel.set()
        result.status = "cancelled"
        result.error = "cancelled by user"
        console.print(
            Text(
                f"Cancelled. Deleting the sandboxes of job {job_id} (if you quit before this finishes, run "
                f"`uv run elves cleanup --job {job_id}`)...",
                style=WARN_STYLE,
            ),
            soft_wrap=True,
        )
        return result
    except Exception as exc:
        from .errors import format_friendly_error  # local import: errors.py imports this module

        result.status = "failed"
        result.error = redact_secrets(f"{type(exc).__name__}: {exc}")
        message, hint = format_friendly_error(exc)
        console.print(safe_text(f"Job {job_id} failed. {message}", style="red"), soft_wrap=True)  # may quote agent output
        if hint:
            console.print(safe_text(f"Hint: {hint}", style=WARN_STYLE), soft_wrap=True)
        try:
            _export_bundle_on_failure(run, result)
        except KeyboardInterrupt:  # Ctrl+C / SIGTERM skips the best-effort bundle, never the cleanup or the real status
            print_warning(console, "Bundle export skipped.")
        return result
    finally:
        run.cancel.set()
        restore_sigint = (
            guard_cleanup_from_ctrl_c(job_id, lambda text: console.print(Text(text, style=WARN_STYLE), soft_wrap=True))
            if in_main
            else None
        )
        try:
            if live is not None:
                live.stop()  # no more live refreshes; the final page is written once everything is recorded
            # Clean up before the report: sandboxes stop costing money sooner and the report shows true lifetimes.
            deleted: list[str] = []
            santa_deleted = False
            cleanup_command = f"uv run elves cleanup --job {job_id}"
            restore_signals = _ignore_interrupts() if in_main else None
            try:  # paid sandboxes: finish deleting them even if SIGINT/SIGTERM arrive during delete
                deleted = run.delete_elves()
                if run.santa is not None and not keep_santa:
                    santa_deleted = safe_delete_sandbox(run.santa)
                    if santa_deleted:
                        run.record_end("santa")
                keep_ids = {run.santa.id} if keep_santa and run.santa is not None else set()
                try:
                    _, remaining = cleanup_job_sandboxes(client, job_id, keep_ids=keep_ids, run_token=run.token)
                    remaining_sandbox_ids[:] = remaining
                    if run.santa is not None and not keep_santa:
                        santa_deleted = run.santa.id not in remaining_sandbox_ids
                    for usage in run.usage_list():  # anything no longer listed for this job has been deleted
                        if usage.sandbox_id not in remaining and not (keep_santa and usage.agent == "santa"):
                            run.record_end(usage.agent)
                except Exception as exc:
                    console.print(
                        Text(
                            f"Could not check this job's sandboxes ({type(exc).__name__}: {exc}). Some may still be "
                            f"running until their Archil TTL ends; run `{cleanup_command}` when the network is back.",
                            style=WARN_STYLE,
                        ),
                        soft_wrap=True,
                    )
            finally:
                if restore_signals is not None:
                    restore_signals()
            if remaining_sandbox_ids:
                console.print(
                    Text(
                        "Could not delete sandbox(es) "
                        + ", ".join(remaining_sandbox_ids)
                        + f"; their Archil TTLs still apply. Run `{cleanup_command}` to retry.",
                        style=WARN_STYLE,
                    ),
                    soft_wrap=True,
                )
            if keep_santa:
                run.record_end("santa", keep_alive_seconds=keep_alive_minutes * 60)
                result.keep_alive_minutes = keep_alive_minutes
            record_cost()
            try:
                write_result(disk, job_id, summary_dict())
                set_status(result.status)
                report_started = time.monotonic()
                result.report_url = publish_report(disk, job_id)
                result.step_timings["report_s"] = round(time.monotonic() - report_started, 1)
                meta.report_url = result.report_url
            except KeyboardInterrupt:  # a second Ctrl+C / SIGTERM skips the report, never the sandbox cleanup
                print_warning(console, "Report skipped; sandboxes already cleaned up.")
            except Exception as exc:  # the report is a bonus: never block cleanup
                console.print(
                    Text(f"could not publish the report: {type(exc).__name__}: {exc}", style=WARN_STYLE), soft_wrap=True
                )
            result.duration_seconds = round(time.monotonic() - started, 1)
            result.step_timings["total_s"] = result.duration_seconds
            try:
                write_result(disk, job_id, {**(read_result(disk, job_id) or {}), **summary_dict()})
                set_status(result.status)
            except Exception:
                pass
            if live is not None and not live.finish():  # the dashboard now shows the final report
                console.print(
                    Text(f"could not write the final dashboard page: {live.last_error}", style=WARN_STYLE),
                    soft_wrap=True,
                )
            if result.status == "done" and not keep_santa and not santa_deleted:
                print_warning(console, f"Santa's sandbox could not be deleted; run `{cleanup_command}`.")
            # App, dashboard and report links, time and cost are printed by `elves run` in its summary box.
            console.print(Text(f"Cleaned up {len(deleted)} elf sandbox(es){' and Santa' if santa_deleted else ''}."))
        finally:
            # child.env holds the Archil key: remove it on every way out, the guard's "quit" Ctrl+C and SIGTERM too.
            shutil.rmtree(brain_dir, ignore_errors=True)
            if restore_sigint is not None:
                restore_sigint()
            if in_main and sigterm is not None and previous_term is not None:
                try:
                    signal.signal(sigterm, previous_term)
                except (ValueError, OSError, AttributeError):
                    pass
            if in_main and sighup is not None and previous_hup is not None:
                try:
                    signal.signal(sighup, previous_hup)
                except (ValueError, OSError, AttributeError):
                    pass
            restore_logs()
