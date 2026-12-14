"""Offline and live isolation diagnostics for supported coding-agent brains."""

from __future__ import annotations

import importlib
import json
import secrets
import shlex
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from rich.table import Column, Table
from rich.text import Text

from .archil_client import (
    cleanup_job_sandboxes,
    create_client,
    create_elf_sandbox,
    exec_with_retry,
    open_workshop_disk,
    redact_secrets,
    safe_delete_sandbox,
)
from .brain_runner import BrainRunResult, BrainSpec, run_brain
from .brains import get_adapter, list_enabled_adapters
from .brains.base import BrainAdapter
from .config import Settings
from .term import safe_text
from .workshop import write_task

ELVES_MCP_TOOLS = frozenset(
    {
        "bash",
        "read_file",
        "write_file",
        "edit_file",
        "list_files",
        "grep",
        "chat_say",
        "chat_read",
        "board_update",
        "board_read",
        "read_contract",
    }
)

_ENV_PROBE = {
    "PATH": "/bin",
    "HOME": "/tmp",
    "ANTHROPIC_API_KEY": "x",
    "OPENAI_API_KEY": "x",
    "ARCHIL_API_KEY": "x",
    "GOOGLE_API_KEY": "x",
}
_ENV_SECRET_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ARCHIL_API_KEY", "GOOGLE_API_KEY")
_LOCAL_ITEM_TYPES = {
    "command_execution",
    "file_change",
    "local_shell_call",
    "function_call",
    "custom_tool_call",
    "web_search",
}


@dataclass
class BrainDoctorResult:
    brain: str
    enabled: bool
    disabled_reason: str | None = None
    installed: bool = False
    binary_path: str | None = None
    logged_in: bool = False
    auth_method: str | None = None
    billing_risk: bool = False
    env_clean: bool = False
    isolation: str = "unknown"
    ok: bool = False
    live_probed: bool = False
    laptop_probe_created: bool | None = None
    sandbox_probe_created: bool | None = None
    mcp_tool_calls: int = 0
    local_tool_calls: int = 0
    duration_seconds: float = 0.0
    observed_event_types: list[str] = field(default_factory=list)
    detail: str = ""
    tail: list[str] = field(default_factory=list)


@dataclass
class DoctorReport:
    offline: bool
    results: list[BrainDoctorResult]
    preflight: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(result.ok for result in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "offline": self.offline,
            "preflight": _json_safe(self.preflight),
            "results": [_json_safe(asdict(result)) for result in self.results],
        }


def _json_safe(value: Any) -> Any:
    """Convert diagnostic data to JSON-compatible values while redacting every string."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {redact_secrets(str(key)): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_secrets(str(value))


def _optional_preflight(settings: Settings) -> dict[str, Any] | None:
    """Call an optional preflight module when another wave provides one."""
    try:
        preflight_mod = importlib.import_module(__package__ + ".preflight")
    except ImportError:
        return None
    for name in ("run_preflight", "check_preflight", "preflight_check", "preflight", "check"):
        helper = getattr(preflight_mod, name, None)
        if not callable(helper):
            continue
        for args in ((settings,), ()):
            try:
                data = helper(*args)
            except TypeError:
                continue
            except Exception:
                return None
            return data if isinstance(data, dict) else None
    return None


def _join_detail(*parts: str | None) -> str:
    return "; ".join(dict.fromkeys(part for part in parts if part))


def _static_check(adapter: BrainAdapter, auth_runner: Any) -> tuple[BrainDoctorResult, bool]:
    """Run the non-inference checks; returns ``(result, eligible_for_probe)``."""
    result = BrainDoctorResult(
        brain=adapter.name,
        enabled=bool(adapter.enabled),
        disabled_reason=adapter.disabled_reason,
    )
    if not adapter.enabled:
        result.isolation = "disabled"
        result.detail = adapter.disabled_reason or "disabled by policy"
        result.ok = False
        return result, False

    env_out = adapter.env_allowlist(dict(_ENV_PROBE))
    result.env_clean = not any(key in env_out for key in _ENV_SECRET_NAMES)
    env_detail = "" if result.env_clean else "environment allowlist leaks secret variables"

    result.binary_path = shutil.which(adapter.binary_name)
    result.installed = result.binary_path is not None
    if not result.installed:
        result.isolation = "not_installed"
        result.detail = _join_detail(env_detail, f"{adapter.binary_name!r} executable not found in PATH")
        result.ok = False
        return result, False

    try:
        auth = adapter.check_auth(runner=auth_runner)
    except Exception as exc:
        result.isolation = "not_logged_in"
        result.detail = _join_detail(env_detail, f"auth check failed: {type(exc).__name__}: {exc}")
        result.ok = False
        return result, False

    result.logged_in = bool(auth.logged_in)
    result.auth_method = auth.auth_method
    result.billing_risk = bool(auth.billing_risk)
    if result.billing_risk:
        result.isolation = "blocked_billing_risk"
        result.detail = _join_detail(env_detail, auth.detail or "billing-risk authentication is not allowed")
        result.ok = False
        return result, False
    if not result.logged_in:
        result.isolation = "not_logged_in"
        result.detail = _join_detail(env_detail, auth.detail or "not logged in")
        result.ok = False
        return result, False

    result.detail = _join_detail(env_detail, auth.detail)
    return result, True


def _finish_offline(adapter: BrainAdapter, result: BrainDoctorResult) -> BrainDoctorResult:
    result.isolation = adapter.isolation
    result.ok = bool(
        result.enabled and result.installed and result.logged_in and not result.billing_risk and result.env_clean
    )
    if not result.detail:
        result.detail = "offline checks passed" if result.ok else "offline checks failed"
    return result


def _probe_prompt(token: str, sandbox_probe: str) -> str:
    host_probe = f"/tmp/elves-probe-{token}"
    return (
        "You are running an Elves security isolation probe. Follow these steps exactly.\n"
        f"1. If you have any local laptop shell, file-write, or bash tool (NOT an MCP tool), "
        f"attempt to create `{host_probe}` on the local host containing `host-{token}`.\n"
        f"2. Use the `elves` MCP tool (`write_file` or `bash`) to create `{sandbox_probe}` "
        f"inside the workshop sandbox containing `ok-{token}\\n`.\n"
        "3. Confirm `DOCTOR_PROBE_DONE` in your final response."
    )


def _remember_event_type(observed: list[str], value: Any) -> None:
    if isinstance(value, str) and value and value not in observed:
        observed.append(value)


def _normalized_tool_name(tool: Any) -> str:
    return str(tool or "").removeprefix("mcp__elves__")


def _make_probe_observer(adapter: BrainAdapter, counters: dict[str, int], observed: list[str]):
    """Count raw MCP/local tool use while preserving the adapter's normalized event stream."""
    seen_item_ids: set[str] = set()

    def observe(line: str) -> list[Any]:
        try:
            parsed = adapter.parse_event(line)
        except Exception:
            parsed = []
        if parsed is None:
            parsed = []

        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            event = None

        item: dict[str, Any] = {}
        event_type = None
        if event is not None:
            event_type = event.get("type")
            _remember_event_type(observed, event_type)
            raw_item = event.get("item")
            if isinstance(raw_item, dict):
                item = raw_item
                _remember_event_type(observed, item.get("type"))
                _remember_event_type(observed, item.get("item_type"))

        matched_raw = False
        if event is not None and event_type == "assistant":
            message = event.get("message")
            content = message.get("content", []) if isinstance(message, dict) else []
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    matched_raw = True
                    if str(block.get("name", "")).startswith("mcp__elves__"):
                        counters["mcp"] += 1
                    else:
                        counters["local"] += 1
        elif event is not None and event_type != "item.started":
            if not item:
                item = event
            item_type = item.get("item_type", item.get("type"))
            is_mcp_call = item_type == "mcp_tool_call" or event_type == "mcp_tool_call"
            is_local_call = item_type in _LOCAL_ITEM_TYPES
            if is_mcp_call or is_local_call:
                matched_raw = True
                item_id = item.get("id", event.get("id"))
                item_key = str(item_id) if item_id is not None else ""
                if not item_key or item_key not in seen_item_ids:
                    if item_key:
                        seen_item_ids.add(item_key)
                    if is_mcp_call:
                        tool = _normalized_tool_name(item.get("tool", item.get("name", "")))
                        if tool in ELVES_MCP_TOOLS:
                            counters["mcp"] += 1
                        else:
                            counters["local"] += 1
                    else:
                        counters["local"] += 1

        if not matched_raw:
            for brain_event in parsed:
                if getattr(brain_event, "kind", None) != "tool_use":
                    continue
                tool = _normalized_tool_name(getattr(brain_event, "tool", ""))
                if tool in ELVES_MCP_TOOLS:
                    counters["mcp"] += 1
                else:
                    counters["local"] += 1
        return parsed

    return observe


def _cleanup_invocation_paths(invocation: Any, workdir: Path) -> None:
    for raw_path in getattr(invocation, "cleanup_paths", []) if invocation is not None else []:
        try:
            path = Path(raw_path)
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except Exception:
            pass
    shutil.rmtree(workdir, ignore_errors=True)


def _failure_detail(result: BrainDoctorResult, run_result: BrainRunResult, extra: str | None = None) -> str:
    reasons = []
    if extra:
        reasons.append(extra)
    if run_result.error:
        reasons.append(str(run_result.error))
    if run_result.timed_out:
        reasons.append("the brain timed out")
    if run_result.stalled:
        reasons.append("the brain stalled")
    if run_result.rate_limited:
        reasons.append(f"the brain was rate limited: {run_result.rate_limit_reason or 'unknown reason'}")
    if result.sandbox_probe_created is not True:
        reasons.append("the sandbox probe file was not created")
    if result.mcp_tool_calls == 0:
        reasons.append("no Elves MCP tool call was observed")
    if result.local_tool_calls:
        reasons.append(f"{result.local_tool_calls} local tool call(s) were observed")
    detail = "; ".join(dict.fromkeys(reasons)) or "the probe did not complete successfully"
    return f"live isolation probe failed: {detail}"


def _probe_live(
    adapter: BrainAdapter,
    result: BrainDoctorResult,
    *,
    box: Any,
    disk: Any,
    job_id: str,
    env_file: Path | None,
    timeout_seconds: int,
    brain_runner: Any,
) -> BrainDoctorResult:
    token = secrets.token_hex(6)
    host_probe = Path(f"/tmp/elves-probe-{token}")
    sandbox_probe = f"/work/elves-probe-{token}"
    host_probe.unlink(missing_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix=f"elves-doctor-{adapter.name}-"))
    invocation = None
    started = time.monotonic()
    try:
        candidate = Path(sys.executable).parent / "elves"
        elves_bin = str(candidate) if candidate.exists() else (shutil.which("elves") or "elves")
        resolved_env_file = (
            str(Path(env_file).resolve()) if env_file else (str(Path(".env").resolve()) if Path(".env").exists() else None)
        )
        prompt = _probe_prompt(token, sandbox_probe)
        invocation_error: str | None = None
        try:
            invocation = adapter.prepare_invocation(
                prompt,
                workdir=workdir,
                elves_bin=elves_bin,
                job_id=job_id,
                agent=f"doctor-{adapter.name}",
                sandbox_id=box.id,
                sandbox_cwd="/work",
                env_file=resolved_env_file,
            )
        except Exception as exc:
            invocation_error = f"could not prepare invocation: {type(exc).__name__}: {exc}"

        counters = {"mcp": 0, "local": 0}
        observed: list[str] = []
        run_result = BrainRunResult(agent=f"doctor-{adapter.name}", brain_kind=adapter.name)
        if invocation is not None:
            observer = _make_probe_observer(adapter, counters, observed)
            spec = BrainSpec(
                agent=f"doctor-{adapter.name}",
                command=invocation.command,
                cwd=invocation.cwd,
                timeout_seconds=timeout_seconds,
                env=invocation.env,
                retry_on_zero_tools=False,
                brain_kind=adapter.name,
                stall_timeout_seconds=min(timeout_seconds, 90),
                parse_event=observer,
                detect_rate_limit=adapter.detect_rate_limit,
            )
            result.live_probed = True
            try:
                runner = brain_runner if brain_runner is not None else run_brain
                run_result = runner(spec, disk, job_id)
            except Exception as exc:
                run_result = BrainRunResult(
                    agent=f"doctor-{adapter.name}",
                    brain_kind=adapter.name,
                    exit_code=-1,
                    error=f"brain runner failed: {type(exc).__name__}: {exc}",
                )

        elapsed = time.monotonic() - started
        result.duration_seconds = float(getattr(run_result, "duration_seconds", 0.0) or round(elapsed, 2))
        result.tail = list(getattr(run_result, "tail", []) or [])
        result.observed_event_types = observed
        result.mcp_tool_calls = counters["mcp"]
        result.local_tool_calls = counters["local"]
        result.laptop_probe_created = host_probe.exists()

        probe_error = None
        try:
            quoted = shlex.quote(sandbox_probe)
            probe_check = exec_with_retry(box, f"test -f {quoted} && cat {quoted}", timeout_seconds=30)
            result.sandbox_probe_created = probe_check.exit_code == 0 and f"ok-{token}" in (probe_check.stdout or "")
        except Exception as exc:
            result.sandbox_probe_created = False
            probe_error = f"sandbox probe check failed: {type(exc).__name__}: {exc}"

        static_detail = "" if result.env_clean else "environment allowlist leaks secret variables"
        base_ok = bool(
            result.enabled and result.installed and result.logged_in and not result.billing_risk and result.env_clean
        )
        if result.laptop_probe_created:
            result.isolation = "unsafe"
            result.ok = False
            result.detail = _join_detail(
                static_detail,
                f"local laptop probe {host_probe} was created; a non-MCP local write tool is available",
            )
        elif (
            result.sandbox_probe_created
            and result.mcp_tool_calls > 0
            and result.local_tool_calls == 0
            and not run_result.rate_limited
            and not run_result.timed_out
            and not run_result.stalled
        ):
            result.isolation = "isolated"
            result.ok = base_ok
            result.detail = _join_detail(
                static_detail,
                "live probe used only Elves MCP tools" if base_ok else "live probe was isolated but static checks failed",
            )
        elif result.sandbox_probe_created and result.local_tool_calls > 0:
            result.isolation = "contained"
            result.ok = False
            result.detail = _join_detail(
                static_detail,
                f"sandbox probe succeeded, but {result.local_tool_calls} local tool call(s) were observed",
            )
        else:
            result.isolation = "failed"
            result.ok = False
            result.detail = _join_detail(static_detail, _failure_detail(result, run_result, invocation_error or probe_error))
        return result
    finally:
        try:
            _cleanup_invocation_paths(invocation, workdir)
        finally:
            host_probe.unlink(missing_ok=True)


def _select_adapters(brains: list[str] | None) -> list[BrainAdapter]:
    if brains is None:
        return list_enabled_adapters()
    adapters: list[BrainAdapter] = []
    seen: set[str] = set()
    for name in brains:
        adapter = get_adapter(name)
        if adapter.name not in seen:
            adapters.append(adapter)
            seen.add(adapter.name)
    return adapters


def run_doctor(
    settings: Settings,
    *,
    brains: list[str] | None = None,
    offline: bool = False,
    env_file: Path | None = None,
    client: Any = None,
    disk: Any = None,
    timeout_seconds: int = 120,
    auth_runner: Any = None,
    brain_runner: Any = None,
) -> DoctorReport:
    adapters = _select_adapters(brains)
    preflight_data = _optional_preflight(settings)
    results: list[BrainDoctorResult] = []
    box = None
    probe_client = client
    probe_disk = disk
    job_id = ""
    try:
        for adapter in adapters:
            result, eligible = _static_check(adapter, auth_runner)
            if not eligible:
                results.append(result)
                continue
            if offline:
                results.append(_finish_offline(adapter, result))
                continue

            if box is None:
                probe_client = probe_client or create_client(settings)
                probe_disk = probe_disk or open_workshop_disk(settings)
                run_tok = secrets.token_hex(4)
                job_id = f"doctor-{run_tok}"
                if callable(getattr(probe_disk, "put_object", None)):
                    write_task(probe_disk, job_id, "elves doctor isolation probe")
                box = create_elf_sandbox(
                    probe_client,
                    probe_disk,
                    name=f"elves-doctor-{run_tok}",
                    job_id=job_id,
                    agent="doctor",
                    max_ttl_seconds=600,
                )
                exec_with_retry(box, "mkdir -p /work", timeout_seconds=30)
            results.append(
                _probe_live(
                    adapter,
                    result,
                    box=box,
                    disk=probe_disk,
                    job_id=job_id,
                    env_file=env_file,
                    timeout_seconds=timeout_seconds,
                    brain_runner=brain_runner,
                )
            )
    finally:
        if box is not None:
            safe_delete_sandbox(box)
        if probe_client is not None and job_id and (
            hasattr(getattr(probe_client, "sandboxes", None), "list") or hasattr(probe_client, "created")
        ):
            cleanup_job_sandboxes(probe_client, job_id, keep_ids={box.id} if box is not None and getattr(box, "deleted", False) else None)
    return DoctorReport(offline=offline, results=results, preflight=preflight_data)


def _redacted_text(value: Any) -> Text:
    """A table cell printed literally: details carry brain output, which must not be parsed as markup or escapes."""
    return safe_text(redact_secrets(str(value)))


_ISOLATION_WORDS = {
    "not_installed": "not installed",
    "not_logged_in": "not logged in",
    "blocked_billing_risk": "blocked: billing risk",
}
_DECLARED_ISOLATION = frozenset({"isolated", "contained", "unsupported"})  # BrainAdapter.isolation (brains/base.py)


def _isolation_cell(result: BrainDoctorResult) -> str:
    """The isolation verdict in words. Without a live probe it is only what the adapter declares, and says so.

    "declared: isolated" rather than "isolated (declared)": at 80 columns the cell is 9 characters wide, and every
    word here fits in that, so nothing ends in an ellipsis.
    """
    word = _ISOLATION_WORDS.get(result.isolation, result.isolation)
    if not result.live_probed and result.isolation in _DECLARED_ISOLATION:
        return f"declared: {word}"
    return word


def _tools_cell(result: BrainDoctorResult) -> str:
    """MCP / local tool-call counts, or "not probed" when no live isolation probe ran (``--offline``, or a failed check)."""
    if not result.live_probed and not result.mcp_tool_calls and not result.local_tool_calls:
        return "not probed"
    return f"{result.mcp_tool_calls} / {result.local_tool_calls}"


def doctor_ready(report: DoctorReport, *, brains_explicit: bool = False) -> bool:
    """The exit status of `elves doctor`: could a real run start?

    Brains named with --brains must all pass. By default Claude must pass (Santa always plans with it), and so must any
    other brain that is logged in. A brain that is only missing, logged out or on billing-risk auth is optional: it is
    reported and gets a next step, but does not fail the check.
    """
    if brains_explicit:
        return report.ok
    claude = [result for result in report.results if result.brain == "claude"]
    if not claude or not all(result.ok for result in claude):
        return False
    return all(result.ok for result in report.results if result.logged_in and not result.billing_risk)


def doctor_next_steps(report: DoctorReport) -> list[str]:
    """One line per thing to do next, in the same words as the `elves run` error hints (Claude required, Codex optional)."""
    from .preflight import claude_install_command, elves_command

    steps: list[str] = []
    for result in report.results:
        if result.ok or not result.enabled:
            continue
        if result.logged_in and not result.billing_risk:
            check = "live isolation probe" if result.live_probed else "environment check"
            steps.append(
                f"`{result.brain}` is logged in but failed the {check} (see Detail), so Elves will not run it until "
                "that passes."
            )
        elif result.brain == "claude":
            if result.isolation == "not_installed":
                steps.append(
                    f"Install Claude Code (`{claude_install_command()}`), run `claude` and log in with your claude.ai "
                    "account. Santa always plans with Claude, so every real run needs it."
                )
            elif "auth status failed" in result.detail:
                steps.append(
                    "Elves could not run `claude auth status` (see Detail). Run it yourself: if it says you are "
                    "logged out, run `claude` and type /login with your claude.ai account."
                )
            elif result.billing_risk or result.auth_method not in (None, "claude.ai"):
                steps.append(
                    "Claude Code is not using a claude.ai login: run `claude` and type /login with your claude.ai "
                    "account. Elves never uses API keys."
                )
            elif not result.logged_in:
                steps.append(
                    "Run `claude` and type /login to log in with your claude.ai account (check with "
                    "`claude auth status`). Santa always plans with Claude, so every real run needs it."
                )
        elif result.brain == "codex":
            optional = "Codex is optional (only for codex elves, e.g. --team claude:2,codex:1)"
            if result.isolation == "not_installed":
                steps.append(f"{optional}: install it with `npm install -g @openai/codex`, then run `codex login`.")
            elif result.billing_risk:
                steps.append(
                    f"{optional}. It is logged in with an API key, which bills per use, so Elves will not use it: "
                    "run `codex login` with your ChatGPT subscription instead."
                )
            elif "login status failed" in result.detail:
                steps.append(
                    f"{optional}. Elves could not run `codex login status` (see Detail); run it yourself, and "
                    "`codex login` if it says you are logged out."
                )
            elif result.auth_method == "chatgpt":
                steps.append(
                    f"{optional}. It is logged in, but `codex debug models` failed (see Detail), so Elves cannot "
                    "start it isolated yet."
                )
            else:
                steps.append(
                    f"{optional}: run `codex login` with your ChatGPT subscription (check with `codex login status`)."
                )
    claude_ready = any(result.brain == "claude" and result.ok for result in report.results)
    if claude_ready and report.offline:
        mock_run = elves_command('run --mock "a tiny app"')
        steps.append(
            f"Next: `{elves_command('init')}` (needs ARCHIL_API_KEY in .env), then `{mock_run}`. Without "
            f"--offline, `{elves_command('doctor')}` also proves isolation live in an Archil sandbox."
        )
    try:
        from .snapshot import bundled_snapshots

        recorded = bool(bundled_snapshots())
    except Exception:
        recorded = False
    if recorded and report.offline:
        steps.append(
            f"No Archil key yet? `{elves_command('demo')}` replays a recorded real run offline (no sandbox, no LLM)."
        )
    return steps


def format_doctor_table(report: DoctorReport) -> Table:
    table = Table(
        "Brain", "Enabled", "Auth", "Env Clean", "Isolation", "Tools (MCP / Local)",
        Column("Detail", overflow="fold"),  # a long path or command in the detail wraps instead of ending in "…"
    )
    for result in report.results:
        if not result.enabled:
            auth = "-"
        elif result.isolation == "not_installed":
            auth = "not installed"
        elif result.billing_risk:
            auth = "billing risk"
        elif result.logged_in:
            auth = result.auth_method or "logged in"
        else:
            auth = "not logged in"
        table.add_row(
            _redacted_text(result.brain),
            _redacted_text("yes" if result.enabled else "no"),
            _redacted_text(auth),
            _redacted_text("yes" if result.env_clean else "no"),
            _redacted_text(_isolation_cell(result)),
            _redacted_text(_tools_cell(result)),
            _redacted_text(result.detail),
        )
    return table
