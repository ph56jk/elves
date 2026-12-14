"""``elves run --review`` end to end and offline, with the reviewer and revision brains as fake SUBPROCESSES.

No ``review_runner`` / ``revision_runner`` hooks: every reviewer is started by the real ``run_brain`` ->
``_run_once`` (``subprocess.Popen``) and talks to the real read-only MCP bridge, its stdout is captured into
``BrainRunResult.output`` and the verdict is parsed out of it; every revision is the author's own brain, which edits,
commits and pushes through the bridge. The fakes are in ``tests/fakes_review.py``.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from fakes import FakeArchil, MemDisk, ScriptedClient
from fakes_review import (
    EMPTY_WISH_FINDING,
    REVIEW_MARK,
    CodexSession,
    NoBrainCLIs,
    ReviewHarness,
    ReviewScenario,
    ReviewSession,
    parse_bridge_args,
    stable,
)

from elves.brains.base import bridge_args

BRANCHES = {"elf-1": "elf-1/store", "elf-2": "elf-2/api", "elf-3": "elf-3/ui"}
TASK_IDS = {"elf-1": "store", "elf-2": "api", "elf-3": "ui"}
DONE_ROWS = {agent: ("done", task, "claude", f"{task} committed and pushed") for agent, task in TASK_IDS.items()}


def review_entry(agent: str, reviewer: str, verdict: str = "approve", *, author_brain: str = "claude",
                 reviewer_brain: str = "claude", findings=(), revised: bool = False, **extra) -> dict:
    """The ``summary["reviews"]`` entry expected for ``agent``'s branch (without its wall-clock ``duration_s``)."""
    return {"agent": agent, "author_brain": author_brain, "branch": BRANCHES[agent], "task_id": TASK_IDS[agent],
            "reviewer": reviewer, "reviewer_brain": reviewer_brain, "verdict": verdict, "findings": list(findings),
            "revised": revised, **extra}


def run_review(monkeypatch, scenario: ReviewScenario | None = None, **options) -> ReviewHarness:
    h = ReviewHarness(monkeypatch, scenario=scenario or ReviewScenario())
    h.run(enable_review=True, **options)
    return h


def elf_rows(h: ReviewHarness) -> dict[str, tuple]:
    """Every non-Santa board row as ``(status, task_id, brain, summary)``."""
    return {agent: (row["status"], row.get("task_id"), row.get("brain"), row["summary"])
            for agent, row in h.board().items() if agent != "santa"}

# ----------------------------------------------------------------------------------------------- the harness itself


def test_bridge_arguments_are_parsed_like_the_cli_keeps_the_read_only_flag():
    args = bridge_args("job-1", "elf-2", "sbx-001", "/work", "/tmp/child.env", team=["elf-1", "santa"], read_only=True)
    assert parse_bridge_args(args) == {"job": "job-1", "agent": "elf-2", "sandbox": "sbx-001", "cwd": "/work",
                                       "env-file": "/tmp/child.env", "team": "elf-1,santa", "read-only": True}
    writable = bridge_args("job-1", "elf-2", "sbx-001", "/work", None, read_only=False)
    assert parse_bridge_args(writable) == {"job": "job-1", "agent": "elf-2", "sandbox": "sbx-001", "cwd": "/work"}


def test_a_read_only_session_is_refused_writes_by_the_real_read_only_mcp_server():
    from elves.bridge import READ_ONLY_TOOL_NAMES

    world = FakeArchil()
    box = world._register(name="elves-j-elf-1", labels={"app": "elves", "job": "j", "agent": "elf-1", "run": "r"},
                          mounts=[], kwargs={})
    session = ReviewSession(SimpleNamespace(world=world), kind="reviewer", prompt="", attempt=1,
                            bridge={"job": "j", "agent": "elf-2", "sandbox": box.id, "cwd": "/", "read-only": True})
    assert session.registered == frozenset(READ_ONLY_TOOL_NAMES)
    for name, args in (("bash", {"command": "touch /pwned"}), ("write_file", {"path": "pwned", "content": "x"}),
                       ("edit_file", {"path": "a", "old_string": "a", "new_string": "b"})):
        assert session.tool(name, **args) == f"Unknown tool: {name}" and session.last_error
    assert [name for name, _ in session.refused] == ["bash", "write_file", "edit_file"]
    assert box.commands == [] and "/pwned" not in box.fs  # nothing reached the sandbox
    listed = session.tool("list_files", path="/")
    assert not session.last_error and not listed.startswith("ERROR"), listed
    assert box.commands, "an allowed tool runs in the sandbox through the real BridgeCore"


def test_the_fake_codex_jsonl_is_read_by_the_real_codex_adapter_runner_and_review_parser():
    from elves.brain_runner import _ended_successfully, _tool_flight
    from elves.brains.codex import CodexAdapter
    from elves.review import parse_review_output

    session = CodexSession.__new__(CodexSession)
    session._items, session._pending, session.codex_lines, session.lines, session.proc = 0, {}, [], [], None
    session.agent, session.attempt = "elf-3", 1
    session.emit({"type": "system", "subtype": "init"})
    session.emit({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__elves__read_file", "input": {"path": "src/api.js"}}]}})
    session.emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1\tx"}]}})
    session.emit({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t2", "name": "mcp__elves__bash", "input": {"command": "ls"}}]}})
    session.emit({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t2", "content": "Unknown tool: bash", "is_error": True}]}})
    session.emit({"type": "result", "is_error": False, "result": json.dumps({"verdict": "approve", "findings": []})})
    events = [e for line in session.codex_lines for e in CodexAdapter().parse_event(line)]
    assert [(e.kind, e.tool, e.ok) for e in events] == [
        ("tool_use", "read_file", True), ("tool_use", "bash", False), ("text", "", True), ("result", "", True)]
    flights = [_tool_flight(json.loads(line)) for line in session.codex_lines]
    assert sum(started for started, _ in flights) == sum(finished for _, finished in flights) == 2
    assert _ended_successfully(session.codex_lines)
    assert parse_review_output("\n".join(session.codex_lines)).verdict == "approve"


# ------------------------------------------------------------------------------------------------- --mock --review


def test_mock_run_with_review_starts_no_reviewer_brain_and_warns_once(monkeypatch):
    """Mock elves have no brain to review: ``--mock --review`` must not start ``claude -p`` reviewers on the laptop."""
    from rich.console import Console

    from elves import orchestrator
    from elves.brain_runner import BrainRunResult
    from elves.config import Settings
    from elves.mock_elf import build_mock_plan

    clis = NoBrainCLIs().install(monkeypatch)
    two_waves = build_mock_plan("Build a tiny wish list app", 2)
    two_waves.tasks[1].depends_on = ["api"]  # the UI waits for the API: two waves, so two chances to review
    monkeypatch.setattr(orchestrator, "build_mock_plan", lambda task, n: two_waves)
    waves: list[list[str]] = []

    def mock_elves(specs, disk, job_id, cancel=None, **_kwargs):  # the mock elves pushed their branches
        waves.append([spec.agent for spec in specs])
        return {spec.agent: BrainRunResult(agent=spec.agent, exit_code=0, tool_calls=2) for spec in specs}

    monkeypatch.setattr(orchestrator, "run_brains_parallel", mock_elves)
    out = io.StringIO()
    result = orchestrator.run_job(
        Settings(), "Build a tiny wish list app", elves=2, mock=True, enable_review=True, soft_cross_elf=False,
        client=ScriptedClient({}), disk=MemDisk(), verify_url=False, keep_alive_minutes=0, live_interval=0.05,
        console=Console(file=out, width=240, color_system=None))

    assert result.status == "done", result.error
    assert waves == [["elf-1"], ["elf-2"]]
    assert clis.calls == []  # no reviewer brain (nor any other CLI) was started
    assert result.reviews == []
    assert out.getvalue().count("--review is ignored with --mock") == 1, out.getvalue()


# ---------------------------------------------------------------------------------------------- the shared board


def test_reviewers_cannot_rewrite_the_board_and_a_revised_author_ends_done(monkeypatch):
    """A reviewer runs under another slot's name: its board_update would overwrite that slot's finished row."""
    h = run_review(monkeypatch, ReviewScenario(reviewer_side_effects=True, reviews={"elf-2": "request_changes"}))
    h.assert_clean_exit("done")

    # board_update is refused like every tool the read-only bridge does not register, and no longer offered...
    assert [e["board_update"] for e in h.scen.review_log] == ["Unknown tool: board_update"] * 3
    assert all("board_update" not in e["offered"] + e["registered"] for e in h.scen.review_log)
    # ...while the chat stays open to reviewers
    assert [(m["agent"], m["message"]) for m in h.chat() if "I am reviewing" in m["message"]] == [
        ("elf-2", "@elf-1 I am reviewing elf-1/store now."), ("elf-1", "@elf-2 I am reviewing elf-2/api now."),
        ("elf-1", "@elf-3 I am reviewing elf-3/ui now.")]
    # every slot shows its own finished task, also elf-2, whose revision brain rewrote its row without the task
    (revision,) = h.scen.revision_log
    assert revision["agent"] == "elf-2" and revision["pushed"]
    assert elf_rows(h) == DONE_ROWS


# ------------------------------------------------------------------------------------------------ reviewer faults
ZERO_TOOLS_REASON = "reviewer finished without calling any Elves tool (did the read-only MCP bridge start?)"


def test_a_reviewer_that_called_no_tool_is_skipped_not_trusted(monkeypatch):
    """A reviewer that read nothing (its bridge never came up) and still answers approve has not reviewed anything."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "zero_tools"}))
    h.assert_clean_exit("done")

    by_author = h.reviews()
    assert by_author["elf-2"]["verdict"] == "skipped" and by_author["elf-2"]["findings"] == []
    assert by_author["elf-2"]["skipped_reason"] == ZERO_TOOLS_REASON
    (proc,) = h.reviewer_procs("elf-2")
    assert proc.returncode == 0 and proc.session.tool_calls == 0  # it exited cleanly with a verdict, but read nothing
    assert by_author["elf-1"]["verdict"] == by_author["elf-3"]["verdict"] == "approve"
    assert h.scen.revision_log == []
    assert f"Review skipped for elf-2/api (claude): {ZERO_TOOLS_REASON}" in [m["message"] for m in h.chat()]
    assert f"Review skipped for elf-2/api (claude): {ZERO_TOOLS_REASON}" in h.console_text()


# ------------------------------------------------------------------------------------------------------ Ctrl+C


def test_ctrl_c_during_the_revision_cancels_cleanly_and_keeps_the_finished_review(monkeypatch):
    """The review finished and asked for changes; a Ctrl+C in the revision round must not erase that verdict."""
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, findings={"elf-2": [EMPTY_WISH_FINDING]},
                              revisions={"elf-2": "ctrl_c"})
    h = run_review(monkeypatch, scenario)
    summary = h.assert_clean_exit("cancelled")

    assert [stable(e) for e in summary["reviews"]] == [
        review_entry("elf-1", "elf-2"),
        review_entry("elf-2", "elf-1", "request_changes", findings=[EMPTY_WISH_FINDING], revision_cancelled=True),
    ]
    (proc,) = h.revision_procs()
    assert proc.session.agent == "elf-2" and proc.signals == ["SIGTERM"] and proc.returncode == -15
    assert [e["author"] for e in h.scen.review_log] == ["elf-1", "elf-2"]  # elf-3 was never reviewed
    origin_head = next(e["origin_head"] for e in h.scen.review_log if e["author"] == "elf-2")
    assert h.world.job_repo(h.job_id).refs["elf-2/api"] == origin_head  # the revision pushed nothing
    assert summary["merged_branches"] == []
    assert '<span class="pill failed">request_changes</span>' in h.report_html()


# ------------------------------------------------------------------------------------------------ revision faults


def test_a_revision_that_pushes_nothing_is_not_reported_as_revised(monkeypatch):
    """The revision brain exits 0 without pushing: the branch Santa merges is the reviewed one, not a revised one."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "noop"}))
    summary = h.assert_clean_exit("done")

    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is False
    assert entry["revision_reason"] == "the revision pushed no new commit to origin/elf-2/api"
    (proc,) = h.revision_procs()
    assert proc.returncode == 0  # the revision brain itself reported success
    origin_head = next(e["origin_head"] for e in h.scen.review_log if e["author"] == "elf-2")
    assert h.world.job_repo(h.job_id).refs["elf-2/api"] == origin_head
    assert [c.split(" ", 1)[1] for c in summary["commits_by_agent"]["elf-2"]] == ["feat: http api server"]
    assert REVIEW_MARK not in h.main_tree()["server.js"]
    assert "elf-2/api" in summary["merged_branches"]


@pytest.mark.parametrize(("outcome", "error"), [("crash", "exit code 139: "), ("fail", "exit code 1: ")])
def test_a_failed_revision_is_reported_and_the_author_row_is_restored(monkeypatch, outcome, error):
    """The revision brain set its row to working, then crashed or gave up: say so, and show the finished task."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": outcome}))
    summary = h.assert_clean_exit("done")

    assert f"Revision failed for elf-2/api: {error}" in h.console_text()
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is False
    assert entry["revision_reason"].startswith(error)
    (said,) = [m["message"] for m in h.chat() if m["agent"] == "santa" and "revision of elf-2/api" in m["message"]]
    assert said == f"@elf-2 your revision of elf-2/api failed: {entry['revision_reason']}. Santa merges the branch as it stands."
    (proc,) = h.revision_procs()
    assert proc.returncode == int(error.split()[2].rstrip(":"))
    assert elf_rows(h)["elf-2"] == DONE_ROWS["elf-2"]  # not the "working" row the revision brain left
    assert "elf-2/api" in summary["merged_branches"] and REVIEW_MARK not in h.main_tree()["server.js"]


def test_the_final_verdict_wins_over_a_draft_written_on_the_way(monkeypatch):
    """The reviewer writes a draft request_changes, reads on, and approves: no revision may run on the draft."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-3": "draft_then_final"}))
    h.assert_clean_exit("done")

    assert stable(h.reviews()["elf-3"]) == review_entry("elf-3", "elf-1")
    (proc,) = h.reviewer_procs("elf-3")
    assert "draft: the tests look thin" in "\n".join(proc.session.lines)  # the draft was in the reviewer's output
    assert h.scen.revision_log == [] and h.revision_procs() == []
    assert "Review (claude) approved elf-3/ui." in [m["message"] for m in h.chat()]
