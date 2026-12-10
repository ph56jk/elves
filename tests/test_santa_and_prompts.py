import json
from types import SimpleNamespace

import pytest

from elves.mock_elf import build_mock_plan
from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.santa import (
    PLAN_JSON_SCHEMA,
    PlanningError,
    _norm_path,
    extract_structured_json,
    heal_with_santa,
    plan_with_santa,
    render_prompt,
    run_claude_json,
    validate_plan,
)

CONTRACT = "# Contract\n" + "GET /api/groups returns {groups: []}. " * 4


def plan(owns_a=("package.json", "server.js"), owns_b=("public/index.html",), contract=CONTRACT, agents=("elf-1", "elf-2")):
    return WorkshopPlan(
        summary="s",
        contract=contract,
        tasks=[
            TaskSpec(id="api", agent=agents[0], title="api", instructions="i", owns=list(owns_a), provides="the API"),
            TaskSpec(id="ui", agent=agents[1], title="ui", instructions="i", owns=list(owns_b), depends_on=["api"]),
        ],
        integration=IntegrationConfig(),
    )


def multi_wave_plan() -> WorkshopPlan:
    p = plan()
    p.tasks.extend(
        [
            TaskSpec(
                id="api-polish",
                agent="elf-1",
                title="api polish",
                instructions="polish the API after the first implementation",
                owns=["src/polish.js", "tests/polish.test.js"],
                depends_on=["api"],
            ),
            TaskSpec(
                id="docs",
                agent="elf-2",
                title="docs",
                instructions="write usage documentation",
                owns=["docs/usage.md"],
                depends_on=["ui"],
            ),
        ]
    )
    return p


# ------------------------------------------------------------------ extract_structured_json
def test_extract_from_structured_output_field():
    raw = json.dumps({"type": "result", "is_error": False, "result": "ok", "structured_output": {"tasks": [], "x": 1}})
    assert extract_structured_json(raw) == {"tasks": [], "x": 1}


def test_extract_from_result_string_dict_and_fenced_block():
    data = {"summary": "s", "tasks": []}
    assert extract_structured_json(json.dumps({"result": json.dumps(data)})) == data
    assert extract_structured_json(json.dumps({"result": data})) == data
    fenced = "Here is the plan:\n```json\n" + json.dumps(data) + "\n```\nDone."
    assert extract_structured_json(json.dumps({"result": fenced})) == data
    assert extract_structured_json(json.dumps(data)) == data


def test_extract_errors():
    with pytest.raises(PlanningError, match="boom"):
        extract_structured_json(json.dumps({"is_error": True, "result": "boom"}))
    with pytest.raises(PlanningError):
        extract_structured_json("not json at all")
    with pytest.raises(PlanningError):
        extract_structured_json(json.dumps({"result": "no object here"}))
    with pytest.raises(PlanningError):
        extract_structured_json(json.dumps([1, 2]))


def test_extract_raw_decodes_the_envelope_when_surrounding_log_noise_has_braces():
    data = {"summary": "s", "tasks": []}
    envelope = json.dumps({"type": "result", "is_error": False, "result": json.dumps(data)})
    raw = 'warning {"startup": true}\n' + envelope + '\nmetrics {"seconds": 1}'
    assert extract_structured_json(raw) == data


# ------------------------------------------------------------------ validate_plan
def test_valid_plans_pass():
    assert validate_plan(plan(), 2) == []
    for n in (1, 2, 3, 5):
        assert validate_plan(build_mock_plan("x", n), n) == []


def test_valid_multi_wave_plan_passes_fixed_and_auto_validation():
    assert validate_plan(multi_wave_plan(), 2) == []
    assert validate_plan(multi_wave_plan(), "auto") == []


def test_overlap_rules():
    assert any("overlapping" in p for p in validate_plan(plan(owns_a=("server.js",), owns_b=("server.js",)), 2))
    assert any("overlapping" in p for p in validate_plan(plan(owns_a=("public/",), owns_b=("public/app.js",)), 2))
    assert any("overlapping" in p for p in validate_plan(plan(owns_a=("./src",), owns_b=("src/a.js",)), 2))
    assert validate_plan(plan(owns_a=("src",), owns_b=("src2/a.js",)), 2) == []  # prefix of the name is not a parent


def test_norm_path_collapses_duplicate_and_dot_segments_without_hiding_invalid_paths():
    assert _norm_path("src//x") == "src/x"
    assert _norm_path("src/./api/") == "src/api"
    assert _norm_path("./src//api") == "src/api"
    assert _norm_path("src\\\\.\\api") == "src/api"
    assert _norm_path("/etc//x") == "/etc/x"
    assert _norm_path("../x") == "../x"
    assert _norm_path("src/../x") == "src/../x"


def test_other_rules():
    assert any("CONTRACT.md" in p for p in validate_plan(plan(owns_b=("CONTRACT.md",)), 2))
    assert any("invalid path" in p for p in validate_plan(plan(owns_b=(".",)), 2))
    assert any("invalid path" in p for p in validate_plan(plan(owns_b=("../x",)), 2))
    assert any("invalid path" in p for p in validate_plan(plan(owns_b=("/etc/x",)), 2))
    assert any("too short" in p for p in validate_plan(plan(contract="tiny"), 2))
    assert any("exactly" in p for p in validate_plan(plan(), 3))
    assert any("exactly" in p for p in validate_plan(plan(agents=("elf-1", "elf-9")), 2))
    assert any("owns no files" in p for p in validate_plan(plan(owns_b=()), 2))
    bad = plan()
    bad.integration.port = 0
    assert any("port" in p for p in validate_plan(bad, 2))
    dup = plan()
    dup.tasks[1].id = "api"
    assert any("unique" in p for p in validate_plan(dup, 2))


# ------------------------------------------------------------------ plan_with_santa
def envelope(p: WorkshopPlan) -> str:
    return json.dumps({"type": "result", "is_error": False, "structured_output": p.model_dump()})


def test_plan_with_santa_first_try():
    calls = []

    def runner(prompt, schema, model, timeout):
        calls.append((prompt, schema, model))
        return envelope(plan())

    got = plan_with_santa("Build X", "README.md", 2, "opus", runner=runner)
    assert got.tasks[0].agent == "elf-1" and len(calls) == 1
    assert calls[0][2] == "opus" and json.loads(calls[0][1]) == PLAN_JSON_SCHEMA
    assert "Build X" in calls[0][0] and "elf-1, elf-2" in calls[0][0]


def test_plan_with_santa_fixed_prompt_allows_dependency_waves():
    prompts = []

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return envelope(multi_wave_plan())

    got = plan_with_santa("Build X", "", 2, "opus", runner=runner)
    assert len(got.tasks) == 4
    assert "team configuration: 2" in prompts[0]
    assert "exactly N elves" in prompts[0]
    assert "multiple tasks to the same elf" in prompts[0]
    assert "depends_on" in prompts[0]
    assert "sequential waves" in prompts[0]


def test_plan_with_santa_auto_prompt_instructs_santa_to_size_the_team():
    prompts = []

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return envelope(multi_wave_plan())

    got = plan_with_santa("Build X", "", "auto", "opus", runner=runner)
    assert len(got.tasks) == 4
    assert "team configuration: auto" in prompts[0]
    assert "choose an appropriate team size K" in prompts[0]
    assert "2..8" in prompts[0]
    assert "never more than 19" in prompts[0]
    assert "elf-1..elf-K" in prompts[0]
    assert "depends_on" in prompts[0]


def test_plan_with_santa_retries_once_on_dependency_graph_feedback():
    cyclic = multi_wave_plan()
    cyclic.tasks[0].depends_on = ["api-polish"]
    answers = [envelope(cyclic), envelope(multi_wave_plan())]
    prompts = []

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return answers.pop(0)

    got = plan_with_santa("Build X", "", 2, "opus", runner=runner)
    assert len(got.tasks) == 4
    assert len(prompts) == 2
    assert "dependency cycle" in prompts[1]


def test_plan_with_santa_retries_once_with_feedback():
    prompts = []
    answers = [envelope(plan(owns_a=("server.js",), owns_b=("server.js",))), envelope(plan())]

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return answers.pop(0)

    got = plan_with_santa("Build X", "", 2, "opus", runner=runner)
    assert got.tasks[1].owns == ["public/index.html"]
    assert len(prompts) == 2 and "previous plan was rejected" in prompts[1] and "overlapping ownership" in prompts[1]


def test_plan_with_santa_gives_up_after_two_bad_answers():
    count = []

    def runner(prompt, schema, model, timeout):
        count.append(1)
        return "garbage"

    with pytest.raises(PlanningError, match="valid plan"):
        plan_with_santa("Build X", "", 2, "opus", runner=runner)
    assert len(count) == 2


def test_plan_with_santa_handles_schema_violation():
    answers = [json.dumps({"structured_output": {"summary": "only a summary"}}), envelope(plan())]
    got = plan_with_santa("t", "", 2, "opus", runner=lambda *a: answers.pop(0))
    assert len(got.tasks) == 2


# ------------------------------------------------------------------ effort propagation
def test_run_claude_json_appends_effort(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr("elves.santa.subprocess.run", fake_run)
    assert run_claude_json("prompt", "{}", "opus", 12, effort="high") == "{}"
    cmd = calls[0][0]
    assert cmd[-2:] == ["--effort", "high"]
    assert calls[0][1]["timeout"] == 12


def test_run_claude_json_omits_effort_when_not_requested(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr("elves.santa.subprocess.run", fake_run)
    run_claude_json("prompt", "{}", "opus", 12)
    assert "--effort" not in calls[0]


def test_plan_with_santa_passes_effort_only_to_the_default_runner(monkeypatch):
    seen = []

    def fake_default_runner(prompt, schema, model, timeout, *, effort=None):
        seen.append(("default", effort))
        return envelope(plan())

    monkeypatch.setattr("elves.santa.run_claude_json", fake_default_runner)
    got = plan_with_santa("Build X", "", 2, "opus", effort="high")
    assert got.tasks[0].agent == "elf-1"
    assert seen == [("default", "high")]

    custom_seen = []

    def custom_runner(prompt, schema, model, timeout):
        custom_seen.append((prompt, schema, model, timeout))
        return envelope(plan())

    got = plan_with_santa("Build X", "", 2, "opus", runner=custom_runner, effort="high")
    assert got.tasks[0].agent == "elf-1"
    assert len(custom_seen) == 1


def test_heal_with_santa_appends_effort_to_the_brain_command(monkeypatch, tmp_path):
    captured = []

    def fake_run_brain(spec, disk, job_id, cancel_event):
        captured.append((spec, disk, job_id, cancel_event))
        return "brain-result"

    monkeypatch.setattr("elves.santa.run_brain", fake_run_brain)
    disk = object()
    result = heal_with_santa(
        prompt="fix it",
        mcp_config=tmp_path / "mcp.json",
        model="opus",
        job_id="job",
        disk=disk,
        cwd=".",
        effort="max",
    )
    assert result == "brain-result"
    command = captured[0][0].command
    assert command[-2:] == ["--effort", "max"]
    assert command.count("--effort") == 1


# ------------------------------------------------------------------ prompts
def test_santa_plan_prompt_demands_a_concrete_contract():
    text = render_prompt("santa_plan.md", task="T", repo_tree="README.md", elves_count=3, elf_names="elf-1, elf-2, elf-3")
    for needle in ("CONTRACT.md", "CommonJS", "package.json", "overlap", "3", "npm test", "3000", "element ids"):
        assert needle in text, needle
    assert "without any further talking" not in text
    assert "crisp, concise, and concrete" in text
    assert "avoid bloated prose" in text
    assert "depends_on" in text
    assert "acyclic" in text
    assert "self-dependencies" in text
    assert "multiple tasks to the same elf" in text
    assert "2..8" in text
    assert "never more than 19" in text


def test_santa_plan_prompt_asks_for_a_short_contract_and_a_dependency_chain():
    text = render_prompt("santa_plan.md", task="T", repo_tree="R", elves_count=3, elf_names="elf-1, elf-2, elf-3")
    for needle in ("depends_on", "provides", "at most about 50 lines", "Plan fast", '{"error": "message"}',
                   "listen on port 0"):
        assert needle in text, needle
    assert "independent work packages" not in text and "without any further talking" not in text


# ------------------------------------------------------------------ handoffs (depends_on / provides)
def test_handoff_rules_apply_only_when_required():
    flat = plan()
    flat.tasks[1].depends_on = []
    assert validate_plan(flat, 2) == []  # default: dependencies are optional (mock plans, older callers)
    assert any("neither depends on nor provides" in p for p in validate_plan(flat, 2, require_handoff=True))
    assert validate_plan(plan(), 2, require_handoff=True) == []
    assert validate_plan(build_mock_plan("x", 2), 2) == []


def test_handoff_rules_catch_unknown_self_cycle_and_missing_provides():
    p = plan()
    p.tasks[0].provides = ""
    assert any("`provides` must say" in x for x in validate_plan(p, 2, require_handoff=True))
    p.tasks[1].depends_on = ["missing-task"]
    assert any("unknown" in x for x in validate_plan(p, 2))
    p.tasks[1].depends_on = ["ui"]
    assert any("depends on itself" in x for x in validate_plan(p, 2))
    p.tasks[0].depends_on, p.tasks[1].depends_on = ["ui"], ["api"]
    assert any("cycle" in x for x in validate_plan(p, 2))


def test_plan_with_santa_replans_when_elves_are_not_connected():
    flat = plan()
    flat.tasks[1].depends_on = []
    answers = [envelope(flat), envelope(plan())]
    prompts = []

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return answers.pop(0)

    got = plan_with_santa("Build X", "", 2, "opus", runner=runner, require_handoff=True)
    assert got.tasks[1].depends_on == ["api"] and len(prompts) == 2
    assert "neither depends on nor provides" in prompts[1]


def test_plan_with_santa_reports_every_attempt():
    flat = plan()
    flat.tasks[1].depends_on = []
    raw_ok = json.dumps({"structured_output": plan().model_dump(), "duration_ms": 61234, "duration_api_ms": 60000,
                         "num_turns": 1, "usage": {"output_tokens": 2345}})
    answers = [envelope(flat), raw_ok]
    stats = []
    plan_with_santa("Build X", "", 2, "opus", runner=lambda *a: answers.pop(0), on_attempt=stats.append, require_handoff=True)
    assert [s["attempt"] for s in stats] == [1, 2]
    assert stats[0]["problems"] and "output_tokens" not in stats[0]
    assert stats[1]["problems"] == [] and stats[1]["output_tokens"] == 2345 and stats[1]["num_turns"] == 1
    assert stats[1]["duration_ms"] == 61234 and isinstance(stats[1]["seconds"], float)


def test_attempt_stats_tolerates_non_json_and_odd_envelopes():
    from elves.santa import attempt_stats

    assert attempt_stats(1, "garbage", 2.04, ["bad"]) == {"attempt": 1, "seconds": 2.0, "problems": ["bad"]}
    odd = attempt_stats(2, json.dumps({"usage": "x", "num_turns": "2"}), 1, [])
    assert "output_tokens" not in odd and "num_turns" not in odd


def test_plan_schema_requires_depends_on_and_provides():
    task_schema = PLAN_JSON_SCHEMA["properties"]["tasks"]["items"]
    assert task_schema["properties"]["provides"] == {"type": "string"}
    assert {"depends_on", "provides"} <= set(task_schema["required"])


def test_elf_prompt_contains_the_protocol():
    text = render_prompt(
        "elf_work.md", agent="elf-2", branch="elf-2", task_title="UI", task_instructions="Build it", job_task="Big goal",
        contract="THE CONTRACT TEXT", owned_files="- public/index.html", peers="elf-1, elf-3", minutes=20,
        team="- elf-1: API. Owns server.js.", upstream="elf-1", downstream="elf-3", provides="public/ page",
    )
    for needle in ("elf-2", "UI", "Build it", "Big goal", "THE CONTRACT TEXT", "- public/index.html", "elf-1, elf-3",
                   "chat_say", "chat_read", "@mention", "board_update", "git push origin elf-2", "ONLY these files",
                   "node_modules", "0.5 to 1 second", "20 minutes", "bash"):
        assert needle in text, needle
    assert '{"items": [...]}' in text  # the escaped example braces render correctly
    assert "@elf-2 lib/store.js pushed, createStore() ready" in text
    assert "before you rely on or integrate" in text
    assert "again before you finish" in text
    assert "ambiguous or underspecified" in text
    assert "NEVER invent fake filler messages" in text
    assert "real handoffs, confirmations, or questions" in text


def test_integrate_prompt():
    text = render_prompt(
        "santa_integrate.md", round_num=1, max_rounds=2, failure_kind="tests failed", details="not ok 3", contract="C",
        install_cmd="npm install", test_cmd="npm test", ownership="- elf-1: server.js",
    )
    for needle in ("round 1 of 2", "tests failed", "not ok 3", "npm install", "npm test", "conflict", "chat_say",
                   "- elf-1: server.js", "@mention only the"):
        assert needle in text, needle


def test_elf_prompt_has_the_handoff_protocol_and_chat_rules():
    text = render_prompt(
        "elf_work.md", agent="elf-2", branch="elf-2", task_title="API", task_instructions="I", job_task="G",
        contract="C", owned_files="- server.js", peers="elf-1, elf-3", minutes=20, team="T", upstream="elf-1",
        downstream="elf-3", provides="routes",
    )
    for needle in ("Upstream (you run their code): elf-1", "Downstream (they run your code): elf-3",
                   "You hand over: routes", "chat_read(wait_seconds=60, mentions_only=true)", "attach_commit=true",
                   "git merge -q --no-edit origin/<upstream>", "Never claim that a teammate",
                   "No \"starting\" notes", "4 empty waits"):
        assert needle in text, needle
    assert "a short note when you start" not in text  # the old unconditional, mention-less chatter


def test_team_lines_describe_handoffs_for_the_elf_prompt():
    from elves.orchestrator import _ownership_lines, _team_lines

    p = plan()
    lines = _team_lines(p, "elf-2").splitlines()
    assert lines[0] == "- elf-1: api. Owns package.json, server.js. Hands over: the API."
    assert lines[1] == "- elf-2 (you): ui. Owns public/index.html. Runs code from: elf-1."
    assert _ownership_lines(p).splitlines()[-1] == "- santa: CONTRACT.md"
