"""Offline tests for opt-in cross-brain read-only branch review (``--review``)."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

from elves.brains.base import bridge_args
from elves.brains.claude import ClaudeAdapter
from elves.brains.codex import CodexAdapter
from elves.bridge import READ_ONLY_TOOL_NAMES, BridgeCore, build_mcp_server
from elves.report_md import render_report_markdown
from elves.review import ReviewParseError, parse_review_output, pick_reviewer
from tests.fakes import E2EHarness, MemDisk


def test_read_only_mcp_server_exposes_only_read_only_tools_and_bridge_args(tmp_path, monkeypatch):
    disk = MemDisk()
    core = BridgeCore(SimpleNamespace(id="sb"), disk, job_id="job-ro", agent="reviewer-elf-1", cwd="/work")
    server = build_mcp_server(core, read_only=True)
    registered = set(server._tool_manager._tools.keys())
    assert registered == set(READ_ONLY_TOOL_NAMES)
    assert registered.isdisjoint({"bash", "write_file", "edit_file"})

    ro_args = bridge_args("j", "reviewer", "sb", "/work", None, team=["elf-1"], read_only=True)
    assert "--read-only" in ro_args
    rw_args = bridge_args("j", "elf-1", "sb", "/work", None, team=["elf-1"], read_only=False)
    assert "--read-only" not in rw_args

    claude_inv = ClaudeAdapter().prepare_invocation(
        "Review",
        workdir=tmp_path / "claude",
        elves_bin="elves",
        job_id="j",
        agent="reviewer",
        sandbox_id="sb",
        sandbox_cwd="/work",
        env_file=None,
        read_only=True,
    )
    mcp_json = json.loads(Path(claude_inv.command[claude_inv.command.index("--mcp-config") + 1]).read_text())
    assert "--read-only" in mcp_json["mcpServers"]["elves"]["args"]

    monkeypatch.setattr(
        "elves.brains.codex.load_isolated_model_catalog",
        lambda env=None: json.dumps({"models": [{"slug": "gpt-5"}]}),
    )
    codex_inv = CodexAdapter().prepare_invocation(
        "Review",
        workdir=tmp_path / "codex",
        elves_bin="elves",
        job_id="j",
        agent="reviewer",
        sandbox_id="sb",
        sandbox_cwd="/work",
        env_file=None,
        read_only=True,
    )
    assert any("--read-only" in part for part in codex_inv.command)


def test_pick_reviewer_cross_brain_and_single_brain_fallback():
    agent_brains = {"elf-1": "claude", "elf-2": "codex", "elf-3": "claude"}
    assert pick_reviewer("elf-1", "claude", agent_brains, ["claude", "codex"]) == ("elf-2", "codex")
    assert pick_reviewer("elf-2", "codex", agent_brains, ["claude", "codex"]) == ("elf-1", "claude")

    single = {"elf-1": "claude", "elf-2": "claude"}
    assert pick_reviewer("elf-1", "claude", single, ["claude"]) == ("elf-2", "claude")
    assert pick_reviewer("elf-1", "claude", {"elf-1": "claude"}, ["claude"]) == ("reviewer-elf-1", "claude")


def test_parse_review_output_variants_and_errors():
    ok = parse_review_output('{"verdict": "approve", "findings": []}')
    assert ok.verdict == "approve" and ok.findings == []

    stream = "\n".join(
        [
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "checking"}]}}),
            json.dumps(
                {
                    "type": "result",
                    "structured_output": {
                        "verdict": "request_changes",
                        "findings": [
                            {"file": "src/api.js", "line": 12, "severity": "high", "summary": "Handle empty body (sk-ant-secret00001234)"}
                        ],
                    },
                }
            ),
        ]
    )
    parsed = parse_review_output(stream)
    assert parsed.verdict == "request_changes" and len(parsed.findings) == 1
    assert "sk-ant-secret" not in parsed.findings[0].summary and "[REDACTED]" in parsed.findings[0].summary

    fenced = 'Here is my review:\n```json\n{"verdict": "approve", "findings": []}\n```'
    assert parse_review_output(fenced).verdict == "approve"

    for bad in ("", "no json here", '{"verdict": "maybe", "findings": []}', '{"verdict": "approve", "findings": "bad"}'):
        with pytest.raises(ReviewParseError):
            parse_review_output(bad)


def test_parse_review_output_prefers_the_last_valid_verdict():
    """A reviewer may write a draft verdict on the way: its final answer, written last, is the verdict."""
    draft = {"verdict": "request_changes", "findings": [
        {"file": "src/api.js", "line": 3, "severity": "high", "summary": "draft: the tests look thin"}]}
    final = {"verdict": "approve", "findings": []}

    def said(text: str) -> str:
        return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})

    claude = "\n".join([said("Draft verdict before reading the tests: " + json.dumps(draft)), said(json.dumps(final)),
                        json.dumps({"type": "result", "is_error": False, "result": json.dumps(final)})])
    assert parse_review_output(claude).verdict == "approve"
    codex = "\n".join(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(v)}})
                      for v in (draft, final))
    assert parse_review_output(codex).verdict == "approve"
    fenced = f"First pass:\n```json\n{json.dumps(draft)}\n```\nAfter the tests:\n```json\n{json.dumps(final)}\n```"
    assert parse_review_output(fenced).verdict == "approve"
    # the newest VALID verdict wins: a broken final one does not hide the review before it
    broken_final = said(json.dumps(draft)) + "\n" + said(json.dumps({"verdict": "maybe", "findings": []}))
    review = parse_review_output(broken_final)
    assert review.verdict == "request_changes" and review.findings[0].summary == "draft: the tests look thin"


def test_parse_review_output_ranks_verdicts_by_position_fenced_or_not():
    """One message holds a draft verdict and, after it, the final one: the final one wins whether either is fenced."""
    draft = {"verdict": "request_changes", "findings": [
        {"file": "src/api.js", "line": 3, "severity": "high", "summary": "draft: the tests look thin"}]}
    final = {"verdict": "approve", "findings": []}
    fenced_draft = f"Draft:\n```json\n{json.dumps(draft)}\n```\nAfter reading the tests, my verdict: {json.dumps(final)}"
    assert parse_review_output(fenced_draft).verdict == "approve"
    fenced_final = f"Draft: {json.dumps(draft)}\nAfter reading the tests:\n```json\n{json.dumps(final)}\n```"
    assert parse_review_output(fenced_final).verdict == "approve"


def test_e2e_review_approve_and_reports(monkeypatch):
    h = E2EHarness(monkeypatch)
    seen: list[tuple[str, str, str]] = []

    def review_runner(*, slot, branch, reviewer_brain, **_kw):
        seen.append((slot, branch, reviewer_brain))
        return json.dumps({"verdict": "approve", "findings": []})

    h.run(enable_review=True, review_runner=review_runner)
    summary = h.assert_clean_exit("done")
    assert len(seen) == 3
    assert len(summary["reviews"]) == 3
    assert all(r["verdict"] == "approve" and r["revised"] is False for r in summary["reviews"])

    html = h.report_html()
    assert "<h2>Reviews</h2>" in html
    assert "approve" in html

    from elves.report import collect_report_data

    md = render_report_markdown(collect_report_data(h.world.disk, h.job_id))
    assert "## Reviews" in md
    assert "| Verdict |" in md


def test_e2e_review_request_changes_triggers_single_revision_round(monkeypatch):
    h = E2EHarness(monkeypatch)
    revisions: list[str] = []

    def review_runner(*, slot, branch, **_kw):
        if slot == "elf-2":
            return json.dumps(
                {
                    "verdict": "request_changes",
                    "findings": [{"file": "src/api.js", "line": 8, "severity": "medium", "summary": "Add review marker"}],
                }
            )
        return json.dumps({"verdict": "approve", "findings": []})

    def revision_runner(*, slot, branch, sandbox, disk, **_kw):
        revisions.append(branch)
        core = BridgeCore(sandbox, disk, job_id=h.job_id, agent=slot, cwd="/work")
        existing = core.read_file("src/api.js")
        core.write_file("src/api.js", existing + "\n// reviewed\n")
        push_out = core.bash(f"git add -A && git commit -qm 'fix: address review' && git push origin {branch}")
        assert "exit_code: 0" in push_out
        return None

    h.run(enable_review=True, review_runner=review_runner, revision_runner=revision_runner)
    summary = h.assert_clean_exit("done")
    assert revisions == ["elf-2/api"]
    rev_entry = next(r for r in summary["reviews"] if r["agent"] == "elf-2")
    assert rev_entry["verdict"] == "request_changes" and rev_entry["revised"] is True
    assert "// reviewed" in h.main_tree()["src/api.js"]


def test_e2e_review_crash_or_timeout_marks_skipped_and_never_blocks(monkeypatch):
    h = E2EHarness(monkeypatch)

    def flaky_review(*, slot, **_kw):
        if slot == "elf-1":
            raise TimeoutError("reviewer timed out after 300s")
        if slot == "elf-2":
            return "garbled output without json"
        return json.dumps({"verdict": "approve", "findings": []})

    h.run(enable_review=True, review_runner=flaky_review)
    summary = h.assert_clean_exit("done")
    by_slot = {r["agent"]: r for r in summary["reviews"]}
    assert by_slot["elf-1"]["verdict"] == "skipped" and "timed out" in by_slot["elf-1"]["skipped_reason"]
    assert by_slot["elf-2"]["verdict"] == "skipped"
    assert by_slot["elf-3"]["verdict"] == "approve"


def test_e2e_ctrl_c_during_review_cancels_cleanly_with_zero_leaked_sandboxes(monkeypatch):
    h = E2EHarness(monkeypatch)

    def cancel_review(**_kw):
        signal.raise_signal(signal.SIGINT)
        return ""

    h.run(enable_review=True, review_runner=cancel_review)
    h.assert_clean_exit("cancelled")


def test_e2e_without_review_flag_keeps_default_flow_identical(monkeypatch):
    h = E2EHarness(monkeypatch)
    h.run()
    summary = h.assert_clean_exit("done")
    assert h.result.reviews == []
    assert "reviews" not in summary
    assert "<h2>Reviews</h2>" not in h.report_html()
