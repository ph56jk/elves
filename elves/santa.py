"""Santa's brain: planning with a real Claude Code process, plan validation, and repair rounds."""

from __future__ import annotations

import json
import re
import subprocess
import threading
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
                },
                "required": ["id", "agent", "title", "instructions", "owns"],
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


def validate_plan(plan: WorkshopPlan, elves_count: int, *, require_package_json: bool | None = None) -> list[str]:
    """Return plan problems; by default infer whether a root Node package is required."""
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
    return problems


Runner = Callable[[str, str, str, int], str]


def run_claude_json(prompt: str, schema_json: str, model: str, timeout_seconds: int) -> str:
    """One non-interactive Claude Code call with a JSON schema and no tools. Never uses ``--bare``."""
    cmd = [
        "claude", "-p", prompt, "--tools", "", "--output-format", "json",
        "--json-schema", schema_json, "--model", model,
    ]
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
) -> WorkshopPlan:
    """Ask Santa for a plan; if it is invalid, ask once more with the problems listed."""
    runner = runner or run_claude_json
    names = ", ".join(f"elf-{i}" for i in range(1, elves_count + 1))
    base = render_prompt("santa_plan.md", task=task, repo_tree=repo_tree, elves_count=elves_count, elf_names=names)
    schema = json.dumps(PLAN_JSON_SCHEMA)
    prompt = base
    problems: list[str] = []
    for attempt in range(2):
        try:
            data = extract_structured_json(runner(prompt, schema, model, timeout_seconds))
            plan = WorkshopPlan.model_validate(data)
            problems = validate_plan(plan, elves_count, require_package_json=True)
        except (PlanningError, ValidationError) as exc:
            problems = [str(exc)[:500]]
        else:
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
) -> BrainRunResult:
    """Run Santa's real brain (bridge pointed at Santa's sandbox) to repair a merge or failing tests."""
    spec = BrainSpec(
        agent="santa",
        command=build_claude_brain_cmd(prompt, mcp_config, model),
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        env=clean_claude_env(),
        retry_on_zero_tools=True,
    )
    return run_brain(spec, disk, job_id, cancel_event)
