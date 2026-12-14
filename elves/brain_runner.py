"""Run agent "brains" (Claude Code processes or mock elves) in parallel on the laptop.

Stream output is redacted for secrets and appended to ``jobs/<job>/logs/<agent>.jsonl`` on the workshop disk.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

from .archil_client import redact_secrets
from .brains.base import (
    _WINDOWS_ENV_EXACT,
    _extract_error_text,
    _is_secret_env_name,
    resolve_cli_binary,
    spawn_argv,
)
from .models import LogEvent
from .preflight import PreflightError
from .workshop import append_log_event

_KEEP_ENV_EXACT = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "TERM",
        "SHELL",
        "TMPDIR",
        "CLAUDE_CONFIG_DIR",
        # Network plumbing, not Claude or Archil credentials: without it brains fail behind a proxy or TLS inspection.
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "NODE_EXTRA_CA_CERTS",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)
_KEEP_ENV_PREFIXES = ("LC_", "XDG_", "ELVES_")
_KEEP_ENV_UPPER = frozenset(name.upper() for name in _KEEP_ENV_EXACT) | _WINDOWS_ENV_EXACT


def _keep_env_var(name: str) -> bool:
    # Secret-looking names lose even when an allow rule matches (for example ELVES_*_API_KEY), as in filter_env().
    if os.name == "nt":
        upper = name.upper()
        allowed = upper in _KEEP_ENV_UPPER or upper.startswith(_KEEP_ENV_PREFIXES)
    else:
        allowed = name in _KEEP_ENV_EXACT or name.startswith(_KEEP_ENV_PREFIXES)
    return allowed and not _is_secret_env_name(name)


def clean_claude_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal environment for a Claude brain; unrelated user secrets are not inherited.

    The small Elves namespace is kept for non-secret orchestration settings needed by bridge/mock children.
    """
    src = os.environ if base is None else base
    return {key: value for key, value in src.items() if _keep_env_var(key)}


class ClaudeAuthProbeError(PreflightError):
    """``claude auth status`` itself failed, so whether Claude Code is logged in is unknown."""


_AUTH_PROBE_HINT = "Run `claude auth status` yourself to see what it reports, fix that, then retry."


def claude_login_method() -> str | None:
    """Auth method Claude Code uses once token variables are removed ('claude.ai' = the subscription login).

    ``None`` means Claude Code is not installed or reports no login. A probe that fails any other way raises
    ``ClaudeAuthProbeError`` naming the failure: callers word ``None`` as "not logged in", which would send a
    logged-in user to /login.
    """
    try:
        done = subprocess.run(
            spawn_argv([resolve_cli_binary("claude"), "auth", "status"]), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace", env=clean_claude_env(),
        )
    except FileNotFoundError:
        return None  # not installed: claude_auth_problem() says so
    except subprocess.TimeoutExpired as exc:
        raise ClaudeAuthProbeError(
            f"Could not check the Claude Code login: `claude auth status` did not answer within {exc.timeout}s.",
            _AUTH_PROBE_HINT,
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClaudeAuthProbeError(
            f"Could not check the Claude Code login: `claude auth status` could not run ({exc}).", _AUTH_PROBE_HINT
        ) from exc
    try:
        info = json.loads(done.stdout)
    except (TypeError, ValueError) as exc:
        # Redact before cutting, so the cut never leaves half a secret the redaction no longer recognises.
        said = redact_secrets(" ".join(f"{done.stdout or ''} {done.stderr or ''}".split()))[:200]
        detail = f": {said}" if said else ""
        raise ClaudeAuthProbeError(
            f"Could not check the Claude Code login: `claude auth status` exited {done.returncode} without a JSON "
            f"status{detail}.",
            _AUTH_PROBE_HINT,
        ) from exc
    if not isinstance(info, dict):  # valid JSON, but not the status object we expect
        return None
    return str(info.get("authMethod")) if info.get("loggedIn") else None


def write_mcp_config(
    directory: Path,
    *,
    elves_bin: str,
    job_id: str,
    agent: str,
    sandbox_id: str,
    cwd: str,
    env_file: str | None,
    team: list[str] | None = None,
) -> Path:
    args = ["bridge", "--job", job_id, "--agent", agent, "--sandbox", sandbox_id, "--cwd", cwd]
    if env_file:
        args += ["--env-file", env_file]
    if team:
        args += ["--team", ",".join(team)]
    path = Path(directory) / f"mcp-{agent}.json"
    path.write_text(json.dumps({"mcpServers": {"elves": {"command": elves_bin, "args": args}}}))
    return path


def build_claude_brain_cmd(
    prompt: str, mcp_config: Path, model: str = "sonnet", effort: str | None = None
) -> list[str]:
    """The ``claude`` command line for one brain. Never uses ``--bare`` (it drops the OAuth login).

    ``effort`` pins ``--effort`` so a run does not depend on the laptop user's own Claude Code settings.
    """
    cmd = [
        resolve_cli_binary("claude"), "-p", prompt,
        "--tools", "",
        "--mcp-config", str(mcp_config),
        "--strict-mcp-config",
        "--allowedTools", "mcp__elves__*",
        "--model", model,
        "--disable-slash-commands",
        "--output-format", "stream-json",
        "--verbose",
    ]
    if effort:
        cmd += ["--effort", effort]
    return cmd


@dataclass
class BrainSpec:
    agent: str
    command: list[str]
    cwd: str
    timeout_seconds: int = 1200
    env: dict[str, str] | None = None
    retry_on_zero_tools: bool = False
    brain_kind: str = "claude"
    stall_timeout_seconds: int | None = None
    parse_event: Callable[[str], list[Any]] | None = None
    detect_rate_limit: Callable[[str, int | None], str | None] | None = None


@dataclass
class BrainRunResult:
    agent: str
    exit_code: int | None = None
    duration_seconds: float = 0.0
    timed_out: bool = False
    cancelled: bool = False
    tool_calls: int = 0
    retries: int = 0
    no_tool_calls: bool = False  # a brain that must use tools never called one, even after its retry
    error: str | None = None
    tail: list[str] = field(default_factory=list)
    brain_kind: str = "claude"
    stalled: bool = False
    rate_limited: bool = False
    rate_limit_reason: str | None = None
    # Redacted stdout, newest lines kept when the brain is chatty: review verdicts are parsed out of it.
    output: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not (
            self.timed_out or self.cancelled or self.stalled or self.rate_limited or self.no_tool_calls
        )


# The longest one Elves tool call may legitimately take: the bridge's ``bash`` tool accepts timeouts up to
# 600 s (``bridge.MAX_BASH_TIMEOUT_SECONDS``). While a call is in flight the brain is waiting on its sandbox,
# not stalled, so the stall window grows by this much; the brain's overall timeout still applies.
TOOL_CALL_GRACE_SECONDS = 600
# ``BrainRunResult.output`` budget in bytes (kept from the end, where result frames and verdicts are).
OUTPUT_CAPTURE_BYTES = 2 * 1024 * 1024
_TOOL_ITEM_TYPES = frozenset(
    {"mcp_tool_call", "command_execution", "file_change", "function_call", "custom_tool_call", "local_shell_call"}
)


def _json_object(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _tool_flight(event: dict[str, Any] | None) -> tuple[int, int]:
    """``(started, finished)`` tool calls in one raw stream frame (Claude stream-json or Codex JSONL)."""
    if not event:
        return 0, 0
    kind = event.get("type")
    if kind in ("assistant", "user"):
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        wanted = "tool_use" if kind == "assistant" else "tool_result"
        count = sum(1 for b in blocks if isinstance(b, dict) and b.get("type") == wanted) if isinstance(blocks, list) else 0
        return (count, 0) if kind == "assistant" else (0, count)
    if kind in ("item.started", "item.completed"):
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if item.get("item_type", item.get("type")) in _TOOL_ITEM_TYPES:
            return (1, 0) if kind == "item.started" else (0, 1)
    return 0, 0


def _ended_successfully(lines: list[str]) -> bool:
    """True when the last result-like frame of the output reports success (Claude ``result`` or Codex turn)."""
    for line in reversed(lines):
        event = _json_object(line.strip())
        if event is None:
            continue
        kind = event.get("type")
        if kind == "result":
            return event.get("is_error") is False and event.get("subtype", "success") == "success"
        if kind == "turn.completed":
            return True
        if kind in ("turn.failed", "error"):
            return False
    return False


def _failure_detail(tail: list[str]) -> str:
    """Why a brain exited non-zero: the error its newest JSON frame carries, else the END of its last lines.

    Frames are long (one tool result can fill the budget), so the start of the last lines would show an old
    tool call and cut off the error Claude or Codex reports last.
    """
    for line in reversed(tail):
        stripped = line.strip()
        if _json_object(stripped) is None:
            continue  # plain text: a stderr warning printed after the result frame must not hide its error
        text = (_extract_error_text(stripped) or "").strip()
        if text and text != stripped:  # an error the frame carries, not a whole frame of an unknown type
            return " ".join(text.split())[:400]
    return " | ".join(tail[-3:])[-400:]


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


_HTTP_429_REASON_RE = re.compile(
    r"(?:http|status|code|error)[^\n]{0,16}\b429\b|\b429\s+(?:too many|rate|error)", re.IGNORECASE
)


def _default_rate_limit_reason(text: str, exit_code: int | None) -> str | None:
    """Return the first output line that looks like provider quota or rate limiting."""
    del exit_code
    for line in text.splitlines():
        candidate = _extract_error_text(line)
        if not candidate:
            continue
        lowered = candidate.lower()
        normalized = lowered.replace("-", " ").replace("_", " ")
        quota_problem = "quota" in normalized and any(
            term in normalized for term in ("exceed", "exhaust", "insufficient", "limit", "out of")
        )
        if (
            _HTTP_429_REASON_RE.search(candidate)
            or "rate limit" in normalized
            or "ratelimit" in lowered
            or "too many requests" in normalized
            or "usage limit" in normalized
            or quota_problem
        ):
            return candidate.strip()[:300]
    return None


def _event_data(event: Any) -> dict[str, Any]:
    """Best-effort mapping for dict, dataclass and simple object parser results."""
    if isinstance(event, dict):
        return event
    if is_dataclass(event) and not isinstance(event, type):
        return asdict(event)
    data = dict(vars(event)) if hasattr(event, "__dict__") else {}
    for key in ("type", "kind", "tool", "name", "args", "input", "ok", "result", "error", "is_error"):
        if key not in data and hasattr(event, key):
            data[key] = getattr(event, key)
    return data


def _event_args(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {key: (item[:120] if isinstance(item, str) else item) for key, item in value.items()}
    if value is None:
        return {}
    return {"value": str(value)[:120]}


def _log_custom_event(disk: Any, job_id: str, agent: str, event: Any) -> int:
    """Log one parser-supplied event and return one when it represents a tool invocation."""
    data = _event_data(event)
    if not data:
        return 0
    if data.get("type") in ("assistant", "result"):
        return _log_stream_event(disk, job_id, agent, data)

    kind = str(data.get("kind") or data.get("type") or "").lower().replace("-", "_")
    tool_name = str(data.get("tool") or data.get("name") or "tool").replace("mcp__elves__", "")
    is_result = "result" in kind
    is_tool = bool(kind and "tool" in kind) or kind == "function_call"
    if not is_result and (is_tool or data.get("tool") or data.get("name")):
        append_log_event(
            disk,
            job_id,
            LogEvent(
                ts_ms=int(time.time() * 1000),
                agent=agent,
                tool=tool_name,
                args=_event_args(data.get("args") if "args" in data else data.get("input")),
                kind="stream",
            ),
        )
        return 1
    if is_result:
        append_log_event(
            disk,
            job_id,
            LogEvent(
                ts_ms=int(time.time() * 1000),
                agent=agent,
                tool="result",
                ok=bool(data.get("ok", not data.get("is_error", False))),
                # An adapter's BrainEvent keeps the result text in ``text``.
                args={"result": str(data.get("result") or data.get("text") or data.get("error") or "")[:300]},
                kind="stream",
            ),
        )
    return 0


def _log_stream_event(disk: Any, job_id: str, agent: str, event: dict[str, Any]) -> int:
    """Log one stream-json event; returns the number of tool calls it contained."""
    tool_calls = 0
    kind = event.get("type")
    if kind == "assistant":
        for block in event.get("message", {}).get("content", []):
            if block.get("type") == "tool_use":
                tool_calls += 1
                name = str(block.get("name", "?")).replace("mcp__elves__", "")
                args = {k: (v[:120] if isinstance(v, str) else v) for k, v in (block.get("input") or {}).items()}
                append_log_event(
                    disk,
                    job_id,
                    LogEvent(ts_ms=int(time.time() * 1000), agent=agent, tool=name, args=args, kind="stream"),
                )
    elif kind == "result":
        append_log_event(
            disk,
            job_id,
            LogEvent(
                ts_ms=int(time.time() * 1000),
                agent=agent,
                tool="result",
                ok=not event.get("is_error", False),
                args={"result": str(event.get("result", ""))[:300]},
                kind="stream",
            ),
        )
    return tool_calls


def _run_once(spec: BrainSpec, disk: Any, job_id: str, cancel_event: threading.Event | None) -> BrainRunResult:
    result = BrainRunResult(agent=spec.agent, brain_kind=spec.brain_kind)
    start = time.monotonic()
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.put(line)
        except Exception as exc:  # a dead reader must still end the run, not turn into a timeout
            lines.put(f"[elves] stdout reader failed: {type(exc).__name__}: {exc}\n")
        finally:
            lines.put(None)

    if cancel_event is not None and cancel_event.is_set():
        result.cancelled = True
        result.error = "cancelled"
        return result

    command = spawn_argv(spec.command)  # on Windows, never through cmd.exe (it cuts multi-line prompts short)
    # Start the brain right before `try`: a Ctrl+C landing between the two would orphan the process.
    proc = subprocess.Popen(
        command,
        cwd=spec.cwd,
        env=spec.env if spec.env is not None else clean_claude_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        # Claude writes UTF-8 whatever the locale (cp1252 on Windows would choke on bytes such as 0x9D in "❌").
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    output_lines: deque[str] = deque()
    output_bytes = 0
    try:
        threading.Thread(target=pump, daemon=True).start()
        deadline = start + spec.timeout_seconds
        last_activity = start  # last tool call started or finished
        in_flight = 0  # tool calls started and not finished yet
        done = False
        while not done:
            if cancel_event is not None and cancel_event.is_set():
                result.cancelled = True
                result.error = "cancelled"
                _stop(proc)
                break
            if time.monotonic() > deadline:
                result.timed_out = True
                result.error = f"timed out after {spec.timeout_seconds}s"
                _stop(proc)
                break
            if spec.stall_timeout_seconds is not None:
                # A long `bash` call (tests, installs) is not a stall: allow it up to the bridge's own tool limit.
                stall_limit = spec.stall_timeout_seconds + (TOOL_CALL_GRACE_SECONDS if in_flight else 0)
                if (time.monotonic() - last_activity) > stall_limit:
                    result.stalled = True
                    result.error = (
                        f"stalled: a tool call made no progress for {stall_limit}s"
                        if in_flight
                        else f"stalled: no tool calls for {spec.stall_timeout_seconds}s"
                    )
                    _stop(proc)
                    break
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                done = True
                break
            clean = redact_secrets(line.rstrip("\n"))
            result.tail = (result.tail + [clean])[-8:]
            output_lines.append(clean)
            output_bytes += len(clean) + 1
            while output_bytes > OUTPUT_CAPTURE_BYTES and len(output_lines) > 1:
                output_bytes -= len(output_lines.popleft()) + 1
            raw_event = _json_object(clean)
            started, finished = _tool_flight(raw_event)
            in_flight = max(0, in_flight + started - finished)
            if started or finished:
                last_activity = time.monotonic()
            tool_calls = 0
            if spec.parse_event is not None:
                parsed = spec.parse_event(clean)
                if parsed is None:
                    events = []
                elif isinstance(parsed, (list, tuple)):
                    events = list(parsed)
                else:
                    events = [parsed]
                for event in events:
                    tool_calls += _log_custom_event(disk, job_id, spec.agent, event)
            elif raw_event is not None:
                tool_calls = _log_stream_event(disk, job_id, spec.agent, raw_event)
            if tool_calls:
                result.tool_calls += tool_calls
                last_activity = time.monotonic()
        if done and proc.poll() is None:
            try:  # EOF: let the process finish exiting instead of SIGTERM-ing it in that window
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    finally:  # also on an exception or Ctrl+C (Santa's repair brain runs in the main thread)
        if proc.poll() is None:
            _stop(proc)
    result.output = "\n".join(output_lines)
    result.exit_code = proc.returncode
    result.duration_seconds = round(time.monotonic() - start, 2)
    if result.exit_code not in (0, None) and not result.error:
        result.error = f"exit code {result.exit_code}: {_failure_detail(result.tail)}"
    detector = spec.detect_rate_limit or _default_rate_limit_reason
    # A run that exited 0 on a successful final result is a success, whatever words its last lines contain.
    succeeded = result.exit_code == 0 and not result.error and _ended_successfully(result.tail)
    reason = None if succeeded else detector("\n".join(result.tail), result.exit_code)
    if reason:
        result.rate_limited = True
        result.rate_limit_reason = reason
        if not result.error:
            result.error = f"rate limited: {reason}"
    return result


def run_brain(spec: BrainSpec, disk: Any, job_id: str, cancel_event: threading.Event | None = None) -> BrainRunResult:
    result = _run_once(spec, disk, job_id, cancel_event)
    if spec.retry_on_zero_tools and result.tool_calls == 0 and not (
        result.timed_out or result.cancelled or result.stalled or result.rate_limited
    ):
        retry = _run_once(spec, disk, job_id, cancel_event)
        retry.retries = 1
        retry.duration_seconds = round(retry.duration_seconds + result.duration_seconds, 2)
        if retry.ok and retry.tool_calls == 0:
            # Twice without a single tool call: the MCP bridge never came up, so nothing was done in the sandbox.
            retry.no_tool_calls = True
            retry.error = "finished twice without calling any Elves tool (did the MCP bridge start?)"
        return retry
    return result


def _drain_threads(threads: list[threading.Thread]) -> None:
    """Wait for every started worker thread to exit, ignoring secondary Ctrl+C until cleanup is safe."""
    for thread in threads:
        started_ev = getattr(thread, "_started", None)
        deadline = time.monotonic() + 0.05
        while started_ev is not None and not started_ev.is_set() and time.monotonic() < deadline:
            try:
                started_ev.wait(timeout=max(0.001, deadline - time.monotonic()))
            except KeyboardInterrupt:
                pass
        while thread.is_alive():
            try:
                thread.join(timeout=0.1)
            except KeyboardInterrupt:
                pass


def run_cancel_safe(
    items: list[Any],
    worker_fn: Callable[[Any], None],
    cancel_event: threading.Event,
    *,
    max_concurrent: int | None = None,
    name_fn: Callable[[Any], str] | None = None,
    on_cancel: Callable[[], None] | None = None,
) -> None:
    """Run ``worker_fn(item)`` concurrently while ensuring every started thread is joined before cancellation unwinds."""
    if not items:
        return
    workers = len(items) if max_concurrent is None else max(1, min(len(items), max_concurrent))
    sem = threading.Semaphore(workers)
    start_gate = threading.Event()
    threads: list[threading.Thread] = []
    started_threads: list[threading.Thread] = []

    def runner(item: Any) -> None:
        while not start_gate.wait(timeout=0.05):
            if cancel_event.is_set():
                return
        if cancel_event.is_set():
            return
        acquired = False
        while not cancel_event.is_set():
            if sem.acquire(timeout=0.05):
                acquired = True
                break
        if not acquired or cancel_event.is_set():
            if acquired:
                sem.release()
            return
        try:
            worker_fn(item)
        finally:
            sem.release()

    for idx, item in enumerate(items):
        threads.append(
            threading.Thread(
                target=runner,
                args=(item,),
                name=name_fn(item) if name_fn is not None else f"elves-worker-{idx}",
            )
        )

    try:
        for thread in threads:
            if cancel_event.is_set():
                break
            started_threads.append(thread)
            thread.start()
        start_gate.set()
        for thread in started_threads:
            while thread.is_alive():
                thread.join(timeout=0.1)
    except BaseException:
        cancel_event.set()
        start_gate.set()
        try:
            if on_cancel is not None:
                try:
                    on_cancel()
                except KeyboardInterrupt:
                    pass
        finally:
            _drain_threads(started_threads)
        raise


def run_brains_parallel(
    specs: list[BrainSpec],
    disk: Any,
    job_id: str,
    cancel_event: threading.Event | None = None,
    max_concurrent: int | None = None,
) -> dict[str, BrainRunResult]:
    """Run every brain concurrently, optionally bounded; returns results keyed by agent name."""
    if not specs:
        return {}
    cancel_event = cancel_event or threading.Event()
    out: dict[str, BrainRunResult] = {}
    out_lock = threading.Lock()

    def run_one(spec: BrainSpec) -> None:
        try:
            res = run_brain(spec, disk, job_id, cancel_event)
        except Exception as exc:  # never lose the other results
            res = BrainRunResult(agent=spec.agent, exit_code=-1, error=f"{type(exc).__name__}: {exc}")
        with out_lock:
            out[spec.agent] = res

    run_cancel_safe(
        specs,
        run_one,
        cancel_event,
        max_concurrent=max_concurrent,
        name_fn=lambda spec: f"elves-brain-{spec.agent}",
    )
    return {spec.agent: out[spec.agent] for spec in specs if spec.agent in out}
