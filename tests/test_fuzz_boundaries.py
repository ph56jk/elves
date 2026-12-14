"""Hypothesis property tests for terminal, bridge, disk, pull, and report boundaries."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

pytest.importorskip("hypothesis")

from hypothesis import given, strategies as st

from elves.bridge import BridgeCore, resolve_sandbox_path
from elves.models import BoardEntry, ChatMessage, JobMetadata, LogEvent, RunResult
from elves.patch_notes import render_patch_notes
from elves.pull import _symlink_escapes, inspect_tree
from elves.receipts import BundleFacts, verify_job_receipts
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.run_summary import print_run_summary
from elves.term import safe_text, terminal_safe, terminal_safe_data
from elves.watch import render_watch_view
from elves.workshop import read_all_tool_logs, read_board, read_chat, read_job_meta, read_plan, read_result
from fakes import FakeResult, MemDisk
from fuzz_strategies import (
    assert_no_control_chars,
    finishes_within,
    hostile_text,
    json_values,
    plain_console,
    run_within,
)


class _DummySandbox:
    id = "sb-fuzz"

    def exec(self, command: str, **_kwargs: Any) -> FakeResult:
        return FakeResult(exit_code=1, stdout="", stderr="fuzz dummy")


# ----------------------------------------------------------------------------- Terminal sanitization


@given(text=hostile_text())
def test_terminal_safe_and_safe_text_never_emit_control_chars(text: str) -> None:
    cleaned = terminal_safe(text)
    assert_no_control_chars(cleaned)

    console, buf = plain_console(width=200)
    console.print(safe_text(text))
    assert_no_control_chars(buf.getvalue())


@given(payload=json_values())
def test_terminal_safe_data_scrubs_every_string_recursively(payload: Any) -> None:
    cleaned = terminal_safe_data(payload)

    def walk(node: Any) -> None:
        if isinstance(node, str):
            assert_no_control_chars(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(k)
                walk(v)

    walk(cleaned)


# ----------------------------------------------------------------------------- Bridge path & tool boundaries


@given(path=hostile_text())
def test_resolve_sandbox_path_blocks_escapes_and_nul(path: str) -> None:
    cwd = "/work"
    try:
        resolved = resolve_sandbox_path(cwd, path)
    except ValueError:
        return
    assert "\0" not in resolved
    if not path.startswith("/"):
        assert (
            resolved == "/work"
            or resolved.startswith("/work/")
            or resolved == "/workshop"
            or resolved.startswith("/workshop/")
        )


@given(
    agent=st.sampled_from(["elf-1", "santa"]),
    path=hostile_text(4),
    message=hostile_text(6),
    status=hostile_text(3),
    summary=hostile_text(4),
)
def test_bridge_core_handles_hostile_tool_arguments_without_crashing_or_hanging(
    agent: str, path: str, message: str, status: str, summary: str
) -> None:
    disk = MemDisk()
    core = BridgeCore(_DummySandbox(), disk, "job-fuzz", agent, "/work", team=["santa", "elf-1", "elf-2"])

    def exercise() -> None:
        for output in (
            core.read_file(path),
            core.edit_file(path, message, summary),
            core.chat_say(message, attach_commit=False),
            core.board_update(status, summary),
        ):
            assert isinstance(output, str)

    finishes_within(1.0, exercise)


# ----------------------------------------------------------------------------- Shared-disk readers


@given(
    chat_payload=json_values(6),
    board_payload=json_values(6),
    plan_payload=json_values(6),
    meta_payload=json_values(6),
    summary_payload=json_values(6),
    log_text=hostile_text(8),
)
def test_workshop_readers_tolerate_arbitrary_corrupted_objects(
    chat_payload: Any,
    board_payload: Any,
    plan_payload: Any,
    meta_payload: Any,
    summary_payload: Any,
    log_text: str,
) -> None:
    disk = MemDisk()
    job_id = "job-fuzz"
    disk.put_object(f"jobs/{job_id}/chat/1000-elf-1.json", json.dumps(chat_payload, allow_nan=True))
    disk.put_object(f"jobs/{job_id}/board/elf-1.json", json.dumps(board_payload, allow_nan=True))
    disk.put_object(f"jobs/{job_id}/plan.json", json.dumps(plan_payload, allow_nan=True))
    disk.put_object(f"jobs/{job_id}/meta.json", json.dumps(meta_payload, allow_nan=True))
    disk.put_object(f"jobs/{job_id}/result/summary.json", json.dumps(summary_payload, allow_nan=True))
    disk.put_object(f"jobs/{job_id}/logs/elf-1.jsonl", log_text)

    assert isinstance(read_chat(disk, job_id), list)
    assert isinstance(read_board(disk, job_id), list)
    assert isinstance(read_all_tool_logs(disk, job_id), dict)
    read_result(disk, job_id)

    for reader in (read_plan, read_job_meta):
        try:
            reader(disk, job_id)
        except Exception:
            pass


# ----------------------------------------------------------------------------- Pull path / symlink safety


@given(
    entries=st.lists(
        st.tuples(
            st.sampled_from(["100644", "100755", "120000", "160000"]),
            st.just("0" * 40),
            hostile_text(4),
        ),
        max_size=20,
    )
)
def test_pull_inspect_tree_returns_structured_lists_fast(entries: list[tuple[str, str, str]]) -> None:
    problems, warnings, symlinks = run_within(0.25, lambda: inspect_tree(entries))
    assert isinstance(problems, list)
    assert isinstance(warnings, list)
    assert isinstance(symlinks, list)


@given(link_path=hostile_text(3), target=hostile_text(3))
def test_pull_symlink_escapes_never_crashes(link_path: str, target: str) -> None:
    out = _symlink_escapes(link_path, target)
    assert isinstance(out, bool)


# ----------------------------------------------------------------------------- Reports, watch, and summary box


@given(
    task=hostile_text(4),
    agent_name=hostile_text(2),
    message=hostile_text(4),
    board_summary=hostile_text(4),
    tool_arg=hostile_text(4),
    merge_graph=hostile_text(4),
    app_url=hostile_text(3),
    error=hostile_text(4),
)
def test_reports_watch_and_summary_escape_html_and_strip_terminal_controls(
    task: str,
    agent_name: str,
    message: str,
    board_summary: str,
    tool_arg: str,
    merge_graph: str,
    app_url: str,
    error: str,
) -> None:
    safe_agent = agent_name or "elf-1"
    meta = JobMetadata(
        job_id="job-fuzz",
        task=task,
        created_at="2026-12-10T12:00:00Z",
        status="done",
        mode="claude",
        elves_count=1,
        app_url=app_url,
    )
    board = [BoardEntry(agent=safe_agent, status="done", summary=board_summary, updated_ms=1_700_000_000_000)]
    chat = [ChatMessage(ts_ms=1_700_000_001_000, agent=safe_agent, message=message, mentions=["santa"])]
    logs = {
        safe_agent: [
            LogEvent(
                ts_ms=1_700_000_000_500,
                agent=safe_agent,
                tool="bash",
                duration_ms=10,
                ok=True,
                args={"command": tool_arg},
            )
        ]
    }
    summary = {
        "status": "done",
        "tests_passed": True,
        "duration_seconds": 12.0,
        "merge_graph": merge_graph,
        "app_url": app_url,
        "error": error,
    }
    data = ReportData(job_id="job-fuzz", task=task, meta=meta, plan=None, summary=summary, board=board, chat=chat, tool_logs=logs)

    html_out = run_within(1.5, lambda: render_report_html(data))
    assert "<script>" not in html_out.lower()
    # href/src attributes never start with javascript:
    assert not re.search(r'(?:href|src)\s*=\s*["\']\s*javascript:', html_out, re.IGNORECASE)

    md_out = run_within(1.5, lambda: render_report_markdown(data))
    assert isinstance(md_out, str)

    snapshot = {
        "job_id": "job-fuzz",
        "task": task,
        "meta": meta,
        "plan": None,
        "board": board,
        "chat": chat,
        "logs": logs,
        "in_flight": {},
        "tool_counts": {safe_agent: 1},
        "result": summary,
        "now_ms": 1_700_000_010_000,
    }
    console, buf = plain_console(width=160)
    run_within(1.5, lambda: console.print(render_watch_view(snapshot, height=30)))
    assert_no_control_chars(buf.getvalue())

    res_obj = RunResult(
        job_id="job-fuzz",
        status="done",
        tests_passed=True,
        duration_seconds=12.0,
        app_url=app_url,
        error=error,
    )
    sum_console, sum_buf = plain_console(width=120)
    run_within(1.5, lambda: print_run_summary(sum_console, res_obj, show_qr=False))
    assert_no_control_chars(sum_buf.getvalue())


@given(
    status_val=json_values(3),
    duration_val=json_values(3),
    step_timings_val=json_values(4),
    heal_val=json_values(3),
    sandboxes_val=json_values(3),
    conflicts_val=json_values(4),
    qa_val=json_values(5),
    counts_val=json_values(4),
    team_val=json_values(4),
    elf_res_val=json_values(4),
    commits_val=json_values(4),
    extra=st.dictionaries(hostile_text(2), json_values(4), max_size=4),
    ts_ms=st.one_of(st.integers(min_value=-(10**18), max_value=10**18), st.just(0)),
)
def test_report_and_watch_tolerate_wrong_shape_known_fields(
    status_val: Any,
    duration_val: Any,
    step_timings_val: Any,
    heal_val: Any,
    sandboxes_val: Any,
    conflicts_val: Any,
    qa_val: Any,
    counts_val: Any,
    team_val: Any,
    elf_res_val: Any,
    commits_val: Any,
    extra: dict[str, Any],
    ts_ms: int,
) -> None:
    summary = {
        **extra,
        "status": status_val,
        "duration_seconds": duration_val,
        "step_timings": step_timings_val,
        "heal_rounds": heal_val,
        "integration_heal_rounds": heal_val,
        "qa_heal_rounds": heal_val,
        "sandboxes_used": sandboxes_val,
        "merge_conflicts": conflicts_val,
        "qa_rounds": qa_val,
        "test_counts": counts_val,
        "team": team_val,
        "elf_results": elf_res_val,
        "commits_by_agent": commits_val,
    }
    data = ReportData(
        job_id="job-fuzz",
        task="fuzz",
        meta=None,
        plan=None,
        summary=summary,
        board=[],
        chat=[ChatMessage(ts_ms=ts_ms, agent="elf-1", message="hi")],
        tool_logs={},
    )
    render_report_html(data)
    render_report_markdown(data)

    snapshot = {
        "job_id": "job-fuzz",
        "task": "fuzz",
        "meta": None,
        "plan": None,
        "board": [],
        "chat": data.chat,
        "logs": {},
        "in_flight": {},
        "tool_counts": {},
        "result": summary,
        "now_ms": ts_ms,
    }
    console, buf = plain_console(width=120)
    console.print(render_watch_view(snapshot, height=30))
    assert_no_control_chars(buf.getvalue())


def test_report_and_watch_regression_wrong_shape_and_extreme_timestamps() -> None:
    """Explicitly pin the exact cases Hypothesis surfaced on first run."""
    summary = {
        "status": "done",
        "duration_seconds": "",
        "step_timings": True,
        "heal_rounds": [None],
        "merge_conflicts": 1,
        "qa_rounds": 1,
        "commits_by_agent": True,
    }
    chat = [ChatMessage(ts_ms=-62_135_535_990_001, agent="elf-1", message="hi")]
    data = ReportData(job_id="job-reg", task="reg", meta=None, plan=None, summary=summary, board=[], chat=chat, tool_logs={})
    assert isinstance(render_report_html(data), str)
    assert isinstance(render_report_markdown(data), str)
    snapshot = {
        "job_id": "job-reg",
        "task": "reg",
        "meta": None,
        "plan": None,
        "board": [],
        "chat": chat,
        "logs": {},
        "in_flight": {},
        "tool_counts": {},
        "result": summary,
        "now_ms": -62_135_535_990_001,
    }
    console, buf = plain_console(width=120)
    console.print(render_watch_view(snapshot, height=30))
    assert_no_control_chars(buf.getvalue())


@given(
    status_val=json_values(3),
    commits_val=json_values(4),
    ownership_val=json_values(4),
    qa_val=json_values(4),
    counts_val=json_values(4),
    merge_graph=hostile_text(4),
    chat_msg=hostile_text(6),
    board_summary=hostile_text(4),
    app_url=hostile_text(3),
)
def test_receipts_and_patch_notes_tolerate_arbitrary_summary_and_chat(
    status_val: Any,
    commits_val: Any,
    ownership_val: Any,
    qa_val: Any,
    counts_val: Any,
    merge_graph: str,
    chat_msg: str,
    board_summary: str,
    app_url: str,
) -> None:
    data = ReportData(
        job_id="job-fuzz-receipts",
        task="fuzz",
        meta=None,
        plan=None,
        summary={
            "status": status_val,
            "commits_by_agent": commits_val,
            "ownership_checks": ownership_val,
            "qa_rounds": qa_val,
            "test_counts": counts_val,
            "merge_graph": merge_graph,
            "app_url": app_url,
        },
        board=[BoardEntry(agent="elf-1", status="done", summary=board_summary, updated_ms=1000)],
        chat=[ChatMessage(ts_ms=2000, agent="elf-1", message=chat_msg)],
        tool_logs={"elf-1": [LogEvent(ts_ms=1500, agent="elf-1", tool="bash", args={"command": "npm test"}, ok=True)]},
    )
    facts = BundleFacts(
        available=True,
        commit_shas={"abcdef0123456789abcdef0123456789abcdef01"},
        branches={"main", "elf-1/work"},
        head_files={"package.json"},
    )
    rep = run_within(0.5, lambda: verify_job_receipts(data, bundle_facts=facts))
    assert rep.total == rep.verified + rep.consistent + rep.contradicted + rep.unverifiable
    assert_no_control_chars(rep.summary_line())
    assert isinstance(json.dumps(rep.to_dict()), str)
    for claim in rep.claims:
        assert_no_control_chars(claim.claim)
        assert_no_control_chars(claim.evidence)

    notes = run_within(0.5, lambda: render_patch_notes(data))
    assert isinstance(notes, str)


def test_agent_sort_and_unittest_parser_tolerate_unicode_superscript_digits_regression() -> None:
    """Explicitly pin the Unicode superscript-digit ('²') bug caught by Hypothesis fuzzing."""
    from elves.report_visuals import parse_test_counts, sort_agents

    assert sort_agents(["²", "elf-10", "elf-2", "santa"]) == ["santa", "elf-2", "elf-10", "²"]
    wrong_shape_data = ReportData(
        job_id="job-unicode-digit",
        task="demo",
        summary={"status": "done", "commits_by_agent": {"²": True, "elf-1": ["abc1234 fix"]}},
    )
    assert isinstance(render_patch_notes(wrong_shape_data), str)
    assert isinstance(render_report_html(wrong_shape_data), str)

    rendered_data = ReportData(
        job_id="job-unicode-digit-list",
        task="demo",
        summary={"status": "done", "commits_by_agent": {"²": ["abc1234 fix"]}},
    )
    assert "²" in render_patch_notes(rendered_data)
    assert "²" in render_report_html(rendered_data)
    assert parse_test_counts("Ran 3 tests in 0.01s\n\nOK (skipped=²)") == {
        "passed": 3,
        "failed": 0,
        "skipped": 0,
        "total": 3,
    }
