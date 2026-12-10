"""Regression tests for stricter Santa plan validation."""

import json

import pytest

from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.santa import MAX_ELVES, plan_with_santa, validate_plan

CONTRACT = "# Contract\n" + "GET /api/items returns {items: []}. " * 4


def make_plan(
    task_id="api",
    *,
    owns_a=("package.json", "server.js"),
    owns_b=("public/index.html",),
    integration=None,
) -> WorkshopPlan:
    return WorkshopPlan(
        summary="s",
        contract=CONTRACT,
        tasks=[
            TaskSpec(id=task_id, agent="elf-1", title="api", instructions="i", owns=list(owns_a)),
            TaskSpec(id="ui", agent="elf-2", title="ui", instructions="i", owns=list(owns_b)),
        ],
        integration=integration or IntegrationConfig(),
    )


def wave_plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="layered app",
        contract=CONTRACT,
        tasks=[
            TaskSpec(
                id="schema",
                agent="elf-1",
                title="schema",
                instructions="define the data schema",
                owns=["package.json", "src/schema.js"],
            ),
            TaskSpec(
                id="api",
                agent="elf-1",
                title="api",
                instructions="implement the API on top of the schema",
                owns=["src/api.js", "tests/api.test.js"],
                depends_on=["schema"],
            ),
            TaskSpec(
                id="ui",
                agent="elf-2",
                title="ui",
                instructions="implement the UI against the API",
                owns=["public/index.html", "public/app.js"],
                depends_on=["api"],
            ),
            TaskSpec(
                id="docs",
                agent="elf-2",
                title="docs",
                instructions="write usage documentation",
                owns=["docs/usage.md"],
            ),
        ],
        integration=IntegrationConfig(),
    )


def generated_auto_plan(count: int) -> WorkshopPlan:
    tasks = []
    for index in range(1, count + 1):
        owns = [f"src/module-{index}.js", f"tests/module-{index}.test.js"]
        if index == 1:
            owns.insert(0, "package.json")
        tasks.append(
            TaskSpec(
                id=f"task-{index}",
                agent=f"elf-{index}",
                title=f"module {index}",
                instructions="implement the module",
                owns=owns,
            )
        )
    return WorkshopPlan(summary="auto", contract=CONTRACT, tasks=tasks, integration=IntegrationConfig())


@pytest.mark.parametrize("task_id", ["api", "api-v2", "123", "x"])
def test_task_id_accepts_lowercase_slugs(task_id):
    assert validate_plan(make_plan(task_id), 2) == []


@pytest.mark.parametrize(
    "task_id",
    [
        "api'; rm -rf /workshop #",
        'api"; rm -rf /workshop #',
        "api$(touch /workshop/pwned)",
        "api`touch /workshop/pwned`",
        "api\nrm -rf /workshop",
        "api;rm -rf /workshop",
        "API",
        "api_v2",
        "api v2",
        "-api",
        "api-",
        "",
    ],
)
def test_task_id_rejects_shell_metacharacters_and_non_slugs(task_id):
    problems = validate_plan(make_plan(task_id), 2)
    assert any("slug" in problem for problem in problems), problems


def test_max_elves_is_nineteen():
    assert MAX_ELVES == 19


def test_fixed_team_accepts_multiple_tasks_per_elf_connected_by_depends_on():
    layered = wave_plan()
    assert len(layered.tasks) > 2
    assert validate_plan(layered, 2) == []


def test_fixed_team_still_requires_every_expected_elf_exactly_once_in_the_agent_set():
    layered = wave_plan()
    layered.tasks[2].agent = "elf-1"
    layered.tasks[3].agent = "elf-1"
    problems = validate_plan(layered, 2)
    assert any("exactly" in problem for problem in problems), problems


@pytest.mark.parametrize("count", [0, 20])
def test_fixed_team_rejects_sizes_outside_one_to_max_elves(count):
    problems = validate_plan(make_plan(), count)
    assert any("between 1 and 19" in problem for problem in problems), problems


def test_auto_team_accepts_contiguous_elves_and_multi_task_dependency_waves():
    assert validate_plan(wave_plan(), "auto") == []


def test_auto_team_accepts_shuffled_agent_order_and_forward_references():
    shuffled = wave_plan()
    shuffled.tasks.reverse()
    assert validate_plan(shuffled, "auto") == []


def test_auto_team_accepts_the_nineteen_elf_maximum():
    assert validate_plan(generated_auto_plan(19), "auto") == []


def test_auto_team_rejects_more_than_max_elves():
    problems = validate_plan(generated_auto_plan(20), "auto")
    assert any("auto team size" in problem and "19" in problem for problem in problems), problems


def test_auto_team_honors_a_custom_maximum():
    problems = validate_plan(wave_plan(), "auto", max_elves=1)
    assert any("between 1 and 1" in problem for problem in problems), problems
    fixed_problems = validate_plan(make_plan(), 2, max_elves=1)
    assert any("between 1 and 1" in problem for problem in fixed_problems), fixed_problems


def test_auto_team_rejects_empty_and_non_contiguous_names():
    empty = WorkshopPlan(summary="empty", contract=CONTRACT, tasks=[], integration=IntegrationConfig())
    empty_problems = validate_plan(empty, "auto")
    assert any("auto team size" in problem for problem in empty_problems), empty_problems

    non_contiguous = wave_plan()
    non_contiguous.tasks[2].agent = "elf-3"
    non_contiguous.tasks[3].agent = "elf-3"
    problems = validate_plan(non_contiguous, "auto")
    assert any("contiguous" in problem for problem in problems), problems


def test_validate_plan_rejects_unknown_depends_on_id():
    broken = wave_plan()
    broken.tasks[1].depends_on = ["missing"]
    problems = validate_plan(broken, 2)
    assert any("unknown depends_on" in problem and "missing" in problem for problem in problems), problems


def test_validate_plan_rejects_self_dependency():
    broken = wave_plan()
    broken.tasks[1].depends_on = ["api"]
    problems = validate_plan(broken, 2)
    assert any("itself" in problem and "api" in problem for problem in problems), problems


@pytest.mark.parametrize(
    "cycle",
    [
        {"api": ["ui"], "ui": ["api"]},
        {"schema": ["docs"], "api": ["schema"], "ui": ["api"], "docs": ["ui"]},
    ],
)
def test_validate_plan_rejects_dependency_cycles(cycle):
    broken = wave_plan()
    for task in broken.tasks:
        task.depends_on = list(cycle.get(task.id, []))
    problems = validate_plan(broken, 2)
    assert any("cycle" in problem for problem in problems), problems


def test_exactly_one_elf_must_own_package_json():
    missing = validate_plan(make_plan(owns_a=("server.js",)), 2)
    assert any("exactly one elf must own package.json" in problem for problem in missing), missing

    multiple = validate_plan(make_plan(owns_a=("package.json", "server.js"), owns_b=("package.json", "public/")), 2)
    assert any("exactly one elf must own package.json" in problem for problem in multiple), multiple


@pytest.mark.parametrize("field", ["install", "test", "start"])
def test_integration_commands_must_not_be_empty(field):
    integration = IntegrationConfig()
    setattr(integration, field, "")
    problems = validate_plan(make_plan(integration=integration), 2)
    assert any("integration.install, integration.test and integration.start must not be empty" in problem for problem in problems)


@pytest.mark.parametrize(
    "command",
    [
        "npm install\nrm -rf /workshop",
        "npm install\rrm -rf /workshop",
        "npm install\x00rm -rf /workshop",
    ],
)
def test_integration_commands_must_be_single_printable_shell_lines(command):
    integration = IntegrationConfig(install=command)
    problems = validate_plan(make_plan(integration=integration), 2)
    assert any("single printable shell lines" in problem for problem in problems), problems


def test_integration_commands_may_use_normal_shell_operators():
    integration = IntegrationConfig(install="npm install", test="npm test && node smoke.js", start="npm start")
    assert validate_plan(make_plan(integration=integration), 2) == []


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_integration_port_rejects_out_of_range_values(port):
    integration = IntegrationConfig(port=port)
    problems = validate_plan(make_plan(integration=integration), 2)
    assert any("integration.port" in problem for problem in problems), problems


def test_planner_strictly_requires_package_json_even_without_a_root_entrypoint():
    without_package = make_plan(owns_a=("src/server.js",), owns_b=("src2/client.js",))
    assert not any(path == "package.json" for task in without_package.tasks for path in task.owns)
    answers = [
        json.dumps({"structured_output": without_package.model_dump()}),
        json.dumps({"structured_output": make_plan().model_dump()}),
    ]
    prompts = []

    def runner(prompt, schema, model, timeout):
        prompts.append(prompt)
        return answers.pop(0)

    got = plan_with_santa("Build X", "", 2, "opus", runner=runner)
    assert got.tasks[0].owns == ["package.json", "server.js"]
    assert len(prompts) == 2
    assert "exactly one elf must own package.json" in prompts[1]
