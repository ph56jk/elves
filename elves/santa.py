"""Santa's brain: planning with a real Claude Code process, plan validation, and repair rounds."""

from __future__ import annotations

import functools
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from .brain_runner import BrainRunResult, BrainSpec, build_claude_brain_cmd, clean_claude_env, run_brain
from .models import WorkshopPlan

PROMPT_DIR = Path(__file__).parent / "prompts"

_TASK_ID_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_TASK_ID_CHARS = 48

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
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        try:
            return json.loads(text[first : last + 1])
        except ValueError:
            pass
    raise PlanningError(f"Santa's answer is not valid JSON: {text[:200]!r}")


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
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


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


def normalize_depends_on(plan: WorkshopPlan) -> None:
    """Accept task ids as well as elf names in ``depends_on``; store elf names (they are what elves @mention)."""
    by_id = {t.id: t.agent for t in plan.tasks}
    for t in plan.tasks:
        t.depends_on = sorted({by_id.get(d.strip(), d.strip()) for d in t.depends_on if d.strip()})


def _dependency_cycle(plan: WorkshopPlan) -> bool:
    deps = {t.agent: [d for d in t.depends_on if d != t.agent] for t in plan.tasks}
    state: dict[str, int] = {}  # 1 = visiting, 2 = done

    def visit(agent: str) -> bool:
        if state.get(agent) == 1:
            return True
        if state.get(agent) == 2:
            return False
        state[agent] = 1
        if any(visit(d) for d in deps.get(agent, []) if d in deps):
            return True
        state[agent] = 2
        return False

    return any(visit(agent) for agent in deps)


def _dependency_problems(plan: WorkshopPlan, *, require_handoff: bool) -> list[str]:
    problems: list[str] = []
    agents = {t.agent for t in plan.tasks}
    for t in plan.tasks:
        for dep in t.depends_on:
            if dep == t.agent:
                problems.append(f"{t.agent} cannot depend on itself")
            elif dep not in agents:
                problems.append(f"{t.agent} depends_on unknown elf {dep!r}; use elf names such as 'elf-1'")
    if _dependency_cycle(plan):
        problems.append("depends_on must not form a cycle")
    if require_handoff and len(plan.tasks) >= 2:
        for t in plan.tasks:
            dependents = [o.agent for o in plan.tasks if t.agent in o.depends_on]
            if not t.depends_on and not dependents:
                problems.append(f"{t.agent} neither depends on nor provides for another elf; connect every elf")
            if dependents and not t.provides.strip():
                problems.append(
                    f"{t.agent} has dependents ({', '.join(dependents)}), so `provides` must say what it hands over"
                )
    return problems


def validate_plan(
    plan: WorkshopPlan,
    elves_count: int,
    *,
    require_package_json: bool | None = None,
    require_handoff: bool = False,
) -> list[str]:
    """Return plan problems; by default infer whether a root Node package is required.

    ``require_handoff`` (used for real Claude plans) also demands that every elf hands work to, or takes work
    from, another elf through ``depends_on``/``provides``.
    """
    problems: list[str] = []
    expected = [f"elf-{i}" for i in range(1, elves_count + 1)]
    agents = [t.agent for t in plan.tasks]
    if sorted(agents) != sorted(expected):
        problems.append(f"tasks must be assigned to exactly {expected}, one task each; got {agents}")
    ids = [t.id for t in plan.tasks]
    if len(ids) != len(set(ids)):
        problems.append("task ids must be unique")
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
    problems += _dependency_problems(plan, require_handoff=require_handoff)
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
    prompt: str, schema_json: str, model: str, timeout_seconds: int, effort: str | None = None
) -> str:
    """One non-interactive Claude Code call with a JSON schema and no tools. Never uses ``--bare``.

    The call loads none of the laptop user's MCP servers or skills and keeps no session, and ``effort`` pins
    ``--effort`` instead of inheriting whatever the user's own Claude Code settings say.
    """
    cmd = [
        "claude", "-p", prompt, "--tools", "", "--output-format", "json",
        "--json-schema", schema_json, "--model", model,
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--disable-slash-commands", "--no-session-persistence",
    ]
    if effort:
        cmd += ["--effort", effort]
    try:
        done = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_seconds, env=clean_claude_env()
        )
    except subprocess.TimeoutExpired as exc:
        raise PlanningError(f"Santa took longer than {timeout_seconds}s to plan") from exc
    if done.returncode != 0 and not done.stdout.strip():
        raise PlanningError(f"claude exited with {done.returncode}: {done.stderr.strip()[:300]}")
    return done.stdout


def plan_with_santa(
    task: str,
    repo_tree: str,
    elves_count: int,
    model: str,
    *,
    runner: Runner | None = None,
    timeout_seconds: int = 600,
    effort: str | None = None,
    on_attempt: Callable[[dict[str, Any]], None] | None = None,
) -> WorkshopPlan:
    """Ask Santa for a plan; if it is invalid, ask once more with the problems listed.

    ``on_attempt`` receives :func:`attempt_stats` for every planning call, accepted or rejected.
    """
    runner = runner or functools.partial(run_claude_json, effort=effort)
    names = ", ".join(f"elf-{i}" for i in range(1, elves_count + 1))
    base = render_prompt("santa_plan.md", task=task, repo_tree=repo_tree, elves_count=elves_count, elf_names=names)
    schema = json.dumps(PLAN_JSON_SCHEMA)
    prompt = base
    problems: list[str] = []
    for attempt in range(2):
        started = time.monotonic()
        raw = ""
        try:
            raw = runner(prompt, schema, model, timeout_seconds)
            plan = WorkshopPlan.model_validate(extract_structured_json(raw))
            normalize_depends_on(plan)
            problems = validate_plan(plan, elves_count, require_package_json=True, require_handoff=True)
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
) -> BrainRunResult:
    """Run Santa's real brain (bridge pointed at Santa's sandbox) to repair a merge or failing tests."""
    spec = BrainSpec(
        agent="santa",
        command=build_claude_brain_cmd(prompt, mcp_config, model, effort=effort),
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        env=clean_claude_env(),
        retry_on_zero_tools=True,
    )
    return run_brain(spec, disk, job_id, cancel_event)
