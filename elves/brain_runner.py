"""Run agent "brains" (Claude Code processes or mock elves) in parallel on the laptop.

Stream output is redacted for secrets and appended to ``jobs/<job>/logs/<agent>.jsonl`` on the workshop disk.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .archil_client import redact_secrets
from .models import LogEvent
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
    }
)
_KEEP_ENV_PREFIXES = ("LC_", "XDG_", "ELVES_")


def _keep_env_var(name: str) -> bool:
    return name in _KEEP_ENV_EXACT or name.startswith(_KEEP_ENV_PREFIXES)


def clean_claude_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal environment for a Claude brain; unrelated user secrets are not inherited.

    The small Elves namespace is kept for non-secret orchestration settings needed by bridge/mock children.
    """
    src = os.environ if base is None else base
    return {key: value for key, value in src.items() if _keep_env_var(key)}


def claude_login_method() -> str | None:
    """Auth method Claude Code uses once token variables are removed ('claude.ai' = the subscription login)."""
    try:
        done = subprocess.run(
            ["claude", "auth", "status"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace", env=clean_claude_env(),
        )
        info = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return str(info.get("authMethod")) if info.get("loggedIn") else None


def write_mcp_config(
    directory: Path, *, elves_bin: str, job_id: str, agent: str, sandbox_id: str, cwd: str, env_file: str | None
) -> Path:
    args = ["bridge", "--job", job_id, "--agent", agent, "--sandbox", sandbox_id, "--cwd", cwd]
    if env_file:
        args += ["--env-file", env_file]
    path = Path(directory) / f"mcp-{agent}.json"
    path.write_text(json.dumps({"mcpServers": {"elves": {"command": elves_bin, "args": args}}}))
    return path


def build_claude_brain_cmd(prompt: str, mcp_config: Path, model: str = "sonnet") -> list[str]:
    """The ``claude`` command line for one brain. Never uses ``--bare`` (it drops the OAuth login)."""
    return [
        "claude", "-p", prompt,
        "--tools", "",
        "--mcp-config", str(mcp_config),
        "--strict-mcp-config",
        "--allowedTools", "mcp__elves__*",
        "--model", model,
        "--output-format", "stream-json",
        "--verbose",
    ]


@dataclass
class BrainSpec:
    agent: str
    command: list[str]
    cwd: str
    timeout_seconds: int = 1200
    env: dict[str, str] | None = None
    retry_on_zero_tools: bool = False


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

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.cancelled and not self.no_tool_calls


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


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
    result = BrainRunResult(agent=spec.agent)
    start = time.monotonic()
    proc = subprocess.Popen(
        spec.command,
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

    try:
        threading.Thread(target=pump, daemon=True).start()
        deadline = start + spec.timeout_seconds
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
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if line is None:
                done = True
                break
            clean = redact_secrets(line.rstrip("\n"))
            result.tail = (result.tail + [clean])[-8:]
            try:
                event = json.loads(clean)
            except ValueError:
                continue
            if isinstance(event, dict):
                result.tool_calls += _log_stream_event(disk, job_id, spec.agent, event)
        if done and proc.poll() is None:
            try:  # EOF: let the process finish exiting instead of SIGTERM-ing it in that window
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    finally:  # also on an exception or Ctrl+C (Santa's repair brain runs in the main thread)
        if proc.poll() is None:
            _stop(proc)
    result.exit_code = proc.returncode
    result.duration_seconds = round(time.monotonic() - start, 2)
    if result.exit_code not in (0, None) and not result.error:
        result.error = f"exit code {result.exit_code}: {' | '.join(result.tail[-3:])[:400]}"
    return result


def run_brain(spec: BrainSpec, disk: Any, job_id: str, cancel_event: threading.Event | None = None) -> BrainRunResult:
    result = _run_once(spec, disk, job_id, cancel_event)
    if spec.retry_on_zero_tools and result.tool_calls == 0 and not (result.timed_out or result.cancelled):
        retry = _run_once(spec, disk, job_id, cancel_event)
        retry.retries = 1
        retry.duration_seconds = round(retry.duration_seconds + result.duration_seconds, 2)
        if retry.ok and retry.tool_calls == 0:
            retry.no_tool_calls = True
            retry.error = "finished twice without calling any Elves tool (did the MCP bridge start?)"
        return retry
    return result


def run_brains_parallel(
    specs: list[BrainSpec], disk: Any, job_id: str, cancel_event: threading.Event | None = None
) -> dict[str, BrainRunResult]:
    """Run every brain concurrently; returns results keyed by agent name."""
    if not specs:
        return {}
    cancel_event = cancel_event or threading.Event()
    out: dict[str, BrainRunResult] = {}
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        futures = {spec.agent: pool.submit(run_brain, spec, disk, job_id, cancel_event) for spec in specs}
        try:
            for agent, fut in futures.items():
                try:
                    out[agent] = fut.result()
                except Exception as exc:  # never lose the other results
                    out[agent] = BrainRunResult(agent=agent, exit_code=-1, error=f"{type(exc).__name__}: {exc}")
        except BaseException:
            # Ctrl+C or SIGTERM: tell every brain to stop *before* the pool waits for them on exit.
            cancel_event.set()
            raise
    return out
