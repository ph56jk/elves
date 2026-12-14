"""``elves hands``: one Archil sandbox as the only hands of an interactive Claude Code session.

Safe-hands mode is the smallest useful piece of Elves: no Santa, no plan, no team. The CLI creates one labelled,
TTL-limited Archil sandbox and starts Claude Code interactively with every built-in tool removed (``--tools ""``),
only the Elves MCP bridge configured (``--strict-mcp-config``) and only the bridge's tools allowed
(``--allowedTools "mcp__elves__*"``). Every command, file edit, install and test the model asks for runs in the
sandbox; nothing the agent writes executes on the laptop.

When the session ends, Elves commits ``/work`` (uncommitted files included) to a ``hands-snapshot`` branch, writes a
git bundle to the job's folder on the workshop disk (``elves pull <job>`` imports it without running agent code)
and deletes the sandbox. ``--print-config`` prints the same bridge as a standard ``mcpServers`` JSON block for any
other MCP client and holds the sandbox until Enter or Ctrl+C.
"""

from __future__ import annotations

import json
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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import typer
from rich.console import Console
from rich.text import Text

from .config import Settings
from .preflight import PreflightError

HANDS_AGENT = "hands"
HANDS_MODE = "hands"
HANDS_TOOLS = "mcp__elves__*"
WORK = "/work"
MOUNT = "/workshop"
SNAPSHOT_BRANCH = "hands-snapshot"
DEFAULT_TTL_MINUTES = 120
MAX_TTL_MINUTES = 24 * 60
SETUP_TIMEOUT_SECONDS = 300
SNAPSHOT_TIMEOUT_SECONDS = 180
CHILD_STOP_SECONDS = 10.0
EXIT_CANCELLED = 130

# Added to the brain allowlist for an interactive terminal: display settings and the network plumbing Claude Code
# needs behind a proxy. None of them is a credential, and filter_env() still drops any secret-looking name.
HANDS_ENV_EXTRA = (
    "CLAUDE_CONFIG_DIR",
    "COLORTERM",
    "TERM_PROGRAM",
    "TERM_PROGRAM_VERSION",
    "NO_COLOR",
    "FORCE_COLOR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)

# Prepares /work inside the sandbox: git identity, the result folder on the job mount, and either a clone of
# ELVES_REPO (its stored remote loses any URL credentials) or a fresh repository with one empty commit, so the exit
# snapshot always has a parent and `elves pull` gets a normal checkout.
SETUP_SCRIPT = """set -e
git config --global user.name "elves hands"
git config --global user.email hands@elves.local
git config --global init.defaultBranch main
mkdir -p "$ELVES_MOUNT/result"
if [ -n "$ELVES_REPO" ]; then
  git clone -q -- "$ELVES_REPO" "$ELVES_WORK"
  if [ "$ELVES_REPO" != "$ELVES_REPO_PUBLIC" ]; then
    git -C "$ELVES_WORK" remote set-url origin "$ELVES_REPO_PUBLIC"
  fi
else
  mkdir -p "$ELVES_WORK"
  git init -q "$ELVES_WORK"
  git -C "$ELVES_WORK" commit -q --allow-empty -m "elves hands: empty start"
fi
"""

# Saves /work at the end of a session without touching the checked-out branch or the index: a private index file
# collects every non-ignored file, the tree is committed on top of HEAD to ELVES_BRANCH, and `git bundle --all`
# writes every ref to the job mount (seen on the disk as jobs/<job>/export/repo.bundle). Prints the snapshot id.
SNAPSHOT_SCRIPT = """set -e
cd "$ELVES_WORK" 2>/dev/null || { echo "$ELVES_WORK does not exist" >&2; exit 3; }
git rev-parse --git-dir >/dev/null 2>&1 || { echo "$ELVES_WORK is not a git repository" >&2; exit 3; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
GIT_INDEX_FILE="$tmp/index" git add -A
tree=$(GIT_INDEX_FILE="$tmp/index" git write-tree)
export GIT_AUTHOR_NAME="elves hands" GIT_AUTHOR_EMAIL=hands@elves.local
export GIT_COMMITTER_NAME="elves hands" GIT_COMMITTER_EMAIL=hands@elves.local
message="elves hands: snapshot of $ELVES_WORK at session end"
if parent=$(git rev-parse -q --verify HEAD); then
  if [ "$(git rev-parse "HEAD^{tree}")" = "$tree" ]; then
    snap=$parent
  else
    snap=$(git commit-tree "$tree" -p "$parent" -m "$message")
  fi
else
  snap=$(git commit-tree "$tree" -m "$message")
fi
git update-ref "refs/heads/$ELVES_BRANCH" "$snap"
mkdir -p "$(dirname "$ELVES_BUNDLE")"
git bundle create "$ELVES_BUNDLE" --all 2>/dev/null
echo "$snap"
"""

_SHA = re.compile(r"[0-9a-f]{7,64}")


class HandsError(PreflightError):
    """A safe-hands session cannot start; ``hint`` says what to do next."""


@dataclass
class HandsOptions:
    """What the user asked for on the command line."""

    prompt: str | None = None
    print_config: bool = False
    repo_url: str | None = None
    port: int | None = None
    ttl_minutes: int = DEFAULT_TTL_MINUTES
    model: str | None = None
    keep: bool = False
    snapshot: bool = True
    keep_awake: bool = True

    def validate(self) -> None:
        if not 1 <= self.ttl_minutes <= MAX_TTL_MINUTES:
            raise HandsError(f"--ttl must be between 1 and {MAX_TTL_MINUTES} minutes; got {self.ttl_minutes}.")
        if self.port is not None and not 1 <= self.port <= 65535:
            raise HandsError(f"--port must be between 1 and 65535; got {self.port}.")
        if self.repo_url is not None and not self.repo_url.strip():
            raise HandsError("--repo must not be empty.")
        if self.prompt is not None:
            if not self.prompt.strip():
                raise HandsError("PROMPT must not be empty; leave it out to start with an empty session.")
            if self.prompt.lstrip().startswith("-"):
                raise HandsError("PROMPT must not start with '-' (Claude Code would read it as an option).")
        if self.print_config and self.prompt is not None:
            raise HandsError(
                "PROMPT starts an interactive Claude Code session, so it cannot be combined with --print-config.",
                "Type the first message into your MCP client instead.",
            )
        if self.print_config and self.model is not None:
            raise HandsError(
                "--model selects the model of the Claude Code session that `elves hands` starts; "
                "with --print-config your MCP client chooses its own model.",
            )


@dataclass
class HandsResult:
    """What happened in one safe-hands session."""

    job_id: str
    status: str = "starting"  # done | kept | failed | cancelled
    sandbox_id: str | None = None
    exit_code: int = 0
    deleted: bool = False
    kept: bool = False
    leftover_sandboxes: list[str] = field(default_factory=list)
    snapshot_commit: str | None = None
    bundle_key: str | None = None
    app_url: str | None = None
    config: dict[str, Any] | None = None
    duration_seconds: float = 0.0
    cost_usd: float | None = None
    error: str | None = None


# ----------------------------------------------------------------------------- building blocks


def hands_mcp_config(elves_bin: str, *, job_id: str, sandbox_id: str, env_file: str | None) -> dict[str, Any]:
    """The standard ``mcpServers`` block that starts ``elves bridge`` for the hands sandbox (no secret values)."""
    from .brains.base import bridge_args, mcp_server_config

    return mcp_server_config(
        elves_bin, bridge_args(job_id, HANDS_AGENT, sandbox_id, WORK, env_file, team=[HANDS_AGENT])
    )


def hands_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal environment for the interactive ``claude`` process: no ARCHIL_*, ANTHROPIC_* or other secrets."""
    from .brains.base import filter_env

    return filter_env(base, extra_exact=HANDS_ENV_EXTRA)


def build_hands_claude_cmd(
    mcp_config: Path | str, *, system_prompt: str, prompt: str | None = None, model: str | None = None
) -> list[str]:
    """Interactive Claude Code whose only tools are the Elves bridge's. Never ``-p``, ``--bare`` or a skip flag.

    The optional first message comes right after ``claude``: ``--tools``, ``--mcp-config`` and ``--allowedTools``
    take several values, so an operand after them could be read as one more value.
    """
    command = ["claude"]
    if prompt:
        command.append(prompt)
    command += [
        "--tools", "",
        "--mcp-config", str(mcp_config),
        "--strict-mcp-config",
        "--allowedTools", HANDS_TOOLS,
        "--append-system-prompt", system_prompt,
    ]
    if model:
        command += ["--model", model]
    return command


def display_command(command: list[str]) -> str:
    """The command line for people: the long system prompt is shown as a placeholder."""
    shown = list(command)
    if "--append-system-prompt" in shown:
        index = shown.index("--append-system-prompt") + 1
        if index < len(shown):
            shown[index] = "<safe-hands brief>"
    return shlex.join(shown)


def hands_system_prompt(
    *,
    job_id: str,
    ttl_minutes: int,
    repo_url: str | None = None,
    app_url: str | None = None,
    port: int | None = None,
    snapshot: bool = True,
    keep: bool = False,
) -> str:
    """Appended to Claude Code's system prompt so the model knows where its hands are."""
    from .archil_client import redact_url_userinfo

    where = f"a clone of {redact_url_userinfo(repo_url)}" if repo_url else "a fresh git repository on branch main"
    lines = [
        "# Elves safe-hands mode",
        "You have no local tools in this session. Your only tools are the Elves MCP tools (mcp__elves__*): bash, "
        "read_file, write_file, edit_file, list_files, grep, chat_say, chat_read and board_update.",
        "Every one of them acts inside one disposable Archil sandbox (Debian bookworm with Node.js 24, Python 3 and "
        "git), never on the user's computer. You cannot see or change the user's local files; if you need one, "
        "ask the user to paste it.",
        f"Your working directory in the sandbox is {WORK}: {where}. Commit your work with git as you go.",
        "bash runs one command per call (timeout_seconds up to 600). Start servers in the background, for example "
        "`nohup npm start > /tmp/server.log 2>&1 &`, then check them with curl.",
    ]
    if app_url and port:
        lines.append(
            f"Sandbox port {port} is public at {app_url}: make servers listen on 0.0.0.0:{port} and give the user "
            "that URL."
        )
    else:
        lines.append("No sandbox port is public in this session; test servers from inside the sandbox with curl.")
    if keep:
        end = f"The sandbox stays up after the session until its time limit ({ttl_minutes} minutes after start)."
    else:
        end = f"The sandbox is deleted when the session ends ({ttl_minutes} minutes after start at the latest)."
    if snapshot:
        end += (
            f" At exit Elves saves {WORK} (uncommitted changes too, but not .gitignored files) as branch "
            f"{SNAPSHOT_BRANCH} in a git bundle the user can import with `elves pull {job_id}`."
        )
    lines.append(end)
    lines.append(f"board_update shows your progress to anyone running `elves watch {job_id}`.")
    return "\n".join(lines)


def env_file_gaps(settings: Settings, env_file: Path | str) -> list[str]:
    """Settings this command uses that ``env_file`` alone would not give a bridge started by another MCP client."""
    from dotenv import dotenv_values

    path = Path(env_file)
    try:
        values = dotenv_values(path) if path.is_file() else {}
    except (OSError, UnicodeDecodeError):
        values = {}

    def clean(name: str, default: str | None = None) -> str | None:
        value = values.get(name)
        value = value.strip() if isinstance(value, str) else None
        return value or default

    gaps = []
    for name, used, default in (
        ("ARCHIL_API_KEY", settings.archil_api_key, None),
        ("ARCHIL_REGION", settings.archil_region, Settings().archil_region),
        ("ELVES_DISK_ID", settings.elves_disk_id, None),
    ):
        if used and clean(name, default) != used:
            gaps.append(name)
    return gaps


def prepare_workdir(box: Any, repo_url: str | None) -> None:
    """Set up ``/work`` in the sandbox: a clone of ``repo_url`` or a fresh repository."""
    from .archil_client import exec_with_retry, redact_secrets, redact_url_userinfo

    env = {
        "ELVES_SCRIPT": SETUP_SCRIPT,
        "ELVES_WORK": WORK,
        "ELVES_MOUNT": MOUNT,
        "ELVES_REPO": repo_url or "",
        "ELVES_REPO_PUBLIC": redact_url_userinfo(repo_url) if repo_url else "",
    }
    res = exec_with_retry(box, 'sh -c "$ELVES_SCRIPT"', env=env, timeout_seconds=SETUP_TIMEOUT_SECONDS)
    if res.exit_code != 0:
        detail = redact_secrets(" ".join((res.stderr or res.stdout or "").split()))[:400] or f"exit {res.exit_code}"
        if repo_url:
            raise HandsError(
                f"Could not clone {redact_url_userinfo(repo_url)} into {WORK} (exit {res.exit_code}): {detail}",
                "The clone runs inside the sandbox, so local SSH keys and credential helpers are not available: "
                "use an HTTPS URL the sandbox can read.",
            )
        raise HandsError(f"Could not prepare {WORK} in the sandbox (exit {res.exit_code}): {detail}")


def snapshot_workdir(box: Any) -> str:
    """Commit ``/work`` to ``hands-snapshot`` and write ``export/repo.bundle``; returns the snapshot id ('' if unknown)."""
    from .archil_client import exec_with_retry, redact_secrets
    from .pull import bundle_path_in_sandbox

    env = {
        "ELVES_SCRIPT": SNAPSHOT_SCRIPT,
        "ELVES_WORK": WORK,
        "ELVES_BRANCH": SNAPSHOT_BRANCH,
        "ELVES_BUNDLE": bundle_path_in_sandbox(MOUNT),
    }
    res = exec_with_retry(box, 'sh -c "$ELVES_SCRIPT"', env=env, timeout_seconds=SNAPSHOT_TIMEOUT_SECONDS)
    if res.exit_code != 0:
        detail = redact_secrets(" ".join((res.stderr or res.stdout or "").split()))[:300]
        raise RuntimeError(detail or f"exit {res.exit_code}")
    words = (res.stdout or "").split()
    return words[-1] if words and _SHA.fullmatch(words[-1]) else ""


# ----------------------------------------------------------------------------- signals and the child process


def _main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def _raise_interrupt(*_: Any) -> None:
    raise KeyboardInterrupt()


def _terminate_as_interrupt() -> Callable[[], None]:
    """Turn SIGTERM and SIGHUP into KeyboardInterrupt so cleanup runs; returns a function restoring the handlers."""
    if not _main_thread():
        return lambda: None
    previous: dict[Any, Any] = {}
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.signal(sig, _raise_interrupt)
        except (OSError, ValueError):
            continue

    def restore() -> None:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)

    return restore


def _leave_ctrl_c_to_child() -> Callable[[], None]:
    """While Claude Code runs, Ctrl+C is its key: this process ignores SIGINT with a Python handler.

    A Python-level handler (unlike ``SIG_IGN``) is reset to the default action when the child is executed, so the
    child keeps normal Ctrl+C behaviour.
    """
    if not _main_thread():
        return lambda: None
    previous = signal.signal(signal.SIGINT, lambda *_: None)

    def restore() -> None:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)

    return restore


def _stop_child(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=CHILD_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def launch_interactive(command: list[str], *, cwd: str, env: dict[str, str]) -> int:
    """Run Claude Code in the foreground with the terminal; returns its exit code.

    SIGTERM or SIGHUP to this process (turned into KeyboardInterrupt) stops the child before cleanup starts.
    """
    from .brains.base import spawn_argv, which_absolute

    # Absolute PATH entries only: the current folder may hold an agent-written claude.exe.
    executable = which_absolute(command[0], path=env.get("PATH")) or command[0]
    # On Windows never through an npm claude.cmd: cmd.exe would cut a multi-line first message and drop the later
    # flags, --tools "" (no local tools) and --strict-mcp-config among them.
    argv = spawn_argv([executable, *command[1:]])
    restore = _leave_ctrl_c_to_child()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env)
        try:
            return proc.wait()
        except BaseException:
            _stop_child(proc)
            raise
    finally:
        restore()


def wait_until_released(ttl_seconds: int) -> str:
    """Hold the sandbox for another MCP client: until Enter or Ctrl+C, or until the TTL without a terminal."""
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if interactive:
        try:
            input()
        except EOFError:
            return "eof"
        return "enter"
    deadline = time.monotonic() + max(0, ttl_seconds)
    while time.monotonic() < deadline:
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    return "ttl"


# ----------------------------------------------------------------------------- the session


def _now_ms() -> int:
    return int(time.time() * 1000)


def _format_duration(seconds: float) -> str:
    seconds = int(round(max(0.0, seconds)))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


class _Session:
    """State of one ``elves hands`` run, so ``finish`` can clean up whatever got created."""

    def __init__(
        self,
        settings: Settings,
        options: HandsOptions,
        *,
        client: Any,
        disk: Any,
        job_id: str,
        out: Console,
        err: Console,
    ) -> None:
        self.settings = settings
        self.options = options
        self.client = client
        self.disk = disk
        self.job_id = job_id
        self.out = out
        self.err = err
        self.token = secrets.token_hex(4)
        self.ttl_seconds = options.ttl_minutes * 60
        self.started = time.monotonic()
        self.box: Any = None
        self.create_attempted = False
        self.workdir_ready = False
        self.tmpdir: Path | None = None
        self.meta: Any = None
        self.usage: Any = None
        self.result = HandsResult(job_id=job_id)

    # Human-readable lines go to stderr with --print-config, so stdout carries only the JSON config.
    def say(self, text: str, style: str | None = "bold cyan", prefix: str = ">> ") -> None:
        console = self.err if self.options.print_config else self.out
        try:
            console.print(Text(prefix + text, style=style or ""), soft_wrap=True)
        except (OSError, ValueError):  # the terminal went away (SIGHUP); cleanup must go on
            pass

    def warn(self, text: str) -> None:
        self.say(text, style="yellow", prefix="!! ")

    def _write_meta(self, **changes: Any) -> None:
        from .workshop import write_job_meta

        if self.meta is None:
            return
        for key, value in changes.items():
            setattr(self.meta, key, value)
        if self.usage is not None:
            self.meta.sandboxes = [self.usage]
        try:
            write_job_meta(self.disk, self.meta)
        except Exception as exc:  # the disk is bookkeeping here; never let it break the session or cleanup
            self.warn(f"Could not update meta.json on the workshop disk ({type(exc).__name__}).")

    def _board(self, status: str, summary: str) -> None:
        from .workshop import update_board

        try:
            update_board(self.disk, self.job_id, HANDS_AGENT, status, summary)
        except Exception as exc:
            self.warn(f"Could not update the board on the workshop disk ({type(exc).__name__}).")

    # ------------------------------------------------------------------ start
    def start(self) -> None:
        from .archil_client import DEFAULT_IMAGE, DEFAULT_MEM_MIB, DEFAULT_VCPU, create_elf_sandbox
        from .models import JobMetadata, SandboxUsage
        from .orchestrator import sandbox_name
        from .workshop import write_task

        options = self.options
        task = _task_text(options)
        write_task(self.disk, self.job_id, task)
        self.meta = JobMetadata(
            job_id=self.job_id,
            task=task,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            mode=HANDS_MODE,
            elves_count=1,
            status="starting",
            team={HANDS_AGENT: "mcp client" if options.print_config else "claude"},
        )
        self._write_meta()
        self.say(f"Safe hands: job {self.job_id}")

        requested_ms = _now_ms()
        self.create_attempted = True
        self.box = create_elf_sandbox(
            self.client,
            self.disk,
            name=sandbox_name(self.job_id, ""),
            job_id=self.job_id,
            agent=HANDS_AGENT,
            max_ttl_seconds=self.ttl_seconds,
            extra_labels={"run": self.token, "mode": HANDS_MODE},
        )
        self.result.sandbox_id = str(getattr(self.box, "id", "") or "")
        self.usage = SandboxUsage(
            agent=HANDS_AGENT,
            sandbox_id=self.result.sandbox_id,
            vcpu=DEFAULT_VCPU,
            mem_mib=DEFAULT_MEM_MIB,
            started_ms=requested_ms,
            max_ttl_seconds=self.ttl_seconds,
        )
        self._write_meta()
        self.say(
            f"Sandbox {self.result.sandbox_id}: {DEFAULT_IMAGE}, {DEFAULT_VCPU} vCPU, {DEFAULT_MEM_MIB // 1024} GiB, "
            f"labels app=elves job={self.job_id} agent={HANDS_AGENT}; Archil deletes it after "
            f"{options.ttl_minutes} min at the latest."
        )

        prepare_workdir(self.box, options.repo_url)
        self.workdir_ready = True
        if options.repo_url:
            from .archil_client import redact_url_userinfo

            self.say(f"{WORK}: clone of {redact_url_userinfo(options.repo_url)}")
        else:
            self.say(f"{WORK}: fresh git repository (branch main)")

        if options.port is not None:
            from .archil_client import expose_port_url

            try:
                self.result.app_url = expose_port_url(self.box, options.port)
                self.say(f"Port {options.port} is public at {self.result.app_url}", style="bold green")
            except Exception as exc:
                self.warn(f"Could not expose port {options.port} ({type(exc).__name__}: {exc}); continuing without it.")
        self._write_meta(status="running", app_url=self.result.app_url)
        client = "an MCP client" if options.print_config else "an interactive Claude Code session"
        self._board("working", f"Hands of {client}; every tool call runs in sandbox {self.result.sandbox_id}.")

    # ------------------------------------------------------------------ the two ways to use the sandbox
    def run_claude(self, elves_bin: str, launcher: Callable[..., int]) -> None:
        from .orchestrator import write_child_env_file

        options = self.options
        self.tmpdir = Path(tempfile.mkdtemp(prefix="elves-hands-"))
        child_env = write_child_env_file(self.settings, str(self.tmpdir))
        config = hands_mcp_config(elves_bin, job_id=self.job_id, sandbox_id=self.result.sandbox_id or "", env_file=str(child_env))
        config_path = self.tmpdir / "mcp-hands.json"
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        workspace = self.tmpdir / "workspace"  # empty: no project settings, hooks, CLAUDE.md or .mcp.json to load
        workspace.mkdir()
        system_prompt = hands_system_prompt(
            job_id=self.job_id,
            ttl_minutes=options.ttl_minutes,
            repo_url=options.repo_url,
            app_url=self.result.app_url,
            port=options.port,
            snapshot=options.snapshot,
            keep=options.keep,
        )
        command = build_hands_claude_cmd(config_path, system_prompt=system_prompt, prompt=options.prompt, model=options.model)
        self.say(f"Watch its tool calls from another terminal: uv run elves watch {self.job_id}", style="cyan")
        self.say("Starting Claude Code with no local tools; its only hands are the Elves MCP tools in that sandbox:")
        self.say(display_command(command), style="dim", prefix="   ")
        self.result.exit_code = int(launcher(command, cwd=str(workspace), env=hands_env()))
        self.result.status = "done"

    def serve_config(self, elves_bin: str, env_file: Path, waiter: Callable[[int], str]) -> None:
        options = self.options
        config = hands_mcp_config(
            elves_bin, job_id=self.job_id, sandbox_id=self.result.sandbox_id or "", env_file=str(Path(env_file).resolve())
        )
        self.result.config = config
        self.out.out(json.dumps(config, indent=2), highlight=False)
        self.say(
            "Add the JSON above to your MCP client (the mcpServers block of Claude Desktop, Cursor, Windsurf or a "
            ".mcp.json file). It holds no secret: the bridge reads your Archil key from the --env-file path.",
            style=None,
        )
        self.say(
            "Claude Code: save it as hands.json and run claude --tools \"\" --strict-mcp-config "
            f"--mcp-config hands.json --allowedTools \"{HANDS_TOOLS}\"",
            style=None,
        )
        self.say(
            "Other clients keep their own built-in tools; turn those off in the client so the sandbox is its only hands.",
            style="yellow",
        )
        if options.keep:
            self.result.status = "kept"
            self.say(
                f"--keep: the sandbox stays up until its TTL ({options.ttl_minutes} min); delete it sooner with "
                f"uv run elves cleanup --job {self.job_id}",
                style="bold",
            )
            return
        self.say(
            "Keep this command running while the client works. Press Enter or Ctrl+C to "
            + ("snapshot /work and " if options.snapshot else "")
            + "delete the sandbox.",
            style="bold",
        )
        try:
            waiter(self.ttl_seconds)
        except KeyboardInterrupt:  # Ctrl+C is the normal way to end this mode
            pass
        self.result.status = "done"

    # ------------------------------------------------------------------ finish
    def _keeps_sandbox(self) -> bool:
        return self.options.keep and self.result.status in {"done", "kept"}

    def finish(self) -> None:
        from .preflight import guard_cleanup_from_ctrl_c

        try:
            restore_guard = guard_cleanup_from_ctrl_c(self.job_id, self.warn) if _main_thread() else (lambda: None)
        except (OSError, ValueError):
            restore_guard = lambda: None  # noqa: E731
        try:
            self._snapshot()
            self._delete_or_keep()
            self._finalize_meta()
        finally:
            restore_guard()
            if self.tmpdir is not None:  # the MCP config and the mode-0600 child.env
                shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.result.duration_seconds = round(time.monotonic() - self.started, 1)

    def _snapshot(self) -> None:
        from .pull import bundle_key

        held_for_client = self.options.print_config and self.options.keep
        if self.box is None or not self.workdir_ready or not self.options.snapshot or held_for_client:
            return
        try:
            commit = snapshot_workdir(self.box)
        except Exception as exc:
            self.warn(f"Could not save a snapshot of {WORK} ({type(exc).__name__}: {exc}).")
            return
        self.result.snapshot_commit = commit or None
        self.result.bundle_key = bundle_key(self.job_id)
        at = f" at {commit[:7]}" if commit else ""
        self.say(
            f"Saved {WORK} as branch {SNAPSHOT_BRANCH}{at} in a git bundle; import it without running agent code: "
            f"uv run elves pull {self.job_id}",
            style="bold green",
        )

    def _delete_or_keep(self) -> None:
        from .archil_client import cleanup_job_sandboxes, safe_delete_sandbox

        if self._keeps_sandbox():
            self.result.kept = True
            return
        if self.box is not None:
            self.result.deleted = safe_delete_sandbox(self.box)
        if not self.create_attempted:
            return
        # Also catches a sandbox whose create call was interrupted before it returned (it carries the run label);
        # the one already deleted is skipped, as Archil may still list it while it shuts down.
        done = {self.result.sandbox_id} if self.result.deleted and self.result.sandbox_id else None
        try:
            _, remaining = cleanup_job_sandboxes(
                self.client, self.job_id, keep_ids=done, run_token=self.token, rounds=2, backoff_seconds=1.0
            )
        except Exception as exc:
            self.warn(f"Could not double-check the job's sandboxes ({type(exc).__name__}).")
            remaining = [] if self.result.deleted else [self.result.sandbox_id or "?"]
        else:
            if self.box is not None and self.result.sandbox_id not in remaining:
                self.result.deleted = True  # already gone (for example Archil's TTL got there first)
        self.result.leftover_sandboxes = list(remaining)

    def _finalize_meta(self) -> None:
        from .cost import approx_usd, estimate_cost, hourly_rate_usd

        if self.usage is not None and self.result.deleted:
            self.usage = self.usage.model_copy(update={"ended_ms": _now_ms()})
        estimate = estimate_cost([self.usage]) if self.usage is not None else None
        self.result.cost_usd = estimate.usd if estimate else None
        # --print-config --keep hands the sandbox over: the client is still working when this command exits.
        status = "running" if self.result.status == "kept" else self.result.status
        elapsed = time.monotonic() - self.started
        self._write_meta(status=status, duration_seconds=round(elapsed, 1), app_url=self.result.app_url)
        summary = {
            "running": "Handed to an MCP client.",
            "failed": f"Session failed: {self.result.error or 'see the CLI output'}",
            "cancelled": "Session cancelled.",
        }.get(status, "Session ended.")
        if self.result.kept:
            summary += " Sandbox kept until its TTL."
        elif self.result.deleted:
            summary += " Sandbox deleted."
        self._board("working" if status == "running" else status, summary)

        cost = f" ({approx_usd(estimate.usd)} Archil compute estimate)" if estimate else ""
        if self.result.leftover_sandboxes or (self.box is not None and not self.result.kept and not self.result.deleted):
            left = ", ".join(self.result.leftover_sandboxes) or self.result.sandbox_id or "?"
            self.warn(
                f"Could not delete sandbox(es) {left}; run uv run elves cleanup --job {self.job_id} "
                f"(Archil deletes them at their TTL in any case)."
            )
        elif self.box is None:
            return
        elif self.result.kept:
            left_minutes = max(0.0, (self.ttl_seconds - elapsed) / 60)
            ceiling = hourly_rate_usd(self.usage.vcpu, self.usage.mem_mib) * left_minutes / 60 if self.usage else 0.0
            self.say(
                f"Sandbox {self.result.sandbox_id} keeps running for up to {left_minutes:.0f} more min "
                f"(at most {approx_usd(ceiling)} more); delete it now with: uv run elves cleanup --job {self.job_id}",
                style="bold",
            )
        else:
            self.say(f"Deleted sandbox {self.result.sandbox_id} after {_format_duration(elapsed)}{cost}.", style="bold")


def _task_text(options: HandsOptions) -> str:
    from .archil_client import redact_url_userinfo

    where = f"a clone of {redact_url_userinfo(options.repo_url)}" if options.repo_url else "a fresh git repository"
    who = "an MCP client (--print-config)" if options.print_config else "an interactive Claude Code session"
    return f"elves hands: {who} whose only tools run in one Archil sandbox ({where} at {WORK})."


# ----------------------------------------------------------------------------- entry point


def _preflight(
    settings: Settings,
    options: HandsOptions,
    *,
    env_file: Path,
    interactive: bool,
    claude_login: Callable[[], str | None] | None,
    elves_bin: str | None,
    note: Callable[[str], None],
) -> str:
    """Every local check, before any sandbox exists. Returns the ``elves`` executable for the bridge."""
    from . import preflight
    from .config import require_disk_id

    preflight.check_archil_key(settings, env_file)
    preflight.check_region(settings)
    require_disk_id(settings)
    binary = elves_bin or preflight.bridge_command()
    if binary is None:
        preflight.check_bridge_command()  # raises with install instructions
        raise HandsError("The `elves` command is not installed.")
    if options.print_config:
        gaps = env_file_gaps(settings, env_file)
        if gaps:
            path = Path(env_file).resolve()
            raise HandsError(
                f"{' and '.join(gaps)} {'is' if len(gaps) == 1 else 'are'} set in your shell but missing from "
                f"(or different in) {path}; another MCP client starts the bridge with only that file, so every "
                "tool call would fail.",
                f"Put the same value in {path} (or unset it in your shell), then retry.",
            )
        return binary
    if not interactive:
        raise HandsError(
            "`elves hands` starts Claude Code interactively and needs a terminal (stdin and stdout are not a TTY).",
            "Run it in a terminal, or use `elves hands --print-config` to connect another MCP client.",
        )
    from .brain_runner import claude_login_method

    method = (claude_login or claude_login_method)()
    if method != "claude.ai":
        installed = shutil.which("claude") is not None
        if installed:
            hint = "Run `claude`, type /login with your claude.ai subscription, and retry."
        else:
            hint = f"Install Claude Code (`{preflight.claude_install_command()}`), log in, and retry."
        raise HandsError(
            preflight.claude_auth_problem(method, installed=installed),
            hint + " Or use `elves hands --print-config` with another MCP client.",
        )
    for line in preflight.claude_notices():
        note(line)
    return binary


def run_hands(
    settings: Settings,
    options: HandsOptions,
    *,
    env_file: Path,
    interactive: bool,
    out: Console | None = None,
    err: Console | None = None,
    client: Any = None,
    disk: Any = None,
    launcher: Callable[..., int] | None = None,
    waiter: Callable[[int], str] | None = None,
    claude_login: Callable[[], str | None] | None = None,
    elves_bin: str | None = None,
) -> HandsResult:
    """Create the hands sandbox, hand it to Claude Code (or print its MCP config), then snapshot and clean up.

    Exceptions raised after the sandbox exists are re-raised after cleanup. Ctrl+C, SIGTERM and SIGHUP end the
    session as ``cancelled`` (in ``--print-config`` mode Ctrl+C is the normal way out and ends it as ``done``).
    """
    options.validate()
    out = out or Console()
    err = err or Console(stderr=True)
    notes = err if options.print_config else out
    binary = _preflight(
        settings,
        options,
        env_file=env_file,
        interactive=interactive,
        claude_login=claude_login,
        elves_bin=elves_bin,
        note=lambda line: notes.print(Text(line, style="yellow"), soft_wrap=True),
    )

    from . import preflight
    from .archil_client import create_client, open_workshop_disk
    from .workshop import unique_job_id

    client = client if client is not None else create_client(settings)
    disk = disk if disk is not None else preflight.open_disk_or_explain(settings, open_workshop_disk)
    session = _Session(settings, options, client=client, disk=disk, job_id=unique_job_id(disk, HANDS_MODE), out=out, err=err)
    restore_signals = _terminate_as_interrupt()
    try:
        from .keep_awake import keep_awake

        with keep_awake(
            "Elves hands session active",
            enabled=options.keep_awake,
            on_warning=lambda msg: err.print(f"[yellow]Warning:[/yellow] {msg}"),
        ):
            session.start()
            if options.print_config:
                session.serve_config(binary, env_file, waiter or wait_until_released)
            else:
                session.run_claude(binary, launcher or launch_interactive)
    except KeyboardInterrupt:
        session.result.status = "cancelled"
        session.result.exit_code = EXIT_CANCELLED
        session.warn("Interrupted; cleaning up.")
    except BaseException as exc:
        session.result.status = "failed"
        session.result.exit_code = 1
        from .archil_client import redact_secrets

        session.result.error = redact_secrets(f"{type(exc).__name__}: {exc}")[:300]
        raise
    finally:
        try:
            session.finish()
        finally:
            restore_signals()
    return session.result


def exit_code_for(result: HandsResult) -> int:
    """Claude Code's own exit code, 130 when cancelled, 1 when a sandbox could not be deleted."""
    if result.status == "cancelled":
        return EXIT_CANCELLED
    if result.leftover_sandboxes or (not result.kept and result.sandbox_id and not result.deleted):
        return 1
    return result.exit_code


def hands_command(
    prompt: Optional[str] = typer.Argument(None, help="Optional first message for the Claude Code session."),
    print_config: bool = typer.Option(
        False, "--print-config", help="Print the MCP config JSON for another MCP client instead of starting Claude Code."
    ),
    repo: Optional[str] = typer.Option(None, "--repo", help="Git URL to clone into /work inside the sandbox."),
    port: Optional[int] = typer.Option(None, "--port", help="Expose this sandbox port as a public HTTPS URL."),
    ttl: int = typer.Option(DEFAULT_TTL_MINUTES, "--ttl", help="Minutes until Archil deletes the sandbox in any case."),
    model: Optional[str] = typer.Option(None, "--model", help="Claude model for the session (default: Claude Code's)."),
    keep: bool = typer.Option(False, "--keep", help="Leave the sandbox running at exit (Archil deletes it at its TTL)."),
    no_snapshot: bool = typer.Option(False, "--no-snapshot", help="Do not save /work as a git bundle at exit."),
    no_keep_awake: bool = typer.Option(
        False, "--no-keep-awake", help="Do not inhibit laptop sleep while this session stays open."
    ),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Give Claude Code one Archil sandbox as its only hands: no local tools (or print the MCP config)."""
    from .config import load_settings

    out, err = Console(), Console(stderr=True)
    options = HandsOptions(
        prompt=prompt,
        print_config=print_config,
        repo_url=repo,
        port=port,
        ttl_minutes=ttl,
        model=model,
        keep=keep,
        snapshot=not no_snapshot,
        keep_awake=not no_keep_awake,
    )
    try:
        settings = load_settings(env_file)
        result = run_hands(settings, options, env_file=env_file, interactive=_has_terminal(), out=out, err=err)
    except KeyboardInterrupt:
        raise typer.Exit(EXIT_CANCELLED) from None
    except Exception as exc:
        _fail(err, exc)
        return
    raise typer.Exit(exit_code_for(result))


def _has_terminal() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _fail(err: Console, exc: BaseException) -> None:
    """Short, secret-redacted message with a hint, like the other commands (no traceback)."""
    from .errors import format_friendly_error

    message, hint = format_friendly_error(exc)
    err.print(Text(f"{message} Hint: {hint}" if hint else message, style="red"), soft_wrap=True)
    raise typer.Exit(1)
