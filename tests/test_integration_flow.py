"""Whole-pipeline tests with scripted sandboxes: Claude mode, merge conflicts, failing tests, repair rounds."""

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.orchestrator import MAX_HEAL_ROUNDS, run_job

from fakes import FakeResult, MemDisk, ScriptedClient, ScriptedSandbox

TASK = "Build a tiny Secret Santa app"


def quiet():
    return Console(file=io.StringIO(), force_terminal=False, width=120)


@pytest.fixture
def wiring(monkeypatch):
    """Fake Claude: no planning call, brains that succeed, a Santa repair brain that records its prompts."""
    state: dict = {"heals": 0, "prompts": [], "specs": []}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))

    def fake_brains(specs, disk, job_id, cancel=None):
        state["specs"] = specs
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=7, duration_seconds=1.0) for s in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)

    def fake_heal(
        *, prompt, mcp_config, model, job_id, disk, cwd, timeout_seconds=600, cancel_event=None, effort=None, **_kw
    ):
        state["effort"] = effort
        state["heals"] += 1
        state["healed"] = True
        state["prompts"].append((prompt, model, json.loads(mcp_config.read_text())))
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=3)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return state


def go(state, **kwargs):
    client, disk = ScriptedClient(state), MemDisk()
    result = run_job(Settings(), TASK, elves=2, client=client, disk=disk, console=quiet(), verify_url=False,
                     keep_alive_minutes=0, mock=kwargs.pop("mock", False), **kwargs)
    return result, client, disk


def test_planning_attempts_are_recorded_in_the_result(wiring, monkeypatch):
    def fake_plan(task, tree, n, model, **kw):
        kw["on_attempt"]({"attempt": 1, "seconds": 42.0, "output_tokens": 1500, "num_turns": 1, "problems": []})
        assert kw["effort"] == "medium"  # ELVES_SANTA_EFFORT default reaches the planning call
        return build_mock_plan(task, n)

    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.plan_attempts == [{"attempt": 1, "seconds": 42.0, "output_tokens": 1500, "num_turns": 1,
                                     "problems": []}]
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["plan_attempts"][0]["output_tokens"] == 1500 and "plan_s" in summary["step_timings"]


def test_commits_are_attributed_to_their_author_and_the_plan_lists_handoffs(wiring, monkeypatch):
    def fake_handoff_plan(task, tree, n, model, **kw):
        p = build_mock_plan(task, n)
        p.tasks[1].depends_on = [p.tasks[0].id]
        return p

    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_handoff_plan)
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    logs = [c for box in client.created for c in box.commands if c.startswith("git log --format")]
    elf2 = next(c for c in logs if "origin/elf-2" in c)
    assert "--no-merges --author=elf-2@elves.local" in elf2  # elf-2 merged elf-1's branch; not its commits
    chat = [json.loads(v) for k, v in disk.store.items() if "/chat/" in k]
    plan_msg = next(m["message"] for m in chat if m["message"].startswith("Plan ready"))
    assert "Handoffs: @elf-1 -> @elf-2" in plan_msg


def test_clean_claude_run_builds_prompts_and_publishes_a_report(wiring):
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.heal_rounds == 0 and result.merge_conflicts == [] and result.tests_passed is True
    assert result.merged_branches == ["elf-1", "elf-2"]
    assert result.sandboxes_used == 3
    assert set(result.step_timings) >= {"init_s", "plan_s", "spawn_s", "work_s", "integrate_s", "showtime_s", "total_s"}
    assert result.commits_by_agent["elf-1"] == ["abc1234 feat: some work"]
    assert result.report_url and result.report_url.startswith("https://share.invalid/")
    # elf brains were built as real Claude commands with the right model and flags
    spec = wiring["specs"][0]
    assert spec.command[0] == "claude" and "--bare" not in spec.command and spec.retry_on_zero_tools is True
    assert spec.command[spec.command.index("--model") + 1] == "sonnet"
    prompt = spec.command[spec.command.index("-p") + 1]
    assert "elf-1" in prompt and "Files you own" in prompt and TASK in prompt
    assert "- elf-2: Festive single-page UI (owns: public/index.html, public/app.js, tests/ui.test.js)" in prompt
    # report and summary exist on the disk, and every sandbox is gone
    assert f"jobs/{result.job_id}/result/report.html" in disk.store
    assert all(box.deleted for box in client.created)
    santa = client.created[0]
    assert b"node_modules/" in santa.files.uploaded["/work/.gitignore"]
    assert any("origin/elf-1" in c and "merge" in c for c in santa.commands)


def test_merge_conflict_is_repaired_by_santa(wiring):
    wiring["conflict"] = True
    result, client, disk = go(wiring)
    assert result.status == "done", result.error
    assert result.merge_conflicts == ["elf-2"] and result.heal_rounds == 1 and wiring["heals"] == 1
    prompt, model, cfg = wiring["prompts"][0]
    assert model == "opus" and "conflict" in prompt and "repair round 1 of 2" in prompt
    assert wiring["effort"] == "medium"  # ELVES_SANTA_EFFORT default reaches the repair brain
    server = cfg["mcpServers"]["elves"]["args"]
    assert "santa" in server and "--sandbox" in server
    assert result.merged_branches == ["elf-1", "elf-2"]
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["merge_conflicts"] == ["elf-2"] and summary["heal_rounds"] == 1
    chat = [json.loads(v)["message"] for k, v in disk.store.items() if "/chat/" in k]
    assert any("Repair round 1" in m for m in chat) and any("repaired" in m for m in chat)


def test_failing_tests_get_one_repair_round_then_pass(wiring):
    wiring["test_fail_until_heals"] = 1
    result, _, _ = go(wiring)
    assert result.status == "done" and result.heal_rounds == 1 and result.tests_passed is True
    assert "tests failed" in wiring["prompts"][0][0] and "not ok 1" in wiring["prompts"][0][0]


def test_repairs_stop_after_two_rounds(wiring):
    wiring["test_fail_until_heals"] = 99
    result, client, _ = go(wiring)
    assert result.status == "failed" and "integration tests failed" in result.error
    assert result.heal_rounds == MAX_HEAL_ROUNDS == wiring["heals"] == 2
    assert all(box.deleted for box in client.created)  # a failed run still cleans up and still gets a report
    assert result.report_url


def test_mock_mode_never_calls_santa(wiring):
    wiring["conflict"] = True
    result, client, _ = go(wiring, mock=True)
    assert result.status == "failed" and "merge of elf-2 failed" in result.error
    assert wiring["heals"] == 0 and all(box.deleted for box in client.created)


def test_failed_repair_brain_fails_the_job(wiring, monkeypatch):
    wiring["test_fail_until_heals"] = 99
    monkeypatch.setattr(
        orchestrator, "heal_with_santa", lambda **kw: BrainRunResult(agent="santa", exit_code=1, error="claude crashed")
    )
    result, client, _ = go(wiring)
    assert result.status == "failed" and "repair round 1 failed" in result.error
    assert all(box.deleted for box in client.created)


@pytest.mark.parametrize("method", [None, "oauth_token", "api_key"])
def test_claude_mode_refuses_anything_but_the_subscription_login(wiring, monkeypatch, method):
    from elves.orchestrator import OrchestratorError

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: method)
    client = ScriptedClient(wiring)
    with pytest.raises(OrchestratorError, match="claude.ai"):
        run_job(Settings(), TASK, client=client, disk=MemDisk(), console=quiet(), mock=False)
    assert client.created == []  # nothing was created


# ----------------------------------------------------------------------------- keep-alive, merge guards, secrets, budget


def client_with(state, box_cls):
    """ScriptedClient that builds ``box_cls`` sandboxes and lists live sandboxes by label, like Archil does."""
    client = ScriptedClient(state)

    def create(**kwargs):
        box = box_cls(state, **kwargs)
        client.created.append(box)
        return box

    def list_by_labels(labels):
        return [
            box for box in client.created
            if not box.deleted and all(box.kwargs["labels"].get(k) == v for k, v in labels.items())
        ]

    client.sandboxes.create = create
    client.sandboxes.list = list_by_labels
    return client


def run_claude(state, box_cls, *, elves=2, keep_alive_minutes=0, mock=False, console=None):
    client, disk = client_with(state, box_cls), MemDisk()
    result = run_job(Settings(), TASK, elves=elves, client=client, disk=disk, console=console or quiet(),
                     verify_url=False, keep_alive_minutes=keep_alive_minutes, mock=mock)
    return result, client, disk


class KeepAliveSandbox(ScriptedSandbox):
    def __init__(self, state, **kwargs):
        super().__init__(state, **kwargs)
        self.timeouts = []

    def set_timeout(self, seconds, *args, **kwargs):
        self.timeouts.append(seconds)


def test_successful_keep_alive_run_keeps_only_santa_and_shortens_its_lifetime(wiring):
    result, client, disk = run_claude(wiring, KeepAliveSandbox, keep_alive_minutes=5)

    assert result.status == "done", result.error
    santa, *elves = client.created
    assert santa.kwargs["labels"]["agent"] == "santa" and santa.id == result.santa_sandbox_id
    assert not santa.deleted and not santa.stopped  # the app URL must stay up after the run...
    assert santa.timeouts == [300]  # ...but only for the requested five minutes
    assert santa.kwargs["on_timeout"] == "delete"
    assert len(elves) == 2 and all(box.deleted for box in elves)
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["remaining_sandboxes"] == [] and summary["keep_alive_minutes"] == 5


class GuardSandbox(ScriptedSandbox):
    """Makes one post-merge integrity check fail: dirty tree, non-ancestor branch, or conflicts Santa left behind."""

    def exec(self, command, **kwargs):
        guard = self.state.get("guard")
        if guard == "dirty" and command.startswith('test -z "$(git status --porcelain)"'):
            self.commands.append(command)
            return FakeResult(exit_code=1)
        if guard == "not-ancestor" and command.startswith("git merge-base --is-ancestor origin/elf-1"):
            self.commands.append(command)
            return FakeResult(exit_code=1)
        if guard == "unresolved" and "--diff-filter=U" in command:
            self.commands.append(command)
            return FakeResult(stdout="server.js\n")  # the repair round left the conflict in place
        return super().exec(command, **kwargs)


@pytest.mark.parametrize(
    ("guard", "conflict", "expected_error", "bad_agent"),
    [
        ("dirty", False, "merge of elf-1 left Santa's worktree dirty", "elf-1"),
        ("not-ancestor", False, "did not make origin/elf-1 an ancestor of HEAD", "elf-1"),
        ("unresolved", True, "Santa could not resolve the conflicts in: server.js", "elf-2"),
    ],
)
def test_a_merge_that_fails_an_integrity_check_is_never_tested_or_pushed(
    wiring, guard, conflict, expected_error, bad_agent
):
    wiring.update(guard=guard, conflict=conflict)
    result, client, _ = run_claude(wiring, GuardSandbox)

    assert result.status == "failed" and expected_error in result.error
    assert bad_agent not in result.merged_branches
    commands = client.created[0].commands
    assert not any(c.startswith("npm test") for c in commands), "tests ran on a broken merge"
    assert not any(c.startswith("git push -q origin main") for c in commands), "a broken merge reached the repo"
    if guard == "unresolved":
        assert wiring["heals"] == 1 and "git merge --abort" in commands
    assert all(box.deleted for box in client.created)


GH_TOKEN = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0"
REGISTRY_PASSWORD = "hunter2-registry-pass"


class LeakySandbox(ScriptedSandbox):
    """Merge or test output that echoes credentials, as a misconfigured remote, registry or fixture would."""

    LEAK = f"fetch https://ci:{REGISTRY_PASSWORD}@registry.example/pkg failed; GITHUB_TOKEN={GH_TOKEN} rejected"

    def exec(self, command, **kwargs):
        st = self.state
        if st["leak"] == "tests" and command.startswith("npm test"):
            self.commands.append(command)
            return FakeResult(exit_code=1, stdout="not ok 1 - registry\n", stderr=self.LEAK)
        if (st["leak"] == "merge" and "git merge --no-ff" in command and "origin/elf-2" in command
                and not st.get("healed")):
            self.commands.append(command)
            return FakeResult(exit_code=1, stdout="CONFLICT (content): Merge conflict in server.js", stderr=self.LEAK)
        return super().exec(command, **kwargs)


@pytest.mark.parametrize(
    ("leak", "mock"),
    [("merge", False), ("tests", False), ("merge", True)],
    ids=["merge-repaired-by-santa", "tests-stay-red", "merge-fails-in-mock-mode"],
)
def test_secrets_in_merge_or_test_output_never_reach_disk_prompts_report_or_console(wiring, leak, mock):
    wiring.update(leak=leak, conflict=(leak == "merge"))
    printed = io.StringIO()
    result, _, disk = run_claude(
        wiring, LeakySandbox, mock=mock, console=Console(file=printed, width=300, force_terminal=False)
    )

    prompts = [prompt for prompt, _model, _cfg in wiring["prompts"]]
    report = disk.store[f"jobs/{result.job_id}/result/report.html"].decode("utf-8")
    # the leaky output really reached what is scanned below (otherwise this test would pass vacuously)
    if mock:  # no repair round: the raw merge output goes straight into the job error
        assert result.status == "failed" and prompts == []
        assert "registry.example" in result.error and "[REDACTED]" in result.error and "[REDACTED]" in report
    else:
        assert prompts and all("registry.example" in p and "[REDACTED]" in p for p in prompts)
        if leak == "tests":
            assert result.status == "failed" and result.heal_rounds == MAX_HEAL_ROUNDS
            assert "[REDACTED]" in report
        else:
            assert result.status == "done" and result.merge_conflicts == ["elf-2"]
    published = {
        "result.error": result.error or "",
        "result.test_output": result.test_output,
        "console": printed.getvalue(),
        **{f"repair prompt {i}": p for i, p in enumerate(prompts, 1)},
        **{key: value.decode("utf-8", "replace") for key, value in disk.store.items()},
    }
    for where, text in published.items():
        for secret in (GH_TOKEN, REGISTRY_PASSWORD):
            assert secret not in text, f"{secret!r} leaked into {where}"


class MultiConflictSandbox(ScriptedSandbox):
    """Every branch in ``state["conflicting"]`` conflicts until a Santa repair round resolves it."""

    def exec(self, command, **kwargs):
        st = self.state
        if command.startswith("git merge --no-ff"):
            st["merging"] = command.rsplit("/", 1)[-1]
            if st["merging"] in st["conflicting"]:
                self.commands.append(command)
                return FakeResult(exit_code=1, stdout=f"CONFLICT (content): Merge conflict in {st['merging']}.js")
        if "--diff-filter=U" in command:
            self.commands.append(command)
            current = st.get("merging")
            return FakeResult(stdout=f"{current}.js\n" if current in st["conflicting"] else "")
        return super().exec(command, **kwargs)


@pytest.mark.parametrize(
    ("elves", "conflicting", "tests_fail", "expected_error"),
    [
        (3, {"elf-1", "elf-2", "elf-3"}, False, "merge of elf-3 failed"),
        (2, {"elf-2"}, True, "integration tests failed"),
    ],
    ids=["three-conflicts", "conflict-then-red-tests"],
)
def test_repair_budget_is_shared_by_conflicts_and_tests_and_never_exceeded(
    wiring, monkeypatch, elves, conflicting, tests_fail, expected_error
):
    wiring.update(conflicting=set(conflicting), test_fail_until_heals=99 if tests_fail else 0)
    repairs = []

    def fake_heal(**kwargs):
        repairs.append(kwargs["prompt"])
        wiring["conflicting"].discard(wiring.get("merging"))  # this round resolves the branch being merged
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=3)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    result, client, _ = run_claude(wiring, MultiConflictSandbox, elves=elves)

    assert result.status == "failed" and expected_error in result.error
    assert len(repairs) == result.heal_rounds == MAX_HEAL_ROUNDS  # never a third Claude repair call
    commands = client.created[0].commands
    if not tests_fail:
        assert result.merged_branches == ["elf-1", "elf-2"]
        last_merge = max(i for i, c in enumerate(commands) if c.startswith("git merge --no-ff") and "origin/elf-3" in c)
        assert "git merge --abort" in commands[last_merge + 1:]  # the half-done merge is rolled back
        assert not any(c.startswith("npm test") for c in commands)
