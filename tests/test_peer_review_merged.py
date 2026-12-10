"""Independent edge-case review for modules merged from other branches."""

import os
from pathlib import Path

import pytest

from elves.models import BoardEntry, ChatMessage, LogEvent
from elves.report import ReportData, render_report_html
from elves.task_loader import MAX_TASK_FILE_CHARS, resolve_task
from elves.watch_format import describe_activity, format_elapsed, status_counts


# ----------------------------------------------------------------------------- task_loader
@pytest.mark.xfail(strict=True, reason="UTF-8 BOM bytes are decoded but not removed from the task text")
def test_task_file_with_utf8_bom_does_not_include_bom_in_task(tmp_path):
    path = tmp_path / "bom-task.md"
    path.write_bytes(b"\xef\xbb\xbfBuild a tiny app\n")
    assert resolve_task(None, path) == "Build a tiny app"


@pytest.mark.xfail(strict=True, reason="a file containing only a BOM and whitespace is treated as a non-empty task")
def test_task_file_with_only_bom_and_whitespace_is_empty(tmp_path):
    path = tmp_path / "empty-bom-task.md"
    path.write_bytes(b"\xef\xbb\xbf \r\n")
    with pytest.raises(ValueError, match="empty after stripping"):
        resolve_task(None, path)


def test_task_file_crlf_is_normalized_and_stripped(tmp_path):
    path = tmp_path / "crlf-task.md"
    path.write_bytes(b"  First line\r\nSecond line  \r\n")
    assert resolve_task(None, path) == "First line\nSecond line"


def test_task_file_one_unicode_character_over_limit_is_rejected(tmp_path):
    path = tmp_path / "too-large-unicode.md"
    path.write_text("é" * (MAX_TASK_FILE_CHARS + 1), encoding="utf-8")
    with pytest.raises(ValueError, match="too large"):
        resolve_task(None, path)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read files despite permission bits")
def test_unreadable_task_file_raises_permission_error_with_path(tmp_path):
    path = tmp_path / "unreadable-task.md"
    path.write_text("Build a tiny app", encoding="utf-8")
    path.chmod(0)
    try:
        with pytest.raises(PermissionError) as excinfo:
            resolve_task(None, path)
    finally:
        path.chmod(0o600)
    assert str(path) in str(excinfo.value)


# ----------------------------------------------------------------------------- watch_format
@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-0.5, "0s"),
        (0.0, "0s"),
        (59.999, "59s"),
        (1e12, "277777777h 46m"),
    ],
)
def test_format_elapsed_edge_values(seconds, expected):
    assert format_elapsed(seconds) == expected


def test_status_counts_merges_blank_and_explicit_unknown_and_counts_duplicate_unknowns():
    board = [
        BoardEntry(agent="elf-1", status="custom"),
        BoardEntry(agent="elf-2", status="custom"),
        BoardEntry(agent="elf-3", status=""),
        BoardEntry(agent="elf-4", status="unknown"),
        BoardEntry(agent="elf-5", status="zebra"),
    ]
    assert status_counts(board) == "2 custom · 2 unknown · 1 zebra"


@pytest.mark.parametrize(
    ("tool", "key", "value", "expected"),
    [
        ("bash", "command", 0, "elf-1 running bash: 0"),
        ("bash", "command", False, "elf-1 running bash: False"),
        ("read_file", "path", Path("src/server.js"), "elf-1 reading src/server.js"),
        ("grep", "pattern", ["one", "two"], "elf-1 searching for ['one', 'two']"),
    ],
)
def test_describe_activity_accepts_non_string_arguments(tool, key, value, expected):
    event = LogEvent(ts_ms=1, agent="elf-1", tool=tool, args={key: value})
    assert describe_activity("elf-1", event) == expected


def test_describe_activity_treats_explicit_none_as_a_missing_argument():
    event = LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": None})
    assert describe_activity("elf-1", event) == "elf-1 running bash"


def test_describe_activity_collapses_crlf_multiline_commands():
    event = LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test\r\n&& echo\t done"})
    assert describe_activity("elf-1", event) == "elf-1 running bash: npm test && echo done"


# ----------------------------------------------------------------------------- report
def test_report_renders_500_chat_messages_in_order():
    chat = [
        ChatMessage(ts_ms=1_700_000_000_000 + i, agent="elf-1", message=f"message {i}")
        for i in range(500)
    ]
    html = render_report_html(ReportData(job_id="j-chat", chat=chat))
    assert html.count('class="msg"') == 500
    assert html.index("message 0") < html.index("message 499")


def test_report_mentions_of_unknown_agents_get_fallback_color_and_do_not_crash():
    chat = [ChatMessage(ts_ms=1, agent="elf-1", message="hello @ghost, are you there?")]
    html = render_report_html(ReportData(job_id="j-mention", chat=chat))
    assert '<span class="chip" style="--h:220">@ghost</span>' in html


def test_report_escapes_agent_names_containing_html_special_characters():
    special = 'elf-<script>alert("x")</script>&'
    data = ReportData(
        job_id="j-special",
        board=[BoardEntry(agent=special, status="done", summary="ok")],
        chat=[ChatMessage(ts_ms=1, agent=special, message="hello")],
        tool_logs={special: [LogEvent(ts_ms=1, agent=special, tool="bash", args={"command": "ls"})]},
    )
    html = render_report_html(data)
    assert special not in html
    assert "elf-&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;&amp;" in html
    assert "<script>alert" not in html


def test_report_flattens_multiline_tool_arguments_in_preview():
    event = LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "npm test\n&& echo done"})
    html = render_report_html(ReportData(job_id="j-logs", tool_logs={"elf-1": [event]}))
    assert "npm test &amp;&amp; echo done" in html
    assert "npm test\n" not in html


@pytest.mark.xfail(strict=True, reason="a measured zero-second duration is rendered as missing instead of 0s")
def test_report_renders_zero_second_duration():
    html = render_report_html(ReportData(job_id="j-zero", summary={"duration_seconds": 0}))
    assert '<div class="k">Time</div><div class="v">0s</div>' in html
