"""Offline Phase 5 orchestration tests: teams, capacity, DAG waves, failover, and QA."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.brains import ADAPTERS
from elves.brains.base import AuthStatus
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.models import TaskSpec, WorkshopPlan
from elves.orchestrator import OrchestratorError, run_job

from fakes import MemDisk, ScriptedClient

TASK = "Build a tiny multi-wave app"


def quiet() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


def wire(monkeypatch, plan=None, brains=None):
    state = {"batches": [], "heals": 0}

    def fake_brains(specs, disk, job_id, cancel=None, **kwargs):
        state["batches"].append(specs)
        if brains is not None:
            return brains(specs, state)
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2, duration_seconds=0.1) for s in specs}

    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: plan or build_mock_plan(task, n))
    monkeypatch.setattr(orchestrator, "run_brains_parallel", fake_brains)

    def fake_heal(**kw):
        state["heals"] += 1
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)
    return state


def run_with(client, **kwargs):
    options = dict(
        elves=2,
        mock=False,
        client=client,
        disk=MemDisk(),
        console=quiet(),
        verify_url=False,
        keep_alive_minutes=0,
    )
    options.update(kwargs)
    return run_job(Settings(), TASK, **options)


def test_invalid_elves_and_team_mismatch_are_rejected_before_sandboxes(monkeypatch):
    wire(monkeypatch)
    client = ScriptedClient({})
    for bad in (0, -1, 20, "", "many"):
        with pytest.raises(OrchestratorError, match="invalid elf count"):
            run_with(client, elves=bad)
    with pytest.raises(OrchestratorError, match="implies 1 elves"):
        run_with(client, elves=2, team="claude")
    with pytest.raises(OrchestratorError, match="Only 'claude' is supported"):
        run_with(client, santa_brain="codex")
    assert client.created == []


def test_contained_team_requires_explicit_opt_in(monkeypatch):
    wire(monkeypatch)
    monkeypatch.setattr(ADAPTERS["codex"], "isolation", "contained")
    monkeypatch.setattr(ADAPTERS["codex"], "requires_allow_contained", True)
    client = ScriptedClient({})
    with pytest.raises(OrchestratorError, match="require --allow-contained"):
        run_with(client, team="claude,codex")
    assert client.created == []


def test_capacity_preflight_happens_before_creating_santa(monkeypatch):
    wire(monkeypatch)
    client = ScriptedClient({})
    client.sandboxes.create(name="existing", labels={"app": "other"})
    before = len(client.created)
    with pytest.raises(OrchestratorError, match="Sandbox capacity is insufficient"):
        run_with(client, sandbox_limit=3)
    assert len(client.created) == before


def dag_plan() -> WorkshopPlan:
    return WorkshopPlan(
        summary="waves",
        contract="# Contract\n\nTiny app.",
        tasks=[
            TaskSpec(id="api", agent="elf-1", title="API", instructions="Build API", owns=["server.js"]),
            TaskSpec(id="ui", agent="elf-2", title="UI", instructions="Build UI", owns=["public/app.js"], depends_on=["api"]),
            TaskSpec(id="docs", agent="elf-1", title="Docs", instructions="Document", owns=["README.md"], depends_on=["ui"]),
        ],
    )


def test_dag_tasks_reuse_two_sandboxes_and_run_three_waves(monkeypatch):
    state = wire(monkeypatch, plan=dag_plan())
    client = ScriptedClient({})

    result = run_with(client, soft_cross_elf=False)

    assert result.status == "done", result.error
    assert len(state["batches"]) == 3
    assert len(client.created) == 3  # Santa plus two reusable elf slots
    assert result.sandboxes_used == 3
    assert [batch[0].agent for batch in state["batches"]] == ["elf-1", "elf-2", "elf-1"]
    assert result.elf_results["elf-1"]["brain"] == "claude"
    assert result.elf_results["elf-1"]["tool_calls"] == 4
    assert set(result.merged_branches) == {"elf-1/api", "elf-2/ui", "elf-1/docs"}
    # Elf sandboxes are created in parallel, so find elf-1 by label rather than by creation order.
    elf_one = next(box for box in client.created if box.kwargs.get("labels", {}).get("agent") == "elf-1")
    assert any("git checkout -q -f -B elf-1/api" in command for command in elf_one.commands)


def test_failed_brain_fails_over_to_the_team_alternative(monkeypatch):
    def flaky(specs, state):
        first = len(state["batches"]) == 1
        return {
            s.agent: BrainRunResult(
                agent=s.agent,
                exit_code=1 if first and s.agent == "elf-1" else 0,
                error="rate limited" if first and s.agent == "elf-1" else None,
                tool_calls=1,
            )
            for s in specs
        }

    state = wire(monkeypatch, brains=flaky)
    monkeypatch.setattr(ADAPTERS["codex"], "check_auth", lambda *a, **kw: AuthStatus(True, auth_method="chatgpt"))
    client = ScriptedClient({})

    result = run_with(client, team="claude,codex", allow_contained=True)

    assert result.status == "done", result.error
    assert len(state["batches"]) == 2
    assert state["batches"][1][0].brain_kind == "codex"
    assert result.elf_results["elf-1"]["brain"] == "codex"
    assert result.elf_results["elf-1"]["ok"] is True


def test_qa_runner_round_is_recorded_without_a_live_brain(monkeypatch):
    state = wire(monkeypatch)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    calls = []

    def qa(prompt, url, plan, round_num):
        calls.append((prompt, url, round_num))
        return {"passed": True, "checks_run": 7, "findings": [], "summary": "everything works"}

    client = ScriptedClient({})
    disk = MemDisk()
    result = run_with(client, disk=disk, mock=True, verify_url=True, qa_runner=qa)

    assert result.status == "done", result.error
    assert len(calls) == 1 and calls[0][2] == 1 and calls[0][1] == result.app_url
    assert "QA elf" in calls[0][0]
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["qa_rounds"] == [
        {"round": 1, "passed": True, "status": "passed", "checks_run": 7, "findings": []}
    ]
    assert summary["team"] == {"elf-1": "claude", "elf-2": "claude"}
    assert any(json.loads(value)["agent"] == "qa-elf" for key, value in disk.store.items() if "/chat/" in key)
    assert state["heals"] == 0


def test_contained_empty_dir_check_records_clean_and_dirty_runs(monkeypatch):
    monkeypatch.setattr(ADAPTERS["codex"], "isolation", "contained")
    monkeypatch.setattr(ADAPTERS["codex"], "requires_allow_contained", True)

    def run_team(specs, state):
        for s in specs:
            if s.brain_kind == "codex" and len(state["batches"]) == 1:
                assert list(Path(s.cwd).iterdir()) == []
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    wire(monkeypatch, brains=run_team)
    monkeypatch.setattr(ADAPTERS["codex"], "check_auth", lambda *a, **kw: AuthStatus(True, auth_method="chatgpt"))
    disk = MemDisk()
    result = run_with(ScriptedClient({}), disk=disk, team="claude,codex", allow_contained=True)
    assert result.status == "done", result.error
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["contained_dir_clean"] is True
    assert summary["contained_dir_checks"] == [
        {"agent": "elf-2", "brain": "codex", "clean": True, "unexpected_entries": []}
    ]

    def dirty_codex(specs, state):
        for s in specs:
            if s.brain_kind == "codex":
                (Path(s.cwd) / "leaked-host-file.txt").write_text("oops", encoding="utf-8")
        return {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs}

    wire(monkeypatch, brains=dirty_codex)
    disk_dirty = MemDisk()
    dirty_result = run_with(ScriptedClient({}), disk=disk_dirty, team="claude,codex", allow_contained=True)
    assert dirty_result.status == "done", dirty_result.error
    dirty_summary = json.loads(disk_dirty.store[f"jobs/{dirty_result.job_id}/result/summary.json"])
    assert dirty_summary["contained_dir_clean"] is False
    assert dirty_summary["contained_dir_checks"] == [
        {"agent": "elf-2", "brain": "codex", "clean": False, "unexpected_entries": ["leaked-host-file.txt"]}
    ]
    assert any(
        "WARNING: Post-run check failed" in json.loads(v)["message"]
        for k, v in disk_dirty.store.items()
        if "/chat/" in k
    )


def test_prepare_slot_for_branch_clears_git_df_ref_conflict(tmp_path):
    bare = tmp_path / "repo.git"
    seed = tmp_path / "seed"
    work = tmp_path / "work"

    def git(*args, cwd):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)

    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("clone", "-q", str(bare), str(seed), cwd=tmp_path)
    git("config", "user.name", "santa", cwd=seed)
    git("config", "user.email", "santa@elves.local", cwd=seed)
    (seed / "README.md").write_text("seed\n", encoding="utf-8")
    git("add", "README.md", cwd=seed)
    git("commit", "-q", "-m", "init", cwd=seed)
    git("push", "-q", "origin", "main", cwd=seed)

    git("clone", "-q", str(bare), str(work), cwd=tmp_path)
    git("config", "user.name", "elf-1", cwd=work)
    git("config", "user.email", "elf-1@elves.local", cwd=work)
    git("checkout", "-q", "-b", "elf-1", cwd=work)
    (work / "stale.txt").write_text("stale\n", encoding="utf-8")
    git("add", "stale.txt", cwd=work)
    git("commit", "-q", "-m", "stale", cwd=work)
    git("push", "-q", "origin", "elf-1", cwd=work)

    class LocalGitSandbox:
        def exec(self, command, cwd=None, **kwargs):
            del kwargs
            real_cwd = work if cwd == orchestrator.WORK else tmp_path
            proc = subprocess.run(["bash", "-lc", command], cwd=real_cwd, capture_output=True, text=True)
            return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    fake_run = SimpleNamespace(elves={"elf-1": LocalGitSandbox()})
    orchestrator._prepare_slot_for_branch(fake_run, "elf-1", "elf-1/core-lib", "main", already_used=False)

    head = git("rev-parse", "--abbrev-ref", "HEAD", cwd=work).stdout.strip()
    assert head == "elf-1/core-lib"
    (work / "core.js").write_text("module.exports = {};\n", encoding="utf-8")
    git("add", "core.js", cwd=work)
    git("commit", "-q", "-m", "feat: core lib", cwd=work)
    git("push", "-q", "origin", "elf-1/core-lib", cwd=work)


def test_merge_intermediate_branches_records_elf_and_santa_commits(tmp_path):
    bare = tmp_path / "repo.git"
    santa_work = tmp_path / "santa"
    elf_work = tmp_path / "elf"

    def git(*args, cwd):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)

    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("clone", "-q", str(bare), str(santa_work), cwd=tmp_path)
    git("config", "user.name", "santa", cwd=santa_work)
    git("config", "user.email", "santa@elves.local", cwd=santa_work)
    (santa_work / "CONTRACT.md").write_text("# Contract\n", encoding="utf-8")
    git("add", "CONTRACT.md", cwd=santa_work)
    git("commit", "-q", "-m", "chore: contract", cwd=santa_work)
    git("push", "-q", "origin", "main", cwd=santa_work)

    git("clone", "-q", str(bare), str(elf_work), cwd=tmp_path)
    git("config", "user.name", "elf-2", cwd=elf_work)
    git("config", "user.email", "elf-2@elves.local", cwd=elf_work)
    git("checkout", "-q", "-b", "elf-2/store", cwd=elf_work)
    (elf_work / "store.js").write_text("exports.ok = true;\n", encoding="utf-8")
    git("add", "store.js", cwd=elf_work)
    git("commit", "-q", "-m", "feat: add store", cwd=elf_work)
    git("push", "-q", "origin", "elf-2/store", cwd=elf_work)

    git("fetch", "-q", "--prune", "origin", cwd=santa_work)

    class SantaSandbox:
        def exec(self, command, cwd=None, **kwargs):
            del kwargs
            real_cwd = santa_work if cwd == orchestrator.WORK else tmp_path
            proc = subprocess.run(["bash", "-lc", command], cwd=real_cwd, capture_output=True, text=True)
            return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    fake_run = SimpleNamespace(santa=SantaSandbox())
    result = orchestrator.RunResult(job_id="j1", status="running")
    premerged: set[str] = set()
    sha = orchestrator._merge_intermediate_branches(
        fake_run,
        result,
        "main",
        [("elf-2", "elf-2/store", "store")],
        premerged,
    )

    assert len(sha) >= 7
    assert "elf-2/store" in premerged
    assert any("feat: add store" in msg for msg in result.commits_by_agent.get("elf-2", []))
    assert any("Merge elf-2/store (store)" in msg for msg in result.commits_by_agent.get("santa", []))
