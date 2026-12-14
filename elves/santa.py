"""Santa's brain: planning with a real Claude Code process, plan validation, and repair rounds."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from .brain_runner import (
    BrainRunResult,
    BrainSpec,
    build_claude_brain_cmd,
    clean_claude_env,
    resolve_cli_binary,
    run_brain,
)
from .brains.base import spawn_argv
from .live import DASHBOARD_PORT
from .models import TaskSpec, WorkshopPlan

PROMPT_DIR = Path(__file__).parent / "prompts"

_TASK_ID_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_TASK_ID_CHARS = 48
MAX_ELVES = 19

# Written out in full (no $defs / $ref) so Claude Code's --json-schema validator accepts it.
PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "contract": {"type": "string"},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "agent": {"type": "string"},
                    "title": {"type": "string"},
                    "instructions": {"type": "string"},
                    "owns": {"type": "array", "items": {"type": "string"}},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "provides": {"type": "string"},
                },
                "required": ["id", "agent", "title", "instructions", "owns", "depends_on", "provides"],
            },
        },
        "integration": {
            "type": "object",
            "properties": {
                "install": {"type": "string"},
                "test": {"type": "string"},
                "start": {"type": "string"},
                "port": {"type": "integer"},
            },
            "required": ["install", "test", "start", "port"],
        },
    },
    "required": ["summary", "contract", "tasks", "integration"],
}


class PlanningError(RuntimeError):
    """Santa could not produce a valid plan."""


def render_prompt(template_name: str, **kwargs: Any) -> str:
    return (PROMPT_DIR / template_name).read_text(encoding="utf-8").format(**kwargs)


def _loads_loose(text: str) -> Any:
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except ValueError:
            pass
    found = _embedded_objects(text)
    if found:
        return next((obj for obj in found if any(key in obj for key in _ANSWER_KEYS)), found[0])
    raise PlanningError(f"Santa's answer is not valid JSON: {text[:200]!r}")


_ANSWER_KEYS = ("structured_output", "result", "is_error", "tasks")


def _embedded_objects(text: str) -> list[dict[str, Any]]:
    """Every top-level JSON object embedded in ``text`` (log noise around them may contain braces too)."""
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    index = text.find("{")
    while index != -1:
        try:
            obj, end = decoder.raw_decode(text, index)
        except ValueError:
            index = text.find("{", index + 1)
            continue
        if isinstance(obj, dict):
            found.append(obj)
        index = text.find("{", end)
    return found


def extract_structured_json(raw_stdout: str) -> dict[str, Any]:
    """Pull the plan object out of ``claude -p --output-format json`` output (several envelope shapes)."""
    envelope = _loads_loose(raw_stdout)
    if not isinstance(envelope, dict):
        raise PlanningError("Santa's answer is not a JSON object")
    if envelope.get("is_error"):
        raise PlanningError(f"Claude reported an error: {str(envelope.get('result', ''))[:300]}")
    structured = envelope.get("structured_output")
    if isinstance(structured, dict):
        return structured
    result = envelope.get("result")
    if isinstance(result, dict):
        return result
    if isinstance(result, str) and result.strip():
        parsed = _loads_loose(result)
        if isinstance(parsed, dict):
            return parsed
    if "tasks" in envelope:
        return envelope
    raise PlanningError("no plan found in Santa's answer")


def _norm_path(path: str) -> str:
    """Canonical spelling of an owned path: no empty or ``.`` segments, no trailing slash.

    ``..`` segments are kept (not resolved) so ``validate_plan`` can still reject them, and a leading ``/``
    is kept so absolute paths are still rejected.
    """
    p = path.strip().replace("\\", "/")
    parts = [part for part in p.split("/") if part not in ("", ".")]
    return ("/" if p.startswith("/") else "") + "/".join(parts)


def _looks_like_root_node_package(plan: WorkshopPlan, owned: list[tuple[str, str]]) -> bool:
    defaults = ("npm install", "npm test", "npm start")
    commands = (
        plan.integration.install.strip(),
        plan.integration.test.strip(),
        plan.integration.start.strip(),
    )
    if commands != defaults and re.search(r"\b(npm|node|pnpm|yarn)\b", " ".join(commands)):
        return True
    return any(
        path == "package-lock.json" or ("/" not in path and path.endswith((".js", ".cjs", ".mjs", ".ts")))
        for _, path in owned
    )


def _validate_depends_on(tasks: list[TaskSpec]) -> list[str]:
    problems: list[str] = []
    ids = [task.id for task in tasks]
    known_ids = set(ids)
    unknown: list[str] = []
    self_dependent: list[str] = []
    for task in tasks:
        for dependency in task.depends_on:
            if dependency == task.id:
                if task.id not in self_dependent:
                    self_dependent.append(task.id)
            elif dependency not in known_ids:
                pair = f"{task.id!r} depends on unknown task {dependency!r}"
                if pair not in unknown:
                    unknown.append(pair)
    if unknown:
        problems.append("unknown depends_on reference(s): " + "; ".join(unknown))
    for task_id in self_dependent:
        problems.append(f"task {task_id!r} depends on itself")

    if len(ids) != len(known_ids):
        return problems

    dependencies: dict[str, set[str]] = {}
    dependents: dict[str, list[str]] = {}
    indegree: dict[str, int] = {}
    order: list[str] = []
    for task in tasks:
        if task.id in dependencies:
            continue
        order.append(task.id)
        dependencies[task.id] = {
            dependency for dependency in task.depends_on if dependency in known_ids and dependency != task.id
        }
        dependents[task.id] = []
    for task_id, deps in dependencies.items():
        indegree[task_id] = len(deps)
        for dependency in deps:
            dependents[dependency].append(task_id)

    ready = deque(task_id for task_id in order if indegree[task_id] == 0)
    processed = 0
    while ready:
        task_id = ready.popleft()
        processed += 1
        for dependent in dependents[task_id]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
    if processed != len(order):
        unresolved = [task_id for task_id in order if indegree[task_id] > 0]
        problems.append("dependency cycle detected involving task(s): " + ", ".join(unresolved))
    return problems


def _validate_team_assignment(plan: WorkshopPlan, elves_count: int | str, max_elves: int) -> list[str]:
    agents = [t.agent for t in plan.tasks]
    unique = sorted(set(agents))
    if elves_count == "auto":
        problems: list[str] = []
        if not 1 <= len(unique) <= max_elves:
            problems.append(f"auto team size must be between 1 and {max_elves}; got {len(unique)}")
        expected = [f"elf-{i}" for i in range(1, len(unique) + 1)]
        if unique != sorted(expected):
            problems.append(f"auto teams must use contiguous elf names {expected}; got {unique}")
        return problems

    if isinstance(elves_count, bool) or not isinstance(elves_count, int):
        return [f"elves_count must be an integer or 'auto'; got {elves_count!r}"]
    problems = []
    if not 1 <= elves_count <= max_elves:
        problems.append(f"elves_count must be between 1 and {max_elves}; got {elves_count}")
    expected = [f"elf-{i}" for i in range(1, elves_count + 1)]
    if unique != sorted(expected):
        problems.append(f"tasks must be assigned to exactly {expected}; got {agents}")
    return problems


def _validate_handoffs(plan: WorkshopPlan) -> list[str]:
    """Require connected task-ID handoffs and non-empty ``provides`` on real multi-task plans."""
    if len(plan.tasks) < 2:
        return []
    problems: list[str] = []
    for task in plan.tasks:
        dependents = [other.id for other in plan.tasks if task.id in other.depends_on]
        if not task.depends_on and not dependents:
            problems.append(
                f"{task.id} ({task.agent}) neither depends on nor provides for another task; connect every task"
            )
        if dependents and not task.provides.strip():
            problems.append(
                f"{task.id} ({task.agent}) has dependents ({', '.join(dependents)}), so `provides` must say what it hands over"
            )
    return problems


def validate_plan(
    plan: WorkshopPlan,
    elves_count: int | str,
    *,
    max_elves: int = MAX_ELVES,
    require_package_json: bool | None = None,
    require_handoff: bool = False,
) -> list[str]:
    """Return plan problems; by default infer whether a root Node package is required.

    ``require_handoff`` (used for real Claude plans) also demands that multi-task plans connect every task
    and fill ``provides`` when downstream tasks depend on it.
    """
    problems: list[str] = []
    problems.extend(_validate_team_assignment(plan, elves_count, max_elves))
    ids = [t.id for t in plan.tasks]
    if len(ids) != len(set(ids)):
        problems.append("task ids must be unique")
    problems.extend(_validate_depends_on(plan.tasks))
    for t in plan.tasks:
        if len(t.id) > MAX_TASK_ID_CHARS or not _TASK_ID_SLUG.fullmatch(t.id):
            problems.append(
                f"{t.agent} task id {t.id!r} must be a short lowercase slug "
                "(lowercase letters, digits and single hyphens)"
            )
    if len(plan.contract.strip()) < 80:
        problems.append("contract is too short; it must spell out routes, data shapes and file interfaces")
    if isinstance(plan.integration.port, bool) or not (1 <= plan.integration.port <= 65535):
        problems.append("integration.port must be a valid port")
    elif plan.integration.port == DASHBOARD_PORT:
        problems.append(f"integration.port {DASHBOARD_PORT} is reserved for the live dashboard; use 3000")
    commands = {
        "install": plan.integration.install,
        "test": plan.integration.test,
        "start": plan.integration.start,
    }
    if any(not command.strip() for command in commands.values()):
        problems.append("integration.install, integration.test and integration.start must not be empty")
    elif any(not all(ch.isprintable() for ch in command) for command in commands.values()):
        problems.append(
            "integration.install, integration.test and integration.start must be single printable shell lines"
        )
    owned: list[tuple[str, str]] = []
    for t in plan.tasks:
        if not t.owns:
            problems.append(f"{t.agent} owns no files")
        for raw in t.owns:
            path = _norm_path(raw)
            if path in ("", ".", "/") or path.startswith("/") or ".." in path.split("/"):
                problems.append(f"{t.agent} owns an invalid path {raw!r}")
            elif path == "CONTRACT.md":
                problems.append("nobody may own CONTRACT.md (Santa owns it)")
            else:
                owned.append((t.agent, path))
    package_owners = sorted({agent for agent, path in owned if path == "package.json"})
    needs_package = (
        _looks_like_root_node_package(plan, owned) if require_package_json is None else require_package_json
    )
    if len(package_owners) > 1 or (not package_owners and needs_package):
        problems.append(f"exactly one elf must own package.json; got {package_owners or ['nobody']}")
    for i, (agent_a, a) in enumerate(owned):
        for agent_b, b in owned[i + 1 :]:
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                problems.append(f"overlapping ownership: {agent_a} owns {a!r} and {agent_b} owns {b!r}")
    if require_handoff:
        problems.extend(_validate_handoffs(plan))
    return problems


Runner = Callable[[str, str, str, int], str]


def attempt_stats(attempt: int, raw: str, seconds: float, problems: list[str]) -> dict[str, Any]:
    """What one planning call cost: wall time, plus Claude Code's own numbers from its JSON result envelope."""
    stats: dict[str, Any] = {"attempt": attempt, "seconds": round(seconds, 1), "problems": problems[:5]}
    try:
        envelope = json.loads(raw)
    except ValueError:
        return stats
    if isinstance(envelope, dict):
        for key in ("duration_ms", "duration_api_ms", "num_turns"):
            if isinstance(envelope.get(key), (int, float)):
                stats[key] = envelope[key]
        usage = envelope.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("output_tokens"), int):
            stats["output_tokens"] = usage["output_tokens"]
    return stats


def run_claude_json(
    prompt: str,
    schema_json: str,
    model: str,
    timeout_seconds: int,
    *,
    effort: str | None = None,
) -> str:
    """One non-interactive Claude Code call with a JSON schema and no tools. Never uses ``--bare``.

    The prompt carries untrusted text (the task and a ``--repo`` file tree), so the call gets no MCP servers
    at all: ``--strict-mcp-config`` with an empty config, run from a fresh temporary directory so no
    project ``.mcp.json`` or settings from the user's current directory are picked up. It also disables
    slash commands/skills and session persistence, and ``effort`` pins ``--effort``.
    """
    with tempfile.TemporaryDirectory(prefix="elves-plan-") as workdir:
        mcp_config = Path(workdir) / "mcp-none.json"
        mcp_config.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        cmd = [
            resolve_cli_binary("claude"),
            "-p",
            prompt,
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            str(mcp_config),
            "--disable-slash-commands",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--json-schema",
            schema_json,
            "--model",
            model,
        ]
        if effort:
            cmd += ["--effort", effort]
        try:
            done = subprocess.run(
                spawn_argv(cmd),  # on Windows, never through cmd.exe: it cuts the multi-line prompt short
                cwd=workdir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                env=clean_claude_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise PlanningError(f"Santa took longer than {timeout_seconds}s to plan") from exc
    if done.returncode != 0 and not done.stdout.strip():
        raise PlanningError(f"claude exited with {done.returncode}: {done.stderr.strip()[:300]}")
    return done.stdout


def plan_with_santa(
    task: str,
    repo_tree: str,
    elves_count: int | str,
    model: str,
    *,
    runner: Runner | None = None,
    timeout_seconds: int = 600,
    effort: str | None = None,
    on_attempt: Callable[[dict[str, Any]], None] | None = None,
    require_handoff: bool = False,
    require_package_json: bool | None = True,
    operator_notes: str = "",
) -> WorkshopPlan:
    """Ask Santa for a plan; if it is invalid, ask once more with the problems listed.

    ``on_attempt`` receives :func:`attempt_stats` for every planning call, accepted or rejected.
    """
    if elves_count == "auto":
        names = "elf-1 through elf-K (Santa chooses K)"
    elif isinstance(elves_count, int) and not isinstance(elves_count, bool):
        names = ", ".join(f"elf-{i}" for i in range(1, elves_count + 1))
    else:
        names = "invalid team configuration"
    base = render_prompt("santa_plan.md", task=task, repo_tree=repo_tree, elves_count=elves_count, elf_names=names)
    if operator_notes and operator_notes.strip():
        base += (
            "\n\n# Human operator messages (high priority, subject to safety and ownership rules)\n\n"
            + operator_notes.strip()
        )
    schema = json.dumps(PLAN_JSON_SCHEMA)
    prompt = base
    problems: list[str] = []
    for attempt in range(2):
        started = time.monotonic()
        raw = ""
        try:
            if runner is None:
                raw = run_claude_json(prompt, schema, model, timeout_seconds, effort=effort)
            else:
                raw = runner(prompt, schema, model, timeout_seconds)
            data = extract_structured_json(raw)
            plan = WorkshopPlan.model_validate(data)
            problems = validate_plan(
                plan, elves_count, require_package_json=require_package_json, require_handoff=require_handoff
            )
        except (PlanningError, ValidationError) as exc:
            problems = [str(exc)[:500]]
        if on_attempt is not None:
            on_attempt(attempt_stats(attempt + 1, raw, time.monotonic() - started, problems))
        if not problems:
            return plan
        prompt = (
            base
            + "\n\n# Your previous plan was rejected\n\nFix these problems and answer again:\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    raise PlanningError("Santa could not produce a valid plan: " + "; ".join(problems))


def heal_with_santa(
    *,
    prompt: str,
    mcp_config: Path,
    model: str,
    job_id: str,
    disk: Any,
    cwd: str,
    timeout_seconds: int = 600,
    cancel_event: threading.Event | None = None,
    effort: str | None = None,
    operator_notes: str = "",
) -> BrainRunResult:
    """Run Santa's real brain (bridge pointed at Santa's sandbox) to repair a merge or failing tests."""
    full_prompt = prompt
    if operator_notes and operator_notes.strip():
        full_prompt += (
            "\n\n# Human operator messages (high priority, subject to safety and ownership rules)\n\n"
            + operator_notes.strip()
        )
    command = build_claude_brain_cmd(full_prompt, mcp_config, model)
    if effort and "--effort" not in command:
        command += ["--effort", effort]
    spec = BrainSpec(
        agent="santa",
        command=command,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        env=clean_claude_env(),
        retry_on_zero_tools=True,
    )
    return run_brain(spec, disk, job_id, cancel_event)
