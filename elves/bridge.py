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
import shlex
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .archil_client import exec_with_retry, redact_secrets

log = logging.getLogger("elves.bridge")

MAX_OUTPUT_CHARS = 30_000
MAX_CHAT_WAIT_SECONDS = 60  # one blocked call stays well under the 120 s the bash tool already allows
CHAT_POLL_SECONDS = 2.0
_MENTION = re.compile(r"@([a-zA-Z0-9_-]+)")
_AGENT_NAME = re.compile(r"elf-\d+|santa")  # mention tokens that must name a real teammate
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


_WORK_ROOT = "/work"
_WORKSHOP_ROOT = "/workshop"


def _norm_root(root: str) -> str:
    return posixpath.normpath(root).rstrip("/") or "/"


def _within_root(path: str, root: str) -> bool:
    root = _norm_root(root)
    return root == "/" or path == root or path.startswith(root + "/")


def allowed_sandbox_roots(cwd: str) -> tuple[str, ...]:
    """Filesystem roots a bridge file tool may use: the checkout, the workshop mount, and cwd."""
    roots: list[str] = []
    for root in (_WORK_ROOT, _WORKSHOP_ROOT, cwd):
        if root.startswith("/"):
            normalized = _norm_root(root)
            if normalized not in roots:
                roots.append(normalized)
    return tuple(roots)


def resolve_sandbox_path(cwd: str, path: str) -> str:
    """Resolve ``path`` against ``cwd`` and reject results outside the bridge's working roots.

    Absolute paths are explicit sandbox paths (for example ``/workshop`` or the working checkout) and
    are only normalized. Relative paths are confined to the working roots, so their ``..`` segments may
    move around inside those roots but may not escape them.
    """
    if "\0" in path:
        raise ValueError("path cannot contain NUL")
    if path.startswith("/"):
        return posixpath.normpath(path)
    normalized = posixpath.normpath(posixpath.join(cwd, path))
    roots = allowed_sandbox_roots(cwd)
    if not any(_within_root(normalized, root) for root in roots):
        raise ValueError(f"path {path!r} is outside the allowed working roots")
    return normalized


_LIST_SCRIPT = """
import os, sys
root = os.environ["ELVES_PATH"]
skip = set(os.environ["ELVES_SKIP"].split(","))
out = []
if not os.path.lexists(root):
    print(f"missing path: {root}", file=sys.stderr)
    sys.exit(2)
if os.path.isfile(root):
    out.append(os.path.basename(root))
elif os.path.isdir(root):
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in skip)
        for f in sorted(fn):
            out.append(os.path.relpath(os.path.join(dp, f), root))
        if len(out) > 5000:
            break
else:
    print(f"not a regular file or directory: {root}", file=sys.stderr)
    sys.exit(2)
print("\\n".join(sorted(out)[:5000]))
"""

_LINK_SCAN_SCRIPT = """
import json, os
path = os.environ["ELVES_PATH"]
depth = int(os.environ["ELVES_DEPTH"])
parts = [part for part in path.split("/") if part]
start = max(0, len(parts) - depth)
current_parts = parts[:start]
links = []
for index in range(min(depth, len(parts) - start)):
    current_parts.append(parts[start + index])
    current = "/" + "/".join(current_parts)
    if os.path.islink(current):
        try:
            target = os.readlink(current)
        except OSError:
            target = ""
        links.append({"index": index, "target": target})
print(json.dumps(links))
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

    def __init__(
        self, sandbox: Any, disk: Any, job_id: str, agent: str, cwd: str = "/work", team: list[str] | None = None
    ) -> None:
        self.sandbox = sandbox
        self.disk = disk
        self.job_id = job_id
        self.agent = agent
        self.cwd = cwd
        self.team = set(team) if team else None  # known agent names, for @mention checks
        self._last_ts = 0
        self._read_cursor = 0  # newest chat timestamp this agent has been shown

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

    def _remote_symlink_scan(self, remote: str) -> list[dict[str, Any]]:
        """Return symlink targets for every component of ``remote`` without resolving them on the laptop."""
        depth = len([part for part in remote.split("/") if part])
        res = exec_with_retry(
            self.sandbox,
            'python3 -c "$ELVES_SCRIPT"',
            cwd=self.cwd,
            env={"ELVES_SCRIPT": _LINK_SCAN_SCRIPT, "ELVES_PATH": remote, "ELVES_DEPTH": str(depth)},
            timeout_seconds=30,
        )
        if res.exit_code != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise ValueError(f"cannot inspect {remote}: {detail or f'exit {res.exit_code}'}")
        try:
            links = json.loads(res.stdout.strip().splitlines()[0])
        except (ValueError, IndexError) as exc:
            raise ValueError(f"cannot inspect {remote}: unexpected symlink scan output") from exc
        if not isinstance(links, list):
            raise ValueError(f"cannot inspect {remote}: unexpected symlink scan output")
        return links

    @staticmethod
    def _apply_remote_link(remote: str, index: int, target: str) -> str:
        parts = [part for part in remote.split("/") if part]
        if index < 0 or index >= len(parts) or not target:
            raise ValueError(f"cannot resolve symlink in {remote}")
        component = "/" + "/".join(parts[: index + 1])
        base = target if target.startswith("/") else posixpath.join(posixpath.dirname(component), target)
        resolved = posixpath.normpath(posixpath.join(base, *parts[index + 1 :]))
        return resolved

    def _resolve_remote_symlinks(self, remote: str) -> str:
        current = remote
        for _ in range(40):
            links = self._remote_symlink_scan(current)
            if not links:
                return current
            first = links[0]
            current = self._apply_remote_link(current, int(first.get("index", -1)), str(first.get("target", "")))
        raise ValueError(f"too many symlink levels resolving {remote}")

    def _reject_symlink_escape(self, remote: str) -> None:
        """Reject a path whose symlink resolution leaves the root containing the lexical path."""
        roots = allowed_sandbox_roots(self.cwd)
        containing = next((root for root in roots if _within_root(remote, root)), None)
        if containing is None:  # resolve_sandbox_path has already rejected this
            raise ValueError(f"path {remote!r} is outside the allowed working roots")
        real = self._resolve_remote_symlinks(remote)
        if not _within_root(real, containing):
            raise ValueError(f"symlink target for {remote!r} escapes {containing}")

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
                self._reject_symlink_escape(remote)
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

        return self._run("write_file", {"path": path, "bytes": len(content.encode("utf-8"))}, go)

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

    def _pushed_head(self) -> str:
        """``<agent>@<short sha>`` if HEAD is exactly what this agent last pushed to its own branch, else raise."""
        ref = f"refs/remotes/origin/{self.agent}"
        res = exec_with_retry(
            self.sandbox, f"git rev-parse --short HEAD {shlex.quote(ref)}", cwd=self.cwd, timeout_seconds=60
        )
        ids = res.stdout.split()
        if res.exit_code != 0 or len(ids) != 2:
            raise ValueError(f"origin/{self.agent} not found: commit and push before using attach_commit")
        if ids[0] != ids[1]:
            raise ValueError(f"HEAD {ids[0]} is not pushed (origin/{self.agent} is at {ids[1]}): push first")
        return f"{self.agent}@{ids[0]}"

    def chat_say(self, message: str, attach_commit: bool = False) -> str:
        """Post a message to the team chat. Use @name to mention a teammate. With ``attach_commit`` the bridge appends
        the id of your HEAD commit, and refuses if HEAD is not pushed to your branch on origin."""

        def go() -> str:
            mentions = sorted(set(_MENTION.findall(message)))
            if self.team is not None:
                unknown = [m for m in mentions if _AGENT_NAME.fullmatch(m) and m not in self.team]
                if unknown:
                    raise ValueError(
                        f"no teammate named {', '.join('@' + m for m in unknown)}; the team is "
                        + ", ".join(sorted(self.team))
                    )
            text = f"{message} [pushed {self._pushed_head()}]" if attach_commit else message
            ts = self._now_ms()
            payload = {"ts_ms": ts, "agent": self.agent, "message": text, "mentions": mentions}
            self.disk.put_object(
                self._key("chat", f"{ts}-{self.agent}.json"),
                json.dumps(payload, ensure_ascii=False),
                "application/json",
            )
            return f"Posted to chat at {ts}" + (f": {text}" if attach_commit else "")

        return self._run("chat_say", {"message": message, "attach_commit": attach_commit}, go)

    def _chat_rows(self, after_ms: int) -> list[tuple[int, str, str, bool]]:
        """``(ts, author, line, mentions_me)`` for every chat message newer than ``after_ms``, oldest first."""
        listing = self.disk.list_objects(self._key("chat") + "/", recursive=True)
        entries: list[tuple[int, str]] = []
        for obj in listing.objects:
            m = re.match(r"^(\d+)-.+\.json$", obj.key.rsplit("/", 1)[-1])
            if m and int(m.group(1)) > after_ms:
                entries.append((int(m.group(1)), obj.key))
        rows = []
        for ts, key in sorted(entries):
            try:
                data = json.loads(self.disk.get_object(key).decode("utf-8"))
            except Exception as exc:
                rows.append((ts, "?", f"[{ts}] (unreadable message: {exc})", False))
                continue
            author = str(data.get("agent", "?"))
            mentioned = self.agent in (data.get("mentions") or [])
            rows.append((ts, author, f"[{ts}] {author}: {data.get('message', '')}", mentioned))
        return rows

    def chat_read(self, since_ms: int = 0, wait_seconds: int = 0, mentions_only: bool = False) -> str:
        """Read chat messages newer than ``since_ms`` (epoch milliseconds); ``mentions_only`` keeps only messages that
        @mention you. With ``wait_seconds`` (at most 60) it blocks until a teammate's message you have not been shown
        yet arrives, and returns only such messages: use it instead of polling."""

        def go() -> str:
            wait = max(0, min(int(wait_seconds), MAX_CHAT_WAIT_SECONDS))
            after = max(since_ms, self._read_cursor) if wait else since_ms
            deadline = time.monotonic() + wait
            while True:
                rows = self._chat_rows(after)
                if rows:
                    after = rows[-1][0]
                    self._read_cursor = max(self._read_cursor, after)
                lines = [
                    line
                    for _, author, line, mentioned in rows
                    if (mentioned or not mentions_only) and not (wait and author == self.agent)
                ]
                remaining = deadline - time.monotonic()
                if lines or remaining <= 0:
                    break
                time.sleep(min(CHAT_POLL_SECONDS, remaining))
            if lines:
                return "\n".join(lines)
            return f"No new messages after waiting {wait}s." if wait else "No new messages."

        return self._run(
            "chat_read", {"since_ms": since_ms, "wait_seconds": wait_seconds, "mentions_only": mentions_only}, go
        )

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
