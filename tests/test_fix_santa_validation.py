"""Regression tests for stricter Santa plan validation."""

import json

import pytest

from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.santa import plan_with_santa, validate_plan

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
            TaskSpec(id=task_id, agent="elf-1", title="api", instructions="i", owns=list(owns_a), provides="the API"),
            TaskSpec(id="ui", agent="elf-2", title="ui", instructions="i", owns=list(owns_b), depends_on=["elf-1"]),
        ],
        integration=integration or IntegrationConfig(),
    )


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
