"""MCP stdio bridge: lets a Claude brain on the laptop act inside an Archil sandbox.

Every tool executes in the agent's own sandbox (``sandbox.exec`` / ``sandbox.files``) or writes to the shared
workshop disk. Nothing the agent asks for ever runs on the laptop. Logging goes to stderr only, because stdout
carries the MCP protocol.
"""

from __future__ import annotations

import json
import logging
import posixpath
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .archil_client import exec_with_retry, redact_secrets

log = logging.getLogger("elves.bridge")

MAX_OUTPUT_CHARS = 30_000
_MENTION = re.compile(r"@([a-zA-Z0-9_-]+)")
_SKIP_DIRS = [".git", "node_modules", "__pycache__", ".venv"]


def configure_stderr_logging(level: int = logging.INFO) -> None:
    """Route all logging to stderr (stdout is reserved for the MCP protocol)."""
    logging.basicConfig(level=level, stream=sys.stderr, format="%(message)s", force=True)


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    """Keep the head and the tail of long output, dropping the middle."""
    if len(text) <= max_chars:
        return text
    keep = max(0, (max_chars - 100) // 2)
    dropped = len(text) - 2 * keep
    return f"{text[:keep]}\n... [truncated {dropped} chars] ...\n{text[-keep:]}"


def resolve_sandbox_path(cwd: str, path: str) -> str:
    """Resolve ``path`` against ``cwd`` as a normalised absolute POSIX path."""
    if "\0" in path:
        raise ValueError("path cannot contain NUL")
    joined = path if path.startswith("/") else posixpath.join(cwd, path)
    return posixpath.normpath(joined)


_LIST_SCRIPT = """
import os, sys
root = os.environ["ELVES_PATH"]
skip = set(os.environ["ELVES_SKIP"].split(","))
out = []
if os.path.isfile(root):
    out.append(os.path.basename(root))
else:
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in skip)
        for f in sorted(fn):
            out.append(os.path.relpath(os.path.join(dp, f), root))
        if len(out) > 5000:
            break
print("\\n".join(sorted(out)[:5000]))
"""

_GREP_SCRIPT = """
import os, re, sys
root = os.environ["ELVES_PATH"]
skip = set(os.environ["ELVES_SKIP"].split(","))
rx = re.compile(os.environ["ELVES_PATTERN"])
hits = 0
def scan(p, shown):
    global hits
    try:
        with open(p, "rb") as fh:
            blob = fh.read(2_000_000)
        if b"\\0" in blob:
            return
        for n, line in enumerate(blob.decode("utf-8", "replace").splitlines(), 1):
            if rx.search(line):
                print(f"{shown}:{n}:{line[:300]}")
                hits += 1
                if hits >= 500:
                    sys.exit(0)
    except OSError:
        pass
if os.path.isfile(root):
    scan(root, os.path.basename(root))
else:
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in skip)
        for f in sorted(fn):
            scan(os.path.join(dp, f), os.path.relpath(os.path.join(dp, f), root))
"""


class BridgeCore:
    """The nine tools an elf can use. Instantiated once per MCP server process."""

    def __init__(self, sandbox: Any, disk: Any, job_id: str, agent: str, cwd: str = "/work") -> None:
        self.sandbox = sandbox
        self.disk = disk
        self.job_id = job_id
        self.agent = agent
        self.cwd = cwd
        self._last_ts = 0

    # ------------------------------------------------------------------ helpers
    def _now_ms(self) -> int:
        ts = int(time.time() * 1000)
        if ts <= self._last_ts:
            ts = self._last_ts + 1
        self._last_ts = ts
        return ts

    def _key(self, *parts: str) -> str:
        return "/".join(("jobs", self.job_id, *parts))

    def _audit(self, tool: str, args: dict[str, Any], duration_ms: int, ok: bool, error: str | None) -> None:
        safe_args = {
            k: (redact_secrets(v if len(v) <= 500 else v[:500] + "...") if isinstance(v, str) else v)
            for k, v in args.items()
        }
        entry = {
            "ts_ms": int(time.time() * 1000),
            "agent": self.agent,
            "tool": tool,
            "duration_ms": duration_ms,
            "ok": ok,
            "args": safe_args,
            "error": redact_secrets(error) if error else error,
        }
        try:
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            self.disk.append_object(self._key("logs", f"{self.agent}.jsonl"), line.encode("utf-8"))
        except Exception as exc:  # logging must never break a tool call
            log.warning("audit log failed: %s", exc)

    def _run(self, tool: str, args: dict[str, Any], fn: Any) -> str:
        start = time.monotonic()
        try:
            result = fn()
        except Exception as exc:
            self._audit(tool, args, int((time.monotonic() - start) * 1000), False, f"{type(exc).__name__}: {exc}")
            return f"ERROR: {type(exc).__name__}: {exc}"
        self._audit(tool, args, int((time.monotonic() - start) * 1000), True, None)
        return result

    def _download(self, remote: str) -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "download"
            self.sandbox.files.download_file(remote, target)
            return target.read_bytes()

    def _upload(self, remote: str, data: bytes) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "upload"
            source.write_bytes(data)
            self.sandbox.files.upload_file(source, remote, mode=0o644)

    # --------------------------------------------------------------------- tools
    def bash(self, command: str, timeout_seconds: int = 120) -> str:
        """Run a shell command in your sandbox. Returns exit code, stdout and stderr."""

        def go() -> str:
            res = exec_with_retry(self.sandbox, command, cwd=self.cwd, timeout_seconds=timeout_seconds)
            text = f"exit_code: {res.exit_code}\nstatus: {res.status}\n--- stdout ---\n{res.stdout}"
            if res.stderr:
                text += f"\n--- stderr ---\n{res.stderr}"
            return truncate_output(text)

        return self._run("bash", {"command": command, "timeout_seconds": timeout_seconds}, go)

    def read_file(self, path: str, offset: int = 0, limit: int = 2000) -> str:
        """Read a file from your sandbox with line numbers. ``offset`` is a 0-based line offset."""

        def go() -> str:
            remote = resolve_sandbox_path(self.cwd, path)
            try:
                raw = self._download(remote)
            except Exception as exc:
                raise FileNotFoundError(f"cannot read {remote}: {exc}") from exc
            lines = raw.decode("utf-8", "replace").splitlines()
            chunk = lines[max(0, offset) : max(0, offset) + max(0, limit)]
            body = "\n".join(f"{i}\t{line}" for i, line in enumerate(chunk, start=max(0, offset) + 1))
            return truncate_output(body if body else f"(empty: {len(lines)} lines in file)")

        return self._run("read_file", {"path": path, "offset": offset, "limit": limit}, go)

    def write_file(self, path: str, content: str) -> str:
        """Create or overwrite a file in your sandbox (parent directories are created)."""

        def go() -> str:
            remote = resolve_sandbox_path(self.cwd, path)
            data = content.encode("utf-8")
            self._upload(remote, data)
            return f"Wrote {len(data)} bytes to {remote}"

        return self._run("write_file", {"path": path, "bytes": len(content)}, go)

    def edit_file(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
        """Replace ``old_string`` with ``new_string`` in a sandbox file. Must match exactly once unless replace_all."""

        def go() -> str:
            remote = resolve_sandbox_path(self.cwd, path)
            text = self._download(remote).decode("utf-8")
            count = text.count(old_string) if old_string else 0
            if count == 0:
                raise ValueError("old_string not found in file")
            if count > 1 and not replace_all:
                raise ValueError(f"old_string matches {count} times; add context or set replace_all=true")
            updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
            self._upload(remote, updated.encode("utf-8"))
            return f"Edited {remote} ({count if replace_all else 1} replacement(s))"

        return self._run("edit_file", {"path": path, "replace_all": replace_all}, go)

    def list_files(self, path: str = ".") -> str:
        """List files under a directory in your sandbox (skips .git, node_modules, __pycache__)."""

        def go() -> str:
            target = resolve_sandbox_path(self.cwd, path)
            res = exec_with_retry(
                self.sandbox,
                'python3 -c "$ELVES_SCRIPT"',
                cwd=self.cwd,
                env={"ELVES_SCRIPT": _LIST_SCRIPT, "ELVES_PATH": target, "ELVES_SKIP": ",".join(_SKIP_DIRS)},
                timeout_seconds=60,
            )
            if res.exit_code != 0:
                raise RuntimeError((res.stderr or res.stdout).strip() or f"exit {res.exit_code}")
            return truncate_output(res.stdout.strip() or "(no files)")

        return self._run("list_files", {"path": path}, go)

    def grep(self, pattern: str, path: str = ".") -> str:
        """Search file contents in your sandbox with a regex. Returns ``file:line:text`` matches."""

        def go() -> str:
            target = resolve_sandbox_path(self.cwd, path)
            res = exec_with_retry(
                self.sandbox,
                'python3 -c "$ELVES_SCRIPT"',
                cwd=self.cwd,
                env={
                    "ELVES_SCRIPT": _GREP_SCRIPT,
                    "ELVES_PATH": target,
                    "ELVES_PATTERN": pattern,
                    "ELVES_SKIP": ",".join(_SKIP_DIRS),
                },
                timeout_seconds=60,
            )
            if res.exit_code != 0:
                raise RuntimeError((res.stderr or res.stdout).strip() or f"exit {res.exit_code}")
            return truncate_output(res.stdout.strip() or "(no matches)")

        return self._run("grep", {"pattern": pattern, "path": path}, go)

    def chat_say(self, message: str) -> str:
        """Post a message to the team chat. Use @name to mention another elf."""

        def go() -> str:
            ts = self._now_ms()
            payload = {
                "ts_ms": ts,
                "agent": self.agent,
                "message": message,
                "mentions": sorted(set(_MENTION.findall(message))),
            }
            self.disk.put_object(
                self._key("chat", f"{ts}-{self.agent}.json"),
                json.dumps(payload, ensure_ascii=False),
                "application/json",
            )
            return f"Posted to chat at {ts}"

        return self._run("chat_say", {"message": message}, go)

    def chat_read(self, since_ms: int = 0) -> str:
        """Read chat messages newer than ``since_ms`` (epoch milliseconds)."""

        def go() -> str:
            prefix = self._key("chat") + "/"
            listing = self.disk.list_objects(prefix, recursive=True)
            entries: list[tuple[int, str]] = []
            for obj in listing.objects:
                name = obj.key.rsplit("/", 1)[-1]
                m = re.match(r"^(\d+)-.+\.json$", name)
                if m and int(m.group(1)) > since_ms:
                    entries.append((int(m.group(1)), obj.key))
            entries.sort()
            lines = []
            for ts, key in entries:
                try:
                    data = json.loads(self.disk.get_object(key).decode("utf-8"))
                    lines.append(f"[{ts}] {data.get('agent', '?')}: {data.get('message', '')}")
                except Exception as exc:
                    lines.append(f"[{ts}] (unreadable message: {exc})")
            return "\n".join(lines) if lines else "No new messages."

        return self._run("chat_read", {"since_ms": since_ms}, go)

    def board_update(self, status: str, summary: str) -> str:
        """Update your row on the task board (for example status 'working', 'blocked' or 'done')."""

        def go() -> str:
            payload = {
                "agent": self.agent,
                "status": status,
                "summary": summary,
                "updated_ms": int(time.time() * 1000),
            }
            self.disk.put_object(
                self._key("board", f"{self.agent}.json"), json.dumps(payload, ensure_ascii=False), "application/json"
            )
            return f"Board updated: {status}"

        return self._run("board_update", {"status": status, "summary": summary}, go)


TOOL_NAMES = [
    "bash",
    "read_file",
    "write_file",
    "edit_file",
    "list_files",
    "grep",
    "chat_say",
    "chat_read",
    "board_update",
]


def build_mcp_server(core: BridgeCore) -> Any:
    """Register every tool on an MCP server named ``elves``."""
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("elves")
    for name in TOOL_NAMES:
        fn = getattr(core, name)
        server.add_tool(fn, name=name, description=(fn.__doc__ or "").strip())
    return server


def run_bridge_stdio(core: BridgeCore) -> None:
    configure_stderr_logging()
    build_mcp_server(core).run(transport="stdio")
