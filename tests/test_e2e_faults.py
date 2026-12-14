"""Failure injection for `elves run`, end to end and offline: elf crashes, rate limits, stalls, fork failures,
failed repairs, sandbox delete errors and a Ctrl+C in every phase.

Whatever goes wrong, every run must end with ZERO leaked sandboxes, a summary, metadata and report that agree,
restored signal handlers and no leftover brain processes or temp files (``E2EHarness.assert_clean_exit``).
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from fakes import E2EHarness, WishListScenario

# ------------------------------------------------------------------------------------------------- elf failures


def _chat_has(h: E2EHarness, agent: str, needle: str) -> bool:
    return any(m["agent"] == agent and needle in m["message"] for m in h.chat())


def test_a_crashed_elf_is_retried_from_its_checkout(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-2", 1): "crash"})
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["merged_branches"] == ["elf-1/store", "elf-3/ui", "elf-2/api-r2"]
    elf2 = summary["elf_results"]["elf-2"]
    assert elf2["attempts"] == 2 and elf2["ok"] is True
    assert _chat_has(h, "santa", "@elf-2 failed api on claude: exit code 139")
    # The retry reset cleanly from main, discarding half-written leftovers without duplicating the README section.
    assert h.main_tree()["README.md"].count("## API") == 1
    assert "half-written" not in h.main_tree()["src/api.js"]
    retry = h.elf_sessions("elf-2")[-1]
    assert "This is retry attempt 2 for task api" in retry.prompt and "branch `elf-2/api-r2`" in retry.prompt


def test_an_elf_that_crashes_twice_fails_the_job_cleanly(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-2", 1): "crash", ("elf-2", 2): "crash"})
    h.run()
    summary = h.assert_clean_exit("failed")
    assert "elves failed: elf-2 (api): exit code 139" in summary["error"]
    assert h.board()["elf-2"]["status"] == "failed"
    assert "failed" in h.report_html()
    assert "Job " in h.console_text() and "failed" in h.console_text()


def test_dependents_that_merged_a_failed_handoff_run_again_so_the_failed_attempt_never_reaches_main(monkeypatch):
    """elf-1 pushes the store, posts READY and dies; elf-2 and elf-3 have merged that attempt by then (soft handoff).

    Merging them would bring the failed attempt's commit into main (the depth judge's cycle-6 replay): they run again
    on fresh branches on top of store's retry instead."""
    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "fail_after_handoff"})
    h.run()
    summary = h.assert_clean_exit("done")
    repo = h.world.job_repo(h.job_id)
    failed = repo.refs["elf-1/store"]
    assert h.world.is_ancestor(failed, repo.refs["elf-2/api"]) and h.world.is_ancestor(failed, repo.refs["elf-3/ui"])
    assert summary["merged_branches"] == ["elf-1/store-r2", "elf-2/api-r2", "elf-3/ui-r2"]
    assert not h.world.is_ancestor(failed, repo.refs["main"])
    assert _chat_has(h, "santa", "@elf-2 I am not merging api yet: elf-2/api holds commits of elf-1/store")
    assert _chat_has(h, "santa", "@elf-3 I am not merging ui yet: elf-3/ui holds commits of elf-1/store")
    assert summary["qa_rounds"][-1]["passed"] is True
    # Cycle-8 code judge: the attempts Santa turned down were saved as ok, so the report said they passed.
    for slot, branch in (("elf-2", "elf-2/api"), ("elf-3", "elf-3/ui")):
        first = next(t for t in summary["elf_results"][slot]["tasks"] if t["branch"] == branch)
        assert first["ok"] is False and first["error"].startswith(f"not merged: {branch} holds commits of elf-1/store")


def test_a_sibling_that_merged_only_the_done_upstream_is_merged_as_it_is(monkeypatch):
    """Cycle-8 code judge: api (built on the store) pushes, posts READY and dies; ui merged only the store. The guard
    took their shared store commit for api's work and ran ui again for nothing."""
    h = E2EHarness(monkeypatch, faults={("elf-2", 1): "fail_after_handoff"})
    h.run()
    summary = h.assert_clean_exit("done")
    repo = h.world.job_repo(h.job_id)
    assert not h.world.is_ancestor(repo.refs["elf-2/api"], repo.refs["elf-3/ui"])  # ui never merged api
    assert summary["merged_branches"] == ["elf-1/store", "elf-3/ui", "elf-2/api-r2"]
    assert len(h.elf_sessions("elf-3")) == 1
    assert not _chat_has(h, "santa", "I am not merging ui yet")


class _ResumingRetry(WishListScenario):
    """store's retry starts by merging its own failed attempt: a natural way to resume after a crash."""

    def elf(self, s, *, die_after_handoff=False):
        if s.agent == "elf-1" and "branch `elf-1/store-r2`" in s.prompt:
            s.bash("git fetch -q origin elf-1/store && git merge -q --no-edit origin/elf-1/store")
        return super().elf(s, die_after_handoff=die_after_handoff)


def test_a_retry_that_resumes_its_own_failed_attempt_is_merged(monkeypatch):
    """Cycle-8 code judge: the guard failed the whole job ("elf-1/store-r2 holds commits of elf-2/api, elf-3/ui")
    because the dependents had merged the same failed store commit the retry resumed. That commit is store's own."""
    h = E2EHarness(monkeypatch, scenario=_ResumingRetry(faults={("elf-1", 1): "fail_after_handoff"}))
    h.run()
    summary = h.assert_clean_exit("done")
    repo = h.world.job_repo(h.job_id)
    assert h.world.is_ancestor(repo.refs["elf-1/store"], repo.refs["elf-1/store-r2"])  # the retry resumed it
    assert summary["merged_branches"] == ["elf-1/store-r2", "elf-2/api-r2", "elf-3/ui-r2"]


def test_a_rate_limited_elf_is_retried(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "rate_limit"})
    h.run()
    summary = h.assert_clean_exit("done")
    elf1 = summary["elf_results"]["elf-1"]
    assert elf1["rate_limited"] is True and "rate limit" in elf1["rate_limit_reason"] and elf1["attempts"] == 2
    # elf-1 never pushed its first attempt, so its dependents hold nothing of it: merged as they are, not re-run.
    assert summary["merged_branches"] == ["elf-1/store-r2", "elf-2/api", "elf-3/ui"]
    assert len(h.elf_sessions("elf-2")) == 1 and len(h.elf_sessions("elf-3")) == 1


def test_a_stalled_elf_is_stopped_and_retried(monkeypatch):
    h = E2EHarness(monkeypatch, stall_timeout=4, faults={("elf-3", 1): "stall"})
    h.run()
    summary = h.assert_clean_exit("done")
    stalled = h.elf_sessions("elf-3")[0].proc
    assert stalled.signals[:1] == ["SIGTERM"] and stalled.returncode == -15
    assert summary["elf_results"]["elf-3"]["stalled"] is True
    assert _chat_has(h, "santa", "stalled: no tool calls for 4s")


def test_a_brain_without_tool_calls_is_rerun_once(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "zero_tools"})
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["elf_results"]["elf-1"]["retries"] == 1
    assert summary["merged_branches"][0] == "elf-1/store"  # the runner's own retry, not a new task attempt


def test_everything_at_once(monkeypatch):
    faults = {("elf-1", 1): "rate_limit", ("elf-2", 1): "crash", ("elf-3", 1): "zero_tools"}
    h = E2EHarness(monkeypatch, faults=faults)
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["qa_rounds"][-1]["passed"] is True


# ------------------------------------------------------------------------------------------ sandbox failures
def test_a_failed_fork_falls_back_to_fresh_sandboxes(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("fork", RuntimeError("archil: 501 fork is not enabled for this account"),
               when=lambda e: e.stage == "request" and e.labels["agent"] == "elf-2")
    h.run()
    h.assert_clean_exit("done")
    assert h.result.spawn_mode == "create"
    assert "Fork spawn unavailable" in h.console_text()
    forks = [b for b in h.world.boxes if b.parent is not None]
    assert len(forks) == 2 and all(b.deleted for b in forks)  # deleted before the fresh sandboxes were made


def test_a_failed_elf_sandbox_fails_the_job_cleanly(monkeypatch):
    h = E2EHarness(monkeypatch, fork=False)
    h.world.on("create", RuntimeError("archil: 503 no capacity in region"),
               when=lambda e: e.stage == "request" and e.labels.get("agent") == "elf-2")
    h.run()
    summary = h.assert_clean_exit("failed")
    assert "could not set up elves" in summary["error"] and "503" in summary["error"]


def test_a_transient_delete_error_is_retried(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("delete", RuntimeError("archil: 409 conflict: sandbox is stopping"),
               when=lambda e: e.box.agent == "elf-1")
    h.run()
    h.assert_clean_exit("done")


def test_a_sandbox_that_cannot_be_deleted_is_reported(monkeypatch):
    import time

    import elves.archil_client

    monkeypatch.setattr(elves.archil_client, "time", SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic,
                                                                     time=time.time))
    h = E2EHarness(monkeypatch)
    h.world.on("delete", RuntimeError("archil: 500 internal error"), when=lambda e: e.box.agent == "elf-2", times=-1)
    h.run()
    stuck = h.world.leaked()
    assert [b.agent for b in stuck] == ["elf-2"]
    assert not h.world.violations and not h.world.harness_errors
    summary = h.summary()
    assert h.result.status == "done" and summary["remaining_sandboxes"] == [stuck[0].id]
    assert f"Could not delete sandbox(es) {stuck[0].id}" in h.console_text()
    assert f"uv run elves cleanup --job {h.job_id}" in h.console_text()
    # The TTL is the safety net: the stuck sandbox still deletes itself.
    assert stuck[0].kwargs["on_timeout"] == "delete" and stuck[0].timeouts and h.result.report_url


def test_a_failed_repair_fails_the_job_cleanly(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("santa", 1): "fail"})
    h.run()
    summary = h.assert_clean_exit("failed")
    assert "Santa's repair round 1 failed" in summary["error"]


def test_a_failed_qa_repair_still_ships_the_app(monkeypatch):
    h = E2EHarness(monkeypatch, faults={("santa", 2): "fail"})
    h.run()
    summary = h.assert_clean_exit("done")
    assert [q["status"] for q in summary["qa_rounds"]] == ["failed"]
    assert summary["qa_rounds"][0]["findings"][0]["repaired"] is False
    assert "QA repair failed" in h.console_text()


def test_an_unplannable_task_fails_cleanly(monkeypatch):
    h = E2EHarness(monkeypatch, plan_rejections=2)
    h.run()
    summary = h.assert_clean_exit("failed")
    assert "Santa could not produce a valid plan" in summary["error"]
    assert [b.agent for b in h.world.boxes if not getattr(b, "bystander", False)] == ["santa"]


# ------------------------------------------------------------------------------------- Ctrl+C in every phase
def _on(event, action, when=None, **kw):
    return lambda h: h.world.on(event, action, when=when, **kw)


def _nth(n, pred):
    """True for the ``n``-th event that matches ``pred`` (1-based)."""
    seen = []

    def when(e):
        if pred(e):
            seen.append(e)
            return len(seen) == n
        return False

    return when


LAPS = ["init_s", "plan_s", "spawn_s", "work_s", "integrate_s", "showtime_s"]

# phase -> (the step whose lap the Ctrl+C must prevent, how to press it)
CTRL_C = {
    # INIT: right after Archil created Santa, before the SDK call returned (only the label sweep can find it).
    "init-create": ("init_s", dict(setup=_on("create", "ctrl_c", lambda e: e.stage == "created" and e.box.agent == "santa"))),
    "init-repo": ("init_s", dict(setup=_on("exec", "ctrl_c", lambda e: "init -q --bare" in e.command))),
    "plan": ("plan_s", dict(faults={("planner", 1): "ctrl_c"})),
    # SPAWN: from a worker thread, as a real Ctrl+C reaches the main thread while it waits on the pool.
    "spawn-fork": ("spawn_s", dict(setup=_on("fork", "sigint", lambda e: e.stage == "created" and e.child.agent == "elf-2"))),
    "spawn-create": ("spawn_s", dict(fork=False, setup=_on("create", "sigint",
                                                            lambda e: e.stage == "created" and e.box.agent == "elf-3"))),
    "spawn-git": ("spawn_s", dict(setup=_on("exec", "sigint", lambda e: "checkout -q -B elf-1" in e.command))),
    "work-elf": ("work_s", dict(faults={("elf-2", 1): "ctrl_c"})),
    "work-elf-start": ("work_s", dict(faults={("elf-1", 1): "ctrl_c_on_start"})),
    "work-fetch": ("work_s", dict(setup=_on("exec", "ctrl_c", lambda e: "refs/remotes/origin/elf-1/store" in e.command))),
    "integrate-merge": ("integrate_s", dict(setup=_on("exec", "ctrl_c",
                                                      lambda e: "git merge --no-ff" in e.command and "elf-2/api" in e.command))),
    "integrate-heal": ("integrate_s", dict(faults={("santa", 1): "ctrl_c"})),
    # Regression: a Ctrl+C right as Santa's repair brain started used to orphan the brain process.
    "integrate-heal-start": ("integrate_s", dict(faults={("santa", 1): "ctrl_c_on_start"})),
    "integrate-tests": ("integrate_s", dict(setup=_on("exec", "ctrl_c", lambda e: e.command == "npm test"))),
    "showtime-start": ("showtime_s", dict(setup=_on("run", "ctrl_c", lambda e: e.command == "npm start"))),
    "showtime-expose": ("showtime_s", dict(setup=_on("expose", "ctrl_c", lambda e: e.port == 3000))),
    "qa": ("showtime_s", dict(faults={("qa-elf", 1): "ctrl_c"})),
    "qa-repair": ("showtime_s", dict(faults={("santa", 2): "ctrl_c"})),
    "qa-restart": ("showtime_s", dict(setup=_on("run", "ctrl_c", _nth(2, lambda e: e.command == "npm start")))),
}


@pytest.mark.parametrize("phase", list(CTRL_C))
def test_ctrl_c_cancels_and_cleans_up_everything(monkeypatch, phase):
    stopped_in, case = CTRL_C[phase]
    h = E2EHarness(monkeypatch, fork=case.get("fork", True), faults=case.get("faults", {}))
    if "setup" in case:
        case["setup"](h)
    h.run()
    summary = h.assert_clean_exit("cancelled")
    assert summary["error"] == "cancelled by user"
    assert "Cancelled. Deleting the sandboxes of job" in h.console_text()
    # The Ctrl+C really landed in that phase: earlier steps finished, that one did not.
    done = LAPS[: LAPS.index(stopped_in)]
    assert [lap for lap in LAPS if lap in summary["step_timings"]] == done, summary["step_timings"]
    if "setup" in case:
        assert h.world.fired, "the injected Ctrl+C never fired"
    for agent, attempt in case.get("faults", {}):
        assert h.claude.attempts.get(agent, 0) >= attempt, f"{agent} attempt {attempt} never ran"


def test_one_ctrl_c_during_the_report_is_swallowed(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("share", "sigint")
    h.run()
    h.assert_clean_exit("done")
    assert "Still cleaning up job" in h.console_text()


def test_a_second_ctrl_c_skips_only_the_report(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("share", "ctrl_c")
    h.run()
    summary = h.assert_clean_exit("done", report=False)
    assert h.result.report_url is None and "report_url" not in summary
    assert "Report skipped; sandboxes already cleaned up." in h.console_text()


def test_ctrl_c_while_deleting_is_ignored(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("delete", "sigint", times=-1)
    h.run()
    h.assert_clean_exit("done")
    assert len([e for e, _ in h.world.fired if e == "delete"]) == 4


def test_a_cancelled_run_never_keeps_santa_alive(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.world.on("exec", "ctrl_c", when=lambda e: "fuser -k 3000/tcp" in e.command)  # restarting the repaired app
    h.run(keep_alive_minutes=5)
    h.assert_clean_exit("cancelled")  # keep-alive is only for a finished run: Santa is deleted too


def test_ctrl_c_work_elf_start_stops_all_brains_before_sandbox_delete(monkeypatch):
    """Deterministically interleave elf-3 doing sandbox work with elf-1 firing ctrl_c_on_start."""
    h = E2EHarness(monkeypatch, faults={("elf-1", 1): "ctrl_c_on_start"})
    elf3_in_work = threading.Event()
    live_during_delete: list[tuple[list[str], list[str]]] = []

    orig_elf = h.scenario.elf

    def gated_elf(s):
        if s.agent == "elf-3":
            s.ok("board_update", status="working", summary="started before ctrl_c")
            elf3_in_work.set()
        return orig_elf(s)

    orig_popen = h.claude.Popen

    def coordinated_popen(argv, **kwargs):
        if h.claude._bridge(argv, "spy").get("agent") == "elf-1":
            assert elf3_in_work.wait(timeout=3.0), "elf-3 did not reach active sandbox work in time"
        return orig_popen(argv, **kwargs)

    def inspect_on_delete(event) -> None:
        running = [p.session.agent for p in h.claude.running()]
        alive = [p.thread.name for p in h.claude.processes if p.thread.is_alive()]
        if running or alive:
            live_during_delete.append((running, alive))

    monkeypatch.setattr(h.scenario, "elf", gated_elf)
    monkeypatch.setattr(h.claude, "Popen", coordinated_popen)
    h.world.on("delete", inspect_on_delete, times=-1)

    h.run()
    h.assert_clean_exit("cancelled")
    assert elf3_in_work.is_set()
    assert live_during_delete == []
