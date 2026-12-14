"""Shared in-memory fakes for the offline tests.

The second half of this module is the offline end-to-end harness used by ``tests/test_e2e_*.py``: ``FakeArchil``
(stateful sandboxes with a small POSIX shell, an in-memory git, fork, background processes, ``expose_port`` and a
shared disk with share links) and ``FakeClaude`` (the ``claude`` CLI, answering planning and QA calls and running
scripted brains that drive the real MCP bridge tools). Upstream repositories for ``--repo`` live in
``tests/fakes_repo.py``. Nothing there touches the network, the laptop's shell or a real model.
"""

from __future__ import annotations

import _thread
import base64
import copy
import fnmatch
import hashlib
import io
import itertools
import json
import posixpath
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace


class MemDisk:
    """Minimal stand-in for an Archil Disk (object API)."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self._mem_lock = threading.Lock()

    def put_object(self, key, body, content_type=None):
        payload = body.encode() if isinstance(body, str) else bytes(body)
        with self._mem_lock:
            self.store[key] = payload

    def get_object(self, key):
        with self._mem_lock:
            if key not in self.store:
                raise KeyError(key)
            return self.store[key]

    def append_object(self, key, body, content_type=None):
        chunk = bytes(body)
        with self._mem_lock:
            self.store[key] = self.store.get(key, b"") + chunk

    def list_objects(self, prefix=None, *, recursive=False, **_):
        prefix = prefix or ""
        objects, prefixes = [], set()
        with self._mem_lock:
            snapshot = self.store.copy()  # the live dashboard thread may write while another thread lists
        for key in sorted(snapshot):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            if not recursive and "/" in rest:
                prefixes.add(prefix + rest.split("/", 1)[0] + "/")
            else:
                objects.append(SimpleNamespace(key=key, size=len(snapshot[key])))
        return SimpleNamespace(objects=objects, common_prefixes=sorted(prefixes), is_truncated=False)


@dataclass
class FakeResult:
    exit_code: int = 0
    status: str = "completed"
    stdout: str = ""
    stderr: str = ""


class FakeSandbox:
    """Records commands; ``fail_on`` makes matching commands exit non-zero."""

    _counter = 0
    _counter_lock = threading.Lock()  # elves create their sandboxes from parallel threads

    def __init__(self, fail_on: str | None = None) -> None:
        with FakeSandbox._counter_lock:
            FakeSandbox._counter += 1
            self.id = f"sbx-{FakeSandbox._counter}"
        self.fail_on = fail_on
        self.commands: list[str] = []
        self.stopped = False
        self.deleted = False

    def exec(self, command, **_):
        self.commands.append(command)
        if self.fail_on and self.fail_on in command:
            return FakeResult(exit_code=1, stderr=f"simulated failure for {self.fail_on}")
        return FakeResult(stdout="ok\n")

    def stop(self, **_):
        self.stopped = True

    def delete(self):
        self.deleted = True


class FakeSandboxes:
    def __init__(self, owner) -> None:
        self.owner = owner

    def create(self, **kwargs):
        box = FakeSandbox(fail_on=self.owner.fail_on if kwargs.get("labels", {}).get("agent") != "santa" else None)
        box.kwargs = kwargs
        self.owner.created.append(box)
        return box


class FakeClient:
    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.created: list[FakeSandbox] = []
        self.sandboxes = FakeSandboxes(self)


def _share(self, key, expires_in=None):
    return SimpleNamespace(url=f"https://share.invalid/{key}?exp={expires_in}", expires_in=expires_in)


MemDisk.share = _share


class _Files:
    def __init__(self) -> None:
        self.uploaded: dict[str, bytes] = {}

    def upload_file(self, local_path, remote_path, *, mode=None):
        from pathlib import Path

        self.uploaded[remote_path] = Path(local_path).read_bytes()

    def download_file(self, remote_path, local_path):
        from pathlib import Path

        Path(local_path).write_bytes(self.uploaded[remote_path])


class _Proc:
    def __init__(self) -> None:
        self.disconnected = False

    def disconnect(self):
        self.disconnected = True

    def kill(self):
        pass


def guard_candidates(command: str) -> list[str]:
    """The candidate branches of an ``orchestrator._branches_holding`` command, in order."""
    return re.findall(r"if git rev-parse --verify --quiet refs/remotes/origin/(\S+) >/dev/null; then", command)


def guard_keep(command: str) -> dict[str, list[str]]:
    """Per candidate of a ``_branches_holding`` command: the refs (origin/ stripped) its merge bases may sit on."""
    keep = {}
    for block in command.split("; fi; fi")[:-1]:
        (name,) = guard_candidates(block + "; fi; fi")
        refs = re.search(r"for k in (.*?); do", block).group(1).split()
        keep[name] = [ref.removeprefix("refs/remotes/origin/") for ref in refs]
    return keep


class ScriptedSandbox(FakeSandbox):
    """A sandbox whose answers depend on shared ``state`` (used to script merge conflicts and failing tests)."""

    def __init__(self, state: dict, **kwargs) -> None:
        super().__init__()
        self.state = state
        self.files = _Files()
        self.kwargs = kwargs
        self.runs: list[tuple[str, dict, _Proc]] = []  # background processes started with run()
        self.exposed: list[int] = []

    def exec(self, command, **kwargs):
        self.commands.append(command)
        st = self.state
        if "holds" in st and "git merge-base --all" in command:
            # orchestrator._branches_holding: st["holds"](branch, candidate) says if branch holds candidate's commits
            names = guard_candidates(command)
            tip = re.search(r"git merge-base --all refs/remotes/origin/\S+ refs/remotes/origin/([^\s)]+)\)", command).group(1)
            return FakeResult(stdout="".join(f"{name}\n" for name in names if st["holds"](tip, name)))
        if "git merge --no-ff" in command and "origin/elf-2" in command and st.get("conflict") and not st.get("healed"):
            return FakeResult(exit_code=1, stdout="CONFLICT (content): Merge conflict in server.js")
        if "--diff-filter=U" in command:
            return FakeResult(stdout="" if st.get("healed") or not st.get("conflict") else "server.js\n")
        if command.startswith("git diff --name-only"):
            by_ref = st.get("diff_files_by_ref") or {}
            for ref, files_out in by_ref.items():
                if ref in command:
                    return FakeResult(stdout=files_out)
            return FakeResult(stdout="")
        if command.startswith("npm test"):
            fails = st.get("test_fail_until_heals", 0)
            if st.get("heals", 0) < fails:
                return FakeResult(exit_code=1, stdout="not ok 1 - something broke")
            return FakeResult(stdout="ok 1 - all good")
        if command.startswith("git log --graph"):
            return FakeResult(stdout=st.get("merge_graph", ""))
        if command.startswith("git log --format"):
            return FakeResult(stdout="abc1234 feat: some work\n")
        if "urllib.request" in command:
            return FakeResult(stdout="200\n")
        env = kwargs.get("env") or {}
        if "ELVES_DEPTH" in env:
            return FakeResult(stdout="[]\n")
        if "ELVES_LIMIT" in env:  # the bridge's bounded read helper: serve files written through upload_file
            import base64

            data = self.files.uploaded.get(env["ELVES_PATH"])
            if data is None:
                return FakeResult(exit_code=2, stderr="No such file or directory")
            if len(data) > int(env["ELVES_LIMIT"]):
                return FakeResult(exit_code=3, stderr="file is too large")
            return FakeResult(stdout=base64.b64encode(data).decode("ascii"))
        return FakeResult(stdout="ok\n")

    def run(self, command, **kwargs):
        proc = _Proc()
        self.runs.append((command, kwargs, proc))
        return proc

    def expose_port(self, port):
        self.exposed.append(port)
        return f"{port}-fake.example.app"

    def set_timeout(self, *a, **k):
        pass


class ScriptedClient(FakeClient):
    def __init__(self, state: dict) -> None:
        super().__init__()
        self.state = state
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ScriptedSandbox(outer.state, **kwargs)
                box.kwargs = kwargs
                outer.created.append(box)
                return box

        self.sandboxes = _Boxes()


# =====================================================================================================================
# Offline end-to-end harness, part 1: a small POSIX shell
# =====================================================================================================================


class ShellSyntaxError(ValueError):
    """The fake shell met syntax it does not model; the sandbox records it as a harness violation."""


class ShellRejected(ShellSyntaxError):
    """A command every real shell (bash, dash, sh) rejects as a syntax error, such as ``--format=%(refname)``."""


class _ShellExit(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Tok:
    kind: str  # "word", "op" or "redir"
    parts: list = field(default_factory=list)  # word parts: (quoting, text), quoting is "u", "sq" or "dq"
    op: str = ""
    fd: int = 1

    def plain(self) -> str | None:
        """The literal text of an unquoted word without expansions (used for reserved words)."""
        if self.kind == "word" and len(self.parts) == 1 and self.parts[0][0] == "u" and "$" not in self.parts[0][1]:
            return self.parts[0][1]
        return None


def _match_dquote(s: str, i: int) -> int:
    """Index of the ``"`` that closes a double-quoted string whose body starts at ``i``."""
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i
        if s.startswith("$(", i):
            i = _match_paren(s, i + 2) + 1
            continue
        i += 1
    raise ShellSyntaxError('unterminated "')


def _match_paren(s: str, i: int) -> int:
    """Index of the ``)`` that closes a ``$(`` whose body starts at ``i``."""
    depth = 1
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            end = s.find("'", i + 1)
            if end < 0:
                raise ShellSyntaxError("unterminated '")
            i = end + 1
            continue
        if c == '"':
            i = _match_dquote(s, i + 1) + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ShellSyntaxError("unterminated $(")


_REDIR = re.compile(r"(\d?)(>>|>&|>|<)")


def _tokenize(src: str) -> list[_Tok]:
    toks: list[_Tok] = []
    parts: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            parts.append(("u", "".join(buf)))
            buf.clear()

    def end_word() -> None:
        flush()
        if parts:
            toks.append(_Tok("word", list(parts)))
            parts.clear()

    i = 0
    while i < len(src):
        c = src[i]
        if c in " \t":
            end_word()
            i += 1
        elif c == "\n":
            end_word()
            toks.append(_Tok("op", op=";"))
            i += 1
        elif c == "\\":
            if src[i + 1 : i + 2] == "\n":
                i += 2
                continue
            flush()
            parts.append(("sq", src[i + 1 : i + 2]))
            i += 2
        elif c == "'":
            end = src.find("'", i + 1)
            if end < 0:
                raise ShellSyntaxError("unterminated '")
            flush()
            parts.append(("sq", src[i + 1 : end]))
            i = end + 1
        elif c == '"':
            end = _match_dquote(src, i + 1)
            flush()
            parts.append(("dq", src[i + 1 : end]))
            i = end + 1
        elif src.startswith("$(", i):
            end = _match_paren(src, i + 2)
            buf.append(src[i : end + 1])
            i = end + 1
        elif c == "#" and not buf and not parts:
            end = src.find("\n", i)
            i = len(src) if end < 0 else end
        elif (c in "<>" or (c.isdigit() and not buf and not parts)) and (m := _REDIR.match(src, i)):
            end_word()
            default_fd = 0 if m.group(2) == "<" else 1
            toks.append(_Tok("redir", op=m.group(2), fd=int(m.group(1)) if m.group(1) else default_fd))
            i = m.end()
        elif src.startswith(("&&", "||"), i):
            end_word()
            toks.append(_Tok("op", op=src[i : i + 2]))
            i += 2
        elif c == "(" and (buf or parts) and (parts or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=?", "".join(buf))):
            # An unquoted `(` glued to a word (other than `name()` or a bash `name=(` array): bash, dash and sh all
            # stop with a syntax error (exit 2) before running anything.
            raise ShellRejected("syntax error near unexpected token `('")
        elif c in ";|&()":
            end_word()
            toks.append(_Tok("op", op=c))
            i += 1
        else:
            buf.append(c)
            i += 1
    end_word()
    return toks


class _Parser:
    """Recursive descent over the token list: lists, and-or chains, pipes, subshells, ``for`` and ``if``."""

    def __init__(self, toks: list[_Tok]) -> None:
        self.toks = toks
        self.i = 0

    def peek(self) -> _Tok | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> _Tok | None:
        tok = self.peek()
        self.i += 1
        return tok

    def at_op(self, *ops: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "op" and tok.op in ops

    def at_word(self, *words: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.plain() in words

    def expect_word(self, word: str) -> None:
        if not self.at_word(word):
            raise ShellSyntaxError(f"expected {word!r}")
        self.i += 1

    def parse(self) -> tuple:
        node = self.parse_list()
        if self.peek() is not None:
            raise ShellSyntaxError(f"unexpected token {self.peek()!r}")
        return node

    def parse_list(self, stop_words: tuple[str, ...] = (), stop_ops: tuple[str, ...] = ()) -> tuple:
        items = []
        while True:
            while self.at_op(";", "&"):
                self.i += 1
            tok = self.peek()
            if tok is None or (tok.kind == "op" and tok.op in stop_ops) or (stop_words and tok.plain() in stop_words):
                break
            items.append(self.parse_and_or())
        return ("list", items)

    def parse_and_or(self) -> tuple:
        first = self.parse_pipeline()
        rest = []
        while self.at_op("&&", "||"):
            op = self.take().op
            rest.append((op, self.parse_pipeline()))
        return ("andor", first, rest) if rest else first

    def parse_pipeline(self) -> tuple:
        cmds = [self.parse_command()]
        while self.at_op("|"):
            self.i += 1
            cmds.append(self.parse_command())
        return ("pipe", cmds) if len(cmds) > 1 else cmds[0]

    def parse_command(self) -> tuple:
        if self.at_op("("):
            self.i += 1
            body = self.parse_list(stop_ops=(")",))
            if not self.at_op(")"):
                raise ShellSyntaxError("missing )")
            self.i += 1
            return ("subshell", body, self.parse_redirs())
        if self.at_word("for"):
            self.i += 1
            var = self.take().plain()
            self.expect_word("in")
            words = []
            while self.peek() is not None and self.peek().kind == "word":
                words.append(self.take())
            while self.at_op(";"):
                self.i += 1
            self.expect_word("do")
            body = self.parse_list(stop_words=("done",))
            self.expect_word("done")
            return ("for", var, words, body)
        if self.at_word("if"):
            self.i += 1
            cond = self.parse_list(stop_words=("then",))
            self.expect_word("then")
            then = self.parse_list(stop_words=("else", "fi"))
            other = None
            if self.at_word("else"):
                self.i += 1
                other = self.parse_list(stop_words=("fi",))
            self.expect_word("fi")
            return ("if", cond, then, other)
        words, redirs = [], []
        while True:
            tok = self.peek()
            if tok is None or tok.kind == "op":
                break
            if tok.kind == "redir":
                redirs.append(self.parse_redir())
            else:
                words.append(self.take())
        if not words and not redirs:
            raise ShellSyntaxError(f"empty command at token {self.i}")
        return ("simple", words, redirs)

    def parse_redirs(self) -> list:
        out = []
        while self.peek() is not None and self.peek().kind == "redir":
            out.append(self.parse_redir())
        return out

    def parse_redir(self) -> tuple:
        tok = self.take()
        target = self.take()
        if target is None or target.kind != "word":
            raise ShellSyntaxError("redirection without a target")
        return (tok.fd, tok.op, target)


class _IO:
    def __init__(self, stdin: str = "") -> None:
        self.stdin = stdin
        self.out: list[str] = []
        self.err: list[str] = []


def _resolve_path(cwd: str, path: str) -> str:
    return posixpath.normpath(posixpath.join(cwd or "/", path))


class MiniShell:
    """A small ``sh``: lists, ``&&``/``||``, pipes, subshells, ``for``, ``if``, ``$(...)``, ``$var``, quoting and
    redirections. Builtins run here; every other program goes to ``run_program(argv, ctx, io) -> exit code``."""

    def __init__(self, run_program, *, file_test, write_file) -> None:
        self.run_program = run_program
        self.file_test = file_test  # (flag, absolute path) -> bool
        self.write_file = write_file  # (absolute path, text, append) for `> file`

    def run(self, command: str, *, cwd: str = "/", env: dict[str, str] | None = None) -> tuple[int, str, str]:
        ctx = SimpleNamespace(vars=dict(env or {}), cwd=cwd or "/", status=0)
        out = _IO()
        node = _Parser(_tokenize(command)).parse()
        try:
            code = self._exec(node, ctx, out)
        except _ShellExit as exc:
            code = exc.code
        return code, "".join(out.out), "".join(out.err)

    # ------------------------------------------------------------------------------------------------- execution
    def _exec(self, node: tuple, ctx: SimpleNamespace, out: _IO) -> int:
        kind = node[0]
        if kind == "list":
            code = 0
            for item in node[1]:
                code = ctx.status = self._exec(item, ctx, out)
            return code
        if kind == "andor":
            code = ctx.status = self._exec(node[1], ctx, out)
            for op, rhs in node[2]:
                if (op == "&&") == (code == 0):
                    code = ctx.status = self._exec(rhs, ctx, out)
            return code
        if kind == "pipe":
            data, code = out.stdin, 0
            for cmd in node[1]:
                stage = _IO(data)
                code = self._exec(cmd, ctx, stage)
                out.err.extend(stage.err)
                data = "".join(stage.out)
            out.out.append(data)
            return code
        if kind == "subshell":
            sub_ctx = SimpleNamespace(vars=dict(ctx.vars), cwd=ctx.cwd, status=ctx.status)
            sub = _IO(out.stdin)
            try:
                code = self._exec(node[1], sub_ctx, sub)
            except _ShellExit as exc:
                code = exc.code
            self._route(sub, node[2], ctx, out)
            return code
        if kind == "for":
            code = 0
            for value in self._expand_words(node[2], ctx):
                ctx.vars[node[1]] = value
                code = ctx.status = self._exec(node[3], ctx, out)
            return code
        if kind == "if":
            if self._exec(node[1], ctx, out) == 0:
                return self._exec(node[2], ctx, out)
            return self._exec(node[3], ctx, out) if node[3] is not None else 0
        return self._simple(node[1], node[2], ctx, out)

    def _simple(self, words: list[_Tok], redirs: list, ctx: SimpleNamespace, out: _IO) -> int:
        words = list(words)
        assigns: list[tuple[str, str]] = []
        while words:
            quoting, text = words[0].parts[0]
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", text) if quoting == "u" else None
            if not m:
                break
            tok = words.pop(0)
            value_parts = [("u", text[m.end() :]), *tok.parts[1:]]
            assigns.append((m.group(1), self._expand_parts(value_parts, ctx, split=False)[0]))
        argv = self._expand_words(words, ctx)
        if not argv:
            ctx.vars.update(assigns)
            self._route(_IO(), redirs, ctx, out)
            return 0
        saved = dict(ctx.vars) if assigns else None
        ctx.vars.update(assigns)
        sub = _IO(out.stdin)
        try:
            code = self._builtin(argv, ctx, sub)
        finally:
            if saved is not None:
                ctx.vars = saved
        self._route(sub, redirs, ctx, out)
        return code

    def _route(self, sub: _IO, redirs: list, ctx: SimpleNamespace, out: _IO) -> None:
        dest: dict[int, object] = {1: "out", 2: "err"}
        for fd, op, target in redirs:
            value = self._expand_parts(target.parts, ctx, split=False)[0]
            if op == ">&":
                dest[fd] = dest.get(int(value), "out")
            elif op in (">", ">>"):
                path = _resolve_path(ctx.cwd, value)
                dest[fd] = "null" if value == "/dev/null" else ("file", path, op == ">>")
                if dest[fd] != "null" and op == ">":
                    self.write_file(path, "", False)
        for fd, chunks in ((1, sub.out), (2, sub.err)):
            text = "".join(chunks)
            where = dest.get(fd, "out")
            if not text or where == "null":
                continue
            if where == "out":
                out.out.append(text)
            elif where == "err":
                out.err.append(text)
            else:
                self.write_file(where[1], text, True)

    # ------------------------------------------------------------------------------------------------- expansion
    def _expand_words(self, toks: list[_Tok], ctx: SimpleNamespace) -> list[str]:
        fields: list[str] = []
        for tok in toks:
            fields.extend(self._expand_parts(tok.parts, ctx, split=True))
        return fields

    def _expand_parts(self, parts: list, ctx: SimpleNamespace, *, split: bool) -> list[str]:
        fields: list[str] = []
        cur: str | None = None
        for quoting, text in parts:
            if quoting == "sq":
                cur = (cur or "") + text
                continue
            for literal, value in self._expand_text(text, ctx, in_dquote=quoting == "dq"):
                if literal or not split or quoting == "dq":
                    cur = (cur or "") + value
                    continue
                pieces = value.split()
                if not pieces:
                    if value and cur is not None:
                        fields.append(cur)
                        cur = None
                    continue
                if value[:1].isspace() and cur is not None:
                    fields.append(cur)
                    cur = None
                for k, piece in enumerate(pieces):
                    cur = (cur or "") + piece
                    if k < len(pieces) - 1:
                        fields.append(cur)
                        cur = None
                if value[-1:].isspace():
                    fields.append(cur)
                    cur = None
        if cur is not None:
            fields.append(cur)
        return fields if split else ["".join(fields)]

    def _expand_text(self, text: str, ctx: SimpleNamespace, *, in_dquote: bool):
        i, lit = 0, []
        while i < len(text):
            c = text[i]
            if c == "\\" and in_dquote and text[i + 1 : i + 2] in ('"', "\\", "$", "`"):
                lit.append(text[i + 1])
                i += 2
                continue
            if text.startswith("$(", i):
                end = _match_paren(text, i + 2)
                if lit:
                    yield True, "".join(lit)
                    lit = []
                yield False, self._substitute(text[i + 2 : end], ctx)
                i = end + 1
                continue
            if c == "$":
                m = re.match(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*)|(\?))", text[i:])
                if m:
                    if lit:
                        yield True, "".join(lit)
                        lit = []
                    name = m.group(1) or m.group(2)
                    yield False, str(ctx.status) if m.group(3) else ctx.vars.get(name, "")
                    i += m.end()
                    continue
            lit.append(c)
            i += 1
        if lit:
            yield True, "".join(lit)

    def _substitute(self, inner: str, ctx: SimpleNamespace) -> str:
        sub_ctx = SimpleNamespace(vars=dict(ctx.vars), cwd=ctx.cwd, status=ctx.status)
        sub = _IO()
        try:
            code = self._exec(_Parser(_tokenize(inner)).parse(), sub_ctx, sub)
        except _ShellExit as exc:
            code = exc.code
        ctx.status = code
        return "".join(sub.out).rstrip("\n")

    # -------------------------------------------------------------------------------------------------- builtins
    def _builtin(self, argv: list[str], ctx: SimpleNamespace, out: _IO) -> int:
        name, args = argv[0], argv[1:]
        if name == "exit":
            raise _ShellExit(int(args[0]) if args else ctx.status)
        if name in ("true", ":"):
            return 0
        if name == "false":
            return 1
        if name == "cd":
            ctx.cwd = _resolve_path(ctx.cwd, args[0] if args else "/")
            return 0
        if name == "echo":
            newline = args[:1] != ["-n"]
            out.out.append(" ".join(args if newline else args[1:]) + ("\n" if newline else ""))
            return 0
        if name == "printf":
            values = list(args[1:])
            fmt = args[0] if args else ""
            text = re.sub(r"%[sd]", lambda _m: values.pop(0) if values else "", fmt)
            out.out.append(text.replace("\\n", "\n"))
            return 0
        if name in ("test", "["):
            if name == "[":
                if args[-1:] != ["]"]:
                    raise ShellSyntaxError("[ without ]")
                args = args[:-1]
            return 0 if self._test(args, ctx) else 1
        if name == "sleep":
            return 0  # the fake world has no clocks to wait for
        if name == "seq":
            nums = [int(a) for a in args]
            first, last = (1, nums[0]) if len(nums) == 1 else (nums[0], nums[-1])
            out.out.append("".join(f"{n}\n" for n in range(first, last + 1)))
            return 0
        if name == "export":
            for item in args:
                key, _, value = item.partition("=")
                ctx.vars[key] = value
            return 0
        return self.run_program(argv, ctx, out)

    def _test(self, args: list[str], ctx: SimpleNamespace) -> bool:
        negate = args[:1] == ["!"]
        if negate:
            args = args[1:]
        if len(args) == 2 and args[0] in ("-z", "-n"):
            result = (args[1] == "") == (args[0] == "-z")
        elif len(args) == 2 and args[0] in ("-f", "-e", "-d"):
            result = self.file_test(args[0], _resolve_path(ctx.cwd, args[1]))
        elif len(args) == 3 and args[1] in ("=", "=="):
            result = args[0] == args[2]
        elif len(args) == 3 and args[1] == "!=":
            result = args[0] != args[2]
        elif len(args) == 3 and args[1] in ("-eq", "-ne", "-gt", "-lt", "-ge", "-le"):
            a, b = int(args[0]), int(args[2])
            result = {"-eq": a == b, "-ne": a != b, "-gt": a > b, "-lt": a < b, "-ge": a >= b, "-le": a <= b}[args[1]]
        elif len(args) == 1:
            result = args[0] != ""
        elif not args:
            result = False
        else:
            raise ShellSyntaxError(f"unsupported test expression {args}")
        return result != negate


# =====================================================================================================================
# Offline end-to-end harness, part 2: an in-memory git
# =====================================================================================================================

# The first line after the header of a fake bundle made from shallow history (`git clone` of the real one fails).
SHALLOW_BUNDLE_MARK = "# fake: shallow history, git clone of this bundle fails"


@dataclass
class Commit:
    sha: str
    parents: tuple[str, ...]
    tree: dict[str, bytes]
    message: str
    author: str
    email: str
    committer: str
    seq: int

    @property
    def subject(self) -> str:
        return self.message.splitlines()[0] if self.message else ""


class BareRepo:
    def __init__(self, head: str = "main") -> None:
        self.head = head
        self.refs: dict[str, str] = {}
        self.detached: str | None = None  # the commit HEAD points at when it is detached (``head`` is then unused)
        self.shallow = False  # a ``--depth`` clone that cut the history (see tests/fakes_repo.py)
        self.origin_url: str | None = None  # ``remote.origin.url`` of a ``git clone --bare`` of an upstream
        self.size_kb = 64  # what ``du -sk`` reports
        # ref -> [the commit other sandboxes still see, fetches left, the pushing sandbox] (FakeArchil.push_lag): their
        # fetches and --git-dir reads see that commit (a clone does not), and only their fetches count the lag down
        self.lagged: dict[str, list] = {}


class WorkTree:
    """A clone's state; its files live in the sandbox filesystem under ``root``."""

    def __init__(self, root: str, branch: str = "main") -> None:
        self.root = root
        self.branch: str | None = branch  # None when HEAD is detached
        self.detached: str | None = None
        self.branches: dict[str, str] = {}
        self.remote_refs: dict[str, str] = {}
        self.origin: str | None = None
        self.index: dict[str, bytes] = {}
        self.merge_head: str | None = None
        self.merge_msg = ""
        self.unmerged: set[str] = set()
        self.shallow = False  # cloned from a shallow repository (``git rev-parse --is-shallow-repository``)


def _conflict_text(ours: bytes | None, theirs: bytes | None, label: str) -> bytes:
    def side(data: bytes | None) -> bytes:
        data = data or b""
        return data if data.endswith(b"\n") or not data else data + b"\n"

    return b"<<<<<<< HEAD\n" + side(ours) + b"=======\n" + side(theirs) + f">>>>>>> {label}\n".encode()


def three_way_merge(base: dict, ours: dict, theirs: dict, label: str) -> tuple[dict, dict[str, str]]:
    """File-level three-way merge: ``(merged tree, {path: conflict kind})``; conflicted files get markers."""
    merged: dict[str, bytes] = {}
    conflicts: dict[str, str] = {}
    for path in sorted(set(base) | set(ours) | set(theirs)):
        b, o, t = base.get(path), ours.get(path), theirs.get(path)
        if o == t:
            value = o
        elif o == b:
            value = t
        elif t == b:
            value = o
        else:
            conflicts[path] = "add/add" if b is None else ("modify/delete" if o is None or t is None else "content")
            value = (o or t) if conflicts[path] == "modify/delete" else _conflict_text(o, t, label)
        if value is not None:
            merged[path] = value
    return merged, conflicts


class FakeGit:
    """``git`` for one sandbox. Repos, worktrees and the object store live in the ``FakeArchil`` world."""

    def __init__(self, world: FakeArchil, box: ArchilSandbox) -> None:
        self.world = world
        self.box = box

    # ------------------------------------------------------------------------------------------------- plumbing
    def run(self, argv: list[str], ctx: SimpleNamespace, out: _IO) -> int:
        self.ctx, self.io, self.argv = ctx, out, argv
        self.cwd, self.git_dir = ctx.cwd, None
        args = list(argv[1:])
        while args and args[0].startswith("-"):
            opt = args.pop(0)
            if opt.startswith("--git-dir="):
                self.git_dir = _resolve_path(self.cwd, opt.split("=", 1)[1])
            elif opt == "--git-dir":
                self.git_dir = _resolve_path(self.cwd, args.pop(0))
            elif opt == "-C":
                self.cwd = _resolve_path(self.cwd, args.pop(0))
            elif opt == "-c":
                args.pop(0)
            else:
                return self.unsupported()
        if not args:
            return self.unsupported()
        handler = getattr(self, "git_" + args[0].replace("-", "_"), None)
        return handler(args[1:]) if handler else self.unsupported()

    def unsupported(self) -> int:
        self.world.violation(f"{self.box.label}: git command not modelled by the fake: {' '.join(self.argv)}")
        self.err(f"fake git: unsupported command: {' '.join(self.argv)}\n")
        return 1

    def out(self, text: str) -> None:
        self.io.out.append(text)

    def err(self, text: str) -> None:
        self.io.err.append(text)

    def wt(self) -> WorkTree | None:
        tree = self.box.worktree_for(self.cwd)
        if tree is None:
            self.err("fatal: not a git repository (or any of the parent directories): .git\n")
        return tree

    def repo(self) -> BareRepo | None:
        return self.world.repo_at(self.box, self.git_dir) if self.git_dir else None

    def origin(self, wt: WorkTree) -> BareRepo | None:
        repo = self.world.repo_at(self.box, wt.origin) if wt.origin else None
        if repo is None:
            self.err("fatal: 'origin' does not appear to be a git repository\n")
        return repo

    def head(self, wt: WorkTree) -> str | None:
        return wt.branches.get(wt.branch) if wt.branch else wt.detached

    def tree(self, sha: str | None) -> dict[str, bytes]:
        return dict(self.world.commits[sha].tree) if sha else {}

    def work_files(self, wt: WorkTree) -> dict[str, bytes]:
        prefix = wt.root.rstrip("/") + "/"
        return {
            path[len(prefix) :]: data
            for path, data in self.box.files_under(wt.root).items()
            if not path[len(prefix) :].startswith(".git/")
        }

    def ignored(self, wt: WorkTree, rel: str, work: dict[str, bytes]) -> bool:
        patterns = [
            line.strip()
            for line in work.get(".gitignore", b"").decode("utf-8", "replace").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        ignored = False
        for pattern in patterns:  # like git, the last matching pattern wins and `!pattern` re-includes
            negate = pattern.startswith("!")
            pattern = pattern[1:] if negate else pattern
            if pattern.endswith("/"):
                if rel.startswith(pattern) or f"/{pattern}" in f"/{rel}":
                    ignored = not negate
            elif fnmatch.fnmatch(posixpath.basename(rel), pattern) or fnmatch.fnmatch(rel, pattern):
                ignored = not negate
        return ignored

    def set_branch(self, wt: WorkTree, name: str, sha: str) -> bool:
        """Create or move a branch; like git, ``a/b`` cannot coexist with a branch ``a`` (ref directory clash)."""
        clash = next((b for b in wt.branches if b != name and (b.startswith(name + "/") or name.startswith(b + "/"))), None)
        if clash is not None:
            self.err(f"fatal: cannot lock ref 'refs/heads/{name}': 'refs/heads/{clash}' exists\n")
            return False
        wt.branches[name] = sha
        return True

    def move_head(self, wt: WorkTree, sha: str) -> None:
        if wt.branch:
            wt.branches[wt.branch] = sha
        else:
            wt.detached = sha

    def switch(self, wt: WorkTree, sha: str | None) -> None:
        """Check out ``sha``: like git, keep local changes to files that are the same in both commits."""
        old, new = self.tree(self.head(wt)), self.tree(sha)
        index = dict(new)
        for path in set(old) | set(new):
            if old.get(path) == new.get(path):
                if path in wt.index:
                    index[path] = wt.index[path]
                else:
                    index.pop(path, None)
                continue
            target = f"{wt.root}/{path}"
            if path in new:
                self.box.write(target, new[path])
            else:
                self.box.remove(target)
        wt.index = index

    def reset_hard(self, wt: WorkTree, sha: str | None) -> None:
        new, head = self.tree(sha), self.tree(self.head(wt))
        work = self.work_files(wt)
        for path in set(work) | set(new):
            if path in new:
                if work.get(path) != new[path]:
                    self.box.write(f"{wt.root}/{path}", new[path])
            elif path in wt.index or path in head:
                self.box.remove(f"{wt.root}/{path}")
        wt.index = dict(new)
        wt.unmerged.clear()
        wt.merge_head = None

    def resolve(self, ref: str) -> str | None:
        if self.git_dir:
            repo = self.repo()
            if repo is None:
                return None
            local = self.mounted_refs(repo)
            remote, head = {}, local.get(repo.head)
        else:
            wt = self.box.worktree_for(self.cwd)
            if wt is None:
                return None
            local, remote, head = wt.branches, wt.remote_refs, self.head(wt)
        m = re.fullmatch(r"(.+?)((?:[~^]\d*)*)", ref)
        if not m:
            return None
        base, suffix = m.group(1), m.group(2)
        if base == "HEAD":
            sha = head
        elif base.startswith("refs/heads/"):
            sha = local.get(base[len("refs/heads/") :])
        elif base.startswith("refs/remotes/origin/"):
            sha = remote.get(base[len("refs/remotes/origin/") :])
        elif base in local:
            sha = local[base]
        elif base.startswith("origin/") and base[len("origin/") :] in remote:
            sha = remote[base[len("origin/") :]]
        elif re.fullmatch(r"[0-9a-f]{4,40}", base):
            found = [s for s in self.world.commits if s.startswith(base)]
            sha = found[0] if len(found) == 1 else None
        else:
            sha = None
        for step in re.findall(r"[~^]\d*", suffix):
            hops = int(step[1:] or 1) if step[0] == "~" else 1
            for _ in range(hops):
                parents = self.world.commits[sha].parents if sha else ()
                sha = parents[0] if parents else None
        return sha

    # ------------------------------------------------------------------------------------------------- commands
    def git_config(self, a: list[str]) -> int:
        a = [x for x in a if x not in ("--global", "--add", "--local")]
        if len(a) >= 2:
            self.box.git_config[a[0]] = a[1]
            return 0
        value = self.box.git_config.get(a[0]) if a else None
        if value is None:
            return 1
        self.out(value + "\n")
        return 0

    def git_init(self, a: list[str]) -> int:
        bare, branch, pos = "--bare" in a, "main", []
        items = iter(a)
        for x in items:
            if x in ("-q", "--quiet", "--bare"):
                continue
            if x in ("-b", "--initial-branch"):
                branch = next(items)
            elif x.startswith("--initial-branch="):
                branch = x.split("=", 1)[1]
            else:
                pos.append(x)
        path = _resolve_path(self.cwd, pos[0]) if pos else self.cwd
        if bare:
            self.world.create_repo(self.box, path, branch)
        else:
            self.box.worktrees[path] = WorkTree(path, branch)
            self.box.mkdir(path)
        return 0

    def git_clone(self, a: list[str]) -> int:
        import fakes_repo

        if "--mirror" in a:
            return self.unsupported()
        if "--bare" in a:  # `elves run --repo URL`: Santa's clone of an upstream (FakeArchil.upstreams)
            return fakes_repo.bare_clone(self, a)
        pos = [x for x in a if not x.startswith("-")]
        source, dest = _resolve_path(self.cwd, pos[0]), _resolve_path(self.cwd, pos[1])
        repo = self.world.repo_at(self.box, source)
        if repo is None:
            self.err(f"fatal: repository '{pos[0]}' does not exist\n")
            return 128
        if dest in self.box.worktrees or self.box.files_under(dest):
            self.err(f"fatal: destination path '{pos[1]}' already exists and is not an empty directory.\n")
            return 128
        branch, sha = fakes_repo.checkout_target(repo)
        wt = WorkTree(dest, branch)
        wt.detached = None if branch else sha  # like git: a detached HEAD in the source gives a detached checkout
        wt.origin = source
        wt.remote_refs = dict(repo.refs)
        wt.shallow = repo.shallow
        self.box.worktrees[dest] = wt
        self.box.mkdir(dest)
        if sha:
            if branch:
                wt.branches[branch] = sha
            for path, data in self.tree(sha).items():
                self.box.write(f"{dest}/{path}", data)
            wt.index = self.tree(sha)
        return 0

    def git_remote(self, a: list[str]) -> int:
        if self.git_dir and a[:1] == ["set-url"]:
            repo = self.repo()
            if repo is not None and a[1:2] == ["origin"] and len(a) == 3:
                repo.origin_url = a[2]
            return 0
        wt = self.wt()
        if wt is None:
            return 128
        if a[:2] in (["add", "origin"], ["set-url", "origin"]):
            wt.origin = _resolve_path(self.cwd, a[2])
            return 0
        if a[:2] == ["get-url", "origin"] and wt.origin:
            self.out(wt.origin + "\n")
            return 0
        return self.unsupported()

    def git_add(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        work = self.work_files(wt)
        paths = [x for x in a if not x.startswith("-")]
        if "-A" in a or "--all" in a or "." in paths:
            wt.index = {p: d for p, d in work.items() if p in wt.index or not self.ignored(wt, p, work)}
            wt.unmerged.clear()
            return 0
        force, refused = "-f" in a or "--force" in a, []
        for raw in paths:
            rel = posixpath.relpath(_resolve_path(self.cwd, raw), wt.root)
            if rel in work and rel not in wt.index and not force and self.ignored(wt, rel, work):
                refused.append(rel)  # like git: an untracked ignored path is only added with -f
                continue
            if rel in work:
                wt.index[rel] = work[rel]
            elif rel in wt.index:
                del wt.index[rel]
            else:
                self.err(f"fatal: pathspec '{raw}' did not match any files\n")
                return 128
            wt.unmerged.discard(rel)
        if refused:
            self.err("The following paths are ignored by one of your .gitignore files:\n" + "\n".join(refused)
                     + "\nhint: Use -f if you really want to add them.\n")
            return 1
        return 0

    def git_commit(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        msg, quiet, all_files, allow_empty = None, False, False, False
        i = 0
        while i < len(a):
            x = a[i]
            if x in ("-m", "--message"):
                msg, i = a[i + 1], i + 2
                continue
            if x.startswith("--message="):
                msg = x.split("=", 1)[1]
            elif x in ("--no-edit", "--no-verify"):
                pass
            elif x == "--allow-empty":
                allow_empty = True
            elif x in ("-q", "--quiet"):
                quiet = True
            elif re.fullmatch(r"-[qam]+", x):
                quiet = quiet or "q" in x
                all_files = all_files or "a" in x
                if x.endswith("m"):
                    msg, i = a[i + 1], i + 2
                    continue
            else:
                return self.unsupported()
            i += 1
        if all_files:
            work = self.work_files(wt)
            for path in list(wt.index):
                if path in work:
                    wt.index[path] = work[path]
                else:
                    del wt.index[path]
        if wt.unmerged:
            self.err("error: Committing is not possible because you have unmerged files.\n")
            return 128
        head = self.head(wt)
        if wt.merge_head is None and wt.index == self.tree(head) and not allow_empty:
            self.out(f"On branch {wt.branch}\nnothing to commit, working tree clean\n")
            return 1
        if msg is None:
            if wt.merge_head is None:
                self.err("Aborting commit due to empty commit message.\n")
                return 1
            msg = wt.merge_msg
        name, email = self.box.git_config.get("user.name"), self.box.git_config.get("user.email")
        if not name or not email:
            self.err("Author identity unknown\n\n*** Please tell me who you are.\n")
            return 128
        parents = tuple(p for p in (head, wt.merge_head) if p)
        commit = self.world.new_commit(parents, dict(wt.index), msg, name, email)
        self.move_head(wt, commit.sha)
        wt.merge_head, wt.merge_msg = None, ""
        if not quiet:
            self.out(f"[{wt.branch or 'detached HEAD'} {commit.sha[:7]}] {commit.subject}\n")
        return 0

    def git_diff(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        flags = {x for x in a if x.startswith("-")}
        pos = [x for x in a if not x.startswith("-")]
        if "--diff-filter=U" in flags:
            self.out("".join(f"{p}\n" for p in sorted(wt.unmerged)))
            return 0
        if "--cached" in flags or "--staged" in flags:
            head = self.tree(self.head(wt))
            changed = sorted(p for p in set(head) | set(wt.index) if head.get(p) != wt.index.get(p))
        elif len(pos) == 1 and ".." in pos[0]:
            left, right = pos[0].split("..", 1)
            a_sha, b_sha = self.resolve(left or "HEAD"), self.resolve(right or "HEAD")
            if a_sha is None or b_sha is None:
                self.err(f"fatal: bad revision '{pos[0]}'\n")
                return 128
            ta, tb = self.tree(a_sha), self.tree(b_sha)
            changed = sorted(p for p in set(ta) | set(tb) if ta.get(p) != tb.get(p))
        elif not pos:
            work = self.work_files(wt)
            changed = sorted(p for p in wt.index if work.get(p) != wt.index.get(p))
        else:
            return self.unsupported()
        if "--quiet" in flags or "--exit-code" in flags:
            return 1 if changed else 0
        if "--name-only" in flags:
            self.out("".join(f"{p}\n" for p in changed))
            return 0
        return self.unsupported()

    def git_status(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        head, work = self.tree(self.head(wt)), self.work_files(wt)
        lines = [f"UU {p}" for p in sorted(wt.unmerged)]
        for path in sorted(set(head) | set(wt.index) | set(work)):
            if path in wt.unmerged:
                continue
            h, i, w = head.get(path), wt.index.get(path), work.get(path)
            if h is None and i is None:
                if w is not None and not self.ignored(wt, path, work):
                    lines.append(f"?? {path}")
                continue
            x = " " if i == h else ("A" if h is None else "D" if i is None else "M")
            y = " " if w == i else ("D" if w is None else "M")
            if x != " " or y != " ":
                lines.append(f"{x}{y} {path}")
        if not ({"--porcelain", "--short", "-s"} & set(a)):
            self.out(f"On branch {wt.branch or 'HEAD'}\n")
        self.out("".join(line + "\n" for line in lines))
        return 0

    def git_rev_parse(self, a: list[str]) -> int:
        if a == ["--is-shallow-repository"]:
            target = self.repo() if self.git_dir else self.wt()
            if target is None:
                return 128
            self.out("true\n" if target.shallow else "false\n")
            return 0
        verify, quiet = "--verify" in a, "--quiet" in a or "-q" in a
        short_flags = [x for x in a if x == "--short" or x.startswith("--short=")]
        short = int(short_flags[-1].split("=", 1)[1]) if short_flags and "=" in short_flags[-1] else 7
        abbrev = "--abbrev-ref" in a
        revs = [x for x in a if not x.startswith("-")]
        if (verify or short_flags) and len(revs) != 1:
            # Like real git: --verify, which --short implies, takes exactly one revision
            # (``git rev-parse --short HEAD origin/x`` dies; Elves once shipped exactly that call).
            if not quiet:
                self.err("fatal: Needed a single revision\n")
            return 1 if quiet else 128
        outs = []
        for ref in revs:
            if abbrev and ref == "HEAD":
                wt = self.wt()
                if wt is None:
                    return 128
                outs.append(wt.branch or "HEAD")
                continue
            sha = self.resolve(ref)
            if sha is None:
                if not quiet:
                    self.err(f"fatal: ambiguous argument '{ref}': unknown revision or path not in the working tree.\n")
                return 1 if verify else 128
            outs.append(sha[:short] if short_flags else sha)
        self.out("".join(o + "\n" for o in outs))
        return 0

    def git_show_ref(self, a: list[str]) -> int:
        refs = [x for x in a if not x.startswith("-")]
        found = [(ref, self.resolve(ref)) for ref in refs]
        if not found or any(sha is None for _, sha in found):
            return 1
        if "--quiet" not in a and "-q" not in a:
            self.out("".join(f"{sha} {ref}\n" for ref, sha in found))
        return 0

    def git_fetch(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is not None and "--unshallow" in a:
            import fakes_repo

            return fakes_repo.unshallow(self, wt, a)
        repo = self.origin(wt) if wt else None
        if repo is None:
            return 128
        refs = self.fetched_refs(repo)
        pos = [x for x in a if not x.startswith("-")]
        if len(pos) >= 2:
            for spec in pos[1:]:
                name = spec.split(":")[0]
                if name not in refs:
                    self.err(f"fatal: couldn't find remote ref {name}\n")
                    return 128
                wt.remote_refs[name] = refs[name]
        elif "--prune" in a or "-p" in a:
            wt.remote_refs = dict(refs)
        else:
            wt.remote_refs.update(refs)
        return 0

    def mounted_refs(self, repo: BareRepo) -> dict[str, str]:
        """The branches of a shared repo as this sandbox's mount shows them when read directly (``--git-dir``): a lagged
        push still shows its previous commit to other sandboxes. Unlike a fetch, a read uses up no lag."""
        refs = dict(repo.refs)
        for name, state in repo.lagged.items():
            old, _left, pusher = (list(state) + [None])[:3]
            if pusher is self.box:
                continue
            if old is None:
                refs.pop(name, None)
            else:
                refs[name] = old
        return refs

    def fetched_refs(self, repo: BareRepo) -> dict[str, str]:
        """The branches a fetch sees: a lagged push (``FakeArchil.push_lag``) still shows its previous commit to other
        sandboxes (the pushing sandbox's own mount shows its own push at once)."""
        refs = dict(repo.refs)
        for name, state in list(repo.lagged.items()):
            old, left, pusher = (list(state) + [None])[:3]
            if pusher is self.box:
                continue
            if old is None:
                refs.pop(name, None)
            else:
                refs[name] = old
            self.world.lagged_fetches.append((name, old))
            state[1] = left - 1
            if state[1] <= 0:
                del repo.lagged[name]
        return refs

    def git_checkout(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        force = "-f" in a or "--force" in a
        a = [x for x in a if x not in ("-q", "--quiet", "-f", "--force")]
        if not force and (wt.unmerged or wt.merge_head):
            self.err("error: you need to resolve your current index first\n")
            return 1
        if a[:1] in (["-b"], ["-B"]):
            name, start = a[1], (a[2] if len(a) > 2 else "HEAD")
            if a[0] == "-b" and name in wt.branches:
                self.err(f"fatal: a branch named '{name}' already exists\n")
                return 128
            sha = self.resolve(start)
            if sha is None and start == "HEAD" and self.head(wt) is None:
                wt.branch = name  # an unborn branch: nothing to check out yet
                return 0
            if sha is None:
                self.err(f"fatal: '{start}' is not a commit and a branch '{name}' cannot be created from it\n")
                return 128
            if not self.set_branch(wt, name, wt.branches.get(name, sha)):
                return 128
            if force:
                self.reset_hard(wt, sha)
            else:
                self.switch(wt, sha)
            wt.branches[name], wt.branch, wt.detached = sha, name, None
            return 0
        if a[:1] == ["--detach"]:
            sha = self.resolve(a[1] if len(a) > 1 else "HEAD")
            if sha is None:
                self.err("fatal: invalid reference\n")
                return 128
            self.switch(wt, sha)
            wt.branch, wt.detached = None, sha
            return 0
        if len(a) == 1:
            name = a[0]
            if name in wt.branches or name in wt.remote_refs:
                sha = wt.branches.get(name) or wt.remote_refs[name]
                if name not in wt.branches and not self.set_branch(wt, name, sha):
                    return 128
                self.switch(wt, sha)
                wt.branch, wt.detached = name, None
                return 0
            sha = self.resolve(name)
            if sha:
                self.switch(wt, sha)
                wt.branch, wt.detached = None, sha
                return 0
            self.err(f"error: pathspec '{name}' did not match any file(s) known to git\n")
            return 1
        return self.unsupported()

    def git_branch(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if a[:1] in (["-D"], ["-d"], ["--delete"]):
            name = a[1]
            if name == wt.branch:
                self.err(f"error: cannot delete branch '{name}' used by worktree at '{wt.root}'\n")
                return 1
            if name not in wt.branches:
                self.err(f"error: branch '{name}' not found.\n")
                return 1
            sha = wt.branches.pop(name)
            self.out(f"Deleted branch {name} (was {sha[:7]}).\n")
            return 0
        if a == ["--show-current"]:
            self.out((wt.branch or "") + "\n")
            return 0
        if not a:
            self.out("".join(f"{'*' if b == wt.branch else ' '} {b}\n" for b in sorted(wt.branches)))
            return 0
        return self.unsupported()

    def git_push(self, a: list[str]) -> int:
        wt = self.wt()
        repo = self.origin(wt) if wt else None
        if repo is None:
            return 128
        force = "-f" in a or "--force" in a
        pos = [x for x in a if not x.startswith("-")]
        if pos[:1] != ["origin"] and not (
            pos and pos[0].startswith("/") and self.world.repo_at(self.box, _resolve_path(self.cwd, pos[0])) is repo
        ):
            return self.unsupported()
        # Like real git: a push to a path moves refs/remotes/origin/* only when it names remote.origin.url exactly.
        track = pos[0] in ("origin", wt.origin)
        specs = pos[1:]
        if "--delete" in a or "-d" in a:
            for name in specs:
                if name not in repo.refs:
                    self.err(f"error: unable to delete '{name}': remote ref does not exist\n")
                    return 1
                del repo.refs[name]
                if track:
                    wt.remote_refs.pop(name, None)
            return 0
        if not specs:
            if not wt.branch:
                self.err("fatal: You are not currently on a branch.\n")
                return 128
            specs = [wt.branch]
        for spec in specs:
            src, _, dst = spec.partition(":")
            force_this = force or src.startswith("+")
            src = src.lstrip("+")
            if src == "HEAD":
                sha, dst = self.head(wt), dst or wt.branch
            else:
                sha, dst = wt.branches.get(src) or self.resolve(src), dst or src
            dst = (dst or "").removeprefix("refs/heads/")
            if not sha or not dst:
                self.err(f"error: src refspec {src} does not match any\n")
                return 1
            clash = next((b for b in repo.refs if b != dst and (b.startswith(dst + "/") or dst.startswith(b + "/"))), None)
            if clash is not None:
                self.err(f" ! [remote rejected] {src} -> {dst} (cannot lock ref 'refs/heads/{dst}': "
                         f"'refs/heads/{clash}' exists)\n")
                return 1
            old = repo.refs.get(dst)
            if old and old != sha and not force_this and not self.world.is_ancestor(old, sha):
                self.err(f" ! [rejected]        {src} -> {dst} (non-fast-forward)\nerror: failed to push some refs\n")
                return 1
            repo.refs[dst] = sha
            if track:
                wt.remote_refs[dst] = sha
            lag = self.world.push_lag.pop(dst, 0)
            if lag:
                repo.lagged[dst] = [old, lag, self.box]
        return 0

    def git_rebase(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if "--abort" in a:
            self.err("fatal: No rebase in progress?\n")
            return 128
        return self.unsupported()

    def git_cherry_pick(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if "--abort" in a:
            self.err("error: no cherry-pick or revert in progress\n")
            return 128
        return self.unsupported()

    def git_merge(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if "--abort" in a:
            if wt.merge_head is None:
                self.err("fatal: There is no merge to abort (MERGE_HEAD missing).\n")
                return 128
            self.reset_hard(wt, self.head(wt))
            return 0
        msg, no_ff, ff_only, pos = None, False, False, []
        i = 0
        while i < len(a):
            x = a[i]
            if x == "-m":
                msg, i = a[i + 1], i + 2
                continue
            if x == "--no-ff":
                no_ff = True
            elif x == "--ff-only":
                ff_only = True
            elif x not in ("-q", "--quiet", "--no-edit", "--no-verify"):
                if x.startswith("-"):
                    return self.unsupported()
                pos.append(x)
            i += 1
        if len(pos) != 1:
            return self.unsupported()
        if wt.merge_head:
            self.err("fatal: You have not concluded your merge (MERGE_HEAD exists).\n")
            return 128
        theirs, ours = self.resolve(pos[0]), self.head(wt)
        if theirs is None:
            self.err(f"merge: {pos[0]} - not something we can merge\n")
            return 1
        if ours is None:
            return self.unsupported()
        if self.world.is_ancestor(theirs, ours):
            self.out("Already up to date.\n")
            return 0
        work, head_tree = self.work_files(wt), self.tree(ours)
        dirty = sorted(
            p for p in set(head_tree) | set(wt.index)
            if wt.index.get(p) != head_tree.get(p) or (p in wt.index and work.get(p) != wt.index[p])
        )
        if dirty:
            self.err("error: Your local changes to the following files would be overwritten by merge:\n\t"
                     + "\n\t".join(dirty) + "\nAborting\n")
            return 1
        if self.world.is_ancestor(ours, theirs) and not no_ff:
            self.switch(wt, theirs)
            self.move_head(wt, theirs)
            self.out(f"Updating {ours[:7]}..{theirs[:7]}\nFast-forward\n")
            return 0
        if ff_only:
            self.err("fatal: Not possible to fast-forward, aborting.\n")
            return 128
        base = self.world.merge_base(ours, theirs)
        merged, conflicts = three_way_merge(self.tree(base), head_tree, self.tree(theirs), pos[0])
        for path in set(head_tree) | set(merged):
            if path in merged:
                if work.get(path) != merged[path]:
                    self.box.write(f"{wt.root}/{path}", merged[path])
            else:
                self.box.remove(f"{wt.root}/{path}")
        message = msg or f"Merge branch '{pos[0]}'"
        if conflicts:
            wt.index = {p: v for p, v in merged.items() if p not in conflicts}
            wt.unmerged, wt.merge_head, wt.merge_msg = set(conflicts), theirs, message
            self.out("".join(f"Auto-merging {p}\nCONFLICT ({kind}): Merge conflict in {p}\n" for p, kind in conflicts.items())
                     + "Automatic merge failed; fix conflicts and then commit the result.\n")
            return 1
        wt.index = dict(merged)
        name, email = self.box.git_config.get("user.name"), self.box.git_config.get("user.email")
        if not name or not email:
            self.err("Author identity unknown\n")
            return 128
        commit = self.world.new_commit((ours, theirs), merged, message, name, email)
        self.move_head(wt, commit.sha)
        self.out("Merge made by the 'ort' strategy.\n")
        return 0

    def git_merge_base(self, a: list[str]) -> int:
        refs = [x for x in a if not x.startswith("-")]
        shas = [self.resolve(r) for r in refs]
        if len(shas) != 2 or None in shas:
            self.err("fatal: Not a valid object name\n")
            return 128
        if "--is-ancestor" in a:
            return 0 if self.world.is_ancestor(shas[0], shas[1]) else 1
        base = self.world.merge_base(shas[0], shas[1])
        if base is None:
            return 1
        self.out(base + "\n")
        return 0

    def git_log(self, a: list[str]) -> int:
        fmt, no_merges, author, committer, limit, graph, revs = None, False, None, None, None, False, []
        i = 0
        while i < len(a):
            x = a[i]
            if x.startswith(("--format=", "--pretty=")):
                fmt = x.split("=", 1)[1].removeprefix("format:").removeprefix("tformat:")
                fmt = {"oneline": "%h %s"}.get(fmt, fmt)
            elif x == "--no-merges":
                no_merges = True
            elif x.startswith("--author="):
                author = x.split("=", 1)[1]
            elif x.startswith("--committer="):
                committer = x.split("=", 1)[1]
            elif x == "-n":
                limit, i = int(a[i + 1]), i + 1
            elif re.fullmatch(r"-\d+", x):
                limit = int(x[1:])
            elif x.startswith("--max-count="):
                limit = int(x.split("=", 1)[1])
            elif x == "--graph":
                graph = True
            elif x == "--oneline":
                fmt = fmt or "%h %s"
            elif x == "--decorate":
                pass
            elif x == "--":
                break
            elif x.startswith("-"):
                return self.unsupported()
            else:
                revs.append(x)
            i += 1
        include, exclude = [], set()
        for rev in revs or ["HEAD"]:
            if ".." in rev:
                left, right = rev.split("..", 1)
                lsha, rsha = self.resolve(left or "HEAD"), self.resolve(right or "HEAD")
                if lsha is None or rsha is None:
                    self.err(f"fatal: bad revision '{rev}'\n")
                    return 128
                exclude |= self.world.ancestors(lsha)
                include.append(rsha)
            else:
                sha = self.resolve(rev)
                if sha is None:
                    self.err(f"fatal: bad revision '{rev}'\n")
                    return 128
                include.append(sha)
        reachable: set[str] = set()
        for sha in include:
            reachable |= self.world.ancestors(sha)
        commits = sorted((self.world.commits[s] for s in reachable - exclude), key=lambda c: c.seq, reverse=True)
        if no_merges:
            commits = [c for c in commits if len(c.parents) < 2]
        if author:
            commits = [c for c in commits if re.search(re.escape(author), f"{c.author} <{c.email}>")]
        if committer:
            commits = [c for c in commits if re.search(re.escape(committer), c.committer)]
        commits = commits[:limit] if limit else commits
        if graph:
            lines = []
            for c in commits:
                lines.append(f"*{'   ' if len(c.parents) > 1 else ' '}{c.sha[:7]}{self.decoration(c.sha)} {c.subject}")
                if len(c.parents) > 1:
                    lines.append("|\\")
            self.out("".join(line + "\n" for line in lines))
            return 0
        fmt = fmt or "commit %H%nAuthor: %an <%ae>%n%n    %s%n"
        for c in commits:
            text = (fmt.replace("%H", c.sha).replace("%h", c.sha[:7]).replace("%s", c.subject)
                    .replace("%an", c.author).replace("%ae", c.email).replace("%cn", c.committer)
                    .replace("%P", " ".join(c.parents)).replace("%n", "\n"))
            self.out(text + "\n")
        return 0

    def decoration(self, sha: str) -> str:
        wt = self.box.worktree_for(self.cwd)
        if wt is None:
            return ""
        names = []
        if self.head(wt) == sha:
            names.append(f"HEAD -> {wt.branch}" if wt.branch else "HEAD")
        names += [b for b, s in sorted(wt.branches.items()) if s == sha and b != wt.branch]
        names += [f"origin/{b}" for b, s in sorted(wt.remote_refs.items()) if s == sha]
        return f" ({', '.join(names)})" if names else ""

    def git_show(self, a: list[str]) -> int:
        pos = [x for x in a if not x.startswith("-")]
        if len(pos) == 1 and ":" in pos[0]:
            ref, path = pos[0].split(":", 1)
            sha = self.resolve(ref)
            tree = self.tree(sha)
            if sha is None or path not in tree:
                self.err(f"fatal: path '{path}' does not exist in '{ref}'\n")
                return 128
            self.out(tree[path].decode("utf-8", "replace"))
            return 0
        return self.unsupported()

    def git_symbolic_ref(self, a: list[str]) -> int:
        repo = self.repo()
        if repo is not None and "HEAD" in a and repo.detached:
            self.err("fatal: ref HEAD is not a symbolic ref\n")
            return 128
        if repo is not None and "HEAD" in a:  # like git, also when HEAD names a branch that does not exist
            self.out(f"{repo.head if '--short' in a else 'refs/heads/' + repo.head}\n")
            return 0
        return self.unsupported()

    def git_for_each_ref(self, a: list[str]) -> int:
        import fakes_repo

        return fakes_repo.for_each_ref(self, a)

    def git_ls_files(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        self.out("".join(f"{p}\n" for p in sorted(wt.index)))
        return 0

    def git_clean(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        work = self.work_files(wt)
        keep_ignored = not any("x" in x for x in a if x.startswith("-"))
        for path in work:
            if path not in wt.index and not (keep_ignored and self.ignored(wt, path, work)):
                self.box.remove(f"{wt.root}/{path}")
        return 0

    def git_reset(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if "--hard" not in a:
            return self.unsupported()
        refs = [x for x in a if not x.startswith("-")]
        sha = self.resolve(refs[0] if refs else "HEAD")
        if sha is None:
            return 128
        self.reset_hard(wt, sha)
        self.move_head(wt, sha)
        return 0

    def git_bundle(self, a: list[str]) -> int:
        wt = self.wt()
        if wt is None:
            return 128
        if a[:1] != ["create"] or "--all" not in a:
            return self.unsupported()
        path = _resolve_path(self.cwd, [x for x in a[1:] if not x.startswith("-")][0])
        refs = {**{f"refs/heads/{b}": s for b, s in wt.branches.items()},
                **{f"refs/remotes/origin/{b}": s for b, s in wt.remote_refs.items()}}
        # A real bundle of shallow history names parents it lacks: `git clone` of it (elves pull, receipts) fails.
        shallow = f"{SHALLOW_BUNDLE_MARK}\n" if wt.shallow else ""
        body = "# v2 git bundle\n" + shallow + "".join(f"{s} {r}\n" for r, s in sorted(refs.items())) + "\n"
        self.box.write(path, body.encode())
        return 0


# =====================================================================================================================
# Offline end-to-end harness, part 3: sandboxes, processes and the Archil account
# =====================================================================================================================


def _noop() -> None:
    """A Python-level call: a signal that ``_thread.interrupt_main`` made pending is handled before it returns."""


def ctrl_c_after_return() -> None:
    """Press Ctrl+C so that it lands at the caller's caller's next Python call, i.e. just after it returns.

    ``interrupt_main()`` alone would be delivered before the fake returns (CPython checks for signals right after
    the call), which no real Ctrl+C can time. From a worker thread it is a plain Ctrl+C for the main thread.
    """
    if threading.current_thread() is not threading.main_thread():
        _thread.interrupt_main()
        return

    def hook(frame, event, arg):
        if event == "call":
            sys.setprofile(None)
            _thread.interrupt_main()

    sys.setprofile(hook)


class FakeProcess:
    """A background process started with ``Sandbox.run`` (the app or the dashboard's static server)."""

    def __init__(self, box: ArchilSandbox, command: str, cwd: str, kind: str, *, port: int | None = None,
                 root: str | None = None, files: dict[str, bytes] | None = None) -> None:
        self.box = box
        self.command = command
        self.cwd = cwd
        self.kind = kind  # "app", "static" or "other"
        self.port = port
        self.root = root
        self.files = files or {}  # the code the app was started from (a snapshot, like a running node process)
        self.alive = True
        self.disconnected = False
        self.state: dict = {}  # the app's in-memory data

    def disconnect(self) -> None:
        self.disconnected = True

    def kill(self) -> None:
        self.alive = False


class _HTTPResponse:
    def __init__(self, status: int, body: bytes, content_type: str) -> None:
        self.status = status
        self._body = io.BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> _HTTPResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _ArchilFiles:
    def __init__(self, box: ArchilSandbox) -> None:
        self.box = box

    def upload_file(self, local_path, remote_path, *, mode=None):
        self.box.require_running("files.upload_file")
        self.box.write(_resolve_path("/", str(remote_path)), Path(local_path).read_bytes())

    def download_file(self, remote_path, local_path):
        self.box.require_running("files.download_file")
        data = self.box.read(str(remote_path))
        if data is None:
            raise FileNotFoundError(remote_path)
        Path(local_path).write_bytes(data)


class ArchilSandbox:
    """One fake Archil sandbox: lifecycle, a filesystem with the job mount, a shell, git, and background processes."""

    def __init__(self, world: FakeArchil, *, name: str, labels: dict, mounts: list[tuple[str, str]],
                 kwargs: dict, parent: ArchilSandbox | None = None) -> None:
        self.world = world
        self.id = f"sbx-{next(world._ids):03d}"
        self.name = name
        self.labels = dict(labels)
        self.kwargs = {**kwargs, "labels": self.labels}  # the cleanup helpers read kwargs["labels"] on fakes
        self.mounts = list(mounts)
        self.parent = parent
        self.status = "running"
        self.deleted = False
        self.stop_calls = 0
        self.fs: dict[str, bytes] = {}
        self.dirs: set[str] = {"/"}
        self.worktrees: dict[str, WorkTree] = {}
        self.git_config: dict[str, str] = {}
        self.processes: list[FakeProcess] = []
        self.exposed: dict[int, str] = {}
        self.timeouts: list[int] = []
        self.commands: list[str] = []
        self.runs: list[tuple[str, str]] = []
        self.files = _ArchilFiles(self)
        self.shell = MiniShell(self._program, file_test=self._file_test, write_file=self._write_text)

    @property
    def agent(self) -> str:
        return str(self.labels.get("agent", "?"))

    @property
    def label(self) -> str:
        return f"{self.agent}[{self.id}]"

    def __repr__(self) -> str:
        return f"<ArchilSandbox {self.label} {self.status}>"

    # ------------------------------------------------------------------------------------------------ lifecycle
    def require_running(self, what: str) -> None:
        if self.status != "running":
            self.world.violation(f"{what} on {self.status} sandbox {self.label}")
            raise RuntimeError(f"archil: 409 conflict: sandbox {self.id} is {self.status}")

    def exec(self, command, *, cwd=None, env=None, timeout_seconds=None, on_output=None, collect_output=None):
        self.world.fire("exec", box=self, command=command)
        self.require_running("exec")
        with self.world.lock:
            self.commands.append(command)
            try:
                code, out, err = self.shell.run(command, cwd=cwd or "/", env=env)
            except ShellRejected as exc:
                self.world.violation(f"{self.label}: a real shell rejects this command ({exc}): {command[:200]}")
                code, out, err = 2, "", f"sh: -c: line 1: {exc}\n"
            except ShellSyntaxError as exc:
                self.world.violation(f"{self.label}: shell syntax not modelled by the fake ({exc}): {command[:200]}")
                code, out, err = 2, "", f"sh: syntax error: {exc}\n"
        return FakeResult(exit_code=code, status="completed", stdout=out, stderr=err)

    def run(self, command, *, cwd=None, env=None, **_):
        self.world.fire("run", box=self, command=command)
        self.require_running("run")
        with self.world.lock:
            proc = self._start_process(command, cwd or "/")
            self.runs.append((command, cwd or "/"))
            self.processes.append(proc)
        return proc

    def expose_port(self, port):
        self.world.fire("expose", box=self, port=port)
        self.require_running("expose_port")
        host = f"{int(port)}-{self.id}.sandbox.fake-archil.dev"
        self.exposed[int(port)] = host
        self.world.hosts[host] = (self, int(port))
        return host

    def set_timeout(self, seconds, *args, **kwargs):
        if self.deleted:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")
        self.timeouts.append(seconds)

    def stop(self, *, wait=True, **_):
        if self.deleted:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")
        self.stop_calls += 1
        self.status = "stopped"
        for proc in self.processes:
            proc.kill()
        return self

    def start(self, *, wait=True, **_):
        if self.deleted:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")
        self.status = "running"
        return self

    def delete(self):
        self.world.fire("delete", box=self)
        if self.deleted:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")
        self.status, self.deleted = "deleted", True
        for proc in self.processes:
            proc.kill()
        for host in list(self.exposed.values()):
            self.world.hosts.pop(host, None)

    # --------------------------------------------------------------------------------------------- filesystem
    def _route(self, path: str) -> tuple[str, str]:
        path = posixpath.normpath(path)
        for mount_path, sub in self.mounts:
            if path == mount_path or path.startswith(mount_path.rstrip("/") + "/"):
                rest = path[len(mount_path) :].strip("/")
                return "disk", "/".join(p for p in (sub, rest) if p)
        return "fs", path

    def read(self, path: str) -> bytes | None:
        kind, key = self._route(path)
        if kind == "disk":
            try:
                return bytes(self.world.disk.get_object(key))
            except KeyError:
                return None
        return self.fs.get(key)

    def write(self, path: str, data: bytes) -> None:
        kind, key = self._route(path)
        if kind == "disk":
            self.world.disk.put_object(key, data)
        else:
            self.fs[key] = bytes(data)
            parent = posixpath.dirname(key)
            while parent not in self.dirs:
                self.dirs.add(parent)
                parent = posixpath.dirname(parent)

    def remove(self, path: str) -> None:
        kind, key = self._route(path)
        if kind == "disk":
            self.world.disk.store.pop(key, None)
        else:
            self.fs.pop(key, None)

    def mkdir(self, path: str) -> None:
        kind, key = self._route(path)
        if kind == "disk":
            self.world.disk_dirs.add(key)
        else:
            while key not in self.dirs:
                self.dirs.add(key)
                key = posixpath.dirname(key)

    def files_under(self, path: str) -> dict[str, bytes]:
        path = posixpath.normpath(path)
        kind, key = self._route(path)
        if kind == "disk":
            prefix = key.rstrip("/") + "/"
            snapshot = self.world.disk.store.copy()
            return {path.rstrip("/") + "/" + k[len(prefix) :]: bytes(v) for k, v in snapshot.items() if k.startswith(prefix)}
        prefix = path.rstrip("/") + "/"
        return {k: v for k, v in self.fs.items() if k.startswith(prefix)}

    def is_dir(self, path: str) -> bool:
        kind, key = self._route(path)
        if kind == "disk":
            return key in self.world.disk_dirs or any(k.startswith(key + "/") for k in self.world.disk.store.copy())
        return key in self.dirs or bool(self.files_under(path))

    def worktree_for(self, path: str) -> WorkTree | None:
        path = posixpath.normpath(path or "/")
        found = [wt for root, wt in self.worktrees.items() if path == root or path.startswith(root.rstrip("/") + "/")]
        return max(found, key=lambda wt: len(wt.root)) if found else None

    def _file_test(self, flag: str, path: str) -> bool:
        if path.endswith("/.git/MERGE_HEAD"):
            wt = self.worktrees.get(path[: -len("/.git/MERGE_HEAD")])
            return wt is not None and wt.merge_head is not None
        if path.endswith("/.git"):
            return path[: -len("/.git")] in self.worktrees
        is_file, is_dir = self.read(path) is not None, self.is_dir(path)
        return {"-f": is_file, "-d": is_dir, "-e": is_file or is_dir}[flag]

    def _write_text(self, path: str, text: str, append: bool) -> None:
        old = (self.read(path) or b"") if append else b""
        self.write(path, old + text.encode("utf-8"))

    def _package_json(self, cwd: str) -> dict | str | None:
        raw = self.read(f"{cwd.rstrip('/')}/package.json")
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return "invalid"
        return data if isinstance(data, dict) else "invalid"

    def _rel_files(self, root: str) -> dict[str, bytes]:
        prefix = root.rstrip("/") + "/"
        return {
            path[len(prefix) :]: data
            for path, data in self.files_under(root).items()
            if not path[len(prefix) :].startswith(("node_modules/", ".git/"))
        }

    # ---------------------------------------------------------------------------------------------- processes
    def _start_process(self, command: str, cwd: str) -> FakeProcess:
        words = command.split()
        if words[:3] == ["python3", "-m", "http.server"]:
            root = words[words.index("--directory") + 1] if "--directory" in words else cwd
            return FakeProcess(self, command, cwd, "static", port=int(words[3]), root=root)
        if words[:2] in (["npm", "start"], ["npm", "run"]) or words[:1] == ["node"]:
            pkg = self._package_json(cwd)
            script = pkg.get("scripts", {}).get("start", "") if isinstance(pkg, dict) else ""
            entry = words[1] if words[0] == "node" else (script.split()[1] if script.startswith("node ") else None)
            files = self._rel_files(cwd)
            proc = FakeProcess(self, command, cwd, "app", files=files)
            broken = any(b"<<<<<<< " in data for rel, data in files.items() if rel.endswith((".js", ".json")))
            if not entry or entry not in files or broken:
                proc.alive = False  # node exits at once: missing entry point or a syntax error
                return proc
            text = files[entry].decode("utf-8", "replace")
            m = re.search(r"\|\|\s*(\d{2,5})\b", text) or re.search(r"listen\(\s*(\d{2,5})\b", text)
            proc.port = int(m.group(1)) if m else 3000
            return proc
        return FakeProcess(self, command, cwd, "other")

    # ----------------------------------------------------------------------------------------------- programs
    def _program(self, argv: list[str], ctx: SimpleNamespace, out: _IO) -> int:
        handler = {
            "git": lambda a, c, o: FakeGit(self.world, self).run(a, c, o),
            "npm": self._npm,
            "node": self._node,
            "python3": self._python,
            "curl": self._curl,
            "fuser": self._fuser,
            "pkill": self._pkill,
            "mkdir": self._mkdir,
            "cat": self._cat,
            "head": self._head,
            "ls": self._ls,
            "rm": self._rm,
            "touch": self._touch,
            "du": self._du,
        }.get(argv[0])
        if handler is None:
            return self._unsupported(argv, out)
        return handler(argv, ctx, out)

    def _unsupported(self, argv: list[str], out: _IO) -> int:
        self.world.violation(f"{self.label}: program not modelled by the fake: {' '.join(argv)[:200]}")
        out.err.append(f"sh: {argv[0]}: not modelled by the fake sandbox\n")
        return 127

    def _npm(self, argv, ctx, out) -> int:
        sub = argv[1] if len(argv) > 1 else ""
        pkg = self._package_json(ctx.cwd)
        if pkg is None:
            out.err.append(f"npm ERR! code ENOENT\nnpm ERR! enoent Could not read package.json in {ctx.cwd}\n")
            return 254
        if pkg == "invalid":
            out.err.append("npm ERR! code EJSONPARSE\nnpm ERR! JSON.parse Failed to parse package.json\n")
            return 1
        if sub in ("install", "i", "ci"):
            self.write(f"{ctx.cwd}/node_modules/.package-lock.json", b"{}\n")
            out.out.append("\nup to date, audited 1 package in 120ms\n\nfound 0 vulnerabilities\n")
            return 0
        if sub in ("test", "t") or argv[1:3] == ["run", "test"]:
            script = (pkg.get("scripts") or {}).get("test", "")
            if not script.startswith("node --test"):
                out.err.append('npm ERR! Missing script: "test"\n')
                return 1
            out.out.append(f"\n> {pkg.get('name', 'app')}@{pkg.get('version', '1.0.0')} test\n> {script}\n\n")
            return self._node_test(script.split()[2:], ctx, out)
        return self._unsupported(argv, out)

    def _node(self, argv, ctx, out) -> int:
        if argv[1:2] == ["--test"]:
            return self._node_test(argv[2:], ctx, out)
        return self._unsupported(argv, out)

    def _node_test(self, patterns: list[str], ctx, out) -> int:
        """``node --test``: each test file passes unless the world's rules find a problem (see ``test_problems``)."""
        files = self._rel_files(ctx.cwd)
        if patterns:
            chosen = sorted(rel for rel in files if any(fnmatch.fnmatchcase(rel, pat) for pat in patterns))
        else:
            chosen = sorted(rel for rel in files if rel.endswith(".test.js"))
        if not chosen:
            out.err.append(f"Could not find '{' '.join(patterns) or '*.test.js'}'\n")
            return 1
        lines, n, passed, failed = ["TAP version 13"], 0, 0, 0
        for rel in chosen:
            problems = self.world.test_problems(files, rel)
            for _ in range(max(1, len(re.findall(r"\btest\(", files[rel].decode("utf-8", "replace"))))):
                n += 1
                if problems:
                    failed += 1
                    lines += [f"not ok {n} - {rel}", "  ---", f"  error: '{problems[0]}'", "  ..."]
                else:
                    passed += 1
                    lines.append(f"ok {n} - {rel}")
        lines += [f"1..{n}", f"# tests {n}", "# suites 0", f"# pass {passed}", f"# fail {failed}",
                  "# cancelled 0", "# skipped 0", "# todo 0", "# duration_ms 42.5"]
        out.out.append("\n".join(lines) + "\n")
        return 1 if failed else 0

    def _du(self, argv, ctx, out) -> int:
        import fakes_repo

        return fakes_repo.disk_usage(self, argv, ctx, out)

    def _python(self, argv, ctx, out) -> int:
        from elves import bridge, orchestrator

        if argv[1:2] != ["-c"] or len(argv) < 3:
            return self._unsupported(argv, out)
        script, env = argv[2], ctx.vars
        if script == bridge._LINK_SCAN_SCRIPT:
            out.out.append("[]\n")  # the fake filesystem has no symlinks
            return 0
        if script == orchestrator._MANIFEST_READ_SCRIPT:  # --repo: the stack detection reads package.json & co.
            import fakes_repo

            return fakes_repo.read_manifests(self, ctx, out)
        if script == bridge._READ_SCRIPT:
            path, limit = env["ELVES_PATH"], int(env["ELVES_LIMIT"])
            data = self.read(path)
            if data is None:
                out.err.append("Is a directory\n" if self.is_dir(path) else "No such file or directory\n")
                return 3 if self.is_dir(path) else 2
            if len(data) > limit:
                out.err.append(f"file is too large ({len(data)} bytes; the limit is {limit})\n")
                return 3
            out.out.append(base64.b64encode(data).decode("ascii"))
            return 0
        if script in (bridge._LIST_SCRIPT, bridge._GREP_SCRIPT):
            root, skip = env["ELVES_PATH"], set(env["ELVES_SKIP"].split(","))
            if self.read(root) is not None:
                found = {posixpath.basename(root): self.read(root)}
            elif self.is_dir(root):
                prefix = root.rstrip("/") + "/"
                found = {k[len(prefix) :]: v for k, v in sorted(self.files_under(root).items())
                         if not set(k[len(prefix) :].split("/")[:-1]) & skip}
            else:
                out.err.append(f"missing path: {root}\n")
                return 2
            if script == bridge._LIST_SCRIPT:
                out.out.append("\n".join(sorted(found)) + "\n")
                return 0
            rx = re.compile(env["ELVES_PATTERN"])
            for shown, data in found.items():
                for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                    if rx.search(line):
                        out.out.append(f"{shown}:{n}:{line[:300]}\n")
            return 0
        m = re.search(r"urlopen\('http://127\.0\.0\.1:(\d+)(/[^']*)'", script)
        if m:  # the orchestrator's "is the app listening yet" probe
            try:
                status, _, _ = self.world.http(self, int(m.group(1)), "GET", m.group(2))
            except ConnectionError:
                out.err.append("ConnectionRefusedError: [Errno 111] Connection refused\n")
                return 1
            out.out.append(f"{status}\n")
            return 0
        return self._unsupported(argv, out)

    def _curl(self, argv, ctx, out) -> int:
        method, data, out_file, wfmt, url, fail = None, None, None, None, None, False
        args = iter(argv[1:])
        for x in args:
            if x in ("-s", "-S", "-sS", "--silent", "-L", "--location"):
                continue
            if x in ("-f", "--fail", "-sf", "-fsS", "-sSf"):
                fail = True
            elif x in ("-X", "--request"):
                method = next(args)
            elif x in ("-d", "--data", "--data-raw"):
                data = next(args)
            elif x in ("-H", "--header", "--max-time", "-m"):
                next(args)
            elif x in ("-o", "--output"):
                out_file = next(args)
            elif x in ("-w", "--write-out"):
                wfmt = next(args)
            elif x.startswith("-"):
                return self._unsupported(argv, out)
            else:
                url = x
        method = method or ("POST" if data is not None else "GET")
        try:
            status, _, body = self.world.http_url(url or "", method, (data or "").encode(), from_box=self)
        except LookupError:
            out.err.append("curl: (6) Could not resolve host\n")
            return 6
        except ConnectionError:
            out.err.append("curl: (7) Failed to connect: Connection refused\n")
            return 7
        if out_file != "/dev/null":
            out.out.append(body.decode("utf-8", "replace"))
        if wfmt:
            out.out.append(wfmt.replace("%{http_code}", str(status)).replace("\\n", "\n"))
        return 22 if fail and status >= 400 else 0

    def _fuser(self, argv, ctx, out) -> int:
        ports = [int(a.split("/")[0]) for a in argv[1:] if re.fullmatch(r"\d+/tcp", a)]
        killed = [p for p in self.processes if p.alive and p.port in ports]
        for proc in killed:
            proc.kill()
        return 0 if killed else 1

    def _pkill(self, argv, ctx, out) -> int:
        pattern = [a for a in argv[1:] if not a.startswith("-")][0]
        killed = [p for p in self.processes if p.alive and re.search(pattern, p.command)]
        for proc in killed:
            proc.kill()
        return 0 if killed else 1

    def _mkdir(self, argv, ctx, out) -> int:
        for path in (a for a in argv[1:] if not a.startswith("-")):
            self.mkdir(_resolve_path(ctx.cwd, path))
        return 0

    def _cat(self, argv, ctx, out) -> int:
        code = 0
        for path in (a for a in argv[1:] if not a.startswith("-")):
            data = self.read(_resolve_path(ctx.cwd, path))
            if data is None:
                out.err.append(f"cat: {path}: No such file or directory\n")
                code = 1
            else:
                out.out.append(data.decode("utf-8", "replace"))
        return code

    def _head(self, argv, ctx, out) -> int:
        count, files = 10, []
        args = iter(argv[1:])
        for x in args:
            if re.fullmatch(r"-\d+", x):
                count = int(x[1:])
            elif x == "-n":
                count = int(next(args))
            else:
                files.append(x)
        text = "".join((self.read(_resolve_path(ctx.cwd, f)) or b"").decode() for f in files) if files else out.stdin
        out.out.append("".join(line + "\n" for line in text.splitlines()[:count]))
        return 0

    def _ls(self, argv, ctx, out) -> int:
        target = _resolve_path(ctx.cwd, next((a for a in argv[1:] if not a.startswith("-")), "."))
        prefix = target.rstrip("/") + "/"
        names = sorted({k[len(prefix) :].split("/")[0] for k in self.files_under(target)})
        out.out.append("".join(f"{n}\n" for n in names))
        return 0

    def _rm(self, argv, ctx, out) -> int:
        for path in (a for a in argv[1:] if not a.startswith("-")):
            full = _resolve_path(ctx.cwd, path)
            for key in list(self.files_under(full)):
                self.remove(key)
            self.remove(full)
        return 0

    def _touch(self, argv, ctx, out) -> int:
        for path in (a for a in argv[1:] if not a.startswith("-")):
            full = _resolve_path(ctx.cwd, path)
            if self.read(full) is None:
                self.write(full, b"")
        return 0


class ForkableSandbox(ArchilSandbox):
    """A sandbox that also supports ``fork`` (archil >= 0.27); the plain class forces the create-spawn path."""

    def fork(self, *, name=None, labels=None, wait=True):
        self.world.fire("fork", box=self, stage="request", labels=labels or {})
        if self.deleted:
            raise RuntimeError(f"archil: 404 sandbox {self.id} not found")
        child = self.world._register(
            name=name or f"{self.name}-fork",
            labels=dict(self.labels if labels is None else labels),
            mounts=self.mounts,
            kwargs={k: v for k, v in self.kwargs.items() if k in ("max_ttl_seconds", "on_timeout", "base_image")},
            parent=self,
        )
        child.fs, child.dirs = dict(self.fs), set(self.dirs)
        child.worktrees = copy.deepcopy(self.worktrees)
        child.git_config = dict(self.git_config)
        self.world.check_labels(child, "fork")
        self.world.fire("fork", box=self, stage="created", child=child, labels=child.labels)
        return child


class ArchilDisk(MemDisk):
    """The shared workshop disk: thread-safe object API, share links, and hooks for failure injection."""

    def __init__(self, world: FakeArchil | None = None) -> None:
        super().__init__()
        self.id = "disk-e2e"
        self.world = world
        self.shared: list[tuple[str, int | None]] = []
        self._lock = threading.RLock()

    def put_object(self, key, body, content_type=None):
        if self.world is not None:
            self.world.fire("put", key=key)
            if "/chat/" in key and key in self.store:
                self.world.violation(f"chat message {key} was overwritten (two writers in one millisecond)")
        with self._lock:
            super().put_object(key, body, content_type)

    def append_object(self, key, body, content_type=None):
        with self._lock:
            super().append_object(key, body, content_type)

    def get_object(self, key):
        with self._lock:
            return super().get_object(key)

    def list_objects(self, prefix=None, *, recursive=False, **kwargs):
        with self._lock:
            return super().list_objects(prefix, recursive=recursive, **kwargs)

    def share(self, key, expires_in=None):
        if self.world is not None:
            self.world.fire("share", key=key)
        if key not in self.store:
            raise KeyError(f"archil: 404 object {key} not found")
        self.shared.append((key, expires_in))
        return SimpleNamespace(url=f"https://share.fake-archil.dev/{key}?expires_in={expires_in}", expires_in=expires_in)

    def text(self, key: str) -> str:
        return self.store[key].decode("utf-8")


class _SandboxesAPI:
    def __init__(self, world: FakeArchil) -> None:
        self.world = world

    def create(self, **kwargs):
        return self.world._create(**kwargs)

    def get(self, sandbox_id, **_):
        box = self.world.find(sandbox_id)
        if box is None or box.deleted:
            raise RuntimeError(f"archil: 404 sandbox {sandbox_id} not found")
        return box

    def list(self, labels=None, **_):
        wanted = labels or {}
        return [b for b in self.world.boxes if not b.deleted and all(b.labels.get(k) == v for k, v in wanted.items())]


def plain_app(proc: FakeProcess, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
    """Default app behaviour: every GET answers 200."""
    return (200, "text/plain", b"ok") if method == "GET" else (404, "text/plain", b"not found")


class FakeArchil:
    """A fake Archil account and the world its sandboxes live in.

    Pass it as ``client`` and ``FakeArchil.disk`` as ``disk`` to ``run_job``. It records ``violations`` (exec on a
    stopped or deleted sandbox, unlabelled sandboxes, commands it cannot model...) and supports failure injection
    through ``on(event, action, when=...)`` with events ``create``, ``fork``, ``exec``, ``run``, ``expose``,
    ``delete``, ``put`` and ``share``; ``action`` is ``"ctrl_c"`` (raise KeyboardInterrupt right there),
    ``"sigint"`` (``_thread.interrupt_main()``, a real Ctrl+C for the main thread), an exception, or a callable.
    """

    def __init__(self, *, fork: bool = True, app=None) -> None:
        self.lock = threading.RLock()
        self.disk = ArchilDisk(self)
        self.supports_fork = fork
        self.app = app or plain_app
        self.boxes: list[ArchilSandbox] = []
        self.created = self.boxes
        self.repos: dict[str, BareRepo] = {}
        self.upstreams: dict[str, BareRepo] = {}  # clone URL -> repository (`--repo`; see fakes_repo.seed_upstream)
        # A push from one sandbox can show on another's mount a moment later: arm ``push_lag[branch] = n`` and the
        # next push of that branch shows its previous commit to the next n fetches from other sandboxes
        # (``lagged_fetches`` lists them), and until then to their ``--git-dir`` reads, which use up no lag (a clone
        # sees the push at once): so a loop that polls with ``--git-dir`` reads only (the elves' wait for the repo)
        # never sees such a push.
        self.push_lag: dict[str, int] = {}
        self.lagged_fetches: list[tuple[str, str | None]] = []
        self.commits: dict[str, Commit] = {}
        self.hosts: dict[str, tuple[ArchilSandbox, int]] = {}
        self.disk_dirs: set[str] = set()
        self.violations: list[str] = []
        self.harness_errors: list[str] = []
        self.hooks: list[SimpleNamespace] = []
        self.fired: list[tuple[str, dict]] = []
        self.sandboxes = _SandboxesAPI(self)
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)

    # ------------------------------------------------------------------------------------------- sandbox API
    def _create(self, **kwargs) -> ArchilSandbox:
        labels = dict(kwargs.get("labels") or {})
        self.fire("create", stage="request", labels=labels)
        mounts = []
        for spec in kwargs.get("mounts") or []:
            if getattr(spec, "disk", None) is not self.disk:
                self.violation(f"sandbox {kwargs.get('name')} mounts a disk that is not the workshop disk")
            mounts.append((getattr(spec, "path", None) or "/mnt/archil", getattr(spec, "subdirectory", None) or ""))
        box = self._register(name=kwargs.get("name", ""), labels=labels, mounts=mounts, kwargs=kwargs)
        self.check_labels(box, "create")
        job = labels.get("job")
        if job and mounts != [("/workshop", f"jobs/{job}")]:
            self.violation(f"{box.label} mounts {mounts}, not only jobs/{job} at /workshop")
        if kwargs.get("on_timeout") != "delete" or not kwargs.get("max_ttl_seconds"):
            self.violation(f"{box.label} has no delete-on-timeout TTL: {kwargs.get('max_ttl_seconds')}, "
                           f"{kwargs.get('on_timeout')}")
        self.fire("create", stage="created", box=box, labels=box.labels)
        return box

    def _register(self, *, name, labels, mounts, kwargs, parent=None) -> ArchilSandbox:
        cls = ForkableSandbox if self.supports_fork else ArchilSandbox
        box = cls(self, name=name, labels=labels, mounts=mounts, kwargs=kwargs, parent=parent)
        with self.lock:
            self.boxes.append(box)
        return box

    def check_labels(self, box: ArchilSandbox, how: str) -> None:
        missing = [k for k in ("app", "job", "agent", "run") if not box.labels.get(k)]
        if missing or box.labels.get("app") != "elves":
            self.violation(f"{how}: {box.label} is missing labels {missing} (labels: {box.labels})")

    def find(self, sandbox_id: str) -> ArchilSandbox | None:
        return next((b for b in self.boxes if b.id == sandbox_id), None)

    def by_agent(self, agent: str) -> list[ArchilSandbox]:
        return [b for b in self.boxes if b.agent == agent]

    def leaked(self) -> list[ArchilSandbox]:
        """Sandboxes of the run that still exist (and would keep costing money until their TTL)."""
        return [b for b in self.boxes if not b.deleted and not getattr(b, "bystander", False)]

    def bystander(self, job: str = "someone-elses-job", agent: str = "elf-1") -> ArchilSandbox:
        """A sandbox of another Elves run on the same account: no cleanup may touch it."""
        box = self._register(name=f"elves-{job}-{agent}", labels={"app": "elves", "job": job, "agent": agent,
                                                                  "run": "0ther0ne"}, mounts=[], kwargs={})
        box.bystander = True
        return box

    # ------------------------------------------------------------------------------------- failure injection
    def on(self, event: str, action, *, when=None, times: int = 1) -> FakeArchil:
        self.hooks.append(SimpleNamespace(event=event, action=action, when=when, times=times))
        return self

    def fire(self, event: str, **info) -> None:
        for hook in list(self.hooks):
            if hook.event != event or hook.times == 0:
                continue
            ev = SimpleNamespace(**info)
            if hook.when is not None and not hook.when(ev):
                continue
            with self.lock:
                if hook.times == 0:
                    continue
                hook.times -= 1
            self.fired.append((event, {k: getattr(v, "label", v) for k, v in info.items()}))
            if hook.action == "ctrl_c":
                raise KeyboardInterrupt()
            if hook.action == "sigint":
                _thread.interrupt_main()
                _noop()
            elif isinstance(hook.action, BaseException):
                raise hook.action
            elif callable(hook.action):
                hook.action(ev)

    def violation(self, message: str) -> None:
        with self.lock:
            self.violations.append(message)

    def harness_error(self, message: str) -> None:
        """A scripted brain or the harness itself hit something unexpected (fails ``assert_clean_exit``)."""
        with self.lock:
            self.harness_errors.append(message)

    # -------------------------------------------------------------------------------------------------- git
    def repo_key(self, box: ArchilSandbox, path: str) -> str:
        kind, key = box._route(path)
        return f"disk:{key}" if kind == "disk" else f"{box.id}:{key}"

    def create_repo(self, box: ArchilSandbox, path: str, head: str) -> BareRepo:
        key = self.repo_key(box, path)
        repo = self.repos.setdefault(key, BareRepo(head))
        if key.startswith("disk:"):  # a marker object, so the disk listing shows the bare repo like Archil would
            self.disk.put_object(key[len("disk:") :] + "/HEAD", f"ref: refs/heads/{head}\n".encode())
        return repo

    def repo_at(self, box: ArchilSandbox, path: str) -> BareRepo | None:
        return self.repos.get(self.repo_key(box, path))

    def job_repo(self, job_id: str) -> BareRepo | None:
        return self.repos.get(f"disk:jobs/{job_id}/repo.git")

    def new_commit(self, parents, tree, message, author, email) -> Commit:
        seq = next(self._seq)
        digest = hashlib.sha1(
            repr((seq, parents, message, author, sorted((k, hashlib.sha1(v).hexdigest()) for k, v in tree.items())))
            .encode()
        ).hexdigest()
        commit = Commit(digest, tuple(parents), dict(tree), message, author, email, author, seq)
        self.commits[digest] = commit
        return commit

    def ancestors(self, sha: str) -> set[str]:
        seen, stack = set(), [sha]
        while stack:
            current = stack.pop()
            if current and current not in seen:
                seen.add(current)
                stack.extend(self.commits[current].parents)
        return seen

    def is_ancestor(self, a: str, b: str) -> bool:
        return a in self.ancestors(b)

    def merge_base(self, a: str, b: str) -> str | None:
        common = self.ancestors(a) & self.ancestors(b)
        return max(common, key=lambda s: self.commits[s].seq) if common else None

    def tree(self, job_id: str, branch: str = "main") -> dict[str, str]:
        """The files of ``branch`` in the job's bare repository (what `elves pull` would hand the user)."""
        repo = self.job_repo(job_id)
        sha = repo.refs.get(branch) if repo else None
        return {k: v.decode("utf-8") for k, v in self.commits[sha].tree.items()} if sha else {}

    # -------------------------------------------------------------------------------------------- node tests
    def test_problems(self, files: dict[str, bytes], rel: str) -> list[str]:
        """Why ``node --test`` fails for test file ``rel``: conflict markers anywhere, a ``require('./x')`` that
        does not resolve (transitively), or a ``// expect: <path> contains|lacks "<text>"`` line that is false."""
        problems = [
            f"SyntaxError: Unexpected token '<<' in {path}"
            for path, data in sorted(files.items())
            if path.endswith((".js", ".json")) and b"<<<<<<< " in data
        ]
        problems += self._missing_requires(files, rel, set())
        text = files[rel].decode("utf-8", "replace")
        for m in re.finditer(r'//\s*expect:\s*(\S+)\s+(contains|lacks)\s+"([^"]*)"', text):
            path, verb, needle = m.groups()
            present = needle in files.get(path, b"").decode("utf-8", "replace")
            if present != (verb == "contains"):
                problems.append(f"AssertionError: expected {path} to {verb[:-1] if verb == 'contains' else 'lack'} {needle!r}")
        return problems

    def _missing_requires(self, files: dict[str, bytes], rel: str, seen: set[str]) -> list[str]:
        if rel in seen:
            return []
        seen.add(rel)
        missing = []
        for m in re.finditer(r"require\('(\.{1,2}/[^']+)'\)", files.get(rel, b"").decode("utf-8", "replace")):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), m.group(1)))
            hit = next((c for c in (target, target + ".js", target + "/index.js") if c in files), None)
            if hit is None:
                missing.append(f"Error: Cannot find module '{m.group(1)}' (required from {rel})")
            else:
                missing += self._missing_requires(files, hit, seen)
        return missing

    # -------------------------------------------------------------------------------------------------- http
    def http(self, box: ArchilSandbox, port: int, method: str, path: str, body: bytes = b"") -> tuple[int, str, bytes]:
        proc = next((p for p in reversed(box.processes) if p.alive and p.port == port), None)
        if proc is None or box.status != "running":
            raise ConnectionRefusedError(f"nothing listens on {box.label}:{port}")
        if proc.kind == "static":
            rel = path.split("?")[0].lstrip("/") or "index.html"
            data = box.read(f"{proc.root}/{rel}")
            return (200, "text/html", data) if data is not None else (404, "text/plain", b"File not found")
        return self.app(proc, method, path, body)

    def http_url(self, url: str, method: str = "GET", body: bytes = b"", *, from_box: ArchilSandbox | None = None):
        parts = urllib.parse.urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if parts.hostname in ("127.0.0.1", "localhost") and from_box is not None:
            return self.http(from_box, parts.port or 80, method, path, body)
        if parts.hostname in self.hosts:
            box, port = self.hosts[parts.hostname]
            return self.http(box, port, method, path, body)
        raise LookupError(parts.hostname)

    def urlopen(self, url, timeout=None, data=None, **_):
        """Stands in for ``urllib.request.urlopen`` on the laptop (the public URL checks)."""
        url = getattr(url, "full_url", url)
        try:
            status, ctype, body = self.http_url(url, "POST" if data else "GET", data or b"")
        except LookupError as exc:
            raise urllib.error.URLError(f"getaddrinfo failed for {exc}") from None
        except ConnectionError:
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, io.BytesIO(b"no upstream")) from None
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(body))
        return _HTTPResponse(status, body, ctype)


# =====================================================================================================================
# Offline end-to-end harness, part 4: the `claude` CLI and its scripted brains
# =====================================================================================================================


class BrainKilled(BaseException):
    """Raised inside a scripted brain once the runner terminated or killed its process."""


class ScriptError(Exception):
    """A scripted brain saw something it did not expect (recorded as a harness error)."""


class _LinePipe:
    """The stdout of a fake brain process: iterating yields lines until the brain closes it."""

    def __init__(self) -> None:
        self._q: queue.Queue[str | None] = queue.Queue()
        self.reading = threading.Event()  # set once the runner reads (a real process starts slower than that)

    def write(self, line: str) -> None:
        self._q.put(line)

    def close(self) -> None:
        self._q.put(None)

    def __iter__(self):
        self.reading.set()
        while True:
            line = self._q.get()
            if line is None:
                return
            yield line


class FakeBrainProcess:
    """What ``subprocess.Popen(["claude", ...])`` returns: a scripted brain running in a thread."""

    def __init__(self, claude: FakeClaude, args: list[str], session: BrainSession, script) -> None:
        self.claude = claude
        self.args = args
        self.session = session
        self.script = script
        self.stdout = _LinePipe()
        self.returncode: int | None = None
        self.killed = threading.Event()
        self.signals: list[str] = []
        self._done = threading.Event()
        self.pid = 40000 + len(claude.processes)
        self.thread = threading.Thread(target=self._main, name=f"fake-brain-{session.agent}", daemon=True)

    def _main(self) -> None:
        code = 1
        try:
            # A real brain boots for seconds; 10 ms keeps the in-process bridge's chat timestamps (wall clock)
            # apart from the orchestrator's own Santa posts, as real process latencies always do.
            booted = time.monotonic() + 0.01
            while not self.stdout.reading.is_set() or time.monotonic() < booted:
                if self.killed.wait(0.002):
                    raise BrainKilled()
            code = int(self.script(self.session) or 0)
        except BrainKilled:
            code = -15
        except ScriptError as exc:
            self.claude.world.harness_error(f"{self.session.agent}: {exc}")
            self.session.emit({"type": "result", "subtype": "error", "is_error": True, "result": str(exc)})
            code = 1
        except BaseException as exc:  # a bug in the harness itself must fail the test, not hang it
            self.claude.world.harness_error(f"{self.session.agent} brain script crashed: {type(exc).__name__}: {exc}")
            code = 1
        finally:
            time.sleep(0.005)  # exiting takes a real process a few ms (its last chat line and Santa's next never
            if self.killed.is_set():  # share a millisecond, and so a chat key)
                code = -15
            self.returncode = code
            self.stdout.close()
            self._done.set()

    def poll(self) -> int | None:
        return self.returncode if self._done.is_set() else None

    def terminate(self) -> None:
        self.signals.append("SIGTERM")
        self.killed.set()

    def kill(self) -> None:
        self.signals.append("SIGKILL")
        self.killed.set()

    def wait(self, timeout: float | None = None) -> int | None:
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode


class BrainSession:
    """One scripted brain's view of the world: the real ``BridgeCore`` (its MCP tools) plus stream-json output."""

    def __init__(self, claude: FakeClaude, *, kind: str, prompt: str, bridge: dict[str, str], attempt: int) -> None:
        from elves.bridge import BridgeCore

        self.claude = claude
        self.world = claude.world
        self.kind = kind  # "elf", "santa", "qa"
        self.prompt = prompt
        self.attempt = attempt  # 1-based invocation count for this agent
        self.agent = bridge["agent"]
        self.job_id = bridge["job"]
        self.bridge = bridge
        self.box = self.world.find(bridge["sandbox"])
        if self.box is None:
            raise ScriptError(f"--sandbox {bridge['sandbox']} is not a sandbox of this account")
        team = [m for m in bridge.get("team", "").split(",") if m] or None
        self.core = BridgeCore(self.box, self.world.disk, self.job_id, self.agent, bridge["cwd"], team=team)
        self.proc: FakeBrainProcess | None = None
        self.transcript: list[tuple[str, dict, str]] = []
        self.lines: list[str] = []
        self.tool_calls = 0

    @property
    def killed(self) -> bool:
        return self.proc is not None and self.proc.killed.is_set()

    def check(self) -> None:
        if self.killed:
            raise BrainKilled()

    def emit(self, event: dict) -> None:
        line = json.dumps(event)
        self.lines.append(line)
        if self.proc is not None:
            self.proc.stdout.write(line + "\n")

    def say(self, text: str) -> None:
        self.emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})

    def tool(self, name: str, **args) -> str:
        self.check()
        self.tool_calls += 1
        use_id = f"toolu_{self.agent}_{self.tool_calls}"
        self.emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": use_id, "name": f"mcp__elves__{name}", "input": args}]}})
        out = getattr(self.core, name)(**args)
        self.transcript.append((name, args, out))
        self.emit({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": use_id, "content": out[:4000]}]}})
        self.check()
        return out

    def ok(self, name: str, **args) -> str:
        out = self.tool(name, **args)
        if out.startswith("ERROR:"):
            raise ScriptError(f"{name}({_short(args)}) failed: {out[:400]}")
        return out

    def bash(self, command: str, *, expect: int | None = 0) -> tuple[int, str]:
        out = self.tool("bash", command=command)
        m = re.match(r"exit_code: (-?\d+)", out)
        if not m:
            raise ScriptError(f"bash({command[:80]!r}) returned no exit code: {out[:300]}")
        code = int(m.group(1))
        stdout = out.split("--- stdout ---\n", 1)[1].split("\n--- stderr ---\n", 1)[0] if "--- stdout ---\n" in out else ""
        if expect is not None and code != expect:
            raise ScriptError(f"bash({command[:120]!r}) exited {code}, expected {expect}: {out[-600:]}")
        return code, stdout

    def read(self, path: str) -> str:
        out = self.ok("read_file", path=path)
        if out.startswith("(empty:"):
            return ""
        return "".join(line.split("\t", 1)[1] + "\n" if "\t" in line else "\n" for line in out.split("\n"))

    def idle(self, seconds: float) -> None:
        """Think without calling tools (or wait to be killed)."""
        if self.proc is not None and self.proc.killed.wait(seconds):
            raise BrainKilled()

    def finish(self, text: str, *, is_error: bool = False) -> int:
        self.emit({"type": "result", "subtype": "error" if is_error else "success", "is_error": is_error,
                   "result": text, "num_turns": self.tool_calls + 1})
        return 1 if is_error else 0


def _short(args: dict) -> str:
    return ", ".join(f"{k}={str(v)[:40]!r}" for k, v in args.items())


_SECRET_ENV = re.compile(r"^(ANTHROPIC_|ARCHIL_|CLAUDE_CODE_OAUTH|AWS_|OPENAI_)")


def _flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


class FakeClaude:
    """Stands in for the ``claude`` CLI: ``subprocess.run`` (auth, planner, QA) and ``subprocess.Popen`` (brains).

    Install it with ``install(monkeypatch)``: it replaces ``subprocess`` inside ``elves.brain_runner``,
    ``elves.santa`` and ``elves.orchestrator`` (the real module everywhere else), so the real planning,
    brain-runner, heal and QA code runs. Every call is checked for the isolation flags Elves promises.
    """

    PIPE = subprocess.PIPE
    STDOUT = subprocess.STDOUT
    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired
    SubprocessError = subprocess.SubprocessError
    CalledProcessError = subprocess.CalledProcessError
    CompletedProcess = subprocess.CompletedProcess

    def __init__(self, world: FakeArchil, scenario: WishListScenario) -> None:
        self.world = world
        self.scenario = scenario
        self.calls: list[tuple[str, str]] = []  # (kind, agent)
        self.processes: list[FakeBrainProcess] = []
        self.sessions: list[BrainSession] = []
        self.attempts: dict[str, int] = {}
        self._lock = threading.Lock()

    def install(self, monkeypatch) -> FakeClaude:
        import elves.bridge
        import elves.brain_runner
        import elves.orchestrator
        import elves.santa

        for module in (elves.brain_runner, elves.santa, elves.orchestrator):
            monkeypatch.setattr(module, "subprocess", self)
        monkeypatch.setattr(elves.bridge, "CHAT_POLL_SECONDS", 0.02)
        return self

    def _attempt(self, agent: str) -> int:
        with self._lock:
            self.attempts[agent] = self.attempts.get(agent, 0) + 1
            return self.attempts[agent]

    # ------------------------------------------------------------------------------------------ checks
    def _check_common(self, argv: list[str], env: dict | None, what: str) -> None:
        if argv[:1] != ["claude"]:
            self.world.violation(f"{what}: unexpected program {argv[:1]}")
        if "--bare" in argv:
            self.world.violation(f"{what}: --bare drops the claude.ai login")
        if _flag(argv, "--tools") != "":
            self.world.violation(f"{what}: built-in tools are not disabled (--tools '')")
        if "--strict-mcp-config" not in argv:
            self.world.violation(f"{what}: missing --strict-mcp-config")
        if env is None:
            self.world.violation(f"{what}: inherits the full environment")
        else:
            leaked = sorted(k for k in env if _SECRET_ENV.match(k))
            if leaked:
                self.world.violation(f"{what}: environment leaks {leaked}")

    def _bridge(self, argv: list[str], what: str) -> dict[str, str]:
        path = _flag(argv, "--mcp-config")
        try:
            config = json.loads(Path(path).read_text(encoding="utf-8"))
            server = config["mcpServers"]["elves"]
            args = list(server["args"])
        except (OSError, TypeError, ValueError, KeyError) as exc:
            raise ScriptError(f"{what}: unreadable --mcp-config {path}: {exc}") from None
        if set(config["mcpServers"]) != {"elves"} or args[:1] != ["bridge"]:
            self.world.violation(f"{what}: MCP config is not just the elves bridge: {config}")
        if _flag(argv, "--allowedTools") != "mcp__elves__*":
            self.world.violation(f"{what}: --allowedTools is not limited to mcp__elves__*")
        bridge = {k[2:]: v for k, v in zip(args[1::2], args[2::2]) if k.startswith("--")}
        env_file = bridge.get("env-file")
        if env_file and "ELVES_DISK_ID=" not in Path(env_file).read_text(encoding="utf-8"):
            self.world.violation(f"{what}: the bridge env file {env_file} does not carry ELVES_DISK_ID")
        return bridge

    # ----------------------------------------------------------------------------------------- run()
    def run(self, argv, **kwargs):
        argv = list(argv)
        if argv == ["claude", "auth", "status"]:
            out = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"})
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        schema = json.loads(_flag(argv, "--json-schema") or "{}").get("properties", {})
        prompt = _flag(argv, "-p") or ""
        if "tasks" in schema:
            self._check_common(argv, kwargs.get("env"), "planner")
            mcp = _flag(argv, "--mcp-config")
            if "--allowedTools" in argv or not mcp or json.loads(Path(mcp).read_text("utf-8")) != {"mcpServers": {}}:
                self.world.violation("planner: the planning call must get no MCP servers and no tools")
            attempt = self._attempt("planner")
            self.calls.append(("plan", "santa"))
            out = self.scenario.plan(self, prompt, attempt)
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        if "passed" in schema:
            self._check_common(argv, kwargs.get("env"), "qa")
            bridge = self._bridge(argv, "qa")
            attempt = self._attempt(bridge["agent"])
            self.calls.append(("qa", bridge["agent"]))
            session = BrainSession(self, kind="qa", prompt=prompt, bridge=bridge, attempt=attempt)
            self.sessions.append(session)
            out = self.scenario.qa(session)
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        self.world.violation(f"unexpected claude invocation: {argv[:4]}")
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="error: unknown invocation")

    # --------------------------------------------------------------------------------------- Popen()
    def Popen(self, argv, **kwargs):  # noqa: N802 - mirrors subprocess.Popen
        argv = list(argv)
        prompt = _flag(argv, "-p") or ""
        self._check_common(argv, kwargs.get("env"), "brain")
        if _flag(argv, "--output-format") != "stream-json" or "--verbose" not in argv:
            self.world.violation("brain: not started with --output-format stream-json --verbose")
        bridge = self._bridge(argv, "brain")
        kind = "santa" if bridge["agent"] == "santa" else "elf"
        attempt = self._attempt(bridge["agent"])
        self.calls.append((kind, bridge["agent"]))
        session = BrainSession(self, kind=kind, prompt=prompt, bridge=bridge, attempt=attempt)
        script = self.scenario.brain_script(session)
        proc = FakeBrainProcess(self, argv, session, script)
        session.proc = proc
        with self._lock:
            self.processes.append(proc)
            self.sessions.append(session)
        proc.thread.start()
        if self.scenario.fault(bridge["agent"], attempt) == "ctrl_c_on_start":
            ctrl_c_after_return()  # Ctrl+C just as the brain starts: delivered right after Popen returns
        return proc

    def running(self) -> list[FakeBrainProcess]:
        return [p for p in self.processes if p.poll() is None]


# ----------------------------------------------------------------------------------------------- the scenario
_WISH_CONTRACT = """# CONTRACT: Holiday wish list

Data: a wish is {"id": number, "text": string}.
- src/store.js (elf-1) exports addWish(text) -> wish and listWishes() -> wish[] (in memory).
- package.json (elf-1): "start": "node server.js", "test": "node --test tests/*.test.js".
HTTP (server.js and src/api.js, elf-2; port process.env.PORT || 3000):
- GET /health -> 200 "ok"
- GET /api/wishes -> 200 JSON array of wishes
- POST /api/wishes with JSON {"text"} -> 201 with the new wish; 400 {"error"} when text is missing or empty
UI (public/, elf-3): GET / serves public/index.html, which loads public/app.js to list and add wishes.
"""

WISH_FILES = {
    "package.json": json.dumps({
        "name": "wish-list", "version": "1.0.0", "private": True,
        "scripts": {"start": "node server.js", "test": "node --test tests/*.test.js"},
    }, indent=2) + "\n",
    "src/store.js": (
        "const wishes = [];\nlet nextId = 1;\n\n"
        "function addWish(text) {\n  const wish = { id: nextId++, text };\n  wishes.push(wish);\n  return wish;\n}\n\n"
        "function listWishes() {\n  return wishes.slice();\n}\n\nmodule.exports = { addWish, listWishes };\n"
    ),
    "tests/store.test.js": (
        "const test = require('node:test');\nconst assert = require('node:assert');\n"
        "const { addWish, listWishes } = require('../src/store');\n\n"
        "test('adds and lists wishes', () => {\n  addWish('a sled');\n  assert.equal(listWishes().length, 1);\n});\n"
    ),
    "src/api.js": (
        "const { addWish, listWishes } = require('./store');\n\n"
        "function sendJson(res, status, body) {\n"
        "  res.writeHead(status, { 'Content-Type': 'application/json' });\n  res.end(JSON.stringify(body));\n}\n\n"
        "function handle(req, res, body) {\n"
        "  if (req.url === '/health') return sendJson(res, 200, 'ok');\n"
        "  if (req.method === 'GET' && req.url === '/api/wishes') return sendJson(res, 200, listWishes());\n"
        "  if (req.method === 'POST' && req.url === '/api/wishes') {\n"
        "    const { text } = JSON.parse(body || '{}');\n"
        "    return sendJson(res, 201, addWish(text));\n"
        "  }\n  return false;\n}\n\nmodule.exports = { handle, sendJson };\n"
    ),
    "server.js": (
        "const http = require('http');\nconst fs = require('fs');\nconst path = require('path');\n"
        "const { handle } = require('./src/api');\n\nconst PORT = process.env.PORT || 3000;\n\n"
        "http.createServer((req, res) => {\n  let body = '';\n  req.on('data', (c) => (body += c));\n"
        "  req.on('end', () => {\n    if (handle(req, res, body) !== false) return;\n"
        "    const file = path.join(__dirname, 'public', req.url === '/' ? 'index.html' : req.url);\n"
        "    fs.readFile(file, (err, data) => (err ? res.writeHead(404).end() : res.end(data)));\n  });\n"
        "}).listen(PORT);\n"
    ),
    "tests/api.test.js": (
        "const test = require('node:test');\nconst assert = require('node:assert');\n"
        "const { handle } = require('../src/api');\n\n"
        "test('lists wishes', () => assert.ok(handle));\n"
        "test('adds a wish', () => assert.ok(handle));\n"
        '// expect: src/api.js contains "sendJson(res, 201"\n'
    ),
    "public/index.html": (
        "<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>Wish list</title></head>\n"
        "<body><h1>Holiday wish list</h1><ul id=\"wishes\"></ul>\n"
        "<form id=\"add\"><input name=\"text\"><button>Add</button></form>\n"
        "<script src=\"app.js\"></script></body></html>\n"
    ),
    "public/app.js": (
        "async function load() {\n  const res = await fetch('/api/wishes');\n"
        "  document.getElementById('wishes').innerHTML = (await res.json()).map((w) => `<li>${w.text}</li>`).join('');\n}\n"
        "document.getElementById('add').onsubmit = async (e) => {\n  e.preventDefault();\n"
        "  await fetch('/api/wishes', { method: 'POST', body: JSON.stringify({ text: e.target.text.value }) });\n"
        "  load();\n};\nload();\n"
    ),
    "tests/ui.test.js": (
        "const test = require('node:test');\nconst assert = require('node:assert');\nconst fs = require('fs');\n\n"
        "test('the page loads app.js', () => assert.ok(fs.existsSync('public/index.html')));\n"
        '// expect: public/index.html contains "app.js"\n'
    ),
}

README_SECTIONS = {
    "api": "## API\n\n`GET /api/wishes` lists wishes; `POST /api/wishes` with `{\"text\"}` adds one.\n",
    "ui": "## Web UI\n\nOpen `/` to see the list and add a wish from the form.\n",
}

QA_FIX_OLD = "    const { text } = JSON.parse(body || '{}');\n"
QA_FIX_NEW = QA_FIX_OLD + "    if (!text) return sendJson(res, 400, { error: 'text is required' });\n"


def wishlist_app(proc: FakeProcess, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
    """The running wish-list app; its behaviour follows the code the process was started from."""
    files = proc.files
    route = path.split("?")[0]
    wishes = proc.state.setdefault("wishes", [])
    api = files.get("src/api.js", b"").decode("utf-8", "replace")
    if route == "/health" and api:
        return 200, "application/json", b'"ok"'
    if route == "/api/wishes" and api:
        if method == "GET":
            return 200, "application/json", json.dumps(wishes).encode()
        if method == "POST":
            try:
                text = json.loads(body or b"{}").get("text")
            except ValueError:
                return 500, "text/plain", b"SyntaxError: Unexpected token in JSON"
            if not text and "if (!text)" in api:
                return 400, "application/json", b'{"error":"text is required"}'
            wish = {"id": len(wishes) + 1, "text": text}
            wishes.append(wish)
            return 201, "application/json", json.dumps(wish).encode()
    rel = "public/index.html" if route == "/" else "public" + route
    if rel in files:
        return 200, "text/html" if rel.endswith(".html") else "text/javascript", files[rel]
    return 404, "text/plain", b"not found"


def _keep_both(text: str) -> str:
    """Resolve whole-file conflict blocks the way the repair prompt asks: keep both sides' additions."""
    out, i, lines = [], 0, text.splitlines(keepends=True)
    while i < len(lines):
        if not lines[i].startswith("<<<<<<< "):
            out.append(lines[i])
            i += 1
            continue
        ours, theirs, side = [], [], None
        i += 1
        side = ours
        while i < len(lines) and not lines[i].startswith(">>>>>>> "):
            if lines[i].startswith("======="):
                side = theirs
            else:
                side.append(lines[i])
            i += 1
        i += 1
        common = 0
        while common < min(len(ours), len(theirs)) and ours[common] == theirs[common]:
            common += 1
        tail = theirs[common:]
        out += ours + (["\n"] if tail and ours and ours[-1].strip() else []) + tail
    return "".join(out)


@dataclass
class WishListScenario:
    """Scripted brains that build a three-elf wish-list app with Elves' whole story in one run:

    Santa plans (``plan_rejections`` bad plans first), elf-1 builds the store and hands it to @elf-2 and @elf-3 with
    a pushed commit, elf-3 asks @elf-2 a question in chat and gets an answer, both append to README.md (a merge
    conflict Santa heals), elf-2 ships a bug (an empty wish is accepted), the QA elf finds it, Santa fixes it in a
    repair round and QA round 2 passes.

    ``faults`` maps ``(agent, invocation)`` to a fault: ``"crash"``, ``"rate_limit"``, ``"stall"``, ``"zero_tools"``,
    ``"ctrl_c"`` (the brain presses Ctrl+C: ``_thread.interrupt_main()``), ``"ctrl_c_on_start"`` (Ctrl+C just as
    ``Popen`` returns), ``"fail"`` (a repair that gives up, saying ``fail_text``) or ``"fail_after_handoff"`` (an
    elf that pushes, posts its READY handoff and then dies, after its same-wave dependents may have merged that
    attempt).
    Agents are ``planner``, ``elf-N``, ``santa`` (repair brains, in order) and ``qa-elf``.
    """

    faults: dict = field(default_factory=dict)
    fail_text: str = "I could not repair this."
    plan_rejections: int = 0
    qa_bug: bool = True
    conflict: bool = True
    chat_wait_seconds: int = 2
    plans: list = field(default_factory=list)
    qa_reports: list = field(default_factory=list)
    handoffs_seen: dict = field(default_factory=dict)
    answers: list = field(default_factory=list)

    TASKS = (
        {"id": "store", "agent": "elf-1", "title": "Wish store module",
         "instructions": "Write src/store.js (addWish, listWishes) with tests, plus package.json.",
         "owns": ["package.json", "src/store.js", "tests/store.test.js"], "depends_on": [],
         "provides": "src/store.js exporting addWish(text) and listWishes(), and package.json with start/test scripts"},
        {"id": "api", "agent": "elf-2", "title": "HTTP API server",
         "instructions": "Write server.js and src/api.js for the routes in CONTRACT.md, with tests.",
         "owns": ["server.js", "src/api.js", "tests/api.test.js"], "depends_on": ["store"], "provides": ""},
        {"id": "ui", "agent": "elf-3", "title": "Web UI",
         "instructions": "Write public/index.html and public/app.js that use /api/wishes, with tests.",
         "owns": ["public/index.html", "public/app.js", "tests/ui.test.js"], "depends_on": ["store"], "provides": ""},
    )
    FILES_BY_TASK = {
        "store": ("package.json", "src/store.js", "tests/store.test.js"),
        "api": ("src/api.js", "server.js", "tests/api.test.js"),
        "ui": ("public/index.html", "public/app.js", "tests/ui.test.js"),
    }

    def fault(self, agent: str, attempt: int) -> str | None:
        return self.faults.get((agent, attempt))

    # -------------------------------------------------------------------------------------------- Santa plans
    def plan(self, claude: FakeClaude, prompt: str, attempt: int) -> str:
        self.plans.append(prompt)
        fault = self.fault("planner", attempt)
        if fault == "ctrl_c":
            raise KeyboardInterrupt()
        if "{task}" in prompt or "{elf_names}" in prompt or "You are Santa" not in prompt:
            raise ScriptError("the planning prompt was not rendered")
        plan = {"summary": "A holiday wish list: a store module, an HTTP API and a small web UI.",
                "contract": _WISH_CONTRACT, "tasks": [dict(t) for t in self.TASKS],
                "integration": {"install": "npm install", "test": "npm test", "start": "npm start", "port": 3000}}
        if attempt <= self.plan_rejections:
            plan["tasks"][1]["depends_on"] = []  # a disconnected task: rejected by the handoff validation
            plan["tasks"][2]["depends_on"] = []
            plan["tasks"][0]["provides"] = ""
        envelope = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 2100,
                    "num_turns": 1, "result": "", "structured_output": plan, "usage": {"output_tokens": 812}}
        return json.dumps(envelope)

    # ---------------------------------------------------------------------------------------------- dispatch
    def brain_script(self, s: BrainSession):
        fault = self.fault(s.agent, s.attempt)
        if s.kind == "santa":
            return lambda s: self._faulted(s, fault, self.santa_repair)
        return lambda s: self._faulted(s, fault, self.elf)

    def _faulted(self, s: BrainSession, fault: str | None, body) -> int:
        s.emit({"type": "system", "subtype": "init", "session_id": f"fake-{s.agent}-{s.attempt}",
                "tools": [f"mcp__elves__{n}" for n in ("bash", "read_file", "write_file", "edit_file", "list_files",
                                                       "grep", "chat_say", "chat_read", "board_update")]})
        if fault == "zero_tools":
            s.say("I could not find any tools to use.")
            return s.finish("nothing to do")
        if fault == "rate_limit":
            s.ok("board_update", status="working", summary="starting")
            s.emit({"type": "result", "subtype": "error", "is_error": True,
                    "result": "API Error: 429 Too Many Requests: rate limit exceeded, retry later"})
            return 1
        if fault == "crash":
            s.ok("board_update", status="working", summary="starting")
            if s.kind == "elf":
                task = self._task_for(s)
                path = self.FILES_BY_TASK[task["id"]][0]
                s.ok("write_file", path=path, content="// half-written before the crash\n")
                self._append_readme(s, task)
            s.say("Segmentation fault (core dumped)")
            return 139
        if fault == "stall":
            s.ok("board_update", status="working", summary="thinking very hard")
            s.idle(3600)
            return 0
        if fault == "ctrl_c":
            s.ok("board_update", status="working", summary="starting")
            _thread.interrupt_main()
            s.idle(3)  # on POSIX the runner kills us at once; Windows delivers the Ctrl+C once the wait ends
            return 130
        if fault == "fail":
            s.ok("board_update", status="working", summary="looking at the problem")
            return s.finish(self.fail_text, is_error=True)
        if fault == "fail_after_handoff":
            return self.elf(s, die_after_handoff=True)
        return body(s)

    # -------------------------------------------------------------------------------------------------- elves
    def _task_for(self, s: BrainSession) -> dict:
        m = re.search(r"^# Your task: (.+)$", s.prompt, re.M)
        task = next((t for t in self.TASKS if m and t["title"] == m.group(1).strip()), None)
        if task is None:
            raise ScriptError("the elf prompt names no task of the plan")
        return task

    def _append_readme(self, s: BrainSession, task: dict) -> None:
        section = README_SECTIONS.get(task["id"]) if self.conflict else None
        if not section:
            return
        readme = s.read("README.md")
        if section.splitlines()[0] in readme:  # a retry that continues from the existing checkout
            return
        s.ok("write_file", path="README.md", content=readme.rstrip("\n") + "\n\n" + section)

    def elf(self, s: BrainSession, *, die_after_handoff: bool = False) -> int:
        task = self._task_for(s)
        m = re.search(r"branch `([^`]+)`", s.prompt)
        if not m:
            raise ScriptError("the elf prompt names no branch")
        branch = m.group(1)
        if s.agent not in s.prompt.split("\n", 1)[0]:
            raise ScriptError(f"the prompt is not addressed to {s.agent}")
        s.ok("board_update", status="working", summary=f"{task['id']}: reading CONTRACT.md")
        contract = s.read("CONTRACT.md")
        if "CONTRACT: Holiday wish list" not in contract:
            raise ScriptError("CONTRACT.md is missing from the checkout")
        _, head = s.bash("git rev-parse --abbrev-ref HEAD && git status --short")
        if head.split("\n", 1)[0] != branch:
            raise ScriptError(f"checked out {head.split()[0]!r}, the prompt says {branch!r}")
        have_store = True
        if task["depends_on"]:
            files = s.ok("list_files", path=".")
            if "src/store.js" in files:
                # Upstream wave was already merged into /work; check mentions and verify store.js.
                mentions = s.ok("chat_read", mentions_only=True)
                self.handoffs_seen.setdefault(s.agent, []).append(mentions)
                if "addWish" not in s.read("src/store.js"):
                    raise ScriptError("the upstream store module is not merged into this checkout")
            else:
                # Running in parallel in Wave 1: wait briefly for upstream handoff and merge its branch.
                up_match = re.search(r"\(in this wave, branch ([^)]+)\)", s.prompt)
                up_branch = up_match.group(1) if up_match else "elf-1/store"
                seen, merged, waits = "", False, 2
                while waits > 0 and not merged:
                    waits -= 1
                    chunk = s.ok("chat_read", wait_seconds=self.chat_wait_seconds, mentions_only=True)
                    if chunk:
                        self.handoffs_seen.setdefault(s.agent, []).append(chunk)
                        seen += "\n" + chunk
                    if "src/store.js is pushed" in seen:
                        code, _ = s.bash(f"git fetch -q origin {up_branch} && git merge -q --no-edit origin/{up_branch}",
                                         expect=None)
                        merged = code == 0
                        if not merged:  # a READY of an earlier, failed attempt: wait for the one for up_branch
                            seen, waits = "", 2
                if merged:
                    if "addWish" not in s.read("src/store.js"):
                        raise ScriptError("the upstream store module is not merged into this checkout")
                else:
                    have_store = False
        if task["id"] == "ui":
            s.ok("chat_say", message="@elf-2 does POST /api/wishes answer 201 with the new wish as JSON?")
        for path in self.FILES_BY_TASK[task["id"]]:
            content = WISH_FILES[path]
            if path == "src/api.js" and not self.qa_bug:
                content = content.replace(QA_FIX_OLD, QA_FIX_NEW)
            s.ok("write_file", path=path, content=content)
        self._append_readme(s, task)
        s.ok("list_files", path=".")
        if have_store:
            s.ok("grep", pattern="module.exports", path="src")
            s.bash("npm install --no-audit --no-fund >/dev/null && npm test")
        s.bash(f"git add -A && (git diff --cached --quiet || git commit -qm 'feat: {task['title'].lower()}') "
               f"&& git push -q origin {branch}")
        if task["id"] == "store":
            s.ok("chat_say", attach_commit=True,
                 message="@elf-2 @elf-3 src/store.js is pushed: addWish(text) returns {id, text}, listWishes() "
                         "returns them all; package.json has the start and test scripts.")
        if task["id"] == "api":
            seen = "\n".join(self.handoffs_seen.get(s.agent, []))
            if "?" not in seen:
                seen += "\n" + s.ok("chat_read", wait_seconds=self.chat_wait_seconds, mentions_only=True)
            if "@elf-2 does POST" in seen:
                s.ok("chat_say", message="@elf-3 yes: 201 with {id, text}; GET /api/wishes returns the array.")
        if task["id"] == "ui":
            answer = s.ok("chat_read", wait_seconds=self.chat_wait_seconds, mentions_only=True)
            self.answers.append(answer)
        if die_after_handoff:
            return s.finish("API Error: 500 Internal server error", is_error=True)
        s.ok("chat_say", attach_commit=True,
             message=f"@santa {task['id']} is pushed on {branch}; npm test passes.")
        s.ok("board_update", status="done", summary=f"{task['id']} committed and pushed")
        return s.finish(f"{task['title']} done on {branch}.")

    # ---------------------------------------------------------------------------------------- Santa repairs
    def santa_repair(self, s: BrainSession) -> int:
        if "repair round" not in s.prompt or "Who owns what" not in s.prompt:
            raise ScriptError("Santa's repair prompt was not rendered")
        s.ok("board_update", status="working", summary="repairing")
        _, status = s.bash("git status --short; git diff --name-only --diff-filter=U; git log --oneline -8")
        if "produced conflicts" in s.prompt:
            _, unmerged = s.bash("git diff --name-only --diff-filter=U")
            files = [f for f in unmerged.split() if f]
            if not files:
                raise ScriptError(f"a conflict repair without unmerged files: {status}")
            for path in files:
                s.ok("write_file", path=path, content=_keep_both(s.read(path)))
            s.bash("git add -A && git commit -q --no-edit")
            s.ok("chat_say", message=f"Resolved the conflict in {', '.join(files)} by keeping both sections.")
            return s.finish("conflict resolved")
        if "QA findings" in s.prompt:
            s.ok("chat_read")
            s.ok("edit_file", path="src/api.js", old_string=QA_FIX_OLD, new_string=QA_FIX_NEW)
            s.bash("npm install && npm test && git add -A "
                   "&& (git diff --cached --quiet || git commit -qm 'fix: reject empty wishes with 400')")
            s.ok("chat_say", message="@elf-2 src/api.js now answers 400 for an empty wish; npm test passes.")
            return s.finish("QA finding fixed")
        if "tests failed" in s.prompt or "install failed" in s.prompt:
            s.bash("npm install && npm test", expect=None)
            return s.finish("nothing I can fix", is_error=True)
        raise ScriptError(f"unknown repair kind in prompt: {s.prompt[:200]}")

    # ------------------------------------------------------------------------------------------------- QA elf
    def qa(self, s: BrainSession) -> str:
        if self.fault("qa-elf", s.attempt) == "ctrl_c":
            raise KeyboardInterrupt()
        m = re.search(r"https://\S+?\.fake-archil\.dev", s.prompt)
        if not m:
            raise ScriptError("the QA prompt has no app URL")
        url = m.group(0)
        checks, findings = 0, []

        def curl(args: str) -> str:
            nonlocal checks
            checks += 1
            return s.bash(f"curl -s {args}")[1]

        if curl(f"-o /dev/null -w '%{{http_code}}' {url}/health") != "200":
            findings.append(("critical", "GET /health", "health check fails", "200", "not 200", ["server.js"]))
        page = curl(f"{url}/")
        if "app.js" not in page:
            findings.append(("major", "GET /", "the page does not load app.js", "app.js", page[:60], ["public/index.html"]))
        added = curl(f"-X POST -H 'Content-Type: application/json' -d '{{\"text\":\"a sled\"}}' {url}/api/wishes")
        if '"a sled"' not in added:
            findings.append(("critical", "POST /api/wishes", "adding a wish fails", "201", added[:60], ["src/api.js"]))
        empty = curl(f"-X POST -d '{{\"text\":\"\"}}' -o /dev/null -w '%{{http_code}}' {url}/api/wishes")
        if empty != "400":
            findings.append(("major", "POST /api/wishes", "an empty wish is accepted",
                             "400 with an error", f"{empty} and an empty wish was stored", ["src/api.js"]))
        listed = curl(f"{url}/api/wishes")
        report = {
            "passed": not findings,
            "checks_run": checks,
            "findings": [dict(zip(("severity", "endpoint_or_area", "summary", "expected", "actual", "suspected_files"), f))
                         for f in findings],
            "summary": "all checks pass" if not findings else f"{len(findings)} problem(s); the list has {listed[:40]}",
        }
        self.qa_reports.append(report)
        envelope = {"type": "result", "subtype": "success", "is_error": False, "result": "QA done",
                    "structured_output": report}
        return json.dumps(envelope)


# =====================================================================================================================
# Offline end-to-end harness, part 5: run `elves run` and check what it left behind
# =====================================================================================================================


class FakeNet:
    """The internet as ``httpx`` sees it during an E2E test (``httpx.get``, ``httpx.Client``, async clients).

    Nothing leaves the machine: ``api.github.com`` (``elves run --issue``) answers from ``routes`` and with
    ``404 Not Found`` otherwise, like GitHub for a missing or private issue; ``ntfy.sh`` and ``api.telegram.org``
    (``--notify``) accept every request and record it in ``posts``; any other host raises ``httpx.ConnectError``.

    ``routes`` maps a full URL (query included) to the answer: a dict or list (``200`` with that JSON), an
    ``httpx.Response``, an exception to raise (``httpx.ReadTimeout(...)``) or a callable ``request -> answer``.
    ``add_issue`` fills the routes of one issue. Every request is recorded in ``requests``.
    """

    GITHUB_API_HOST = "api.github.com"
    NOTIFY_HOSTS = ("ntfy.sh", "api.telegram.org")

    def __init__(self) -> None:
        self.routes: dict[str, object] = {}
        self.requests: list = []  # httpx.Request
        self.posts: list[dict] = []  # notifications: {"url", "headers", "body"}
        self._lock = threading.Lock()

    def add_issue(self, issue_url: str, payload: object, comments: object = None) -> str:
        """Serve ``https://github.com/<owner>/<repo>/issues/<n>`` (and its comments); returns the API URL."""
        owner, repo, _, number = urllib.parse.urlsplit(issue_url).path.strip("/").split("/")
        api = f"https://{self.GITHUB_API_HOST}/repos/{owner}/{repo}/issues/{number}"
        self.routes[api] = payload
        if comments is not None:
            self.routes[api + "/comments?per_page=5"] = comments
        return api

    def github_calls(self) -> list[str]:
        return [str(r.url) for r in self.requests if r.url.host == self.GITHUB_API_HOST]

    def handle(self, request):
        import httpx

        url, host = str(request.url), request.url.host
        with self._lock:
            self.requests.append(request)
            if host in self.NOTIFY_HOSTS:
                self.posts.append({"url": url, "headers": dict(request.headers), "body": request.read()})
        if url in self.routes:
            answer = self.routes[url]
        elif host == self.GITHUB_API_HOST:
            answer = httpx.Response(404, json={"message": "Not Found"})
        elif host in self.NOTIFY_HOSTS:
            answer = {"ok": True, "id": f"fake-{len(self.posts)}"}
        else:
            raise httpx.ConnectError(f"the E2E harness blocks network access to {host}", request=request)
        if callable(answer) and not isinstance(answer, httpx.Response):
            answer = answer(request)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, httpx.Response):  # a fresh copy: one Response object serves one request
            return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)
        if isinstance(answer, str):
            return httpx.Response(200, text=answer)
        return httpx.Response(200, json=answer)

    def install(self, monkeypatch) -> FakeNet:
        import httpx

        net = self

        def handle_request(transport, request):
            return net.handle(request)

        async def handle_async_request(transport, request):
            return net.handle(request)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
        return self


class E2EHarness:
    """Runs the real ``run_job`` (what ``elves run`` calls) on ``FakeArchil`` with ``FakeClaude`` brains.

    ``assert_clean_exit`` then checks the contract of every run, whatever went wrong: the right status, zero leaked
    sandboxes, a summary, metadata and report that agree, restored signal handlers, no temp files, no threads or
    brain processes left, and no isolation violations.

    ``net`` (a ``FakeNet``) stands in for everything ``httpx`` would reach; ``--repo`` URLs are cloned from
    ``world.upstreams`` (``tests/fakes_repo.py``: ``seed_upstream``).
    """

    TASK = "Build a holiday wish list app"

    def __init__(self, monkeypatch, *, fork: bool = True, scenario: WishListScenario | None = None,
                 stall_timeout: int = 60, **scenario_kwargs) -> None:
        import urllib.request

        from elves.config import Settings

        self.world = FakeArchil(fork=fork, app=wishlist_app)
        self.scenario = scenario or WishListScenario(**scenario_kwargs)
        self.claude = FakeClaude(self.world, self.scenario).install(monkeypatch)
        monkeypatch.setattr(urllib.request, "urlopen", self.world.urlopen)
        world = self.world

        class _FakeOpener:
            def open(self, url, data=None, timeout=None):
                return world.urlopen(url, data=data, timeout=timeout)

        monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: _FakeOpener())
        # httpx (`--issue` fetches GitHub, `--notify` posts alerts) never reaches the network either.
        self.net = FakeNet().install(monkeypatch)
        # Secrets in the user's shell must never reach a brain: FakeClaude flags any that do.
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-e2e-must-not-leak-00000000")
        monkeypatch.setenv("ARCHIL_API_KEY", "key-e2e-must-not-leak-00000000")
        self.settings = Settings(
            archil_api_key="key-e2e-offline-00000000",
            elves_disk_id="disk-e2e",
            elves_stall_timeout_seconds=stall_timeout,
        )
        self.result = None
        self.job_id = ""
        self.console_file = io.StringIO()
        self.bystanders = [self.world.bystander()]

    # --------------------------------------------------------------------------------------------------- run
    def run(self, task: str | None = None, **options):
        from rich.console import Console

        from elves.orchestrator import run_job

        kwargs = dict(
            elves="auto", mock=False, keep_alive_minutes=0, brain_timeout=300, verify_url=True, live_interval=0.05,
            console=Console(file=self.console_file, width=240, color_system=None, force_terminal=False),
            client=self.world, disk=self.world.disk,
        )
        kwargs.update(options)
        self.signals_before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
        try:
            self.result = run_job(self.settings, task or self.TASK, **kwargs)
            for _ in range(3):  # a Ctrl+C still pending would be delivered here
                time.sleep(0.01)
                _noop()
        except KeyboardInterrupt:
            raise AssertionError(
                "KeyboardInterrupt escaped run_job (it must turn every Ctrl+C into a cancelled, cleaned-up run)\n"
                + self.console_text()[-3000:]
            ) from None
        self.job_id = self.result.job_id
        return self.result

    # ------------------------------------------------------------------------------------------- inspection
    def _json(self, key: str) -> dict:
        return json.loads(self.world.disk.text(f"jobs/{self.job_id}/{key}"))

    def summary(self) -> dict:
        return self._json("result/summary.json")

    def meta(self) -> dict:
        return self._json("meta.json")

    def report_html(self) -> str:
        return self.world.disk.text(f"jobs/{self.job_id}/result/report.html")

    def chat(self) -> list[dict]:
        prefix = f"jobs/{self.job_id}/chat/"
        keys = sorted((k for k in self.world.disk.store if k.startswith(prefix)),
                      key=lambda k: int(k[len(prefix):].split("-", 1)[0]))
        return [json.loads(self.world.disk.store[k]) for k in keys]

    def chat_text(self) -> str:
        return "\n".join(f"{m['agent']}: {m['message']}" for m in self.chat())

    def board(self) -> dict[str, dict]:
        prefix = f"jobs/{self.job_id}/board/"
        return {k[len(prefix):-5]: json.loads(v) for k, v in self.world.disk.store.copy().items() if k.startswith(prefix)}

    def console_text(self) -> str:
        return self.console_file.getvalue()

    def main_tree(self, branch: str | None = None) -> dict[str, str]:
        """The files of ``branch``: by default the job's main branch (``main``, or a ``--repo``'s default branch)."""
        if branch is None:
            info = getattr(self.result, "repo_info", None) or {}
            branch = info.get("default_branch") or "main"
        return self.world.tree(self.job_id, branch)

    def elf_sessions(self, agent: str) -> list[BrainSession]:
        return [s for s in self.claude.sessions if s.agent == agent]

    def explain(self) -> str:
        r = self.result
        return (f"status={getattr(r, 'status', None)!r} error={getattr(r, 'error', None)!r}\n"
                f"violations={self.world.violations}\nharness errors={self.world.harness_errors}\n"
                f"--- console ---\n{self.console_text()[-4000:]}\n--- chat ---\n{self.chat_text()[-3000:]}")

    # -------------------------------------------------------------------------------------------- the checks
    def assert_clean_exit(self, status: str, *, keep_alive_minutes: int = 0, report: bool = True) -> dict:
        """The guarantees of every run, whatever happened; returns the summary for further checks."""
        r = self.result
        assert r is not None, "run() was not called"
        assert r.status == status, self.explain()
        assert not self.world.violations, self.explain()
        assert not self.world.harness_errors, self.explain()
        # Zero leaked sandboxes (Santa alone stays up for the demo keep-alive), and nobody else's were touched.
        leaked = self.world.leaked()
        if keep_alive_minutes:
            assert [b.agent for b in leaked] == ["santa"], leaked
            assert leaked[0].id == r.santa_sandbox_id and leaked[0].status == "running"
            assert leaked[0].timeouts[-1] == keep_alive_minutes * 60
        else:
            assert leaked == [], f"leaked sandboxes: {leaked}\n{self.explain()}"
        assert all(not b.deleted for b in self.bystanders), "the cleanup deleted another run's sandbox"
        # Every brain process ended; nothing of the run keeps running on the laptop.
        assert not self.claude.running(), self.claude.running()
        for proc in self.claude.processes:
            proc.thread.join(timeout=10)
            assert not proc.thread.is_alive(), f"brain thread {proc.thread.name} is still running"
        alive = [t.name for t in threading.enumerate() if t.name.startswith(("elves-live-", "elves-plan-hb-"))
                 and t.is_alive()]
        assert not alive, f"threads left running: {alive}"
        # Ctrl+C and SIGTERM handling is restored; brain temp files (MCP configs, child.env) are gone.
        assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == self.signals_before
        for session in self.claude.sessions:
            env_file = session.bridge.get("env-file")
            assert not env_file or not Path(env_file).exists(), f"{env_file} survived the run"
        for proc in self.claude.processes:
            config = _flag(proc.args, "--mcp-config")
            assert config and not Path(config).parent.exists(), f"brain dir {Path(config).parent} survived the run"
        # The summary, the metadata and the report agree with the result.
        summary, meta = self.summary(), self.meta()
        assert summary["status"] == meta["status"] == status
        assert summary["remaining_sandboxes"] == []
        assert summary["error"] == r.error
        for key in ("merged_branches", "merge_conflicts", "heal_rounds", "spawn_mode", "app_url", "tests_passed",
                    "bundle_key", "elf_results", "plan_attempts"):
            assert summary[key] == getattr(r, key), f"summary.{key} does not match the run result"
        assert meta["app_url"] == r.app_url and meta["tests_passed"] == r.tests_passed
        ended = [u for u in meta["sandboxes"] if u.get("ended_ms") is None]
        assert not ended, f"sandboxes recorded without an end time: {ended}"
        if report:
            html = self.report_html()
            assert self.job_id in html and status in html
            missing = [a for a in r.elf_results if a not in html] + [u for u in [r.app_url] if u and u not in html]
            assert not missing, f"the report does not show {missing}"
            assert r.report_url and r.report_url.startswith("https://share.fake-archil.dev/")
            assert summary["report_url"] == meta["report_url"] == r.report_url
        if r.dashboard_url:
            live = self.world.disk.text(f"jobs/{self.job_id}/result/live.html")
            assert 'http-equiv="refresh"' not in live, "the live dashboard was not replaced by the final report"
        return summary
