"""MCP stdio bridge: lets a Claude brain on the laptop act inside an Archil sandbox.

Every tool executes in the agent's own sandbox (``sandbox.exec`` / ``sandbox.files``) or writes to the job's
isolated workshop area. The sandbox-visible ``/workshop`` mount exposes only that job's ``jobs/<job_id>``
subdirectory. Nothing the agent asks for ever runs on the laptop. Logging goes to stderr only, because stdout
carries the MCP protocol.
"""

from __future__ import annotations

import base64
import binascii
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
from .workshop import MAX_CHAT_MESSAGES, MAX_MESSAGE_BYTES, ObjectTooLarge, listed_size, read_object

log = logging.getLogger("elves.bridge")

MAX_OUTPUT_CHARS = 30_000
MAX_FILE_BYTES = 5_000_000
# The bash tool's ceiling for the agent-chosen timeout, and the bytes of each output stream kept on the laptop
# (head and tail; the middle is dropped as it streams in, so `yes` cannot grow the bridge's memory).
MAX_BASH_TIMEOUT_SECONDS = 600
MAX_STREAM_BYTES = 128_000
CHAT_LAG_MS = 10_000  # how far before the chat_read cursor a message that landed late is still delivered
MAX_CHAT_WAIT_SECONDS = 60  # one blocked call stays well under the 120 s the bash tool already allows
CHAT_POLL_SECONDS = 2.0
MAX_CHAT_READ_TRIES = 5  # downloads of a chat message (one per poll) before a failing one is reported unreadable
_AUDIT_TEXT_CHARS = 500  # of a string argument kept in the tool log, then "..."
_AUDIT_REDACT_CHARS = 64 * 1024  # of a long argument redacted before the cut (far more than 500 + any secret)


def _audit_text(value: str) -> str:
    """A string argument as the tool log keeps it: secrets redacted first, then cut to 500 characters + "...".

    Cutting first split a secret that its pattern then no longer matched (its head stayed in the log), and the
    bearer pattern could eat the "..." that tells receipts a command was cut short.
    """
    if len(value) <= _AUDIT_TEXT_CHARS:
        return redact_secrets(value)
    redacted = redact_secrets(value[:_AUDIT_REDACT_CHARS])
    if len(value) <= _AUDIT_REDACT_CHARS and len(redacted) <= _AUDIT_TEXT_CHARS:
        return redacted  # whole after redaction: nothing was cut
    return redacted[:_AUDIT_TEXT_CHARS] + "..."


_MENTION = re.compile(r"@([a-zA-Z0-9_-]+)")
_AGENT_NAME = re.compile(r"elf-\d+|santa")  # mention tokens that must name a real teammate
_BARE_LF = re.compile(r"(?<!\r)\n")  # how read_file shows a CRLF file's line breaks
_SKIP_DIRS = [".git", "node_modules", "__pycache__", ".venv"]


def configure_stderr_logging(level: int = logging.INFO) -> None:
    """Route all logging to stderr (stdout is reserved for the MCP protocol)."""
    logging.basicConfig(level=level, stream=sys.stderr, format="%(message)s", force=True)


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    """Keep the head and the tail of long output, dropping the middle."""
    if len(text) <= max_chars:
        return text
    if max_chars <= 0:
        return ""
    keep = (max_chars - 100) // 2
    if keep <= 0:
        marker = f"... [truncated {len(text)} chars] ..."
        if max_chars >= len(marker):
            return marker
        if max_chars >= 4:
            return text[: max_chars - 3] + "..."
        return text[:max_chars]
    dropped = len(text) - 2 * keep
    tail = text[-keep:] if keep else ""  # text[-0:] would be the whole text
    return f"{text[:keep]}\n... [truncated {dropped} chars] ...\n{tail}"


class BoundedOutput:
    """``on_output`` handler that keeps the head and tail of each stream within ``max_bytes`` per stream.

    ``sandbox.exec`` would otherwise collect all output in memory on the laptop before the bridge truncates it.
    A retried exec starts a new process whose offsets restart at 0; the buffers are reset when that happens, and
    ``restart`` (``exec_with_retry``'s ``on_retry``) resets them even when the new process prints nothing.
    """

    def __init__(self, max_bytes: int | None = None) -> None:
        self.half = max(1, (MAX_STREAM_BYTES if max_bytes is None else max_bytes) // 2)
        self.seen = False
        self._reset()

    def restart(self) -> None:
        """Start over as a fresh handler: what a failed attempt printed is not the retried command's output."""
        self.seen = False
        self._reset()

    def _reset(self) -> None:
        self._next_offset = 0
        self._head = {"stdout": bytearray(), "stderr": bytearray()}
        self._tail = {"stdout": bytearray(), "stderr": bytearray()}
        self._total = {"stdout": 0, "stderr": 0}

    def __call__(self, output: Any) -> None:
        if output.offset < self._next_offset:
            self._reset()
        self.seen = True
        self._next_offset = output.offset + len(output.data)
        stream = "stderr" if output.stream == "stderr" else "stdout"
        data = bytes(output.data)
        self._total[stream] += len(data)
        head = self._head[stream]
        room = self.half - len(head)
        if room > 0:
            head += data[:room]
            data = data[room:]
        if data:
            tail = self._tail[stream]
            tail += data
            if len(tail) > self.half:
                del tail[: len(tail) - self.half]

    def text(self, stream: str) -> str:
        head, tail = self._head[stream], self._tail[stream]
        dropped = self._total[stream] - len(head) - len(tail)
        if dropped <= 0:
            return (bytes(head) + bytes(tail)).decode("utf-8", "replace")
        return (
            f"{bytes(head).decode('utf-8', 'replace')}\n... [truncated {dropped} bytes] ...\n"
            f"{bytes(tail).decode('utf-8', 'replace')}"
        )


_WORK_ROOT = "/work"
_WORKSHOP_ROOT = "/workshop"


def _norm_root(root: str) -> str:
    return posixpath.normpath(root).rstrip("/") or "/"


def _within_root(path: str, root: str) -> bool:
    root = _norm_root(root)
    return root == "/" or path == root or path.startswith(root + "/")


def allowed_sandbox_roots(cwd: str) -> tuple[str, ...]:
    """Filesystem roots a bridge file tool may use: the checkout, the isolated job workshop mount, and cwd.

    The workshop mount is not the whole shared disk in the sandbox view; it is limited to this job's
    ``jobs/<job_id>`` subdirectory.
    """
    roots: list[str] = []
    for root in (_WORK_ROOT, _WORKSHOP_ROOT, cwd):
        if root.startswith("/"):
            normalized = _norm_root(root)
            if normalized not in roots:
                roots.append(normalized)
    return tuple(roots)


def resolve_sandbox_path(cwd: str, path: str) -> str:
    """Resolve ``path`` against ``cwd`` and reject results outside the bridge's working roots.

    Absolute paths are explicit sandbox paths (for example the job-isolated ``/workshop`` mount or the
    working checkout) and are only normalized. Relative paths are confined to the working roots, so their ``..`` segments may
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

# Prints the symlinks in the last ELVES_DEPTH components of the path, then the permission bits of the regular file
# the path names, links followed (null if there is none): an upload renames a fresh file onto the path with exactly
# the mode it is given, so write_file/edit_file pass these on to keep an executable executable.
_LINK_SCAN_SCRIPT = """
import json, os, stat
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
try:
    info = os.stat(path)
    print(json.dumps(info.st_mode & 0o777 if stat.S_ISREG(info.st_mode) else None))
except OSError:
    print("null")
"""


# Reads one regular file and prints it base64-encoded, never more than ELVES_LIMIT bytes of it. The checks use
# fstat on the opened descriptor, so the file cannot be swapped for a device, FIFO or huge file after the check;
# O_NONBLOCK keeps a FIFO from blocking the open. Exit 2: cannot open; exit 3: not a regular file or too large.
_READ_SCRIPT = """
import base64, os, stat, sys
path = os.environ["ELVES_PATH"]
limit = int(os.environ["ELVES_LIMIT"])
flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
try:
    fd = os.open(path, flags)
except OSError as exc:
    print(exc.strerror or str(exc), file=sys.stderr)
    sys.exit(2)
try:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        print("not a regular file", file=sys.stderr)
        sys.exit(3)
    if info.st_size > limit:
        print(f"file is too large ({info.st_size} bytes; the limit is {limit})", file=sys.stderr)
        sys.exit(3)
    chunks, size = [], 0
    while size <= limit:
        chunk = os.read(fd, min(1 << 20, limit + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    if size > limit:
        print(f"file is too large (more than {limit} bytes)", file=sys.stderr)
        sys.exit(3)
finally:
    os.close(fd)
sys.stdout.write(base64.b64encode(b"".join(chunks)).decode("ascii"))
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
# As in _LIST_SCRIPT: os.walk yields nothing for a missing path, which would read as "(no matches)".
if not os.path.lexists(root):
    print(f"missing path: {root}", file=sys.stderr)
    sys.exit(2)
if os.path.isfile(root):
    scan(root, os.path.basename(root))
elif os.path.isdir(root):
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in skip)
        for f in sorted(fn):
            scan(os.path.join(dp, f), os.path.relpath(os.path.join(dp, f), root))
else:
    print(f"not a regular file or directory: {root}", file=sys.stderr)
    sys.exit(2)
"""


def _helper_failure(res: Any, timed_out: str) -> str | None:
    """Why a helper script's exec failed (``timed_out`` if it hit its time limit), or None if it succeeded.

    The SDK returns a process killed at its ``timeout_seconds`` with status "timed_out", often without an exit code,
    instead of raising. Its stdout is data cut short (grep's first matches), never the reason.
    """
    status = getattr(res, "status", None) or "completed"
    if status == "timed_out":
        return timed_out
    if status == "completed" and res.exit_code == 0:
        return None
    reason = (res.stderr or "").strip() or getattr(res, "exit_reason", None)
    if reason:
        return reason
    return f"exit {res.exit_code}" if status == "completed" else f"{status} (exit {res.exit_code})"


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
        self._seen_chat: set[str] = set()  # chat keys chat_read has returned (to replay late arrivals only once)
        self._chat_retry: dict[str, int] = {}  # chat key -> failed downloads so far (read again on later polls)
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
        safe_args = {k: (_audit_text(v) if isinstance(v, str) else v) for k, v in args.items()}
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
        """Fetch a regular file of at most ``MAX_FILE_BYTES``; the size limit is enforced inside the sandbox.

        ``sandbox.files.download_file`` streams ``cat`` output to the laptop without any limit, so a sandbox could
        fill the laptop's disk and memory with ``/dev/zero`` or a huge sparse file.
        """
        res = exec_with_retry(
            self.sandbox,
            'python3 -c "$ELVES_SCRIPT"',
            cwd=self.cwd,
            env={"ELVES_SCRIPT": _READ_SCRIPT, "ELVES_PATH": remote, "ELVES_LIMIT": str(MAX_FILE_BYTES)},
            timeout_seconds=60,
        )
        failure = _helper_failure(res, "timed out after 60s")
        if failure is not None:
            raise (FileNotFoundError if res.exit_code == 2 else ValueError)(failure)
        try:
            return base64.b64decode((res.stdout or "").strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("unexpected output from the sandbox read helper") from exc

    def _upload(self, remote: str, data: bytes, mode: int | None = None) -> None:
        """Replace ``remote`` with ``data``. The SDK renames a fresh file with exactly ``mode`` onto the path, so pass
        the mode of the file being rewritten (``_remote_symlink_scan``); a new file gets 0644."""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "upload"
            source.write_bytes(data)
            self.sandbox.files.upload_file(source, remote, mode=0o644 if mode is None else mode)

    def _remote_symlink_scan(self, remote: str) -> tuple[list[dict[str, Any]], int | None]:
        """Return symlink targets for every component of ``remote`` without resolving them on the laptop, and the
        permission bits of the regular file it names (None if there is none or the scan did not say)."""
        depth = len([part for part in remote.split("/") if part])
        res = exec_with_retry(
            self.sandbox,
            'python3 -c "$ELVES_SCRIPT"',
            cwd=self.cwd,
            env={"ELVES_SCRIPT": _LINK_SCAN_SCRIPT, "ELVES_PATH": remote, "ELVES_DEPTH": str(depth)},
            timeout_seconds=30,
        )
        failure = _helper_failure(res, "timed out after 30s")
        if failure is not None:
            raise ValueError(f"cannot inspect {remote}: {failure}")
        lines = res.stdout.strip().splitlines()
        try:
            links = json.loads(lines[0])
        except (ValueError, IndexError) as exc:
            raise ValueError(f"cannot inspect {remote}: unexpected symlink scan output") from exc
        if not isinstance(links, list):
            raise ValueError(f"cannot inspect {remote}: unexpected symlink scan output")
        try:
            mode = json.loads(lines[1]) if len(lines) > 1 else None
        except ValueError:
            mode = None
        if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o777:
            mode = None
        return links, mode

    @staticmethod
    def _apply_remote_link(remote: str, index: int, target: str) -> str:
        parts = [part for part in remote.split("/") if part]
        if index < 0 or index >= len(parts) or not target:
            raise ValueError(f"cannot resolve symlink in {remote}")
        component = "/" + "/".join(parts[: index + 1])
        base = target if target.startswith("/") else posixpath.join(posixpath.dirname(component), target)
        resolved = posixpath.normpath(posixpath.join(base, *parts[index + 1 :]))
        return resolved

    def _resolve_remote_symlinks(self, remote: str) -> tuple[str, int | None, bool]:
        """``remote`` with every symlink resolved on paper, the permission bits of the regular file it names, and
        whether that resolution is exactly the kernel's.

        The mode comes from the first scan, which stats ``remote`` itself with the kernel following its links. The
        resolution normalises each joined link target, so a target with a ``..`` after a component that is itself a
        link (``sub/../b.txt``) can name another file than the kernel reaches: it is then good for the escape check
        only, and reads and writes must go through ``remote`` itself.
        """
        current = remote
        mode: int | None = None
        exact = True
        for step in range(40):
            links, scanned_mode = self._remote_symlink_scan(current)
            if step == 0:
                mode = scanned_mode
            if not links:
                return current, mode, exact
            first = links[0]
            target = str(first.get("target", ""))
            exact = exact and ".." not in target.split("/")
            current = self._apply_remote_link(current, int(first.get("index", -1)), target)
        raise ValueError(f"too many symlink levels resolving {remote}")

    def _reject_symlink_escape(self, remote: str) -> tuple[str, int | None]:
        """Reject a path whose symlink resolution leaves the root containing the lexical path.

        Returns the resolved path and the permission bits of the file it names (see ``_resolve_remote_symlinks``).
        """
        roots = allowed_sandbox_roots(self.cwd)
        containing = next((root for root in roots if _within_root(remote, root)), None)
        if containing is None:  # resolve_sandbox_path returns absolute paths unchanged (/etc/passwd,
            # /dev/zero): nothing has rejected them yet, so this branch is what rejects them
            raise ValueError(f"path {remote!r} is outside the allowed working roots")
        real, mode, exact = self._resolve_remote_symlinks(remote)
        if not _within_root(real, containing):
            raise ValueError(f"symlink target for {remote!r} escapes {containing}")
        return (real if exact else remote), mode

    def _write_target(self, remote: str) -> tuple[str, int | None]:
        """Where a rewrite of ``remote`` must land, and the permission bits to keep.

        An upload renames a fresh file onto its path, which would replace a symlink there. A link that stays inside the
        root containing ``remote`` is written through, as a shell redirect would; a link that leaves it (or a path
        outside every root) is replaced at ``remote`` as before, so no write leaves its root through a link.
        """
        real, mode, exact = self._resolve_remote_symlinks(remote)
        containing = next((root for root in allowed_sandbox_roots(self.cwd) if _within_root(remote, root)), None)
        inside = exact and containing is not None and _within_root(real, containing)
        return (real if inside else remote), mode

    # --------------------------------------------------------------------- tools
    def bash(self, command: str, timeout_seconds: int = 120) -> str:
        """Run a shell command in your sandbox. Returns exit code, stdout and stderr.

        ``timeout_seconds`` is capped at 600; start long-running servers in the background (``&``).
        """

        def go() -> str:
            timeout = max(1, min(int(timeout_seconds), MAX_BASH_TIMEOUT_SECONDS))
            captured = BoundedOutput()
            res = exec_with_retry(  # an agent's command may commit, push or append: never run it twice
                self.sandbox, command, cwd=self.cwd, timeout_seconds=timeout,
                on_output=captured, collect_output=False, rerun_safe=False, on_retry=captured.restart,
            )
            stdout = captured.text("stdout") if captured.seen else (res.stdout or "")
            stderr = captured.text("stderr") if captured.seen else (res.stderr or "")
            text = f"exit_code: {res.exit_code}\nstatus: {res.status}\n--- stdout ---\n{stdout}"
            if stderr:
                text += f"\n--- stderr ---\n{stderr}"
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
            target, mode = self._write_target(remote)
            self._upload(target, data, mode)
            return f"Wrote {len(data)} bytes to {remote}"

        return self._run("write_file", {"path": path, "bytes": len(content.encode("utf-8"))}, go)

    def edit_file(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
        """Replace ``old_string`` with ``new_string`` in a sandbox file. Must match exactly once unless replace_all."""

        def go() -> str:
            remote = resolve_sandbox_path(self.cwd, path)
            real, mode = self._reject_symlink_escape(remote)  # edit what a link names, keeping its mode
            text = self._download(real).decode("utf-8")
            old, new = old_string, new_string
            count = text.count(old) if old else 0
            crlf = count == 0 and "\r\n" in text and _BARE_LF.search(old) is not None
            if crlf:
                # read_file shows a CRLF file's lines without the "\r", so an old_string copied from it has "\n" line
                # breaks: match them, and write new_string's, as the file's "\r\n".
                old, new = _BARE_LF.sub("\r\n", old), _BARE_LF.sub("\r\n", new)
                count = text.count(old)
            if count == 0:
                hint = " (the file uses CRLF line endings; old_string was also tried with CRLF line breaks)"
                raise ValueError("old_string not found in file" + (hint if crlf else ""))
            if count > 1 and not replace_all:
                raise ValueError(f"old_string matches {count} times; add context or set replace_all=true")
            updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
            self._upload(real, updated.encode("utf-8"), mode)
            note = ", with the file's CRLF line breaks" if crlf else ""
            return f"Edited {remote} ({count if replace_all else 1} replacement(s){note})"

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
            failure = _helper_failure(res, "list_files timed out after 60s; list a smaller directory")
            if failure is not None:
                raise RuntimeError(failure)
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
            failure = _helper_failure(res, "grep timed out after 60s; narrow the path or simplify the pattern")
            if failure is not None:
                raise RuntimeError(failure)
            return truncate_output(res.stdout.strip() or "(no matches)")

        return self._run("grep", {"pattern": pattern, "path": path}, go)

    def _pushed_head(self) -> str:
        """``<agent>@<short sha>`` if HEAD is exactly what was pushed to the current branch on origin, else raise."""
        cmd = (
            f"branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || printf %s {shlex.quote(self.agent)}); "
            f'[ -n "$branch" ] && [ "$branch" != HEAD ] || branch={shlex.quote(self.agent)}; '
            'printf "branch=%s\\n" "$branch"; '
            # Full ids: `--short` implies `--verify`, which takes one revision only ("Needed a single revision").
            'git rev-parse HEAD "refs/remotes/origin/$branch"'
        )
        res = exec_with_retry(self.sandbox, cmd, cwd=self.cwd, timeout_seconds=60)
        tokens = res.stdout.split()
        branch = self.agent
        if tokens and tokens[0].startswith("branch="):
            branch = tokens.pop(0).split("=", 1)[1] or self.agent
        if res.exit_code != 0 or len(tokens) != 2:
            raise ValueError(f"origin/{branch} not found: commit and push before using attach_commit")
        head, pushed = tokens
        if head != pushed:
            raise ValueError(f"HEAD {head[:7]} is not pushed (origin/{branch} is at {pushed[:7]}): push first")
        return f"{self.agent}@{head[:7]}"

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

    def _chat_rows(self, after_ms: int, *, include_lag: bool = True) -> list[tuple[int, str, str, bool]]:
        """``(ts, author, line, mentions_me)`` for new chat messages, oldest first."""
        listing = self.disk.list_objects(self._key("chat") + "/", recursive=True)
        entries: list[tuple[int, str, int | None]] = []
        for obj in listing.objects:
            m = re.match(r"^(\d+)-.+\.json$", obj.key.rsplit("/", 1)[-1])
            if not m:
                continue
            ts = int(m.group(1))
            if (
                ts > after_ms
                or (include_lag and ts > after_ms - CHAT_LAG_MS and obj.key not in self._seen_chat)
                or obj.key in self._chat_retry  # its download failed: read it again, though the cursor moved on
            ):
                entries.append((ts, obj.key, listed_size(obj)))
        # Any sandbox can write chat files: read only the newest few, each one size-checked before it is downloaded.
        entries = sorted(entries, key=lambda entry: entry[:2])[-MAX_CHAT_MESSAGES:]
        rows = []
        for ts, key, size in entries:
            try:
                raw = read_object(self.disk, key, MAX_MESSAGE_BYTES, size=size)
            except Exception as exc:
                # A message not read yet whose download failed (a 503 burst, a read timeout) stays unseen, so the next
                # polls read it again: marking it seen would lose a mention for good. A key that keeps failing, is too
                # large to download, or was read before is reported as unreadable, as before.
                tries = self._chat_retry.pop(key, 0) + 1
                if tries < MAX_CHAT_READ_TRIES and key not in self._seen_chat and not isinstance(exc, ObjectTooLarge):
                    self._chat_retry[key] = tries
                    continue
                self._seen_chat.add(key)
                rows.append((ts, "?", f"[{ts}] (unreadable message: {exc})", False))
                continue
            self._chat_retry.pop(key, None)
            self._seen_chat.add(key)
            try:
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not a chat message object")
            except Exception as exc:
                rows.append((ts, "?", f"[{ts}] (unreadable message: {exc})", False))
                continue
            author = str(data.get("agent", "?"))
            if author == "you":
                # The operator addresses agents by name, in any case (@ALL, @Elf-2). Other @tokens (express@4.19,
                # ops@example.com, @types/node) address nobody, so a message that names no agent is for everyone.
                mentions = data.get("mentions")
                names = [m.lower() for m in mentions if isinstance(m, str)] if isinstance(mentions, list) else []
                known = {self.agent.lower(), "all", "qa-elf", *(name.lower() for name in self.team or ())}
                targets = {n for n in names if n in known or _AGENT_NAME.fullmatch(n.removeprefix("reviewer-"))}
                mentioned = not targets or "all" in targets or self.agent.lower() in targets
                rows.append((ts, author, f"[{ts}] {author} [from the human operator]: {data.get('message', '')}", mentioned))
            else:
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
                rows = self._chat_rows(after, include_lag=(not wait or after > 0))
                if rows:
                    after = max(after, rows[-1][0])
                    self._read_cursor = max(self._read_cursor, after)
                selected = [
                    (author, line)
                    for _, author, line, mentioned in rows
                    if (mentioned or not mentions_only) and not (wait and author == self.agent)
                ]
                human_lines = [line for author, line in selected if author == "you"]
                agent_lines = [line for author, line in selected if author != "you"]
                lines = human_lines + agent_lines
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
# A reviewer runs under another slot's agent name, so board_update would overwrite that slot's row: not offered.
READ_ONLY_TOOL_NAMES = [
    "read_file",
    "list_files",
    "grep",
    "chat_say",
    "chat_read",
]


def build_mcp_server(core: BridgeCore, *, read_only: bool = False) -> Any:
    """Register every tool (or read-only review subset) on an MCP server named ``elves``."""
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("elves")
    names = READ_ONLY_TOOL_NAMES if read_only else TOOL_NAMES
    for name in names:
        fn = getattr(core, name)
        server.add_tool(fn, name=name, description=(fn.__doc__ or "").strip())
    return server


def run_bridge_stdio(core: BridgeCore, *, read_only: bool = False) -> None:
    configure_stderr_logging()
    build_mcp_server(core, read_only=read_only).run(transport="stdio")
