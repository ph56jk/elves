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
from fakes import QA_FIX_NEW, FakeArchil, MemDisk, ScriptedClient
from fakes_review import (
    EMPTY_WISH_FINDING,
    REVIEW_MARK,
    REVIEW_PROMPT_MARK,
    WRITE_TOOLS,
    CodexSession,
    NoBrainCLIs,
    ReviewHarness,
    ReviewScenario,
    ReviewSession,
    SoloScenario,
    parse_bridge_args,
    stable,
)

from elves.brains.base import bridge_args
from elves.bridge import READ_ONLY_TOOL_NAMES

BRANCHES = {"elf-1": "elf-1/store", "elf-2": "elf-2/api", "elf-3": "elf-3/ui"}
TASK_IDS = {"elf-1": "store", "elf-2": "api", "elf-3": "ui"}
OWNS = {task["agent"]: task["owns"] for task in ReviewScenario.TASKS}
DONE_ROWS = {agent: ("done", task, "claude", f"{task} committed and pushed") for agent, task in TASK_IDS.items()}
CLAUDE_REVIEWERS = {"elf-1": "elf-2", "elf-2": "elf-1", "elf-3": "elf-1"}  # author -> reviewer on a 3-claude team
EMPTY_WISH_LINE = ("high", "src/api.js", 8, "POST /api/wishes accepts an empty wish")  # as the revision prompt has it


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


def santa_said(h: ReviewHarness) -> list[str]:
    return [m["message"] for m in h.chat() if m["agent"] == "santa"]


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


# --------------------------------------------------------------------------------------------- the review round


def test_every_branch_is_approved_by_another_claude_slot_and_nothing_is_revised(monkeypatch):
    h = run_review(monkeypatch)
    summary = h.assert_clean_exit("done")

    assert [stable(e) for e in summary["reviews"]] == [review_entry(a, r) for a, r in CLAUDE_REVIEWERS.items()]
    # each reviewer: a read-only brain on the AUTHOR's sandbox, offered and given only the read-only tools...
    assert [(e["reviewer"], e["author"], e["box"], e["brain"], e["read_only"]) for e in h.scen.review_log] == [
        (r, a, a, "claude", True) for a, r in CLAUDE_REVIEWERS.items()]
    assert all(e["registered"] == sorted(READ_ONLY_TOOL_NAMES) for e in h.scen.review_log)
    assert all(e["offered"] == ["read_file", "list_files", "grep", "chat_read", "chat_say"] for e in h.scen.review_log)
    # ...that read every file the author owns, and answered on stdout
    assert [e["owned"] for e in h.scen.review_log] == [OWNS[a] for a in CLAUDE_REVIEWERS]
    assert [[args["path"] for name, args, _ in s.transcript if name == "read_file"] for s in h.sessions("reviewer")] == [
        OWNS[a] for a in CLAUDE_REVIEWERS]
    assert [(p.returncode, p.signals) for p in h.processes() if p.session.kind == "reviewer"] == [(0, [])] * 3
    assert h.revision_procs() == [] and h.scen.revision_log == []

    assert [m for m in santa_said(h) if m.startswith("Review")] == [
        f"Review (claude) approved {b}." for b in BRANCHES.values()]
    assert [ln.strip() for ln in h.console_text().splitlines() if ln.strip().startswith("review (")] == [
        f"review (claude): approved {b}" for b in BRANCHES.values()]
    assert elf_rows(h) == DONE_ROWS
    assert summary["merged_branches"] == list(BRANCHES.values()) and summary["tests_passed"] is True
    assert [r["passed"] for r in summary["qa_rounds"]] == [False, True]  # approvals change nothing: QA finds the bug
    html = h.report_html()
    assert "<h2>Reviews</h2>" in html and html.count('<span class="pill done">approve</span>') == 3


def test_request_changes_runs_one_revision_by_the_author_and_the_fix_reaches_main(monkeypatch):
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, findings={"elf-2": [EMPTY_WISH_FINDING]})
    h = run_review(monkeypatch, scenario)
    summary = h.assert_clean_exit("done")

    assert [stable(e) for e in summary["reviews"]] == [
        review_entry("elf-1", "elf-2"),
        review_entry("elf-2", "elf-1", "request_changes", findings=[EMPTY_WISH_FINDING], revised=True),
        review_entry("elf-3", "elf-1"),
    ]
    # exactly one revision: the author's own writable brain, on its own sandbox, given the reviewer's findings
    (revision,) = h.scen.revision_log
    assert {key: revision[key] for key in ("agent", "brain", "box", "read_only", "reviewer", "reviewer_brain",
                                           "branch", "findings", "owned", "pushed")} == {
        "agent": "elf-2", "brain": "claude", "box": "elf-2", "read_only": False, "reviewer": "elf-1",
        "reviewer_brain": "claude", "branch": "elf-2/api", "findings": [EMPTY_WISH_LINE], "owned": OWNS["elf-2"],
        "pushed": True}
    (proc,) = h.revision_procs()
    assert (proc.session.kind, proc.returncode, proc.signals) == ("elf", 0, [])
    # the fix is on main, so QA passes its first round and Santa has nothing to repair after it
    assert QA_FIX_NEW in h.main_tree()["src/api.js"]
    assert [r["passed"] for r in summary["qa_rounds"]] == [True] and summary["qa_heal_rounds"] == 0
    assert [c.split(" ", 1)[1] for c in summary["commits_by_agent"]["elf-2"]] == [
        "fix: address the review of elf-2/api", "feat: http api server"]
    assert summary["merged_branches"] == list(BRANCHES.values())

    assert "@elf-2 review (claude) requested changes on elf-2/api: POST /api/wishes accepts an empty wish" in santa_said(h)
    assert any(m["agent"] == "elf-2" and m["message"].startswith(
        "@santa addressed the review findings on elf-2/api. [pushed elf-2@") for m in h.chat())
    assert "review (claude): requested changes on elf-2/api" in h.console_text()
    assert elf_rows(h) == DONE_ROWS
    html = h.report_html()
    assert '<span class="pill failed">request_changes</span>' in html and "POST /api/wishes accepts an empty wish" in html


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


def test_a_crashing_reviewer_and_a_malformed_verdict_are_skipped_and_the_run_goes_on(monkeypatch):
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-1": "crash", "elf-3": "malformed"}))
    summary = h.assert_clean_exit("done")

    by_author = h.reviews()
    assert by_author["elf-1"]["skipped_reason"].startswith("exit code 139: ")
    assert by_author["elf-3"]["skipped_reason"] == "Reviewer output did not contain a valid JSON object with 'verdict'."
    for author in ("elf-1", "elf-3"):
        entry = stable(by_author[author])
        reason = entry.pop("skipped_reason")
        assert entry == review_entry(author, CLAUDE_REVIEWERS[author], "skipped")
        assert f"Review skipped for {BRANCHES[author]} (claude): {reason}" in santa_said(h)
        assert f"Review skipped for {BRANCHES[author]} (claude): {reason}" in h.console_text()
    assert stable(by_author["elf-2"]) == review_entry("elf-2", "elf-1")  # the other review still lands
    assert [p.returncode for p in h.reviewer_procs("elf-1")] == [139]
    assert h.scen.revision_log == []
    assert summary["merged_branches"] == list(BRANCHES.values()) and summary["tests_passed"] is True
    assert h.report_html().count('<span class="pill working">skipped</span>') == 2


def test_a_reviewer_that_never_finishes_is_stopped_at_the_review_timeout(monkeypatch):
    """One elf, so one reviewer: whatever the machine's speed, the only outcome is the timeout."""
    h = run_review(monkeypatch, SoloScenario(qa_bug=False, reviews={"elf-1": "timeout"}), team="claude:1",
                   review_timeout=1)
    summary = h.assert_clean_exit("done")

    (entry,) = summary["reviews"]
    assert stable(entry) == {
        "agent": "elf-1", "author_brain": "claude", "branch": "elf-1", "task_id": "app", "reviewer": "reviewer-elf-1",
        "reviewer_brain": "claude", "verdict": "skipped", "findings": [], "revised": False,
        "skipped_reason": "timed out after 1s"}
    (proc,) = h.reviewer_procs("elf-1")
    assert proc.signals == ["SIGTERM"] and proc.returncode == -15  # stopped by the runner, not finished
    assert "Review skipped for elf-1 (claude): timed out after 1s" in santa_said(h)
    assert summary["merged_branches"] == ["elf-1"] and summary["tests_passed"] is True


def test_the_final_verdict_wins_over_a_draft_written_on_the_way(monkeypatch):
    """The reviewer writes a draft request_changes, reads on, and approves: no revision may run on the draft."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-3": "draft_then_final"}))
    h.assert_clean_exit("done")

    assert stable(h.reviews()["elf-3"]) == review_entry("elf-3", "elf-1")
    (proc,) = h.reviewer_procs("elf-3")
    assert "draft: the tests look thin" in "\n".join(proc.session.lines)  # the draft was in the reviewer's output
    assert h.scen.revision_log == [] and h.revision_procs() == []
    assert "Review (claude) approved elf-3/ui." in [m["message"] for m in h.chat()]


# ------------------------------------------------------------------------------------------------------ Ctrl+C


def test_ctrl_c_during_a_review_cancels_cleanly_and_keeps_the_reviews_that_finished(monkeypatch):
    """elf-2's reviewer presses Ctrl+C: elf-1's finished review stays, elf-2's is not recorded, elf-3's never runs."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "ctrl_c"}))
    summary = h.assert_clean_exit("cancelled")

    assert [stable(e) for e in summary["reviews"]] == [review_entry("elf-1", "elf-2")]
    assert [e["author"] for e in h.scen.review_log] == ["elf-1", "elf-2"]
    (proc,) = h.reviewer_procs("elf-2")
    assert proc.session.agent == "elf-1" and proc.signals == ["SIGTERM"] and proc.returncode == -15
    assert h.reviewer_procs("elf-3") == [] and h.revision_procs() == []
    assert summary["merged_branches"] == []
    assert elf_rows(h) == DONE_ROWS
    assert '<span class="pill done">approve</span>' in h.report_html()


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


WAVE_FETCH = "for i in $(seq 1 30); do if git fetch -q --prune origin"  # Santa's fetch after each wave
REVIEW_WAIT = "for i in $(seq 1 30); do git fetch -q origin elf-2/api; "  # Santa's wait for a revision's push
READ_HEAD = "git rev-parse --verify --quiet refs/remotes/origin/elf-2/api"  # also Santa's merge-time check
AUTHOR_READ = "git --git-dir=/workshop/repo.git rev-parse --verify --quiet refs/heads/elf-2/api"  # in elf-2's sandbox
UNREAD = "could not read elf-2/api in the shared repo from elf-2's sandbox to check whether the revision pushed"


def test_a_revision_whose_push_shows_late_on_santas_mount_is_reported_revised(monkeypatch):
    """The author's push reaches Santa's mount one fetch late, as a push from another sandbox can: Santa waits for the
    commit the author pushed, so the report says revised, as main does."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "fix_late"}))
    summary = h.assert_clean_exit("done")

    assert [name for name, _ in h.world.lagged_fetches] == ["elf-2/api"]  # one fetch still saw the reviewed commit
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is True and "revision_reason" not in entry
    assert "fix: address the review of elf-2/api" in [c.split(" ", 1)[1] for c in summary["commits_by_agent"]["elf-2"]]
    assert any(REVIEW_MARK in text for text in h.main_tree().values())


def test_a_revision_whose_push_never_shows_on_santas_mount_says_so(monkeypatch):
    """The revision's push stays hidden from all 30 of Santa's fetches while it waits: not revised, and the reason
    names the commit the author pushed and the one Santa still sees, and says the merge may still take it (here it
    does: by the merge the push has reached Santa's mount)."""
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "fix_unseen"})
    h = run_review(monkeypatch, scenario)
    h.assert_clean_exit("done")

    reviewed = next(e["origin_head"] for e in scenario.review_log if e["author"] == "elf-2")
    pushed = h.world.job_repo(h.job_id).refs["elf-2/api"]
    assert pushed != reviewed and h.world.lagged_fetches == [("elf-2/api", reviewed)] * 30
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is False
    assert entry["revision_reason"] == (
        f"the revision pushed {pushed[:7]}, but Santa's origin/elf-2/api still shows {reviewed[:7]} after the wait "
        "(the merge may still take it)"
    )
    assert any(REVIEW_MARK in text for text in h.main_tree().values())


def test_a_stale_santa_head_never_makes_a_revision_that_pushed_nothing_count(monkeypatch):
    """When the reviews start, Santa's origin/<branch> still shows an earlier commit (the author's last push reached
    Santa's mount late), and the revision then pushes nothing. Santa's view moves during the revision, but the
    branch as the author's sandbox shows it does not: no revision."""
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "noop"})
    h = ReviewHarness(monkeypatch, scenario=scenario)
    seen = {}

    def show_an_earlier_commit(ev) -> None:  # Santa's wave fetch sees elf-2/api where it started: main's commit
        repo = next(r for r in h.world.repos.values() if "elf-2/api" in r.refs)
        seen["base"] = repo.refs["main"]
        repo.lagged["elf-2/api"] = [repo.refs["main"], 1]

    h.world.on("exec", show_an_earlier_commit,
               when=lambda ev: ev.box.agent == "santa" and ev.command.startswith(WAVE_FETCH))
    h.run(enable_review=True)
    h.assert_clean_exit("done")

    assert h.world.lagged_fetches == [("elf-2/api", seen["base"])]
    assert [e["outcome"] for e in scenario.revision_log] == ["noop"]
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is False
    assert entry["revision_reason"] == "the revision pushed no new commit to origin/elf-2/api"


def _read_in_review(scenario, box: str, command: str):
    def when(ev) -> bool:
        reviewed = any(e["author"] == "elf-2" for e in scenario.review_log)
        return reviewed and ev.box.agent == box and ev.command == command
    return when


def test_unreadable_origin_heads_never_count_as_a_revision(monkeypatch):
    """Neither Santa's origin/<branch> before the revision nor the branch as the author's sandbox shows it can be
    read, and the revision pushes nothing: an unknown head is not a moved one, so it is not reported as revised."""
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "noop"})
    h = ReviewHarness(monkeypatch, scenario=scenario)
    h.world.on("exec", RuntimeError("exec failed"), when=_read_in_review(scenario, "santa", READ_HEAD))  # before
    h.world.on("exec", RuntimeError("exec failed"), when=_read_in_review(scenario, "elf-2", AUTHOR_READ), times=2)
    h.run(enable_review=True)
    h.assert_clean_exit("done")

    assert [e["outcome"] for e in scenario.revision_log] == ["noop"]
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is False
    assert entry["revision_reason"] == UNREAD
    fired = [(info["box"].split("[")[0], info["command"]) for event, info in h.world.fired if event == "exec"]
    assert fired == [("santa", READ_HEAD), ("elf-2", AUTHOR_READ), ("elf-2", AUTHOR_READ)]


def test_a_revision_pushed_by_path_is_reported_revised(monkeypatch):
    """The revision pushes to the shared repo by its path, not `origin`: real git then leaves the author's
    refs/remotes/origin/<branch> where it was, but the branch moved and the merge takes the fix. Santa reads the
    branch in the shared repo from the author's sandbox, so the report says revised, as main does."""
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "fix_by_path"}))
    h.assert_clean_exit("done")

    entry = h.reviews()["elf-2"]
    assert entry["revised"] is True and "revision_reason" not in entry
    assert any(REVIEW_MARK in text for text in h.main_tree().values())


def test_a_stale_santa_head_and_an_unreadable_author_head_never_count_a_revision_that_pushed_nothing(monkeypatch):
    """Santa's origin/<branch> is stale when the reviews start, the revision pushes nothing, and the branch can no longer
    be read in the author's sandbox afterwards. Santa's own view moved, but only to the head the author showed before
    the revision: no revision."""
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "noop"})
    h = ReviewHarness(monkeypatch, scenario=scenario)

    def show_an_earlier_commit(ev) -> None:
        repo = next(r for r in h.world.repos.values() if "elf-2/api" in r.refs)
        repo.lagged["elf-2/api"] = [repo.refs["main"], 1]

    h.world.on("exec", show_an_earlier_commit,
               when=lambda ev: ev.box.agent == "santa" and ev.command.startswith(WAVE_FETCH))
    revised = _read_in_review(scenario, "elf-2", AUTHOR_READ)
    h.world.on("exec", RuntimeError("exec failed"), when=lambda ev: revised(ev) and bool(scenario.revision_log))
    h.run(enable_review=True)
    h.assert_clean_exit("done")

    fired = [(info["box"].split("[")[0], info["command"]) for event, info in h.world.fired if event == "exec"]
    assert fired.count(("elf-2", AUTHOR_READ)) == 1  # the author's read after the revision
    assert [name for name, _ in h.world.lagged_fetches] == ["elf-2/api"]  # Santa's wave fetch saw main's commit
    entry = h.reviews()["elf-2"]
    assert [e["outcome"] for e in scenario.revision_log] == ["noop"]
    assert entry["revised"] is False
    assert entry["revision_reason"] == UNREAD


def test_a_wait_that_saw_the_pushed_commit_counts_even_when_the_last_read_fails(monkeypatch):
    """Santa's wait loop exits 0 only once its origin/<branch> is the commit the author pushed: a failed read of it
    right after does not undo that."""
    h = ReviewHarness(monkeypatch, scenario=ReviewScenario(reviews={"elf-2": "request_changes"}))
    waited: list[str] = []
    h.world.on("exec", waited.append,
               when=lambda ev: ev.box.agent == "santa" and ev.command.startswith(REVIEW_WAIT))
    h.world.on("exec", RuntimeError("exec failed"), times=1,
               when=lambda ev: bool(waited) and ev.box.agent == "santa" and ev.command == READ_HEAD)
    h.run(enable_review=True)
    h.assert_clean_exit("done")

    fired = [(info["box"].split("[")[0], info["command"]) for event, info in h.world.fired if event == "exec"]
    assert ("santa", READ_HEAD) in fired and len(waited) == 1  # the wait ran; the read right after it failed
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is True and "revision_reason" not in entry


@pytest.mark.parametrize(("fault", "status"), [(KeyboardInterrupt, "cancelled"), (OSError, "done")])
def test_a_failed_board_restore_after_the_revision_keeps_the_review(monkeypatch, fault, status):
    """Writing the author's finished row back after its revision fails (a disk error, or a Ctrl+C right there): the
    finished review and its revision stay recorded, and a disk error does not fail the run."""
    import elves.orchestrator as orchestrator

    scenario = ReviewScenario(reviews={"elf-2": "request_changes"})
    real_update_board, failed = orchestrator._update_board, []

    def update_board(disk, job_id, agent, row_status, row_summary, **kwargs):
        if agent == "elf-2" and row_status == "done" and not failed and any(e.get("pushed") for e in scenario.revision_log):
            failed.append(agent)
            raise fault("the board write failed")
        return real_update_board(disk, job_id, agent, row_status, row_summary, **kwargs)

    monkeypatch.setattr(orchestrator, "_update_board", update_board)
    h = run_review(monkeypatch, scenario)
    h.assert_clean_exit(status)

    assert failed == ["elf-2"]
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is True


@pytest.mark.parametrize(("post", "fault", "status"), [
    ("approved elf-2/api", OSError, "done"),
    ("approved elf-2/api", KeyboardInterrupt, "cancelled"),
    ("requested changes on elf-2/api", OSError, "done"),
    ("requested changes on elf-2/api", KeyboardInterrupt, "cancelled"),
])
def test_a_failed_verdict_post_keeps_the_review(monkeypatch, post, fault, status):
    """Santa's chat post of a verdict fails (a disk error, or a Ctrl+C right there): the review stays recorded and a
    disk error does not fail the run. After a failed requested-changes post the revision still runs; a Ctrl+C there
    cancels it, and the review is kept."""
    import elves.orchestrator as orchestrator

    verdict = "approve" if post.startswith("approved") else "request_changes"
    real_post_chat, failed = orchestrator.post_chat, []

    def post_chat(disk, job_id, author, text, *args, **kwargs):
        if author == "santa" and post in text and not failed:
            failed.append(text)
            raise fault("the chat write failed")
        return real_post_chat(disk, job_id, author, text, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "post_chat", post_chat)
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": verdict}))
    h.assert_clean_exit(status)

    assert len(failed) == 1
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == verdict
    if verdict == "request_changes":
        assert entry["revised"] is (fault is OSError)
        assert entry.get("revision_cancelled", False) is (fault is KeyboardInterrupt)


@pytest.mark.parametrize(("fault", "status"), [(KeyboardInterrupt, "cancelled"), (OSError, "done")])
def test_a_failed_post_about_a_failed_revision_keeps_the_review(monkeypatch, fault, status):
    """The revision fails, and Santa's chat post saying so fails too (a disk error, or a Ctrl+C right there, which the
    warning printed just before invites): the review and the revision's failure stay recorded."""
    import elves.orchestrator as orchestrator

    real_post_chat, failed = orchestrator.post_chat, []

    def post_chat(disk, job_id, author, text, *args, **kwargs):
        if author == "santa" and "your revision of elf-2/api failed" in text and not failed:
            failed.append(text)
            raise fault("the chat write failed")
        return real_post_chat(disk, job_id, author, text, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "post_chat", post_chat)
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "fail"}))
    h.assert_clean_exit(status)

    assert len(failed) == 1
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is False and entry["revision_reason"]


@pytest.mark.parametrize(("where", "line", "revision"), [
    ("print_detail", "requested changes on elf-2/api", "fix"),
    ("print_warning", "Revision failed for elf-2/api", "fail"),
], ids=["requested-changes-line", "revision-failed-warning"])
def test_a_ctrl_c_at_a_console_line_of_the_review_keeps_the_review(monkeypatch, where, line, revision):
    """A Ctrl+C right at the "requested changes" line, or at the "Revision failed" warning (which invites one): the run
    is cancelled and the finished review stays recorded."""
    import elves.orchestrator as orchestrator

    real, pressed = getattr(orchestrator, where), []

    def ctrl_c_at_the_line(console, text, *args, **kwargs):
        if line in text and not pressed:
            pressed.append(text)
            raise KeyboardInterrupt()
        return real(console, text, *args, **kwargs)

    monkeypatch.setattr(orchestrator, where, ctrl_c_at_the_line)
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": revision}))
    h.assert_clean_exit("cancelled")

    assert len(pressed) == 1
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is False


def test_a_console_error_at_the_requested_changes_line_still_runs_the_revision(monkeypatch):
    """Printing "requested changes" fails (say, a closed console): that line is best effort, so the revision still runs
    and its fix is reported."""
    import elves.orchestrator as orchestrator

    real = orchestrator.print_detail

    def print_detail(console, text, *args, **kwargs):
        if "requested changes on elf-2/api" in text:
            raise OSError("the console write failed")
        return real(console, text, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "print_detail", print_detail)
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"})
    h = run_review(monkeypatch, scenario)
    h.assert_clean_exit("done")

    assert [e["outcome"] for e in scenario.revision_log] == ["fix"]
    entry = h.reviews()["elf-2"]
    assert entry["revised"] is True and "revision_reason" not in entry


def test_a_ctrl_c_while_the_failed_revision_is_redacted_keeps_the_review(monkeypatch):
    """The revision fails, and a Ctrl+C lands while Elves redacts its error for the warning: the run is cancelled and
    the finished review stays recorded, with the type of the failure as its reason."""
    import elves.orchestrator as orchestrator

    real, pressed = orchestrator.redact_secrets, []

    def ctrl_c_in_the_redaction(text, *args, **kwargs):
        if "I could not address the review findings" in str(text) and not pressed:
            pressed.append(text)
            raise KeyboardInterrupt()
        return real(text, *args, **kwargs)

    monkeypatch.setattr(orchestrator, "redact_secrets", ctrl_c_in_the_redaction)
    h = run_review(monkeypatch, ReviewScenario(reviews={"elf-2": "request_changes"}, revisions={"elf-2": "fail"}))
    h.assert_clean_exit("cancelled")

    assert len(pressed) == 1
    entry = h.reviews()["elf-2"]
    assert entry["verdict"] == "request_changes" and entry["revised"] is False
    assert entry["revision_reason"] == "RuntimeError", entry  # the brain's error, redacted only after the record


# ------------------------------------------------------------------------------------------------------- teams
UI_FINDING = {"file": "public/app.js", "line": 1, "severity": "medium", "summary": "Add a review marker comment"}


def test_a_mixed_team_reviews_every_branch_with_the_other_brain_read_only(monkeypatch):
    scenario = ReviewScenario(reviews={"elf-2": "request_changes", "elf-3": "request_changes"},
                              findings={"elf-2": [EMPTY_WISH_FINDING]}, reviewer_tries_writes=True)
    h = run_review(monkeypatch, scenario, team="claude:2,codex:1")
    summary = h.assert_clean_exit("done")

    assert summary["team"] == {"elf-1": "claude", "elf-2": "claude", "elf-3": "codex"}
    assert [stable(e) for e in summary["reviews"]] == [
        review_entry("elf-1", "elf-3", reviewer_brain="codex"),
        review_entry("elf-2", "elf-3", "request_changes", reviewer_brain="codex", findings=[EMPTY_WISH_FINDING],
                     revised=True),
        review_entry("elf-3", "elf-1", "request_changes", author_brain="codex", findings=[UI_FINDING], revised=True),
    ]
    # every reviewer is the other brain kind, on the author's sandbox, behind the read-only bridge
    assert [(e["author"], e["reviewer"], e["brain"], e["box"], e["read_only"]) for e in h.scen.review_log] == [
        ("elf-1", "elf-3", "codex", "elf-1", True), ("elf-2", "elf-3", "codex", "elf-2", True),
        ("elf-3", "elf-1", "claude", "elf-3", True)]
    refused = [(tool, f"Unknown tool: {tool}") for tool in WRITE_TOOLS]
    assert [(e["refused"], e["branch_unchanged"]) for e in h.scen.review_log] == [(refused, True)] * 3
    # the codex reviewer is `codex exec -s read-only` with the read-only bridge (FakeCodex checks every other flag)
    codex_reviews = [i for i in h.codex.invocations if REVIEW_PROMPT_MARK in i["prompt"]]
    assert [(i["agent"], i["read_only"], i["argv"][i["argv"].index("-s") + 1]) for i in codex_reviews] == [
        ("elf-3", True, "read-only")] * 2
    # each revision is the AUTHOR's brain kind, writable, on its own sandbox
    assert [(r["agent"], r["brain"], r["box"], r["read_only"], r["reviewer_brain"]) for r in h.scen.revision_log] == [
        ("elf-2", "claude", "elf-2", False, "codex"), ("elf-3", "codex", "elf-3", False, "claude")]
    tree = h.main_tree()
    assert QA_FIX_NEW in tree["src/api.js"] and tree["public/app.js"].rstrip().endswith(REVIEW_MARK)
    assert [r["passed"] for r in summary["qa_rounds"]] == [True]
    assert elf_rows(h) == {**DONE_ROWS, "elf-3": ("done", "ui", "codex", "ui committed and pushed")}


def test_an_all_codex_team_is_reviewed_by_another_codex_slot(monkeypatch):
    scenario = ReviewScenario(reviews={"elf-2": "request_changes"}, findings={"elf-2": [EMPTY_WISH_FINDING]})
    h = run_review(monkeypatch, scenario, team="codex:3")
    summary = h.assert_clean_exit("done")

    codex = {"author_brain": "codex", "reviewer_brain": "codex"}
    assert [stable(e) for e in summary["reviews"]] == [
        review_entry("elf-1", "elf-2", **codex),
        review_entry("elf-2", "elf-1", "request_changes", findings=[EMPTY_WISH_FINDING], revised=True, **codex),
        review_entry("elf-3", "elf-1", **codex),
    ]
    assert [(e["reviewer"], e["brain"], e["box"], e["read_only"]) for e in h.scen.review_log] == [
        ("elf-2", "codex", "elf-1", True), ("elf-1", "codex", "elf-2", True), ("elf-1", "codex", "elf-3", True)]
    assert not any(REVIEW_PROMPT_MARK in s.prompt for s in h.claude.sessions)  # no claude reviewer on a codex team
    assert [(r["agent"], r["brain"], r["read_only"]) for r in h.scen.revision_log] == [("elf-2", "codex", False)]
    assert QA_FIX_NEW in h.main_tree()["src/api.js"] and [r["passed"] for r in summary["qa_rounds"]] == [True]


@pytest.mark.parametrize("brain", ["claude", "codex"])
def test_a_one_elf_team_is_reviewed_by_reviewer_elf_1(monkeypatch, brain):
    h = run_review(monkeypatch, SoloScenario(qa_bug=False, reviews={"elf-1": "request_changes"}), team=f"{brain}:1")
    summary = h.assert_clean_exit("done")

    store_finding = {"file": "src/store.js", "line": 1, "severity": "medium", "summary": "Add a review marker comment"}
    (entry,) = summary["reviews"]
    assert stable(entry) == {
        "agent": "elf-1", "author_brain": brain, "branch": "elf-1", "task_id": "app", "reviewer": "reviewer-elf-1",
        "reviewer_brain": brain, "verdict": "request_changes", "findings": [store_finding], "revised": True}
    (review,) = h.scen.review_log
    assert (review["reviewer"], review["brain"], review["box"], review["read_only"]) == (
        "reviewer-elf-1", brain, "elf-1", True)
    assert [(r["agent"], r["brain"], r["box"], r["read_only"]) for r in h.scen.revision_log] == [
        ("elf-1", brain, "elf-1", False)]
    assert h.main_tree()["src/store.js"].rstrip().endswith(REVIEW_MARK)
    assert summary["merged_branches"] == ["elf-1"] and summary["tests_passed"] is True
    assert elf_rows(h) == {"elf-1": ("done", "app", brain, "app committed and pushed")}  # no reviewer-elf-1 row


# --------------------------------------------------------------------------------------------- the read-only bridge


def test_a_reviewer_is_refused_every_write_and_the_authors_branch_is_unchanged(monkeypatch):
    h = run_review(monkeypatch, ReviewScenario(reviewer_tries_writes=True))
    summary = h.assert_clean_exit("done")

    refused = [(tool, f"Unknown tool: {tool}") for tool in WRITE_TOOLS]
    assert [(e["author"], e["refused"], e["branch_unchanged"]) for e in h.scen.review_log] == [
        (author, refused, True) for author in BRANCHES]
    # the MCP server refused them itself: no command reached any sandbox, nothing reached main
    assert not any("pwned" in command for box in h.world.boxes for command in box.commands)
    assert not any("pwned" in path or "pwned" in text for path, text in h.main_tree().items())
    for session in h.sessions("reviewer"):  # the brain saw each refusal as a failed tool call
        results = [block for line in session.lines for block in json.loads(line).get("message", {}).get("content", [])
                   if block.get("type") == "tool_result" and block.get("is_error")]
        assert [block["content"] for block in results] == [f"Unknown tool: {tool}" for tool in WRITE_TOOLS]
    assert [stable(e) for e in summary["reviews"]] == [review_entry(a, r) for a, r in CLAUDE_REVIEWERS.items()]
    assert summary["merged_branches"] == list(BRANCHES.values()) and summary["tests_passed"] is True


def test_the_review_phase_keeps_every_elf_sandbox_and_santa_alive(monkeypatch):
    """The reviews (and any revision) run after the wave, one branch at a time, on the authors' sandboxes. The TTLs
    raised before the wave covered only its brains, so a long review phase outlived the sandboxes (Archil deletes an
    expired sandbox mid-review, and the next wave lands on a dead slot)."""
    from elves.orchestrator import (
        INSTALL_TEST_BUDGET_S,
        MAX_HEAL_ROUNDS,
        REPAIR_BRAIN_S,
        REVIEW_FETCH_TIMEOUT_S,
        SLACK_S,
        WAVE_SLACK_S,
    )

    scenario = ReviewScenario()
    ttls_when_reviews_start: list[dict] = []
    review = scenario.reviewer

    def reviewer(s: ReviewSession) -> int:
        boxes = [b for b in s.box.world.boxes if not b.deleted and not getattr(b, "bystander", False)]
        ttls_when_reviews_start.append({b.agent: b.timeouts[-1] if b.timeouts else b.kwargs.get("max_ttl_seconds")
                                        for b in boxes})
        return review(s)

    scenario.reviewer = reviewer
    h = run_review(monkeypatch, scenario, review_timeout=900)
    h.assert_clean_exit("done")

    # Per branch: the review, one revision brain (the harness's --timeout) and Santa's wait for the revision's push.
    phase_s = len(BRANCHES) * (900 + 300 + REVIEW_FETCH_TIMEOUT_S)
    after_work_s = INSTALL_TEST_BUDGET_S + MAX_HEAL_ROUNDS * (REPAIR_BRAIN_S + INSTALL_TEST_BUDGET_S) + SLACK_S
    first = ttls_when_reviews_start[0]
    assert {agent: first[agent] >= phase_s + WAVE_SLACK_S for agent in BRANCHES} == dict.fromkeys(BRANCHES, True), first
    assert first["santa"] >= phase_s + after_work_s, first
