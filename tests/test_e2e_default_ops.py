"""A default `elves run` must make exactly the sandbox API calls its golden records: those it made before wave 4
(baseline commit c3607a2), plus the default-path bug fixes that the golden's ``rerecorded`` list names.

Wave 4 added ``--notify``, ``--review``, ``elves say``, receipts, patch notes and keep-awake (on by default, laptop
side). None of them may change what a run with no new flags does to its sandboxes. This module records every sandbox
operation of an offline run (``tests/fakes.py``: fake Archil account, scripted Claude brains, the real orchestrator
and bridge) and compares it, byte for byte after normalisation, with its committed golden: the c3607a2 recording,
re-recorded since only for the fixes its ``rerecorded`` list names.

What is recorded (by wrapping the fakes from the test; product code is never patched):

- every sandbox operation, with all its arguments and its result: ``sandboxes.create/get/list``, ``fork`` (plus a
  ``forked`` event on the child: name, labels, inherited settings, mounts), ``exec`` (exit code, stdout, stderr;
  base64 file reads of the bridge are decoded), ``run``, ``expose_port``, ``set_timeout``, ``stop``, ``start``,
  ``delete``, ``files.upload_file`` (remote path, mode and bytes) and ``download_file``, and ``kill``/``disconnect`` of
  background processes;
- who made it: ``orchestrator`` (the main thread), a worker thread (``elves-fork-elf-1``, ``pool``...), or
  ``bridge:<agent>/<tool>`` when a brain's MCP tool call caused it;
- the laptop's HTTP requests to exposed ports (``laptop.http``: URL, body, status) and every ``claude`` launch with
  its MCP bridge config (which sandbox, job, agent and directory the brain's tools drive);
- every bridge tool call of the scripted brains with its arguments, except ``chat_read``: how often a brain polls
  the chat is timing, and chat_read only reads the workshop disk;
- the outcome (status, merged branches, conflicts, heal rounds, tests, commits, app URL...) and the fake world's
  isolation violations and harness errors (both empty; a brain started without its isolation flags is a violation).

Not compared: laptop-side facts (prompts and other ``claude`` flags, the brain environment, local processes, temp
files, OS calls) and, on the Archil side, the workshop disk API (a default run now writes
``jobs/<JOB>/result/PATCH_NOTES.md``, a directory Santa's dashboard serves, and reads the bundle for receipts), the
``elves bridge`` process start-up (the scripted brains build ``BridgeCore`` directly), calls to sandbox APIs the
fake does not model, and connection-loss fault paths (no scenario loses a connection, so 4bca64b's exec retries are
not pinned).
Wave 4 changed some of these on purpose (an operator-priority rule in the elf prompt, the notify namespace in the
brain env filter, PATCH_NOTES.md, local receipts, keep-awake). A default run must not make any HTTP request through
httpx either: E2EHarness answers httpx offline (FakeNet), and the test fails if a default run sent it anything.

Normalisation makes two runs of the same code produce the same text: the job id, run token and sandbox ids become
``<JOB>``, ``<RUN>`` and ``<sbx:elf-1>``; laptop temp dirs become ``<tmp>/...-<rand>``; a commit SHA (or a prefix of
one) becomes a content-based id ``<C:hash/len>`` (message, author, tree and parents, so a change in a commit's
content still shows); ``git log`` lines of sibling commits that parallel elves made in any order are sorted. Thread
interleaving is canonicalised in ``Normaliser.timeline``: the main thread keeps its order, and the work other threads
do between two main-thread operations forms a ``parallel`` block, ordered per sandbox (each sandbox is driven by one
thread there; Santa's concurrent fork requests are sorted by child).

Scenarios (each runs once): ``direct`` is ``run_job`` exactly as ``E2EHarness.run()`` calls it, the whole story
(fork spawn, wave-1 soft handoffs, a README merge conflict that Santa heals, QA fails, a repair, QA passes); ``cli`` is
``elves run "<task>"`` through Typer with every option at its default (keep-alive 30, timeout 1200, keep-awake on with
the OS power call replaced by a no-op), the config from a fake ``.env`` in tmp_path; ``create`` has an SDK without
fork; ``clean`` needs no repair; ``replan`` gets its first plan rejected; ``retry`` has elf-2 crash in wave 1, be
reset to the merged main and retried.

The goldens are ``tests/snapshots/default_run_ops/<scenario>.json``: one operation per line with sorted keys, strings
longer than 120 characters in a ``blobs`` table (keyed by sha256, stored as lines), and a mount with every field of
``archil.SandboxMountSpec`` (a read-only workshop mount must show). The baseline is recorded in the c3607a2 tree;
branch opus4-e2e (every wave-4 feature plus the fixes it carried) matched it byte for byte until it took
opus4-core's 4e2fc2b, a default-path fix. Each re-record names its default-path bug fixes in the golden's
``rerecorded`` list, and a failure message shows that provenance: the goldens are the baseline plus those re-records.

If this test fails, the default path changed. A new feature or option must never be the cause: put its behaviour
behind the option that needs it. The ONLY other legitimate cause is a deliberate fix of a proven bug on the default
path (for example 2f2c0e4, opus4-core's 4e2fc2b, whose ``_pushed_head`` no longer runs ``git rev-parse --short A B``,
which real git rejects). Then re-record at HEAD with a reason that names the fix,
``ELVES_RECORD_GOLDEN=<dir> ELVES_RECORD_GOLDEN_REASON="<commit>: <why the ops change>"``, check that
``<dir>/<scenario>.diff`` (what changed against the committed golden) contains only that fix's operations, and commit
the new goldens: the reason is stored in them. Without a reason, record mode refuses a tree that has wave-4 modules,
and it never runs in CI. To record the c3607a2 baseline itself with this module (Git Bash, from the repository root;
it does not touch git state)::

    base="$(mktemp -d)/base" && mkdir -p "$base" && git archive c3607a2 | tar -x -C "$base"
    cp tests/test_e2e_default_ops.py tests/conftest.py "$base/tests/"   # HEAD's conftest also hides installed brain CLIs
    (cd "$base" && ELVES_RECORD_GOLDEN="$base/golden" uv run --python 3.13 pytest -q -p no:cacheprovider tests/test_e2e_default_ops.py)

``$base/golden/<scenario>.json`` then differs from the committed golden only by the operations of the fixes its
``rerecorded`` list names, and by that list (empty there). That tree has no goldens to compare with, so no .diff is
written: compare by hand (``git diff --no-index tests/snapshots/default_run_ops "$base/golden"``). A new scenario's
golden is recorded at HEAD, with a reason, and its operations checked by hand.

Record mode (``ELVES_RECORD_GOLDEN=<dir>``, a path relative to the current directory or absolute) writes
``<dir>/<scenario>.json`` (plus, when it differs from the committed golden, the whole ``<dir>/<scenario>.diff``, or a
line saying the operations are unchanged when only the ``rerecorded`` list is) and skips the comparison. In a tree
that contains wave-4 modules it also needs ``ELVES_RECORD_GOLDEN_REASON``, which it adds to that list once. A golden
that a merge left with conflict markers fails the comparison; record mode then records afresh and warns (in pytest's
warnings summary and in the .diff) that the old ``rerecorded`` list, lost with the unreadable golden, must be merged
back by hand.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import difflib
import functools
import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import warnings
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import fakes
from fakes import E2EHarness, WishListScenario

BASELINE = "c3607a2"
GOLDEN_DIR = Path(__file__).parent / "snapshots" / "default_run_ops"
RECORD_DIR = str(Path(os.environ["ELVES_RECORD_GOLDEN"]).resolve()) if os.environ.get("ELVES_RECORD_GOLDEN") else None
# Why a golden is re-recorded after the baseline: the default-path bug fix that changes the ops (see the docstring).
RECORD_REASON = os.environ.get("ELVES_RECORD_GOLDEN_REASON", "").strip()
# Modules wave 4 added: without a RECORD_REASON, record mode refuses a tree that has any of them.
WAVE4_MODULES = ("keep_awake", "notify", "patch_notes", "receipts", "review", "say")
# WishListScenario's brains wait on chat for a teammate (wave-1 handoff, elf-3's question, elf-2's answer). Each awaited
# message always arrives and chat_read returns as soon as it lands, so a long wait only removes the timeout race of
# the 2 s default on a loaded machine.
CHAT_WAIT_SECONDS = 30
BLOB_MIN = 120  # longer strings go to the blobs table so that every op stays one readable line
RESULT_FIELDS = ("status", "error", "spawn_mode", "merged_branches", "merge_conflicts", "heal_rounds", "tests_passed",
                 "test_counts", "commits_by_agent", "app_url", "sandboxes_used", "merge_graph")


# ---------------------------------------------------------------------------------------------------- recording
class Recorder:
    """Wraps the fake Archil and Claude classes: every call the product makes becomes an event, in call order."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: list[dict] = []
        self.tools: list[tuple[str, str, dict]] = []  # (brain session "agent#attempt", tool, args), chat_read excluded
        self.tls = threading.local()

    def event(self, box, op: str, **fields) -> dict:
        thread = threading.current_thread()
        ev = {"box": box, "op": op, "main": thread is threading.main_thread(), "thread": thread.name,
              "actor": getattr(self.tls, "actor", None), **fields}
        with self.lock:
            ev["seq"] = len(self.events)
            self.events.append(ev)
        return ev

    def call(self, box, op: str, fn, args: tuple, kwargs: dict, result=None, *, box_is_result: bool = False,
             **fields):
        """Run ``fn(*args, **kwargs)`` as one recorded op. What a fake calls inside it (``stop`` killing the box's
        processes, ``delete`` dropping its hosts) is the fake's own behaviour, so nested calls are not recorded."""
        if getattr(self.tls, "depth", 0):
            return fn(*args, **kwargs)
        ev = self.event(box, op, args=list(args), kwargs=dict(kwargs), **fields)
        self.tls.depth = 1
        try:
            out = fn(*args, **kwargs)
        except BaseException as exc:
            ev["raised"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.tls.depth = 0
        if box_is_result:
            ev["box"] = out
        if result is not None:
            ev["result"] = result(out)
        return out

    def install(self, mp: pytest.MonkeyPatch) -> Recorder:
        rec = self

        def wrap(cls, name: str, op: str, target, result=None, **options):
            orig = getattr(cls, name)

            def wrapper(obj, *args, **kwargs):
                return rec.call(target(obj), op, functools.partial(orig, obj), args, kwargs, result, **options)

            mp.setattr(cls, name, wrapper)

        def itself(obj):
            return obj

        def nobody(obj):
            return None

        box_cls = fakes.ArchilSandbox
        wrap(box_cls, "exec", "exec", itself,
             lambda r: {"rc": r.exit_code, "status": r.status, "stdout": r.stdout, "stderr": r.stderr})
        wrap(box_cls, "run", "run", itself, lambda p: {"kind": p.kind, "port": p.port, "alive": p.alive})
        wrap(box_cls, "expose_port", "expose_port", itself, lambda host: host)
        for name in ("set_timeout", "stop", "start", "delete"):
            wrap(box_cls, name, name, itself)
        wrap(fakes._SandboxesAPI, "create", "create", nobody, box_is_result=True)
        wrap(fakes._SandboxesAPI, "get", "sandboxes.get", nobody, box_is_result=True)
        wrap(fakes._SandboxesAPI, "list", "sandboxes.list", nobody, lambda boxes: {"boxes": list(boxes)})

        for name in ("kill", "disconnect"):
            orig_proc = getattr(fakes.FakeProcess, name)

            def proc_wrapper(proc, *args, _orig=orig_proc, _name=name, **kwargs):
                return rec.call(proc.box, f"process.{_name}", functools.partial(_orig, proc), args, kwargs,
                                process=proc.command, process_cwd=proc.cwd)

            mp.setattr(fakes.FakeProcess, name, proc_wrapper)

        orig_fork = fakes.ForkableSandbox.fork

        def fork(box, *args, **kwargs):
            nested = getattr(rec.tls, "depth", 0)
            child = rec.call(box, "fork", functools.partial(orig_fork, box), args, kwargs, lambda c: {"child": c})
            if not nested:
                rec.event(child, "forked", parent=box, name=child.name, labels=dict(child.labels),
                          inherited=dict(child.kwargs), mounts=list(child.mounts))
            return child

        mp.setattr(fakes.ForkableSandbox, "fork", fork)

        # The local side of a file transfer is a laptop temp file: what reaches the sandbox is its bytes.
        orig_upload, orig_download = fakes._ArchilFiles.upload_file, fakes._ArchilFiles.download_file

        def upload_file(files, local_path, *args, **kwargs):
            def go(*a, **k):
                return orig_upload(files, local_path, *a, **k)

            return rec.call(files.box, "files.upload_file", go, args, kwargs, data=Path(local_path).read_bytes())

        def download_file(files, remote_path, local_path, *args, **kwargs):
            def go(*a, **k):
                return orig_download(files, remote_path, local_path, *a, **k)

            return rec.call(files.box, "files.download_file", go, args, kwargs, remote=remote_path)

        mp.setattr(fakes._ArchilFiles, "upload_file", upload_file)
        mp.setattr(fakes._ArchilFiles, "download_file", download_file)

        orig_urlopen = fakes.FakeArchil.urlopen

        def urlopen(world, url, *args, **kwargs):  # the laptop's requests to exposed ports: what is sent, what answers
            def go():
                return orig_urlopen(world, url, *args, **kwargs)

            return rec.call(None, "laptop.http", go, (), {}, lambda resp: {"status": getattr(resp, "status", None)},
                            url=getattr(url, "full_url", url), data=kwargs.get("data"))

        mp.setattr(fakes.FakeArchil, "urlopen", urlopen)

        # The `claude` CLI: auth check, planner and QA (run), brains (Popen). Only the launch and its MCP bridge config
        # (the sandbox, job, agent and directory its tools drive) are kept: CLI flags are laptop-side, and the fakes
        # already report a launch without the isolation flags as a violation. The bridge work is recorded, so no depth
        # here; the config is read now because the runner deletes it when the brain ends.
        for name in ("run", "Popen"):
            orig_cli = getattr(fakes.FakeClaude, name)

            def cli_wrapper(claude, argv, *args, _orig=orig_cli, _name=name, **kwargs):
                argv = [str(a) for a in argv]
                mcp = None
                if "--mcp-config" in argv[:-1]:
                    try:
                        mcp = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        mcp = "<unreadable>"
                rec.event(None, f"claude.{_name}", argv=argv, mcp=mcp)
                return _orig(claude, argv, *args, **kwargs)

            mp.setattr(fakes.FakeClaude, name, cli_wrapper)

        orig_tool = fakes.BrainSession.tool

        def tool(session, name, **args):
            if name != "chat_read":
                with rec.lock:
                    rec.tools.append((f"{session.agent}#{session.attempt}", name, dict(args)))
            previous = getattr(rec.tls, "actor", None)
            rec.tls.actor = f"bridge:{session.agent}/{name}"  # sandbox ops of this tool call are the bridge's
            try:
                return orig_tool(session, name, **args)
            finally:
                rec.tls.actor = previous

        mp.setattr(fakes.BrainSession, "tool", tool)
        return self


def _block_real_network(mp: pytest.MonkeyPatch) -> list[str]:
    """Archil's SDK, --notify and --issue speak httpx; urllib ends in http.client. The harness fakes urllib's
    urlopen, and E2EHarness then answers httpx with its offline FakeNet (the test asserts a default run sent it
    nothing). Anything that still reaches a real transport is refused instead of leaving the machine, and listed in
    the returned attempts, which the test asserts empty: a product that swallows the refusal still fails it."""
    attempts: list[str] = []

    def refuse(*args, **kwargs):
        where = [str(getattr(a, "url", "") or getattr(a, "host", "")) for a in args]  # httpx request, http.client
        attempts.append(next((w for w in where if w), "?"))
        raise AssertionError("an offline test tried to use the network")

    mp.setattr(httpx.HTTPTransport, "handle_request", refuse)
    mp.setattr(http.client.HTTPConnection, "connect", refuse)
    return attempts


# -------------------------------------------------------------------------------------------------- normalising
_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")
_COMMIT = re.compile(r"<C:([0-9a-f]{8})/\d+>")
_SBX = re.compile(r"\bsbx-\d{3,}\b")
_BLOB = re.compile(r"<blob:([0-9a-f]{12}):\d+>")
# Laptop temp dirs in the bridge config (the brain's env file): the root in every spelling (8.3 short and long form on
# Windows, both slash styles), then mkdtemp's 8 random characters.
_TMP_ROOTS = sorted({form for path in {tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir()),
                                       str(Path(tempfile.gettempdir()).resolve())}
                     for form in (path, path.replace("\\", "/"))}, key=len, reverse=True)
_TMP_RAND = re.compile(r"(<tmp>[\\/]+(?:[A-Za-z][A-Za-z0-9_-]*?-|tmp))[a-z0-9_]{8}(?=[\\/]|$)")
_THREADS = ((re.compile(r"^ThreadPoolExecutor-\d+_\d+$"), "pool"), (re.compile(r"^Thread-\d+"), "Thread-N"))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


class Normaliser:
    """Turns the raw events of one run into JSON that is identical for every run of the same code."""

    def __init__(self, world: fakes.FakeArchil, job_id: str) -> None:
        self.world = world
        self.blobs: dict[str, str] = {}
        self.labels: dict[str, str] = {}
        per_agent: dict[str, int] = {}
        for box in sorted(world.boxes, key=lambda b: int(b.id.split("-")[1])):
            if getattr(box, "bystander", False):
                self.labels[box.id] = "bystander"
                continue
            n = per_agent[box.agent] = per_agent.get(box.agent, 0) + 1
            self.labels[box.id] = box.agent if n == 1 else f"{box.agent}#{n}"
        slug = re.sub(r"[^a-z0-9]+", "-", job_id.lower()).strip("-")
        self.job_forms = sorted({job_id, job_id.lower(), slug} - {""}, key=len, reverse=True)
        self.run_tokens = sorted({str(b.labels["run"]) for b in world.boxes
                                  if b.labels.get("run") and not getattr(b, "bystander", False)})
        self.canon: dict[str, str] = {}
        for sha in world.commits:
            self._canon(sha)
        self.by_prefix: dict[str, set[str]] = {}
        for sha, canon in self.canon.items():
            for n in range(7, len(sha) + 1):
                self.by_prefix.setdefault(sha[:n], set()).add(canon)
        self.ancestors = {self.canon[sha]: {self.canon[a] for a in world.ancestors(sha)} for sha in world.commits}

    def _canon(self, sha: str) -> str:
        """A commit id from the commit's content and its parents' ids, independent of the order commits were made."""
        if sha not in self.canon:
            c = self.world.commits[sha]
            parents = [self._canon(p) for p in c.parents]
            tree = sorted((path, hashlib.sha256(data).hexdigest()) for path, data in c.tree.items())
            payload = json.dumps([c.message, c.author, c.email, c.committer, parents, tree])
            self.canon[sha] = hashlib.sha256(payload.encode()).hexdigest()[:8]
        return self.canon[sha]

    def _related(self, a: str, b: str) -> bool:
        return a in self.ancestors.get(b, ()) or b in self.ancestors.get(a, ())

    def canon_log(self, text: str) -> str:
        """The fake git lists commits in creation order, as git does by date; parallel elves commit in any order.
        Sort each run of consecutive log lines whose commits are pairwise unrelated (siblings: any order is valid)."""
        out: list[str] = []
        run: list[tuple[str, str]] = []

        def flush() -> None:
            out.extend(line for line, _ in sorted(run))
            run.clear()

        for line in text.split("\n"):
            m = _COMMIT.search(line)
            if m is None:
                flush()
                out.append(line)
                continue
            if any(self._related(m.group(1), other) for _, other in run):
                flush()
            run.append((line, m.group(1)))
        flush()
        return "\n".join(out)

    def label(self, box) -> str:
        return self.labels.get(getattr(box, "id", None), f"<unknown {getattr(box, 'id', box)!r}>")

    def text(self, s: str, *, laptop: bool = False) -> str:
        for form in self.job_forms:
            s = s.replace(form, "<JOB>")
        for token in self.run_tokens:
            s = re.sub(rf"(?<![0-9a-f]){re.escape(token)}(?![0-9a-f])", "<RUN>", s)
        s = _SBX.sub(lambda m: f"<sbx:{self.labels.get(m.group(0), m.group(0))}>", s)
        if laptop:  # paths on the laptop: the temp root and mkdtemp's suffix, "/" separators
            for root in _TMP_ROOTS:
                s = s.replace(root, "<tmp>")
            s = _TMP_RAND.sub(r"\1<rand>", s).replace("\\", "/")

        def sha(m: re.Match) -> str:
            canons = self.by_prefix.get(m.group(0))
            return f"<C:{next(iter(canons))}/{len(m.group(0))}>" if canons and len(canons) == 1 else m.group(0)

        return _HEX.sub(sha, s)

    def blob(self, s: str, *, log: bool = False) -> str:
        s = self.text(s)
        if log:
            s = self.canon_log(s)
        if len(s) <= BLOB_MIN:
            return s
        key = _digest(s)
        self.blobs[key] = s
        return f"<blob:{key}:{len(s)}>"

    def value(self, v):
        if isinstance(v, str):
            return self.blob(v)
        if isinstance(v, bytes):
            try:
                return {"bytes": self.blob(v.decode("utf-8"))}
            except UnicodeDecodeError:
                return {"bytes_sha256": hashlib.sha256(v).hexdigest()[:12], "len": len(v)}
        if isinstance(v, dict):
            return {str(k): self.value(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
        if isinstance(v, (list, tuple, set, frozenset)):
            items = [self.value(x) for x in v]
            return sorted(items, key=json.dumps) if isinstance(v, (set, frozenset)) else items
        if isinstance(v, fakes.ArchilSandbox):
            return f"<sbx:{self.label(v)}>"
        if v is None or isinstance(v, (bool, int, float)):
            return v
        if hasattr(v, "disk") and hasattr(v, "path"):  # archil.SandboxMountSpec: every field, the disk by its id
            disk = v.disk
            mount = {"disk": getattr(disk, "id", repr(disk)), "path": self.value(v.path),
                     "subdirectory": self.value(getattr(v, "subdirectory", None))}
            if dataclasses.is_dataclass(v) and not isinstance(v, type):
                for f in dataclasses.fields(v):  # read_only, conditional, queue_ms...
                    mount.setdefault(f.name, self.value(getattr(v, f.name)))
            return {"mount": mount}
        if dataclasses.is_dataclass(v) and not isinstance(v, type):  # any other argument object: all its fields
            return {type(v).__name__: self.value({f.name: getattr(v, f.name) for f in dataclasses.fields(v)})}
        return f"<{type(v).__name__}>"

    def thread(self, name: str) -> str:
        for rx, repl in _THREADS:
            if rx.match(name):
                return rx.sub(repl, name)
        return self.text(name)

    # -- one op ---------------------------------------------------------------------------------------------------
    def key(self, ev: dict) -> str:
        """Where an op happened: a sandbox (``santa``, ``elf-3#2``...), ``<account>``, ``<laptop>`` or a launch."""
        if ev["op"].startswith("claude."):
            argv, mcp = ev["argv"], ev.get("mcp")
            bridge: dict = {}
            if isinstance(mcp, dict):
                args = ((mcp.get("mcpServers") or {}).get("elves") or {}).get("args") or []
                bridge = {k[2:]: v for k, v in zip(args[1::2], args[2::2]) if str(k).startswith("--")}
            schema = argv[argv.index("--json-schema") + 1] if "--json-schema" in argv[:-1] else ""
            return f"<claude:{bridge.get('agent') or ('planner' if 'tasks' in schema else 'cli')}>"
        if ev["op"] == "laptop.http":
            return "<laptop>"
        return "<account>" if ev["box"] is None else self.label(ev["box"])

    def op(self, ev: dict) -> dict:
        kind = ev["op"]
        out: dict = {"op": kind, "by": ev["actor"] or ("orchestrator" if ev["main"] else self.thread(ev["thread"]))}
        if kind.startswith("claude."):
            return self.brain(ev, out)
        if kind == "forked":
            out.update(parent=self.label(ev["parent"]), name=self.value(ev["name"]), labels=self.value(ev["labels"]),
                       inherited=self.value(ev["inherited"]), mounts=self.value(ev["mounts"]))
            return out
        args, kwargs = list(ev["args"]), dict(ev["kwargs"])
        if kind in ("exec", "run") and args:
            out["cmd"] = self.blob(args.pop(0))
        if callable(kwargs.get("on_output")):  # a streaming exec: what matters is that output is streamed
            kwargs["on_output"] = "<callback>"
        for name in ("data", "remote", "process", "process_cwd", "url"):
            if name in ev:
                out[name] = self.value(ev[name])
        if args:
            out["args"] = self.value(args)
        if kwargs:
            out["kw"] = self.value(kwargs)
        if "raised" in ev:
            out["raised"] = self.blob(ev["raised"])
        result = ev.get("result")
        if result is None:
            return out
        if kind == "exec":
            stdout = result["stdout"]
            script = str((kwargs.get("env") or {}).get("ELVES_SCRIPT", ""))
            if "b64encode" in script and result["rc"] == 0 and stdout:
                try:  # the bridge's read helper: show the file, not its base64
                    stdout = {"b64": self.value(base64.b64decode(stdout.strip(), validate=True))}
                except (binascii.Error, ValueError):
                    pass
            is_log = isinstance(stdout, str) and "git log" in str(ev["args"][0] if ev["args"] else "")
            out.update(rc=result["rc"], status=result["status"], stderr=self.value(result["stderr"]),
                       stdout=self.blob(stdout, log=True) if is_log else self.value(stdout))
        elif kind == "sandboxes.list":  # Archil lists in no particular order; the fakes list in creation order
            out["result"] = sorted(f"<sbx:{self.label(b)}>" for b in result["boxes"])
        elif kind == "fork":
            out["child"] = f"<sbx:{self.label(result['child'])}>"
        else:
            out["result"] = self.value(result)
        return out

    def brain(self, ev: dict, out: dict) -> dict:
        """A ``claude`` launch (``key`` says which: auth check, planner, QA or a brain) with its MCP bridge config,
        which says what sandbox, job, agent and directory the brain's tools drive."""
        mcp = ev.get("mcp")
        if isinstance(mcp, dict):
            mcp = json.loads(json.dumps(mcp))
            for server in (mcp.get("mcpServers") or {}).values():
                if isinstance(server, dict) and "command" in server:  # the `elves` launcher: elves.exe on Windows
                    name = Path(str(server["command"]).replace("\\", "/")).name
                    server["command"] = re.sub(r"(?i)\.exe$", "", name)
                if isinstance(server, dict) and isinstance(server.get("args"), list):
                    server["args"] = [self.text(str(x), laptop=True) for x in server["args"]]
        out["mcp"] = self.value(mcp)
        return out

    # -- the whole run ----------------------------------------------------------------------------------------------
    def timeline(self, events: list[dict]) -> tuple[list, list[str]]:
        """Main-thread ops in call order. The ops other threads make between two main-thread ops (spawning, brains,
        parallel cleanup) become one ``{"parallel": [...]}`` block, ordered by sandbox and, within a sandbox, by call
        order: each sandbox is driven by one thread there, except Santa's fork requests, which are sorted by child."""
        items: list = []
        warnings: list[str] = []
        block: dict[str, list] = {}
        threads: dict[str, set] = {}

        def flush() -> None:
            if not block:
                return
            ops = []
            for key in sorted(block):
                box_ops = block[key]
                if len(threads[key]) > 1 and not all(o["op"] == "fork" for o in box_ops):
                    warnings.append(f"{key} was driven by {sorted(threads[key])} in one parallel block")
                i = 0
                while i < len(box_ops):  # sort each run of consecutive fork requests by child
                    j = i
                    while j < len(box_ops) and box_ops[j]["op"] == "fork":
                        j += 1
                    box_ops[i:j] = sorted(box_ops[i:j], key=lambda o: o.get("child", ""))
                    i = max(j, i + 1)
                ops += box_ops
            items.append({"parallel": ops})
            block.clear()
            threads.clear()

        for ev in sorted(events, key=lambda e: e["seq"]):
            key = self.key(ev)
            op = {"box": key, **self.op(ev)}
            if ev["main"]:
                flush()
                items.append(op)
            else:
                block.setdefault(key, []).append(op)
                threads.setdefault(key, set()).add(self.thread(ev["thread"]))
        flush()
        return items, warnings


def normalise(rec: Recorder, world: fakes.FakeArchil, job_id: str, outcome: dict, scenario: str) -> tuple[dict, list]:
    """The comparable record of one run, and the canonicalisation warnings (which must be empty)."""
    n = Normaliser(world, job_id)
    timeline, warnings = n.timeline(rec.events)
    tools: dict[str, list] = {}
    for session, name, args in rec.tools:
        tools.setdefault(session, []).append({"tool": name, "args": n.value(args)})
    result = n.value({k: v for k, v in outcome.items() if k != "merge_graph"})
    graph = outcome.get("merge_graph")
    result["merge_graph"] = n.blob(graph, log=True) if isinstance(graph, str) else n.value(graph)
    record = {
        "scenario": scenario,
        "baseline": BASELINE,
        "result": result,
        "violations": n.value(list(world.violations)),
        "harness_errors": n.value(list(world.harness_errors)),
        "timeline": timeline,
        "bridge_tools": {k: tools[k] for k in sorted(tools)},
    }
    record["blobs"] = {k: n.blobs[k] for k in sorted(n.blobs)}
    return record, warnings


# ------------------------------------------------------------------------------------------- rendering, goldens
def _line(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def render(record: dict) -> str:
    """The golden file format: JSON with one op, tool call or blob line per text line (stable and diff-friendly)."""

    def items(values: list, indent: str, item: Callable[[object, str], str]) -> str:
        if not values:
            return "[]"
        return "[\n" + ",\n".join(indent + " " + item(v, indent + " ") for v in values) + "\n" + indent + "]"

    def timeline_item(v, indent: str) -> str:
        if isinstance(v, dict) and set(v) == {"parallel"}:
            return '{"parallel": ' + items(v["parallel"], indent, lambda op, _: _line(op)) + "}"
        return _line(v)

    def mapping(values: dict, item: Callable[[object, str], str]) -> str:
        if not values:
            return "{}"
        return "{\n" + ",\n".join(f"  {_line(k)}: {item(v, '  ')}" for k, v in values.items()) + "\n }"

    sections = [
        ("scenario", _line(record["scenario"])),
        ("baseline", _line(record["baseline"])),
        ("rerecorded", items(record.get("rerecorded", []), " ", lambda v, _: _line(v))),
        ("result", mapping(dict(sorted(record["result"].items())), lambda v, _: _line(v))),
        ("violations", items(record["violations"], " ", lambda v, _: _line(v))),
        ("harness_errors", items(record["harness_errors"], " ", lambda v, _: _line(v))),
        ("timeline", items(record["timeline"], " ", timeline_item)),
        ("bridge_tools", mapping(record["bridge_tools"], lambda v, ind: items(v, ind, lambda t, _: _line(t)))),
        ("blobs", mapping(record["blobs"], lambda v, ind: items(v.split("\n"), ind, lambda t, _: _line(t)))),
    ]
    return "{\n" + ",\n".join(f" {_line(name)}: {body}" for name, body in sections) + "\n}\n"


def load_golden(path: Path) -> dict:
    record = json.loads(path.read_text(encoding="utf-8"))
    record["blobs"] = {k: "\n".join(lines) for k, lines in record["blobs"].items()}
    record.setdefault("rerecorded", [])
    return record


def _per_box(record: dict) -> list[str]:
    """The timeline regrouped per sandbox, each line prefixed with it: the most readable view of what changed where."""
    boxes: dict[str, list] = {}
    for item in record["timeline"]:
        for op in item["parallel"] if set(item) == {"parallel"} else [item]:
            boxes.setdefault(op["box"], []).append(_line({k: v for k, v in op.items() if k != "box"}))
    return [f"[{key}] {op}" for key in sorted(boxes) for op in boxes[key]]


def _unified(a: list[str], b: list[str], title: str, limit: int | None = 8000) -> str:
    text = "\n".join(difflib.unified_diff(a, b, "golden", "now", n=2, lineterm=""))
    if limit is not None and len(text) > limit:
        text = text[:limit] + f"\n... ({len(text) - limit} more characters)"
    return f"--- {title} ---\n{text}\n" if text else ""


def _changed_blobs(golden: dict, now: dict, limit: int | None = 3000) -> str:
    """Line diffs of the long strings (commands, outputs, file contents) that took each other's place."""
    a = render(golden).split('\n "blobs"')[0].splitlines()
    b = render(now).split('\n "blobs"')[0].splitlines()
    pairs: list[tuple[str | None, str | None]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        old = [k for line in a[i1:i2] for k in _BLOB.findall(line)]
        new = [k for line in b[j1:j2] for k in _BLOB.findall(line)]
        for k_old, k_new in zip(old, new):
            if k_old != k_new:
                pairs.append((k_old, k_new))
        pairs += [(None, k) for k in new[len(old):] if k not in golden["blobs"]]
    out, seen = [], set()
    for k_old, k_new in pairs:
        if (k_old, k_new) in seen:
            continue
        seen.add((k_old, k_new))
        old = golden["blobs"].get(k_old, "").split("\n") if k_old else []
        new = now["blobs"].get(k_new, "").split("\n")
        out.append(_unified(old, new, f"blob {k_old or '(new)'} -> {k_new}", limit=limit))
    return "".join(out)


def explain(golden: dict, now: dict, path: Path, *, whole: bool = False) -> str:
    """Why the record differs from the golden; ``whole`` (record mode's .diff) leaves no diff cut short."""
    root = GOLDEN_DIR.parents[2]  # the repository
    shown = path.relative_to(root) if path.is_relative_to(root) else path
    since = "; ".join(golden.get("rerecorded") or []) or "none"
    return (
        f"The default run's sandbox operations differ from the golden {shown.as_posix()} (baseline "
        f"{golden.get('baseline', BASELINE)}; re-recorded since for: {since}).\n"
        "A default `elves run` (no new options) must drive Archil exactly as its golden records: put the new "
        "behaviour behind the option that needs it. Only a deliberate fix of a proven default-path bug may change "
        "these operations; then "
        "re-record with ELVES_RECORD_GOLDEN and ELVES_RECORD_GOLDEN_REASON naming the fix (see this module's "
        "docstring).\n\n"
        + _unified(_per_box(golden), _per_box(now), "ops per sandbox (- golden, + now)", None if whole else 8000)
        + _unified(render(golden).splitlines(), render(now).splitlines(), "the whole record, in run order",
                   None if whole else 8000)
        + _changed_blobs(golden, now, None if whole else 3000)
    )


def _baseline_tree() -> bool:
    import elves

    root = Path(elves.__file__).parent
    return not any((root / f"{name}.py").exists() for name in WAVE4_MODULES)


def test_the_normaliser_records_every_mount_field_and_argument_object():
    """A workshop mount that turns read-only (or changes any other SandboxMountSpec field) changes the record, and so
    does any other dataclass argument: no dataclass an SDK call is given collapses to its bare type name."""
    import archil

    n = Normaliser(fakes.FakeArchil(), "job")
    disk = SimpleNamespace(id="disk-e2e")
    writable = n.value(archil.SandboxMountSpec(disk=disk, path="/mnt/workshop"))
    read_only = n.value(archil.SandboxMountSpec(disk=disk, path="/mnt/workshop", read_only=True))
    assert writable == {"mount": {"disk": "disk-e2e", "path": "/mnt/workshop", "subdirectory": None,
                                  "read_only": False, "conditional": False, "queue_ms": None}}
    assert read_only["mount"]["read_only"] is True and read_only != writable

    @dataclasses.dataclass
    class Limits:
        cpus: int
        mem_mib: int

    assert n.value(Limits(2, 4096)) == {"Limits": {"cpus": 2, "mem_mib": 4096}}


# -------------------------------------------------------------------------------------------------- scenarios
class _ShortWaitAfterPush(WishListScenario):
    """The crash scenario's brains. An elf's chat wait after it pushed its own work is for a teammate that crashed or
    already finished, so it always times out: it is 1 s (the bridge rounds down to whole seconds) instead of the long
    wait every other chat wait keeps (those end as soon as the awaited message lands)."""

    def elf(self, s):
        ok = s.ok

        def ok_with_short_waits(name, **args):
            pushed = any(t == "bash" and "git push" in str(a.get("command", "")) for t, a, _ in s.transcript)
            if name == "chat_read" and args.get("wait_seconds") and pushed:
                args["wait_seconds"] = 1
            return ok(name, **args)

        s.ok = ok_with_short_waits
        return super().elf(s)


def _harness(mp: pytest.MonkeyPatch, **kwargs) -> tuple[Recorder, E2EHarness]:
    refused = _block_real_network(mp)
    rec = Recorder().install(mp)  # before the harness, which binds urllib.request.urlopen to FakeArchil.urlopen
    rec.refused_network = refused
    if "scenario" not in kwargs:
        kwargs.setdefault("chat_wait_seconds", CHAT_WAIT_SECONDS)
    return rec, E2EHarness(mp, **kwargs)


def _direct(scenario: Callable[[], WishListScenario] | None = None, **harness_kwargs):
    """``run_job`` as ``E2EHarness.run()`` calls it (what `elves run` calls), with the harness's default options."""

    def go(mp: pytest.MonkeyPatch, tmp_path: Path):
        rec, h = _harness(mp, **harness_kwargs, **({"scenario": scenario()} if scenario else {}))
        result = h.run()
        return rec, h, {k: getattr(result, k) for k in RESULT_FIELDS}

    return go


def _keep_awake_without_the_os(mp: pytest.MonkeyPatch) -> list | None:
    """Keep-awake stays on, as `elves run` defaults to, but never touches the OS: the real context manager runs its
    Windows branch on every platform with a stand-in for SetThreadExecutionState (no systemd-inhibit or caffeinate
    process). Returns the ``enabled`` value of each use; None in a tree without keep-awake (c3607a2)."""
    try:
        import elves.keep_awake as module
    except ImportError:
        return None
    real, uses = module.keep_awake, []

    def keep_awake(*args, **kwargs):
        uses.append(kwargs.get("enabled", True))
        return real(*args, **{**kwargs, "platform": "win32", "set_execution_state": lambda flags: 0x80000000})

    mp.setattr(module, "keep_awake", keep_awake)
    return uses


def _cli(mp: pytest.MonkeyPatch, tmp_path: Path):
    """`elves run "<task>"`: every option at its default; the settings come from a fake .env in tmp_path."""
    from typer.testing import CliRunner

    import elves.orchestrator
    import elves.preflight
    from elves.cli import app

    rec, h = _harness(mp)
    mp.setattr(elves.orchestrator, "create_client", lambda settings: h.world)
    mp.setattr(elves.orchestrator, "open_workshop_disk", lambda settings: h.world.disk)
    mp.setattr(elves.preflight, "bridge_command", lambda: "elves")
    keep_awake_uses = _keep_awake_without_the_os(mp)
    (tmp_path / ".env").write_text("ARCHIL_API_KEY=key-e2e-cli-00000000\nELVES_DISK_ID=disk-e2e\n", encoding="utf-8")
    mp.chdir(tmp_path)
    out = CliRunner().invoke(app, ["run", h.TASK], catch_exceptions=False)
    assert out.exit_code == 0, out.output
    assert keep_awake_uses in (None, [True]), f"keep-awake was not used as patched, on by default: {keep_awake_uses}"
    jobs = sorted({key.split("/")[1] for key in h.world.disk.store if key.startswith("jobs/")})
    assert len(jobs) == 1, jobs
    h.job_id = jobs[0]
    summary = h.summary()  # the CLI prints the RunResult; summary.json carries the same fields
    return rec, h, {k: summary.get(k) for k in RESULT_FIELDS}


SCENARIOS = {
    "direct": _direct(),
    "cli": _cli,
    "create": _direct(fork=False),
    "clean": _direct(qa_bug=False, conflict=False),
    "replan": _direct(plan_rejections=1),
    "retry": _direct(lambda: _ShortWaitAfterPush(faults={("elf-2", 1): "crash"}, chat_wait_seconds=CHAT_WAIT_SECONDS)),
}


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_default_run_drives_the_sandboxes_exactly_as_its_golden(scenario, monkeypatch, tmp_path):
    if RECORD_DIR and os.environ.get("CI"):
        pytest.fail("ELVES_RECORD_GOLDEN is set in CI: goldens are only ever re-recorded by hand")
    if RECORD_DIR and not _baseline_tree() and not RECORD_REASON:
        pytest.fail(f"ELVES_RECORD_GOLDEN is set in a tree with wave-4 modules: re-record only for a default-path bug "
                    f"fix, named in ELVES_RECORD_GOLDEN_REASON (the goldens are the {BASELINE} recording plus the fixes "
                    "their rerecorded lists name)")
    rec, h, outcome = SCENARIOS[scenario](monkeypatch, tmp_path)
    assert outcome["status"] == "done", h.explain()
    assert not h.world.violations and not h.world.harness_errors, h.explain()
    net = getattr(h, "net", None)  # E2EHarness's offline httpx; the c3607a2 harness has none (_block_real_network)
    assert net is None or not net.requests, f"a default run made HTTP requests: {[str(r.url) for r in net.requests]}"
    assert not rec.refused_network, f"a default run tried to reach the network: {rec.refused_network}"
    record, uncanonical = normalise(rec, h.world, h.job_id, outcome, scenario)
    assert not uncanonical, f"the thread interleaving cannot be canonicalised: {uncanonical}"
    path = GOLDEN_DIR / f"{scenario}.json"
    golden, unreadable, unreadable_text = None, "", ""
    if path.exists():
        try:
            golden = load_golden(path)
        except ValueError as exc:  # not JSON: a merge left conflict markers in it, say
            if not RECORD_DIR:
                pytest.fail(f"the golden {path.name} is not valid JSON ({exc}): a merge conflict? Re-record it (see "
                            "this module's docstring) and merge its rerecorded list by hand", pytrace=False)
            unreadable_text = path.read_text(encoding="utf-8", errors="replace")  # before a record in place
            unreadable = (f"WARNING: the committed {path.name} is not valid JSON ({exc}), so its rerecorded list is "
                          "lost: merge it back by hand")
    record["rerecorded"] = list(golden["rerecorded"]) if golden else []  # provenance, not run output
    if RECORD_DIR:
        if RECORD_REASON and not _baseline_tree() and RECORD_REASON not in record["rerecorded"]:
            record["rerecorded"].append(RECORD_REASON)
        text = render(record)
        target = Path(RECORD_DIR) / f"{scenario}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        diff = target.with_suffix(".diff")
        if unreadable:  # a skip reason is not shown by default: warn in pytest's summary, and where the review looks
            old = unreadable_text.splitlines()  # read before the record: ELVES_RECORD_GOLDEN may be the golden dir
            diff.write_text(unreadable + "\n\n" + _unified(old, text.splitlines(), f"{path.name} (unreadable) -> now",
                                                           None), encoding="utf-8", newline="\n")
            warnings.warn(f"{scenario}: {unreadable}", UserWarning, stacklevel=1)
        elif golden is not None and render({**golden, "rerecorded": record["rerecorded"]}) == text != render(golden):
            diff.write_text(f"The sandbox operations are unchanged; only the rerecorded list changed: "
                            f"{golden['rerecorded']} -> {record['rerecorded']}\n", encoding="utf-8", newline="\n")
        elif golden is not None and render(golden) != text:  # what the re-record changes, to check before committing
            diff.write_text(explain(golden, record, path, whole=True), encoding="utf-8", newline="\n")
        elif diff.exists():
            diff.unlink()  # from an earlier recording
        pytest.skip(f"recorded {target}" + (f"; {unreadable}" if unreadable else ""))
    text = render(record)
    assert golden is not None, (f"no golden {path}: record a new scenario's golden at HEAD, with a reason, and check its "
                                "operations by hand (see this module's docstring)")
    if render(golden) != text:
        pytest.fail(explain(golden, record, path), pytrace=False)
