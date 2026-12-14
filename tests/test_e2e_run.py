"""Offline end-to-end tests of `elves run`: the real orchestrator, bridge, planner, brain runner, heal and QA code,
against a fake Archil account (sandboxes, shared disk, fork, expose_port, share) and scripted Claude brains.

The fakes live in ``tests/fakes.py`` (``E2EHarness``, ``FakeArchil``, ``FakeClaude``, ``WishListScenario``).
Nothing here talks to Archil or Claude.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request

import pytest
from typer.testing import CliRunner

from fakes import QA_FIX_NEW, E2EHarness


@pytest.fixture
def story(monkeypatch):
    """One full run of the scripted three-elf wish-list story (fork spawn)."""
    h = E2EHarness(monkeypatch)
    h.run()
    return h


def _message(h: E2EHarness, agent: str, needle: str) -> dict:
    found = [m for m in h.chat() if m["agent"] == agent and needle in m["message"]]
    assert found, f"no chat message from {agent} containing {needle!r}:\n{h.chat_text()}"
    return found[0]


# ------------------------------------------------------------------------------------------------ the whole story
def test_full_story_ends_done_with_zero_leaked_sandboxes(story):
    summary = story.assert_clean_exit("done")
    r = story.result
    assert r.tests_passed is True
    assert summary["merged_branches"] == ["elf-1/store", "elf-2/api", "elf-3/ui"]
    assert summary["sandboxes_used"] == 4
    assert story.console_text().rstrip().endswith("Cleaned up 3 elf sandbox(es) and Santa.")


def test_santa_plans_once_and_writes_the_contract(story):
    r = story.result
    assert [a["attempt"] for a in r.plan_attempts] == [1]
    assert r.plan_attempts[0]["problems"] == [] and r.plan_attempts[0]["output_tokens"] == 812
    tree = story.main_tree()
    assert "CONTRACT: Holiday wish list" in tree["CONTRACT.md"]
    assert story.meta()["team"] == {"elf-1": "claude", "elf-2": "claude", "elf-3": "claude"}
    plan_msg = _message(story, "santa", "Plan ready")
    assert plan_msg["mentions"] == ["elf-1", "elf-2", "elf-3"]
    assert "Handoffs: @elf-1 -> @elf-2, @elf-1 -> @elf-3" in plan_msg["message"]


def test_elves_are_forked_from_a_stopped_santa(story):
    santa = story.world.find(story.result.santa_sandbox_id)
    elves = [b for b in story.world.boxes if b.agent.startswith("elf-") and not getattr(b, "bystander", False)]
    assert story.result.spawn_mode == "fork"
    assert sorted(b.agent for b in elves) == ["elf-1", "elf-2", "elf-3"]
    assert all(b.parent is santa for b in elves)
    assert all(b.labels["run"] == santa.labels["run"] and b.labels["job"] == story.job_id for b in elves)
    assert santa.stop_calls >= 1  # stopped once for a consistent fork, then started again for the work
    assert all(b.timeouts and b.timeouts[0] >= 1800 for b in elves)  # each fork gets its own elf TTL
    assert _message(story, "santa", "Forked myself into")["mentions"] == ["elf-1", "elf-2", "elf-3"]


def test_elves_hand_off_and_talk_with_real_mentions(story):
    handoff = _message(story, "elf-1", "src/store.js is pushed")
    assert handoff["mentions"] == ["elf-2", "elf-3"]
    sha = re.search(r"\[pushed elf-1@([0-9a-f]{7})\]", handoff["message"]).group(1)
    store_head = story.world.job_repo(story.job_id).refs["elf-1/store"]
    assert store_head.startswith(sha), "the handoff must name the commit elf-1 actually pushed"
    # The downstream elves read the handoff through the bridge's chat_read (mentions only).
    for agent in ("elf-2", "elf-3"):
        assert any("src/store.js is pushed" in seen for seen in story.scenario.handoffs_seen[agent])
    question = _message(story, "elf-3", "does POST /api/wishes answer 201")
    answer = _message(story, "elf-2", "yes: 201 with {id, text}")
    assert question["mentions"] == ["elf-2"] and answer["mentions"] == ["elf-3"]
    assert question["ts_ms"] < answer["ts_ms"]
    assert any("yes: 201" in got for got in story.scenario.answers), "elf-3 never received the answer"
    for agent in ("elf-1", "elf-2", "elf-3"):
        done = _message(story, agent, "is pushed on")
        assert done["mentions"] == ["santa"] and "[pushed " in done["message"]
        assert story.board()[agent]["status"] == "done"


def test_branches_merge_with_a_conflict_that_santa_heals(story):
    r, summary = story.result, story.summary()
    assert r.merge_conflicts == ["elf-3"]
    assert summary["heal_rounds"] == 2  # the README.md conflict, then the QA finding
    readme = story.main_tree()["README.md"]
    assert "## API" in readme and "## Web UI" in readme
    assert "<<<<<<<" not in readme and ">>>>>>>" not in readme
    assert _message(story, "santa", "Repair round 1: merging origin/elf-3/ui")
    assert _message(story, "santa", "Resolved the conflict in README.md")
    assert "(conflicts in elf-3, repaired). Tests PASSED." in _message(story, "santa", "Merged ")["message"]
    assert r.test_counts == {"passed": 4, "failed": 0, "skipped": 0, "total": 4}
    assert "Merge elf-3/ui (ui)" in r.merge_graph and "|\\" in r.merge_graph


def test_ownership_checks_flag_the_shared_readme(story):
    checks = {c["agent"]: c for c in story.result.ownership_checks}
    assert checks["elf-1"]["clean"] is True
    assert checks["elf-1"]["touched"] == ["package.json", "src/store.js", "tests/store.test.js"]
    for agent in ("elf-2", "elf-3"):
        assert checks[agent]["violations"] == ["README.md"]
        assert _message(story, "santa", f"Ownership check: @{agent}")["mentions"] == [agent]


def test_qa_finds_the_bug_and_the_fix_wave_repairs_it(story):
    rounds = story.summary()["qa_rounds"]
    assert [q["status"] for q in rounds] == ["failed", "passed"]
    finding = rounds[0]["findings"][0]
    assert finding == {"owner": "elf-2", "severity": "major", "summary": "an empty wish is accepted", "repaired": True}
    assert _message(story, "qa-elf", "QA round 1 failed")["mentions"] == ["elf-2"]
    assert _message(story, "santa", "now answers 400 for an empty wish")["mentions"] == ["elf-2"]
    assert QA_FIX_NEW in story.main_tree()["src/api.js"]  # the fix reached main on the shared repo
    reports = story.scenario.qa_reports
    assert [rep["passed"] for rep in reports] == [False, True]
    assert "an empty wish is accepted" in story.report_html()


def test_commits_are_attributed_and_the_bundle_lands_on_the_disk(story):
    by_agent = story.result.commits_by_agent
    assert [c.split(" ", 1)[1] for c in by_agent["elf-1"]] == ["feat: wish store module"]
    assert [c.split(" ", 1)[1] for c in by_agent["elf-2"]] == ["feat: http api server"]
    santa = [c.split(" ", 1)[1] for c in by_agent["santa"]]
    assert "Merge elf-3/ui (ui)" in santa and not any(s.startswith("feat:") for s in santa)
    bundle = story.world.disk.text(f"jobs/{story.job_id}/export/repo.bundle")
    assert story.result.bundle_key and "refs/heads/main" in bundle and "refs/remotes/origin/elf-2/api" in bundle


def test_brains_run_isolated_with_the_configured_models(story):
    elves = [p for p in story.claude.processes if p.session.agent.startswith("elf-")]
    santa = [p for p in story.claude.processes if p.session.agent == "santa"]
    assert sorted(p.session.agent for p in elves) == ["elf-1", "elf-2", "elf-3"]
    assert len(santa) == 2
    for proc in elves:
        assert proc.args[proc.args.index("--model") + 1] == "sonnet"
        assert proc.args[proc.args.index("--effort") + 1] == "medium"
    assert all(p.args[p.args.index("--model") + 1] == "opus" for p in santa)
    assert [kind for kind, _ in story.claude.calls].count("qa") == 2
    # Each elf's bridge was pointed at its own sandbox and the job's team.
    for proc in elves:
        bridge = proc.session.bridge
        assert story.world.find(bridge["sandbox"]).agent == proc.session.agent
        assert bridge["team"] == "elf-1,elf-2,elf-3,santa" and bridge["cwd"] == "/work"
    logs = story.world.disk.text(f"jobs/{story.job_id}/logs/elf-1.jsonl")
    assert '"tool": "chat_say"' in logs and '"kind": "stream"' in logs


def test_after_the_run_the_app_url_is_gone(story):
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(story.result.app_url + "/health", timeout=5)


# --------------------------------------------------------------------------------------------------- variants
def test_keep_alive_leaves_only_santa_serving_the_app(monkeypatch):
    from elves.archil_client import cleanup_sandboxes

    h = E2EHarness(monkeypatch)
    h.run(keep_alive_minutes=5)
    h.assert_clean_exit("done", keep_alive_minutes=5)
    with urllib.request.urlopen(h.result.app_url + "/health", timeout=5) as resp:
        assert resp.status == 200
    with urllib.request.urlopen(h.result.dashboard_url, timeout=5) as resp:
        assert b"Elves report" in resp.read()  # the dashboard now shows the final report
    santa = h.world.find(h.result.santa_sandbox_id)
    assert all(p.disconnected for p in santa.processes if p.kind == "app" and p.alive)
    assert h.summary()["keep_alive_minutes"] == 5 and h.result.keep_alive_cost_usd > 0
    # `elves cleanup --job` is how the user ends the demo early.
    deleted, failed = cleanup_sandboxes(h.world, job_id=h.job_id)
    assert deleted == [santa.id] and failed == [] and h.world.leaked() == []


def test_create_spawn_when_the_sdk_cannot_fork(monkeypatch):
    h = E2EHarness(monkeypatch, fork=False)
    h.run()
    h.assert_clean_exit("done")
    assert h.result.spawn_mode == "create"
    elves = [b for b in h.world.boxes if b.agent.startswith("elf-") and not getattr(b, "bystander", False)]
    assert all(b.parent is None and b.mounts == [("/workshop", f"jobs/{h.job_id}")] for b in elves)
    assert h.result.merge_conflicts == ["elf-3"] and h.summary()["qa_rounds"][-1]["passed"] is True


def test_a_rejected_plan_is_replanned(monkeypatch):
    h = E2EHarness(monkeypatch, plan_rejections=1)
    h.run()
    h.assert_clean_exit("done")
    attempts = h.result.plan_attempts
    assert [a["attempt"] for a in attempts] == [1, 2]
    assert any("neither depends on nor provides" in p for p in attempts[0]["problems"]) and not attempts[1]["problems"]
    assert "# Your previous plan was rejected" in h.scenario.plans[1]
    assert _message(h, "santa", "Plan attempt 1 rejected")


def test_a_clean_team_needs_no_repairs(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["heal_rounds"] == 0 and summary["merge_conflicts"] == []
    assert [q["status"] for q in summary["qa_rounds"]] == ["passed"]
    assert all(c["clean"] for c in summary["ownership_checks"])
    assert not [p for p in h.claude.processes if p.session.agent == "santa"]


def test_without_qa_the_bug_ships_but_the_run_is_done(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.run(enable_qa=False)
    summary = h.assert_clean_exit("done")
    assert summary["qa_rounds"] == [] and summary["heal_rounds"] == 1
    assert "if (!text)" not in h.main_tree()["src/api.js"]


def test_elves_run_cli_end_to_end(monkeypatch, tmp_path):
    import elves.keep_awake
    import elves.orchestrator
    import elves.preflight
    from elves.cli import app
    from elves.keep_awake import ES_CONTINUOUS, ES_SYSTEM_REQUIRED

    h = E2EHarness(monkeypatch)
    monkeypatch.setattr(elves.orchestrator, "create_client", lambda settings: h.world)
    monkeypatch.setattr(elves.orchestrator, "open_workshop_disk", lambda settings: h.world.disk)
    monkeypatch.setattr(elves.preflight, "bridge_command", lambda: "elves")
    # The default keep-awake path stays on, but never on this machine: the real context manager runs with a
    # recording SetThreadExecutionState (its popen/which defaults are bound at import, out of FakeClaude's reach).
    execution_states: list[int] = []
    real_keep_awake = elves.keep_awake.keep_awake

    def keep_awake_on_a_fake_backend(reason="Elves run in progress", **kwargs):
        def set_execution_state(flags: int) -> int:
            execution_states.append(flags)
            return ES_CONTINUOUS

        return real_keep_awake(reason, **{**kwargs, "platform": "win32", "set_execution_state": set_execution_state})

    monkeypatch.setattr(elves.keep_awake, "keep_awake", keep_awake_on_a_fake_backend)
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-e2e-cli-00000000\nELVES_DISK_ID=disk-e2e\n", encoding="utf-8")
    out = CliRunner().invoke(
        app, ["run", h.TASK, "--keep-alive", "0", "--timeout", "300", "--env-file", str(env)], catch_exceptions=False
    )
    assert out.exit_code == 0, out.output
    jobs = sorted({key.split("/")[1] for key in h.world.disk.store if key.startswith("jobs/")})
    assert len(jobs) == 1
    h.job_id = jobs[0]
    summary = h.summary()
    assert summary["status"] == h.meta()["status"] == "done"
    assert h.world.leaked() == [] and not h.world.violations and not h.world.harness_errors
    assert summary["app_url"] in out.output and summary["report_url"] in out.output
    assert execution_states == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]  # held for the run, then released
