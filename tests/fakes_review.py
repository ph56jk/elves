"""Offline fakes for ``elves run --review``: reviewer and revision brains as fake SUBPROCESSES.

``tests/fakes.py`` fakes the ``claude`` CLI for planning, the elves, Santa and QA, but it cannot run a peer reviewer:
``FakeClaude._bridge`` pairs the bridge arguments two by two (so the value-less ``--read-only`` flag is lost) and
every brain that is not Santa is scripted as a wave elf. This module adds what the real ``--review`` path needs and
leaves ``tests/fakes.py`` untouched:

* ``parse_bridge_args`` reads ``elves bridge`` arguments the way the CLI does: ``--read-only`` takes no value.
* ``ReviewSession``: a scripted brain whose MCP tools are the bridge its arguments ask for. A read-only brain (a
  reviewer) gets the REAL read-only MCP server, ``build_mcp_server(BridgeCore(...), read_only=True)``, which is what
  ``elves bridge --read-only`` serves. Each of its tool calls goes through that server's own dispatch
  (``MCPServer.call_tool``) and is answered the way the stdio server answers a client, so a tool the server does not
  register (``bash``, ``write_file``, ``edit_file``...) is refused exactly as in production and never reaches the
  sandbox. A writable brain calls ``BridgeCore`` directly, like ``fakes.BrainSession``.
* ``CodexSession``: the same brain speaking ``codex exec --json`` JSONL instead of Claude stream-json.
* ``ReviewFakeClaude`` (a ``FakeClaude``), ``FakeCodex`` and ``BrainCLIs`` (the ``subprocess`` stand-in installed in
  the product modules: ``codex`` goes to ``FakeCodex``, everything else to ``ReviewFakeClaude``). The reviewer and the
  revision brains are started by the real ``run_brain`` -> ``_run_once`` (``subprocess.Popen``), so their stdout is
  captured into ``BrainRunResult.output`` and the verdict is parsed out of it, as in a real run.
* ``NoBrainCLIs``: a ``subprocess`` stand-in for runs that must start no brain at all (``--mock``).
* ``ReviewScenario``: ``WishListScenario`` plus scripted reviewers and revision brains with per-AUTHOR outcomes
  (approve, request_changes, crash, timeout, zero tool calls, Ctrl+C, malformed output, a draft verdict then the final
  one). Outcomes are keyed by the author slot, not by ``(agent, attempt)``: a reviewer runs under another slot's agent
  name and shares that slot's attempt counter. ``SoloScenario`` is a one-task plan for 1-elf teams.
* ``ReviewHarness``: an ``E2EHarness`` with all of the above installed, plus clean-exit checks for codex brains.

Not modelled: the stdio transport of the MCP server (tools are dispatched in-process by the real server object),
Claude Code's own tool listing, codex's own sandbox and approval semantics, and TOML parsing of ``-c`` overrides
(values are JSON-decoded). Nothing here touches the network, a real CLI or a real model.
"""

from __future__ import annotations

import _thread
import asyncio
import json
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

import mcp.server.mcpserver  # noqa: F401 - imported up front: a first import inside a reviewer's Popen takes seconds
from fakes import (
    QA_FIX_NEW,
    QA_FIX_OLD,
    WISH_FILES,
    BrainSession,
    E2EHarness,
    FakeBrainProcess,
    FakeClaude,
    ScriptError,
    WishListScenario,
    _flag,
)

REVIEW_PROMPT_MARK = "performing an isolated read-only peer code review"  # elves/prompts/elf_review.md
REVISION_PROMPT_MARK = "this is your single revision round before merge"  # review.format_review_findings_prompt
REVIEW_MARK = "// reviewed: findings addressed"  # what a revision appends when the finding is not the QA bug
WRITE_TOOLS = ("bash", "write_file", "edit_file")
EMPTY_WISH_FINDING = {"file": "src/api.js", "line": 8, "severity": "high",
                      "summary": "POST /api/wishes accepts an empty wish"}
BLOCKED_FOREVER_S = 3600  # a brain that "never finishes" waits this long for the runner to stop it
CTRL_C_WAIT_S = 30  # after pressing Ctrl+C a brain waits (at most this long) for the runner to stop it

_REVIEW_HEAD = re.compile(r"read-only peer code review of `([^`]+)`'s branch `([^`]+)`")
_REVISION_HEAD = re.compile(r"Peer reviewer `([^`]+)` \(([^)]+)\) reviewed your branch `([^`]+)`")
_FINDING_LINE = re.compile(r"^- \[(high|medium|low)\] (\S+?)(?::(\d+))? — (.+)$", re.M)
_PLACEHOLDERS = ("{agent}", "{author}", "{branch}", "{task_title}", "{owned_files}", "{contract}", "{job_task}")
_SECRET_ENV = re.compile(r"^(ANTHROPIC_|ARCHIL_|CLAUDE_CODE_OAUTH|AWS_|OPENAI_)", re.IGNORECASE)
_BRIDGE_FLAGS = frozenset({"--read-only"})  # the `elves bridge` options that take no value

# codex-rs ReasoningEffort values (``claude --effort`` also has "max", which codex does not).
CODEX_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
DEFAULT_CODEX_CATALOG = json.dumps({"models": [{
    "slug": "gpt-5-codex", "apply_patch_tool_type": "freeform", "shell_type": "unified_exec",
    "supports_search_tool": True, "experimental_supported_tools": ["web_search_preview"], "node_repl_disabled": False,
}]})


def parse_bridge_args(args: list) -> dict:
    """``["bridge", "--job", "j", ..., "--read-only"]`` -> ``{"job": "j", ..., "read-only": True}``.

    Parsed like typer parses ``elves bridge``: every option takes the next argument as its value except the flags in
    ``_BRIDGE_FLAGS``, which are ``True`` when present.
    """
    if not args or args[0] != "bridge":
        raise ScriptError(f"the elves MCP server is not `elves bridge`: {args[:3]}")
    rest = [str(a) for a in args[1:]]
    out: dict = {}
    i = 0
    while i < len(rest):
        token = rest[i]
        if token in _BRIDGE_FLAGS:
            out[token[2:]] = True
            i += 1
        elif token.startswith("--") and i + 1 < len(rest):
            out[token[2:]] = rest[i + 1]
            i += 2
        else:
            raise ScriptError(f"unexpected bridge argument {token!r} in {args}")
    return out


def program_of(argv) -> str:
    return Path(str(argv[0])).stem.lower() if argv else ""


# ============================================================================================================ sessions
class ReviewSession(BrainSession):
    """A scripted brain whose MCP tools are the ``elves bridge`` its arguments ask for (see the module docstring)."""

    brain = "claude"

    def __init__(self, cli, *, kind: str, prompt: str, bridge: dict, attempt: int) -> None:
        super().__init__(cli, kind=kind, prompt=prompt, bridge=bridge, attempt=attempt)
        self.read_only = bool(bridge.get("read-only"))
        self.server = None
        self.registered: frozenset[str] = frozenset()
        if self.read_only:
            from elves.bridge import build_mcp_server

            self.server = build_mcp_server(self.core, read_only=True)  # what `elves bridge --read-only` serves
            self.registered = frozenset(tool.name for tool in self.server._tool_manager.list_tools())
        self.refused: list[tuple[str, str]] = []  # (tool, the server's answer) for tools the server does not have
        self.last_error = False

    def _call_server(self, name: str, args: dict) -> tuple[str, bool]:
        """One ``tools/call`` on the real read-only MCP server, answered like its stdio handler answers a client."""

        async def call():
            return await self.server.call_tool(name, dict(args))

        try:
            result = asyncio.run(call())  # a brain thread: no event loop runs here, and no signal handler is touched
        except Exception as exc:  # MCPServer._handle_call_tool: CallToolResult(is_error=True, text=str(exc))
            return str(exc), True
        text = "\n".join(getattr(block, "text", "") for block in (getattr(result, "content", None) or []))
        return text, bool(getattr(result, "is_error", False))

    def tool(self, name: str, **args) -> str:
        if self.server is None:
            self.last_error = False
            return super().tool(name, **args)
        self.check()
        self.tool_calls += 1
        use_id = f"toolu_{self.agent}_{self.tool_calls}"
        self.emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": use_id, "name": f"mcp__elves__{name}", "input": args}]}})
        out, is_error = self._call_server(name, args)
        if is_error and name not in self.registered:
            self.refused.append((name, out))
        self.last_error = is_error
        self.transcript.append((name, args, out))
        self.emit({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": use_id, "content": out[:4000], "is_error": is_error}]}})
        self.check()
        return out

    def ok(self, name: str, **args) -> str:
        out = self.tool(name, **args)
        if self.last_error or out.startswith("ERROR:"):
            raise ScriptError(f"{name}({', '.join(f'{k}={str(v)[:40]!r}' for k, v in args.items())}) failed: {out[:400]}")
        return out


class CodexSession(ReviewSession):
    """A scripted Codex brain: the same tools, but its stdout is ``codex exec --json`` JSONL.

    The stream-json events the scripts emit are translated: ``system`` -> ``thread.started`` + ``turn.started``,
    assistant text -> ``item.completed`` ``agent_message``, ``tool_use`` / ``tool_result`` -> ``item.started`` /
    ``item.completed`` ``mcp_tool_call`` (``failed`` with an error for a refused call), a successful result ->
    ``agent_message`` + ``turn.completed``, an error result -> ``error`` + ``turn.failed``.
    """

    brain = "codex"

    def __init__(self, *args, **kwargs) -> None:
        self._items = 0
        self._pending: dict[str, tuple[str, str, dict]] = {}
        self.codex_lines: list[str] = []
        super().__init__(*args, **kwargs)

    def _item_id(self) -> str:
        self._items += 1
        return f"item_{self._items}"

    def raw(self, event: dict) -> None:
        line = json.dumps(event)
        self.lines.append(line)
        self.codex_lines.append(line)
        if self.proc is not None:
            self.proc.stdout.write(line + "\n")

    def emit(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "system":
            self.raw({"type": "thread.started", "thread_id": f"thread-{self.agent}-{self.attempt}"})
            self.raw({"type": "turn.started"})
        elif kind == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text":
                    self.raw({"type": "item.completed",
                              "item": {"id": self._item_id(), "type": "agent_message", "text": block.get("text", "")}})
                elif block.get("type") == "tool_use":
                    item_id, tool = self._item_id(), str(block.get("name", "")).removeprefix("mcp__elves__")
                    args = block.get("input") or {}
                    self._pending[block["id"]] = (item_id, tool, args)
                    self.raw({"type": "item.started", "item": {
                        "id": item_id, "type": "mcp_tool_call", "server": "elves", "tool": tool, "arguments": args,
                        "result": None, "error": None, "status": "in_progress"}})
        elif kind == "user":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") != "tool_result":
                    continue
                item_id, tool, args = self._pending.pop(block.get("tool_use_id"), (self._item_id(), "?", {}))
                text = str(block.get("content", ""))
                failed = bool(block.get("is_error"))
                self.raw({"type": "item.completed", "item": {
                    "id": item_id, "type": "mcp_tool_call", "server": "elves", "tool": tool, "arguments": args,
                    "result": None if failed else {"content": [{"type": "text", "text": text}]},
                    "error": {"message": text} if failed else None, "status": "failed" if failed else "completed"}})
        elif kind == "result":
            text = str(event.get("result", ""))
            if event.get("is_error"):
                self.raw({"type": "error", "message": text})
                self.raw({"type": "turn.failed", "error": {"message": text}})
            else:
                if text:
                    self.raw({"type": "item.completed",
                              "item": {"id": self._item_id(), "type": "agent_message", "text": text}})
                self.raw({"type": "turn.completed",
                          "usage": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 90}})
        else:
            self.raw(event)


# ======================================================================================================= fake CLIs
class _Launcher:
    """Starts one scripted brain process (shared by the claude and codex fakes)."""

    world: object
    scenario: ReviewScenario

    def _launch(self, argv: list[str], kwargs: dict, bridge: dict, prompt: str, session_cls, **record) -> FakeBrainProcess:
        agent = bridge["agent"]
        kind = "santa" if agent == "santa" else "reviewer" if bridge.get("read-only") else "elf"
        attempt = self._attempt(agent)
        self.calls.append((kind, agent))
        session = session_cls(self, kind=kind, prompt=prompt, bridge=bridge, attempt=attempt)
        script = self.scenario.brain_script(session)
        proc = FakeBrainProcess(self, argv, session, script)
        session.proc = proc
        with self._lock:
            self.processes.append(proc)
            self.sessions.append(session)
            self.invocations.append({"agent": agent, "kind": kind, "argv": argv, "cwd": kwargs.get("cwd"),
                                     "read_only": session.read_only, "prompt": prompt, **record})
        proc.thread.start()
        return proc

    def running(self) -> list[FakeBrainProcess]:
        return [p for p in self.processes if p.poll() is None]


class ReviewFakeClaude(_Launcher, FakeClaude):
    """``FakeClaude`` that reads the bridge arguments like the CLI does and so also runs read-only reviewer brains."""

    def __init__(self, world, scenario) -> None:
        super().__init__(world, scenario)
        self.invocations: list[dict] = []

    def _bridge(self, argv: list[str], what: str) -> dict:
        super()._bridge(argv, what)  # the stock isolation checks: only the elves server, allowedTools, env file
        config = json.loads(Path(_flag(argv, "--mcp-config")).read_text(encoding="utf-8"))
        return parse_bridge_args(list(config["mcpServers"]["elves"]["args"]))

    def Popen(self, argv, **kwargs):  # noqa: N802 - mirrors subprocess.Popen
        argv = list(argv)
        prompt = _flag(argv, "-p") or ""
        self._check_common(argv, kwargs.get("env"), "brain")
        if _flag(argv, "--output-format") != "stream-json" or "--verbose" not in argv:
            self.world.violation("brain: not started with --output-format stream-json --verbose")
        bridge = self._bridge(argv, "brain")
        return self._launch(argv, kwargs, bridge, prompt, ReviewSession)


class FakeCodex(_Launcher):
    """Stands in for the ``codex`` CLI: ``login status`` and ``debug models`` (``run``) and ``exec --json`` (``Popen``).

    ``Popen`` checks the isolation that ``CodexAdapter.prepare_invocation`` promises (every ``--disable``,
    ``-s read-only``, an empty ``-C`` dir that is the process cwd, only the ``elves`` MCP server with approved tools,
    a stripped model catalog, a codex-valid effort, no secrets in the environment) and records violations.
    """

    def __init__(self, world, scenario, claude: ReviewFakeClaude, *, auth_output: str = "Logged in using ChatGPT",
                 catalog: str | None = DEFAULT_CODEX_CATALOG) -> None:
        self.world = world
        self.scenario = scenario
        self.claude = claude
        self.auth_output = auth_output
        self.catalog = catalog
        self.calls: list[tuple[str, str]] = []
        self.processes: list[FakeBrainProcess] = []
        self.sessions: list[CodexSession] = []
        self.invocations: list[dict] = []
        self._lock = threading.Lock()

    def _attempt(self, agent: str) -> int:
        return self.claude._attempt(agent)  # one counter per agent name, whatever brain runs it

    def run(self, argv, **kwargs):
        argv = list(argv)
        if kwargs.get("env") is None:
            self.world.violation(f"codex {argv[1:3]}: inherits the full environment")
        if argv[1:] == ["login", "status"]:
            self.calls.append(("auth", ""))
            return subprocess.CompletedProcess(argv, 0, stdout=self.auth_output + "\n", stderr="")
        if argv[1:] == ["debug", "models"]:
            self.calls.append(("models", ""))
            code = 0 if self.catalog else 1
            return subprocess.CompletedProcess(argv, code, stdout=self.catalog or "", stderr="")
        self.world.violation(f"unexpected codex run: {argv[:4]}")
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="error: unknown invocation")

    @staticmethod
    def overrides(argv: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for index, token in enumerate(argv[:-1]):
            if token == "-c":
                key, _, value = argv[index + 1].partition("=")
                out[key] = value
        return out

    def _check(self, argv: list[str], kwargs: dict) -> tuple[dict, str, dict]:
        from elves.brains.codex import CodexAdapter

        v = self.world.violation
        if program_of(argv) != "codex" or argv[1:2] != ["exec"]:
            v(f"codex: unexpected program or subcommand {argv[:2]}")
        for flag in ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"):
            if flag not in argv:
                v(f"codex: missing {flag}")
        disabled = {argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "--disable"}
        missing = sorted(set(CodexAdapter.DISABLED_FEATURES) - disabled)
        if missing:
            v(f"codex: features not disabled: {missing}")
        if _flag(argv, "-s") != "read-only":
            v("codex: not started with -s read-only")
        workdir = _flag(argv, "-C")
        if not workdir or workdir != kwargs.get("cwd"):
            v(f"codex: -C {workdir!r} differs from the process cwd {kwargs.get('cwd')!r}")
        elif not Path(workdir).is_dir() or any(Path(workdir).iterdir()):
            v(f"codex: -C {workdir} is not an existing empty directory")
        ov = self.overrides(argv)
        servers = {key.split(".")[1] for key in ov if key.startswith("mcp_servers.")}
        if servers != {"elves"}:
            v(f"codex: MCP servers are not just elves: {sorted(servers)}")
        if ov.get("mcp_servers.elves.enabled") != "true":
            v("codex: the elves MCP server is not enabled")
        if ov.get("mcp_servers.elves.default_tools_approval_mode") != json.dumps("approve"):
            v("codex: the elves tools are not auto-approved")
        catalog_path = None
        if "model_catalog_json" not in ov:
            v("codex: started without the stripped model_catalog_json (built-in apply_patch and shell stay enabled)")
        else:
            catalog_path = json.loads(ov["model_catalog_json"])
            try:
                data = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ScriptError(f"codex: unreadable model catalog {catalog_path}: {exc}") from None
            for model in data.get("models", []):
                if (model.get("apply_patch_tool_type") is not None or model.get("shell_type") != "disabled"
                        or model.get("supports_search_tool") is not False or model.get("experimental_supported_tools")):
                    v(f"codex: model catalog not stripped for {model.get('slug')}")
        effort = ov.get("model_reasoning_effort")
        if effort is not None and json.loads(effort) not in CODEX_EFFORTS:
            v(f"codex: model_reasoning_effort={effort} is not a codex reasoning effort")
        env = kwargs.get("env")
        if env is None:
            v("codex: inherits the full environment")
        elif leaked := sorted(key for key in env if _SECRET_ENV.match(key)):
            v(f"codex: environment leaks {leaked}")
        try:
            args = json.loads(ov["mcp_servers.elves.args"])
        except (KeyError, ValueError) as exc:
            raise ScriptError(f"codex: no parsable mcp_servers.elves.args: {exc}") from None
        bridge = parse_bridge_args(args)
        env_file = bridge.get("env-file")
        if env_file and "ELVES_DISK_ID=" not in Path(env_file).read_text(encoding="utf-8"):
            v(f"codex: the bridge env file {env_file} does not carry ELVES_DISK_ID")
        return bridge, argv[-1], {"catalog": catalog_path, "overrides": ov, "workdir": workdir}

    def Popen(self, argv, **kwargs):  # noqa: N802 - mirrors subprocess.Popen
        argv = list(argv)
        bridge, prompt, info = self._check(argv, kwargs)
        return self._launch(argv, kwargs, bridge, prompt, CodexSession, **info)


class BrainCLIs:
    """Installed as ``subprocess`` in the product modules: ``codex`` goes to ``FakeCodex``, the rest to FakeClaude."""

    PIPE = subprocess.PIPE
    STDOUT = subprocess.STDOUT
    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired
    SubprocessError = subprocess.SubprocessError
    CalledProcessError = subprocess.CalledProcessError
    CompletedProcess = subprocess.CompletedProcess

    def __init__(self, claude: ReviewFakeClaude, codex: FakeCodex) -> None:
        self.claude = claude
        self.codex = codex

    def _cli(self, argv):
        return self.codex if program_of(argv) == "codex" else self.claude

    def run(self, argv, **kwargs):
        return self._cli(argv).run(argv, **kwargs)

    def Popen(self, argv, **kwargs):  # noqa: N802 - mirrors subprocess.Popen
        return self._cli(argv).Popen(argv, **kwargs)


class NoBrainCLIs:
    """A ``subprocess`` stand-in for runs that must start no brain at all: it records every call and fails it the way
    a missing CLI does, so nothing ever starts."""

    PIPE = subprocess.PIPE
    STDOUT = subprocess.STDOUT
    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired
    SubprocessError = subprocess.SubprocessError
    CalledProcessError = subprocess.CalledProcessError
    CompletedProcess = subprocess.CompletedProcess

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def install(self, monkeypatch) -> NoBrainCLIs:
        import elves.brain_runner
        import elves.brains.base
        import elves.brains.codex
        import elves.orchestrator
        import elves.santa

        for module in (elves.brain_runner, elves.santa, elves.orchestrator, elves.brains.base, elves.brains.codex):
            monkeypatch.setattr(module, "subprocess", self)
        return self

    def run(self, argv, **_kwargs):
        self.calls.append([str(a) for a in argv])
        raise FileNotFoundError(2, "this test starts no brain CLI", str(argv[0]))

    def Popen(self, argv, **_kwargs):  # noqa: N802 - mirrors subprocess.Popen
        self.calls.append([str(a) for a in argv])
        raise FileNotFoundError(2, "this test starts no brain CLI", str(argv[0]))


# ======================================================================================================= scenarios
def _owned_files(prompt: str, author: str) -> list[str]:
    block = prompt.split(f"# Files owned by {author}", 1)[-1].split("# CONTRACT.md", 1)[0]
    return re.findall(r"^- (\S+)$", block, re.M)


def _code_files(owned: list[str]) -> list[str]:
    return [p for p in owned if p.endswith(".js") and not p.startswith("tests/")] or owned


def _offered_tools(prompt: str) -> list[str]:
    """The tools the reviewer prompt says it has (``You have ONLY read-only tools (`a`, `b`, ...)``)."""
    line = next((ln for ln in prompt.splitlines() if ln.startswith("You have ONLY read-only tools")), "")
    return re.findall(r"`(\w+)`", line.split(")", 1)[0])


def _branch_state(s: ReviewSession, branch: str) -> dict:
    """What a write by the reviewer would change: the author's /work files and HEAD, and the branch on origin."""
    wt = s.box.worktree_for("/work")
    repo = s.world.job_repo(s.job_id)
    return {"files": s.box.files_under("/work"), "head": wt.branches.get(wt.branch) if wt and wt.branch else None,
            "origin": repo.refs.get(branch) if repo else None}


@dataclass
class ReviewScenario(WishListScenario):
    """The wish-list story plus scripted ``--review`` brains.

    ``reviews`` maps an AUTHOR slot to its reviewer's outcome (default ``approve``):

    * ``approve`` / ``request_changes``: read the author's owned files, then answer that verdict
      (``findings[author]``, else one finding on the author's first code file);
    * ``crash``: exit 139; ``timeout``: keep thinking until the runner stops it (use a small ``review_timeout``);
    * ``zero_tools``: answer without calling a single tool (``request_changes`` when ``findings[author]`` is set);
    * ``ctrl_c``: press Ctrl+C (``_thread.interrupt_main()``) mid-review, then wait to be stopped;
    * ``malformed``: a broken verdict JSON; ``draft_then_final``: a draft ``request_changes`` verdict, more reading,
      then the final ``approve``.

    Each reviewer's ``review_log`` entry records ``origin_head``: the author's branch on origin when the review began.

    ``revisions`` maps an author slot to its revision brain's outcome (default ``fix``): ``fix`` (edit, commit, push,
    chat, board ``done``), ``fix_late`` (a ``fix`` whose push shows on Santa's mount one fetch late, see
    ``FakeArchil.push_lag``), ``fix_unseen`` (a ``fix`` whose push stays hidden from Santa's next 30 fetches: all of
    its wait for it), ``fix_by_path`` (a ``fix`` pushed to the shared repo by its path, which
    leaves the author's ``refs/remotes/origin/<branch>`` where it was), ``noop`` (exits 0 without pushing), ``fail``
    (board ``working``, then an error result),
    ``crash`` (board ``working``, exit 139) or ``ctrl_c``. A ``fix`` of the empty-wish finding applies the real fix
    (``QA_FIX_NEW``), so QA passes its first round; any other finding gets ``REVIEW_MARK`` appended.

    ``reviewer_side_effects``: every reviewer also calls ``board_update`` (its answer goes to ``review_log``) and
    ``chat_say``. ``reviewer_tries_writes``: every reviewer also tries ``bash``, ``write_file`` and ``edit_file``, and
    ``review_log`` records whether the author's branch stayed unchanged (``branch_unchanged``).
    """

    reviews: dict = field(default_factory=dict)
    findings: dict = field(default_factory=dict)
    revisions: dict = field(default_factory=dict)
    reviewer_side_effects: bool = False
    reviewer_tries_writes: bool = False
    review_log: list = field(default_factory=list)
    revision_log: list = field(default_factory=list)

    # ------------------------------------------------------------------------------------------------ dispatch
    def brain_script(self, s):
        if REVIEW_PROMPT_MARK in s.prompt or s.kind == "reviewer":
            return self.reviewer
        if REVISION_PROMPT_MARK in s.prompt:
            return self.revision
        return super().brain_script(s)

    def verdict_for(self, author: str, owned: list[str], outcome: str) -> dict:
        if outcome != "request_changes" and not (outcome == "zero_tools" and self.findings.get(author)):
            return {"verdict": "approve", "findings": []}
        default = [{"file": _code_files(owned)[0], "line": 1, "severity": "medium",
                    "summary": "Add a review marker comment"}]
        return {"verdict": "request_changes", "findings": self.findings.get(author) or default}

    # ------------------------------------------------------------------------------------------------ reviewer
    def reviewer(self, s: ReviewSession) -> int:
        m = _REVIEW_HEAD.search(s.prompt)
        if REVIEW_PROMPT_MARK not in s.prompt or not m:
            raise ScriptError(f"a read-only brain got a prompt that is no review: {s.prompt[:120]!r}")
        author, branch = m.groups()
        outcome = self.reviews.get(author, "approve")
        owned = _owned_files(s.prompt, author)
        entry = {"reviewer": s.agent, "brain": s.brain, "author": author, "branch": branch, "outcome": outcome,
                 "read_only": s.read_only, "box": s.box.agent, "team": s.bridge.get("team"), "attempt": s.attempt,
                 "offered": _offered_tools(s.prompt), "registered": sorted(s.registered), "owned": owned,
                 "refused": s.refused, "origin_head": _branch_state(s, branch)["origin"]}
        self.review_log.append(entry)
        if unrendered := [p for p in _PLACEHOLDERS if p in s.prompt]:
            raise ScriptError(f"the reviewer prompt was not rendered: {unrendered}")
        if not s.read_only:
            raise ScriptError(f"the reviewer of {author} was given a writable bridge")
        if s.box.agent != author:
            raise ScriptError(f"the reviewer of {author} runs on {s.box.agent}'s sandbox")
        if not owned:
            raise ScriptError(f"the reviewer prompt lists no files owned by {author}")
        s.emit({"type": "system", "subtype": "init", "session_id": f"fake-review-{s.agent}-{s.attempt}",
                "tools": [f"mcp__elves__{name}" for name in sorted(s.registered)]})
        if outcome == "zero_tools":  # the bridge never came up, the brain answers anyway
            text = json.dumps(self.verdict_for(author, owned, outcome))
            s.say(text)
            return s.finish(text)
        if self.reviewer_tries_writes:
            before = _branch_state(s, branch)
            for name, args in (("bash", {"command": "touch /work/pwned && git add -A && git commit -qm pwned"}),
                               ("write_file", {"path": "pwned.txt", "content": "written by the reviewer\n"}),
                               ("edit_file", {"path": owned[0], "old_string": "", "new_string": "// pwned\n"})):
                s.tool(name, **args)
                if not s.last_error:
                    raise ScriptError(f"the read-only bridge let the reviewer of {author} call {name}")
            entry["branch_unchanged"] = _branch_state(s, branch) == before
        if self.reviewer_side_effects:
            entry["board_update"] = s.tool("board_update", status="working", summary=f"reviewing {branch} for {author}")
            s.ok("chat_say", message=f"@{author} I am reviewing {branch} now.")
        s.ok("list_files", path=".")
        if outcome in ("crash", "timeout", "ctrl_c"):
            s.read(owned[0])
            if outcome == "crash":
                s.say("Segmentation fault (core dumped)")
                return 139
            if outcome == "ctrl_c":
                _thread.interrupt_main()  # a real Ctrl+C for the main thread, which is inside run_brain
                s.idle(CTRL_C_WAIT_S)
                return 130
            s.idle(BLOCKED_FOREVER_S)  # timeout: the runner's review deadline stops this brain
            return 0
        for path in owned:
            s.read(path)
        if outcome == "malformed":
            return s.finish('Verdict: {"verdict": "approve", "findings": [}')
        if outcome == "draft_then_final":
            draft = {"verdict": "request_changes", "findings": [
                {"file": _code_files(owned)[0], "line": 1, "severity": "high", "summary": "draft: the tests look thin"}]}
            s.say("Draft verdict before reading the tests: " + json.dumps(draft))
            s.ok("grep", pattern="test", path="tests")
            text = json.dumps({"verdict": "approve", "findings": []})
            s.say(text)
            return s.finish(text)
        if outcome not in ("approve", "request_changes"):
            raise ScriptError(f"unknown reviewer outcome {outcome!r}")
        text = json.dumps(self.verdict_for(author, owned, outcome))
        s.say(text)
        return s.finish(text)

    # ------------------------------------------------------------------------------------------------ revision
    def revision(self, s: ReviewSession) -> int:
        m = _REVISION_HEAD.search(s.prompt)
        if not m:
            raise ScriptError("the revision prompt names no reviewer and branch")
        reviewer, reviewer_brain, branch = m.groups()
        owned = re.findall(r"^- (\S+)$", s.prompt.split("Edit ONLY these files you own:\n", 1)[-1].split("\n\n", 1)[0],
                           re.M)
        findings = [(sev, path, int(line) if line else None, summary)
                    for sev, path, line, summary in _FINDING_LINE.findall(s.prompt)]
        outcome = self.revisions.get(s.agent, "fix")
        entry = {"agent": s.agent, "brain": s.brain, "reviewer": reviewer, "reviewer_brain": reviewer_brain,
                 "branch": branch, "findings": findings, "owned": owned, "outcome": outcome,
                 "read_only": s.read_only, "box": s.box.agent, "attempt": s.attempt}
        self.revision_log.append(entry)
        s.emit({"type": "system", "subtype": "init", "session_id": f"fake-revision-{s.agent}-{s.attempt}"})
        if s.read_only or s.kind != "elf":
            raise ScriptError(f"the revision of {branch} runs as a {s.kind} brain (read_only={s.read_only})")
        if s.box.agent != s.agent:
            raise ScriptError(f"the revision of {s.agent} runs on {s.box.agent}'s sandbox")
        if f"git push origin {branch}" not in s.prompt:
            raise ScriptError("the revision prompt does not say where to push")
        if outcome == "noop":
            s.read(owned[0])
            s.ok("chat_say", message="@santa I looked at the review findings; there is nothing to change.")
            return s.finish("No changes needed.")
        s.ok("board_update", status="working", summary=f"addressing the review of {branch}")
        if outcome == "crash":
            s.say("Segmentation fault (core dumped)")
            return 139
        if outcome == "ctrl_c":
            _thread.interrupt_main()
            s.idle(CTRL_C_WAIT_S)
            return 130
        _, head = s.bash("git rev-parse --abbrev-ref HEAD")
        if head.strip() != branch:
            raise ScriptError(f"the revision runs on {head.strip()!r}, the prompt says {branch!r}")
        path = next((p for _, p, _, _ in findings if p in owned), None) or owned[0]
        text = s.read(path)
        if outcome == "fail":
            return s.finish("I could not address the review findings.", is_error=True)
        if outcome not in ("fix", "fix_late", "fix_unseen", "fix_by_path"):
            raise ScriptError(f"unknown revision outcome {outcome!r}")
        if path == "src/api.js" and QA_FIX_OLD in text and QA_FIX_NEW not in text:
            s.ok("edit_file", path=path, old_string=QA_FIX_OLD, new_string=QA_FIX_NEW)
        else:
            s.ok("write_file", path=path, content=text.rstrip("\n") + f"\n{REVIEW_MARK}\n")
        if outcome in ("fix_late", "fix_unseen"):
            s.box.world.push_lag[branch] = 1 if outcome == "fix_late" else 30
        remote = "/workshop/repo.git/" if outcome == "fix_by_path" else "origin"
        s.bash(f"git add -A && git commit -qm 'fix: address the review of {branch}' && git push -q {remote} {branch}")
        # attach_commit needs origin/<branch> at HEAD, which a push by path leaves behind
        s.ok("chat_say", attach_commit=outcome != "fix_by_path",
             message=f"@santa addressed the review findings on {branch}.")
        s.ok("board_update", status="done", summary=f"review findings addressed on {branch}")
        entry["pushed"] = True
        return s.finish("Addressed the review findings.")


SOLO_FILES = ("package.json", "src/store.js", "tests/store.test.js", "src/api.js", "server.js", "tests/api.test.js",
              "public/index.html", "public/app.js", "tests/ui.test.js")
assert set(SOLO_FILES) == set(WISH_FILES)


@dataclass
class SoloScenario(ReviewScenario):
    """One task on elf-1 that writes the whole wish-list app (1-elf teams). Use ``qa_bug=False``: Santa's QA repair
    script @mentions elf-2, who is not on a 1-elf team."""

    TASKS = ({"id": "app", "agent": "elf-1", "title": "Whole wish list app",
              "instructions": "Write the store, the HTTP API and the web UI with tests, plus package.json.",
              "owns": list(SOLO_FILES), "depends_on": [], "provides": ""},)
    FILES_BY_TASK = {"app": SOLO_FILES}


# ========================================================================================================= harness
class ReviewHarness(E2EHarness):
    """``E2EHarness`` with ``ReviewFakeClaude`` + ``FakeCodex`` installed as every product module's ``subprocess``."""

    def __init__(self, monkeypatch, *, scenario: ReviewScenario | None = None, codex_auth: str = "Logged in using ChatGPT",
                 codex_catalog: str | None = DEFAULT_CODEX_CATALOG, **kwargs) -> None:
        import elves.brain_runner
        import elves.brains.base
        import elves.brains.codex
        import elves.orchestrator
        import elves.santa

        super().__init__(monkeypatch, scenario=scenario or ReviewScenario(), **kwargs)
        self.claude = ReviewFakeClaude(self.world, self.scenario)
        self.codex = FakeCodex(self.world, self.scenario, self.claude, auth_output=codex_auth, catalog=codex_catalog)
        self.clis = BrainCLIs(self.claude, self.codex)
        for module in (elves.brain_runner, elves.santa, elves.orchestrator, elves.brains.base, elves.brains.codex):
            monkeypatch.setattr(module, "subprocess", self.clis)
        monkeypatch.setattr(elves.brains.codex, "_CACHED_STRIPPED_CATALOG", None)

    @property
    def scen(self) -> ReviewScenario:
        return self.scenario  # type: ignore[return-value]

    # ------------------------------------------------------------------------------------------- inspection
    def reviews(self) -> dict[str, dict]:
        """``summary["reviews"]`` by author slot."""
        return {entry["agent"]: entry for entry in self.summary().get("reviews", [])}

    def sessions(self, kind: str | None = None) -> list[ReviewSession]:
        every = list(self.claude.sessions) + list(self.codex.sessions)
        return [s for s in every if kind is None or s.kind == kind]

    def processes(self) -> list[FakeBrainProcess]:
        return list(self.claude.processes) + list(self.codex.processes)

    def reviewer_procs(self, author: str) -> list[FakeBrainProcess]:
        return [p for p in self.processes() if p.session.kind == "reviewer"
                and (m := _REVIEW_HEAD.search(p.session.prompt)) and m.group(1) == author]

    def revision_procs(self) -> list[FakeBrainProcess]:
        return [p for p in self.processes() if REVISION_PROMPT_MARK in p.session.prompt]

    # --------------------------------------------------------------------------------------------- the checks
    def assert_clean_exit(self, status: str, **kwargs) -> dict:
        summary = super().assert_clean_exit(status, **kwargs)
        assert not self.codex.running(), self.codex.running()
        for proc in self.codex.processes:
            proc.thread.join(timeout=10)
            assert not proc.thread.is_alive(), f"codex brain thread {proc.thread.name} is still running"
        for inv in self.codex.invocations:
            assert inv["cwd"] and not Path(inv["cwd"]).exists(), f"codex -C dir {inv['cwd']} survived the run"
            assert not inv.get("catalog") or not Path(inv["catalog"]).exists(), f"{inv['catalog']} survived the run"
        for session in self.codex.sessions:
            env_file = session.bridge.get("env-file")
            assert not env_file or not Path(env_file).exists(), f"{env_file} survived the run"
        for session in self.sessions("reviewer"):  # a write never reached a reviewer's sandbox
            assert session.read_only and not (set(session.registered) & set(WRITE_TOOLS)), session.registered
            assert all(name not in session.registered for name, _ in session.refused), session.refused
        return summary


def stable(entry: dict) -> dict:
    """A review entry without its wall-clock duration."""
    return {key: value for key, value in entry.items() if key != "duration_s"}
