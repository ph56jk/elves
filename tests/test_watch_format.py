import math

import pytest
from rich.text import Text

from elves.models import BoardEntry, LogEvent
from elves.watch_format import (
    ACTIVITY_ARG_MAX_CHARS,
    describe_activity,
    format_elapsed,
    highlight_mentions,
    progress_ratio,
    status_counts,
)


def entry(agent, status):
    return BoardEntry(agent=agent, status=status)


def event(tool, **args):
    return LogEvent(ts_ms=1, agent="elf-1", tool=tool, args=args)


# ----------------------------------------------------------------------------- elapsed time
@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0s"),
        (0.9, "0s"),
        (45, "45s"),
        (59.99, "59s"),
        (60, "1m 00s"),
        (65, "1m 05s"),
        (135, "2m 15s"),
        (3599, "59m 59s"),
        (3600, "1h 00m"),
        (3780, "1h 03m"),
        (90_061, "25h 01m"),
        (-3, "0s"),
    ],
)
def test_format_elapsed(seconds, expected):
    assert format_elapsed(seconds) == expected


@pytest.mark.parametrize("seconds", [math.nan, math.inf, -math.inf])
def test_format_elapsed_rejects_non_finite_input(seconds):
    with pytest.raises(ValueError, match="finite"):
        format_elapsed(seconds)


# ----------------------------------------------------------------------------- board summaries
def test_status_counts_uses_stable_status_order_regardless_of_board_order():
    board = [
        entry("elf-5", "queued"),
        entry("elf-4", "failed"),
        entry("elf-3", "blocked"),
        entry("elf-2", "working"),
        entry("elf-1", "done"),
    ]
    assert status_counts(board) == "1 done · 1 working · 1 blocked · 1 failed · 1 queued"


def test_status_counts_combines_counts_and_omits_missing_statuses():
    board = [
        entry("elf-1", "queued"),
        entry("elf-2", "done"),
        entry("elf-3", "working"),
        entry("elf-4", "done"),
    ]
    assert status_counts(board) == "2 done · 1 working · 1 queued"


def test_status_counts_empty_board_is_empty():
    assert status_counts([]) == ""


def test_status_counts_puts_unknown_statuses_after_known_statuses_in_sorted_order():
    board = [
        entry("elf-1", "planning"),
        entry("elf-2", "done"),
        entry("elf-3", "cancelled"),
        entry("elf-4", "planning"),
        entry("elf-5", "queued"),
    ]
    assert status_counts(board) == "1 done · 1 queued · 1 cancelled · 2 planning"


def test_status_counts_treats_blank_status_as_unknown():
    assert status_counts([entry("elf-1", "")]) == "1 unknown"


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], 0.0),
        (["working"], 0.0),
        (["done"], 1.0),
        (["done", "working", "done", "failed"], 0.5),
        (["done", "cancelled"], 0.5),
    ],
)
def test_progress_ratio(statuses, expected):
    board = [entry(f"elf-{i}", status) for i, status in enumerate(statuses, 1)]
    assert progress_ratio(board) == expected


# ----------------------------------------------------------------------------- activity descriptions
@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("bash", {"command": "npm test"}, "elf-2 running bash: npm test"),
        ("write_file", {"path": "server.js"}, "elf-1 writing server.js"),
        ("edit_file", {"path": "server.js"}, "elf-1 editing server.js"),
        ("read_file", {"path": "CONTRACT.md"}, "elf-3 reading CONTRACT.md"),
        ("list_files", {"path": "src"}, "elf-4 listing src"),
        ("grep", {"pattern": "TODO"}, "elf-5 searching for TODO"),
        ("chat_say", {"message": "hello"}, "elf-2 chatting"),
        ("chat_read", {"since_ms": 10}, "elf-2 chatting"),
        ("board_update", {"status": "done"}, "elf-1 updating board"),
    ],
)
def test_describe_activity_maps_every_bridge_tool(tool, args, expected):
    agent = expected.split(" ", 1)[0]
    assert describe_activity(agent, event(tool, **args)) == expected


def test_describe_activity_falls_back_to_unknown_tool_name():
    assert describe_activity("elf-9", event("mystery_tool", input="x")) == "elf-9 mystery_tool"


def test_describe_activity_has_a_clear_fallback_for_an_empty_tool_name():
    assert describe_activity("elf-9", event("")) == "elf-9 using an unknown tool"


@pytest.mark.parametrize(
    ("tool", "expected"),
    [
        ("bash", "elf-1 running bash"),
        ("write_file", "elf-1 writing"),
        ("edit_file", "elf-1 editing"),
        ("read_file", "elf-1 reading"),
        ("list_files", "elf-1 listing"),
        ("grep", "elf-1 searching"),
    ],
)
def test_describe_activity_tolerates_missing_arguments(tool, expected):
    assert describe_activity("elf-1", event(tool)) == expected


def test_describe_activity_truncates_very_long_commands_with_an_ellipsis():
    command = "npm test -- " + "x" * 100
    activity = describe_activity("elf-2", event("bash", command=command))
    prefix = "elf-2 running bash: "
    assert activity.startswith(prefix)
    detail = activity.removeprefix(prefix)
    assert detail.endswith("…")
    assert len(detail) == ACTIVITY_ARG_MAX_CHARS
    assert command.startswith(detail[:-1])
    assert len(activity) < len(prefix) + len(command)


def test_describe_activity_collapses_whitespace_before_display():
    activity = describe_activity("elf-2", event("bash", command="npm test\n&& echo\t done"))
    assert activity == "elf-2 running bash: npm test && echo done"


def test_describe_activity_preserves_unicode_arguments():
    activity = describe_activity("elf-3", event("read_file", path="docs/café/ñandú-🎄.py"))
    assert activity == "elf-3 reading docs/café/ñandú-🎄.py"


def test_describe_activity_truncates_long_unicode_arguments_by_character_count():
    path = "café/" + "\u96ea" * 100
    activity = describe_activity("elf-3", event("read_file", path=path))
    detail = activity.removeprefix("elf-3 reading ")
    assert detail.endswith("…")
    assert len(detail) == ACTIVITY_ARG_MAX_CHARS


# ----------------------------------------------------------------------------- mention highlighting
def test_highlight_mentions_styles_multiple_mentions_and_preserves_unicode_text():
    message = "héllo @elf-2, please sync with @santa — café 🎄"
    seen = []

    def style_for(agent):
        seen.append(agent)
        return {"elf-2": "cyan", "santa": "red"}[agent]

    text = highlight_mentions(message, style_for)
    assert isinstance(text, Text)
    assert text.plain == message
    assert seen == ["elf-2", "santa"]
    assert [(span.start, span.end, span.style) for span in text.spans] == [
        (message.index("@elf-2"), message.index("@elf-2") + len("@elf-2"), "bold underline cyan"),
        (message.index("@santa"), message.index("@santa") + len("@santa"), "bold underline red"),
    ]


def test_highlight_mentions_without_mentions_returns_plain_unstyled_text():
    text = highlight_mentions("plain unicode message ✨", lambda agent: "red")
    assert text.plain == "plain unicode message ✨"
    assert text.spans == []


def test_highlight_mentions_handles_adjacent_mentions_and_punctuation():
    message = "@elf-1 @elf-2!"
    text = highlight_mentions(message, lambda agent: "blue")
    assert text.plain == message
    assert [(span.start, span.end) for span in text.spans] == [(0, 6), (7, 13)]
    assert message[13] == "!"
