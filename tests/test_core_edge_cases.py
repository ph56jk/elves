"""Peer review of core planning, best-of, and orchestration edge cases.

Bug found by this review, since fixed:

- ``validate_plan`` normalized leading ``./`` and trailing slashes, but not nested ``/./`` or repeated
  slashes, so ownership written as ``src/./api`` or ``src//api`` evaded the overlap check. ``_norm_path``
  now collapses empty and ``.`` segments; the tests below pin that.
"""

import io
import json
import re

import pytest
from rich.console import Console

from elves import orchestrator
from elves.best_of import run_best_of
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.orchestrator import MAX_HEAL_ROUNDS, run_job, sandbox_name
from elves.santa import validate_plan

from fakes import FakeClient, FakeResult, FakeSandbox, MemDisk, ScriptedClient, ScriptedSandbox

CONTRACT = "# Contract\n" + ("The API, data shapes, file interfaces, errors, and integration rules are specified. " * 2)


def quiet():
    return Console(file=io.StringIO(), force_terminal=False)


def ownership_plan(first_owns, second_owns) -> WorkshopPlan:
    return WorkshopPlan(
        summary="ownership fixture",
        contract=CONTRACT,
        tasks=[
            TaskSpec(id="api", agent="elf-1", title="API", instructions="build api", owns=first_owns),
            TaskSpec(id="ui", agent="elf-2", title="UI", instructions="build ui", owns=second_owns),
        ],
        integration=IntegrationConfig(install="npm install", test="npm test", start="npm start", port=3000),
    )


# ----------------------------------------------------------------------------- validate_plan ownership paths
def test_validate_plan_catches_plain_nested_directory_ownership():
    problems = validate_plan(ownership_plan(["src"], ["src/api/index.js"]), 2)
    assert any("overlapping ownership" in problem for problem in problems)


def test_validate_plan_catches_trailing_slash_and_leading_dot_slash_overlap():
    problems = validate_plan(ownership_plan(["src/"], ["./src/api/index.js"]), 2)
    assert any("overlapping ownership" in problem for problem in problems)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("src/./api/", "src/api/index.js"),
        ("src//api/", "src/api/index.js"),
    ],
)
def test_validate_plan_catches_equivalent_nested_dot_or_duplicate_slash_paths(first, second):
    problems = validate_plan(ownership_plan([first], [second]), 2)
    assert any("overlapping ownership" in problem for problem in problems)


def test_validate_plan_still_rejects_invalid_absolute_parent_and_contract_paths():
    problems = validate_plan(ownership_plan(["/tmp/app"], ["../secret"]), 2)
    assert any("invalid path" in problem for problem in problems)
    contract_problem = validate_plan(ownership_plan(["./CONTRACT.md"], ["public/app.js"]), 2)
    assert any("CONTRACT.md" in problem for problem in contract_problem)


def test_validate_plan_accepts_sequential_tasks_assigned_to_the_same_elf():
    layered = ownership_plan(["package.json", "src/api.js"], ["public/app.js"])
    layered.tasks.append(
        TaskSpec(
            id="api-polish",
            agent="elf-1",
            title="API polish",
            instructions="polish the API after the first implementation",
            owns=["src/polish.js"],
            depends_on=["api"],
        )
    )
    assert validate_plan(layered, 2) == []


def test_validate_plan_rejects_overlapping_ownership_even_on_the_same_elf():
    layered = ownership_plan(["package.json", "src/api.js"], ["public/app.js"])
    layered.tasks.append(
        TaskSpec(
            id="api-polish",
            agent="elf-1",
            title="API polish",
            instructions="polish the API after the first implementation",
            owns=["src/api.js"],
            depends_on=["api"],
        )
    )
    problems = validate_plan(layered, 2)
    assert any("overlapping ownership" in problem for problem in problems), problems


# ----------------------------------------------------------------------------- sandbox names
NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


def test_sandbox_name_normalizes_case_and_invalid_characters():
    name = sandbox_name("20261210-0900Z_Build.App++", "Elf_One")
    assert NAME_RE.fullmatch(name), name
    assert name == name.lower() and len(name) <= 63


def test_sandbox_name_truncates_long_names_without_a_trailing_hyphen():
    name = sandbox_name("j" * 100, "elf-99")
    assert len(name) <= 63
    assert NAME_RE.fullmatch(name), name


def test_sandbox_name_has_valid_shape_even_when_inputs_have_no_alphanumerics():
    name = sandbox_name("!!!", "***")
    assert NAME_RE.fullmatch(name), name
    assert name == "elves"


# ----------------------------------------------------------------------------- best-of cleanup
class ForkingSandbox(FakeSandbox):
    def __init__(self, children=()) -> None:
        super().__init__()
        self.children = list(children)
        self.fork_calls = 0

    def fork(self):
        self.fork_calls += 1
        return self.children.pop(0)


def test_best_of_deletes_every_fork_when_winner_selection_raises():
    first_child, second_child = ForkingSandbox(), ForkingSandbox()
    root = ForkingSandbox([first_child, second_child])

    def incomparable_scores(candidate):
        return "not comparable with int" if candidate.index == 1 else 1

    with pytest.raises(TypeError):
        run_best_of(root, "implement", "test", count=3, score=incomparable_scores)

    assert first_child.stopped and first_child.deleted
    assert second_child.stopped and second_child.deleted
    assert not root.stopped and not root.deleted


def test_best_of_deletes_partially_created_forks_when_a_later_fork_fails():
    first_child = ForkingSandbox()

    class SometimesBrokenForks(ForkingSandbox):
        def fork(self):
            self.fork_calls += 1
            if self.fork_calls == 2:
                raise RuntimeError("fork capacity exhausted")
            return self.children.pop(0)

    root = SometimesBrokenForks([first_child])
    with pytest.raises(RuntimeError, match="fork capacity exhausted"):
        run_best_of(root, "implement", "test", count=3)

    assert first_child.stopped and first_child.deleted
    assert not root.stopped and not root.deleted


# ----------------------------------------------------------------------------- orchestrator helpers
def successful_brains(specs, disk, job_id, cancel=None):
    return {
        spec.agent: BrainRunResult(agent=spec.agent, exit_code=0, tool_calls=1, duration_seconds=0.1)
        for spec in specs
    }


@pytest.fixture
def claude_healing_harness(monkeypatch):
    """Scripted Claude seams for the offline heal-loop test; no Claude process is ever started."""
    state: dict = {"heals": 0, "test_fail_until_heals": 99}
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", successful_brains)

    def fake_heal(**kwargs):
        state["heals"] += 1
        state["healed"] = True
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1, duration_seconds=0.1)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return state


def test_heal_loop_is_capped_at_max_heal_rounds(claude_healing_harness):
    state = claude_healing_harness
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        mock=False,
        client=ScriptedClient(state),
        disk=MemDisk(),
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )

    assert result.status == "failed"
    assert result.heal_rounds == MAX_HEAL_ROUNDS
    assert state["heals"] == MAX_HEAL_ROUNDS
    assert "integration tests failed" in result.error


def test_failed_run_publishes_a_report_before_cleanup():
    disk = MemDisk()
    result = run_job(
        Settings(),
        "Build a tiny Node app",
        elves=2,
        mock=True,
        client=FakeClient(fail_on="git clone -q"),
        disk=disk,
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )

    key = f"jobs/{result.job_id}/result/report.html"
    assert result.status == "failed"
    assert key in disk.store
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["status"] == "failed"
    assert summary["report_url"].startswith("https://share.invalid/")
    assert b"failed" in disk.store[key]


def test_cancelled_run_publishes_a_report_before_cleanup(monkeypatch):
    disk = MemDisk()

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(orchestrator, "run_brains_parallel", interrupted)
    result = run_job(
        Settings(),
        "Build a tiny Node app",
        elves=2,
        mock=True,
        client=FakeClient(),
        disk=disk,
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )

    key = f"jobs/{result.job_id}/result/report.html"
    assert result.status == "cancelled"
    assert key in disk.store
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["status"] == "cancelled"
    assert summary["report_url"].startswith("https://share.invalid/")


class EmptyCommitSandbox(ScriptedSandbox):
    def exec(self, command, **kwargs):
        if command.startswith("git log --format"):
            self.commands.append(command)
            return FakeResult(stdout="")
        return super().exec(command, **kwargs)


class EmptyCommitClient(FakeClient):
    def __init__(self) -> None:
        super().__init__()
        outer = self

        class Boxes:
            def create(self, **kwargs):
                box = EmptyCommitSandbox({}, **kwargs)
                box.kwargs = kwargs
                outer.created.append(box)
                return box

        self.sandboxes = Boxes()


def test_empty_commit_lists_are_propagated_to_result_summary_and_report(monkeypatch):
    monkeypatch.setattr(orchestrator, "run_brains_parallel", successful_brains)
    disk = MemDisk()
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        mock=True,
        client=EmptyCommitClient(),
        disk=disk,
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )

    assert result.status == "done"
    assert result.commits_by_agent["elf-1"] == []
    assert result.commits_by_agent["elf-2"] == []
    assert result.commits_by_agent["santa"] == []
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["commits_by_agent"]["elf-1"] == []
    assert f"jobs/{result.job_id}/result/report.html" in disk.store
