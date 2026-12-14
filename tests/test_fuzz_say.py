"""Hypothesis property tests for ``elves say`` sanitization, mention parsing, and operator-note formatting."""

from __future__ import annotations

import re
from typing import Any

import pytest

pytest.importorskip("hypothesis")

from hypothesis import example, given, strategies as st

from elves.bridge import BridgeCore
from elves.models import ChatMessage, JobMetadata
from elves.say import MAX_SAY_CHARS, format_operator_notes_for_santa, post_human_message, sanitize_say_message
from elves.workshop import post_chat, read_chat, write_job_meta
from fakes import FakeResult, MemDisk
from fuzz_strategies import assert_no_control_chars, hostile_text


class _DummySandbox:
    id = "sb-fuzz-say"

    def exec(self, command: str, **_kwargs: Any) -> FakeResult:
        return FakeResult(exit_code=1, stderr=f"unexpected exec in say fuzz test: {command}")


_SECRET_AND_FRAGMENT = st.sampled_from(
    [
        ("sk-ant-secret00001234", "sk-ant-secret00001234"),
        ("sk-proj-abcdefghijklmnopqrstuvwx", "sk-proj-abcdefghijklmnopqrstuvwx"),
        ("key-1234567890abcdef", "key-1234567890abcdef"),
        ("ghp_123456789abcdef", "ghp_123456789abcdef"),
        ("github_pat_ABCDEFGHIJKLMNOP", "github_pat_ABCDEFGHIJKLMNOP"),
        ("Bearer abcdef1234567890", "abcdef1234567890"),
        ("https://user:password@example.invalid/path", "user:password"),
    ]
)


def _write_active_job(disk: MemDisk, job_id: str = "job-fuzz-say") -> None:
    write_job_meta(disk, JobMetadata(job_id=job_id, task="fuzz say", created_at="now", status="working"))


# ----------------------------------------------------------------------------- sanitize_say_message


@given(prefix=hostile_text(4), secret=_SECRET_AND_FRAGMENT, suffix=hostile_text(4))
def test_sanitize_say_message_strips_controls_and_redacts_supported_secrets(
    prefix: str, secret: tuple[str, str], suffix: str
) -> None:
    token, sensitive_fragment = secret
    cleaned = sanitize_say_message(f"operator {prefix} {token} {suffix}")

    assert_no_control_chars(cleaned)
    assert sensitive_fragment not in cleaned
    assert "[REDACTED]" in cleaned
    assert 0 < len(cleaned) <= MAX_SAY_CHARS
    assert cleaned == cleaned.strip()


@given(length=st.integers(min_value=0, max_value=MAX_SAY_CHARS + 5))
@example(0)
@example(1)
@example(MAX_SAY_CHARS)
@example(MAX_SAY_CHARS + 1)
def test_sanitize_say_message_accepts_exactly_up_to_max_chars(length: int) -> None:
    message = "x" * length
    if 1 <= length <= MAX_SAY_CHARS:
        assert sanitize_say_message(message) == message
    else:
        with pytest.raises(ValueError):
            sanitize_say_message(message)


@given(message=st.text(max_size=MAX_SAY_CHARS + 100))
def test_sanitize_say_message_only_returns_control_free_text_within_bounds_or_raises(message: str) -> None:
    try:
        cleaned = sanitize_say_message(message)
    except ValueError as exc:
        assert "empty" in str(exc) or "maximum length" in str(exc)
        return

    assert_no_control_chars(cleaned)
    assert 0 < len(cleaned) <= MAX_SAY_CHARS
    assert cleaned == cleaned.strip()


# ----------------------------------------------------------------------------- post_human_message on a fake disk


@given(length=st.integers(min_value=0, max_value=MAX_SAY_CHARS + 5))
@example(0)
@example(1)
@example(MAX_SAY_CHARS)
@example(MAX_SAY_CHARS + 1)
def test_post_human_message_enforces_length_bounds_without_writing_rejected_messages(length: int) -> None:
    disk = MemDisk()
    _write_active_job(disk)
    message = "x" * length

    if 1 <= length <= MAX_SAY_CHARS:
        assert post_human_message(disk, "job-fuzz-say", message).message == message
        assert len(read_chat(disk, "job-fuzz-say")) == 1
    else:
        with pytest.raises(ValueError):
            post_human_message(disk, "job-fuzz-say", message)
        assert read_chat(disk, "job-fuzz-say") == []


@given(
    mention_groups=st.lists(
        st.lists(st.sampled_from(["all", "santa", "elf-1", "elf-2", "elf-12"]), min_size=1, max_size=3),
        min_size=1,
        max_size=3,
    ),
    words=st.lists(st.text(alphabet="abcxyz", min_size=1, max_size=8), max_size=4),
)
def test_post_human_message_parses_mentions_once_and_stores_the_sanitized_message(
    mention_groups: list[list[str]], words: list[str]
) -> None:
    disk = MemDisk()
    _write_active_job(disk)
    mentions = [mention for group in mention_groups for mention in group]
    message = " ".join(["please", *("@" + mention for mention in mentions), *words])

    posted = post_human_message(disk, "job-fuzz-say", message)

    assert posted.agent == "you"
    assert posted.message == message
    assert posted.mentions == sorted(set(mentions))
    stored = read_chat(disk, "job-fuzz-say")
    assert len(stored) == 1
    assert stored[0] == posted


@given(
    left=st.sampled_from(["", " ", "\n", "\t", "(", "\""]),
    right=st.sampled_from(["", " ", "\n", "\t", ")", ",", "."]),
    mention=st.sampled_from(["all", "santa", "elf-1", "elf-2"]),
)
def test_post_human_message_parses_mentions_after_token_boundaries(left: str, right: str, mention: str) -> None:
    disk = MemDisk()
    _write_active_job(disk)

    posted = post_human_message(disk, "job-fuzz-say", f"{left}@{mention}{right} please")

    assert posted.mentions == [mention]


@given(
    local_part=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_", min_size=1, max_size=12
    ),
    mention=st.sampled_from(["all", "santa", "elf-1", "elf-2"]),
)
def test_post_human_message_does_not_parse_email_addresses_as_mentions(local_part: str, mention: str) -> None:
    disk = MemDisk()
    _write_active_job(disk)

    posted = post_human_message(disk, "job-fuzz-say", f"contact {local_part}@{mention}.example please")

    assert posted.mentions == []


@given(noise=hostile_text(4), marker=st.text(alphabet="abcxyz", min_size=1, max_size=8))
def test_post_human_message_stores_exactly_the_sanitized_text(noise: str, marker: str) -> None:
    disk = MemDisk()
    _write_active_job(disk)
    raw = f" {noise} operator-{marker} \x1b[31m\x07"

    posted = post_human_message(disk, "job-fuzz-say", raw)

    assert posted.message == sanitize_say_message(raw)
    assert_no_control_chars(posted.message)
    assert f"operator-{marker}" in posted.message
    assert read_chat(disk, "job-fuzz-say")[-1].message == posted.message


@given(status=st.sampled_from(["starting", "planning", "spawning", "working", "integrating", "showtime", "running", "done", "failed", "cancelled"]))
def test_post_human_message_accepts_only_active_job_statuses(status: str) -> None:
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id="job-fuzz-say", task="fuzz say", created_at="now", status=status))

    if status in {"starting", "planning", "spawning", "working", "integrating", "showtime", "running"}:
        assert post_human_message(disk, "job-fuzz-say", "operator update").agent == "you"
    else:
        with pytest.raises(ValueError, match="not running"):
            post_human_message(disk, "job-fuzz-say", "operator update")


# ----------------------------------------------------------------------------- human-vs-agent chat ordering


@given(kinds=st.lists(st.sampled_from(["human", "agent"]), min_size=1, max_size=12))
def test_chat_read_groups_human_operator_lines_before_agent_lines_without_reordering_either_group(
    kinds: list[str],
) -> None:
    disk = MemDisk()
    _write_active_job(disk)
    core = BridgeCore(_DummySandbox(), disk, "job-fuzz-say", "elf-1", "/work")

    for index, kind in enumerate(kinds):
        if kind == "human":
            post_human_message(disk, "job-fuzz-say", f"@all operator m{index}")
        else:
            post_chat(disk, "job-fuzz-say", "elf-2", f"@elf-1 agent m{index}")

    output = core.chat_read(since_ms=0, mentions_only=True)
    lines = output.splitlines()
    human_indexes = [index for index, line in enumerate(lines) if "[from the human operator]" in line]
    agent_indexes = [index for index, line in enumerate(lines) if "] elf-2:" in line]

    assert len(human_indexes) == kinds.count("human")
    assert len(agent_indexes) == kinds.count("agent")
    if human_indexes and agent_indexes:
        assert max(human_indexes) < min(agent_indexes)

    def markers(indexes: list[int]) -> list[int]:
        return [int(re.search(r"\bm(\d+)\b", lines[index]).group(1)) for index in indexes]

    assert markers(human_indexes) == [index for index, kind in enumerate(kinds) if kind == "human"]
    assert markers(agent_indexes) == [index for index, kind in enumerate(kinds) if kind == "agent"]


# ----------------------------------------------------------------------------- format_operator_notes_for_santa


@given(noise=hostile_text(3), secret=_SECRET_AND_FRAGMENT)
def test_format_operator_notes_redacts_supported_secret_formats(noise: str, secret: tuple[str, str]) -> None:
    token, sensitive_fragment = secret
    chat = [ChatMessage(ts_ms=1000, agent="you", message=f"{noise} {token} end")]

    output = format_operator_notes_for_santa(chat)

    assert_no_control_chars(output)
    assert sensitive_fragment not in output
    assert "[REDACTED]" in output


@given(events=st.lists(st.tuples(st.sampled_from(["you", "elf-1", "santa"]), hostile_text(3)), max_size=12))
def test_format_operator_notes_keeps_human_order_ignores_agents_and_redacts_secrets(
    events: list[tuple[str, str]],
) -> None:
    chat: list[ChatMessage] = []
    for index, (author, noise) in enumerate(events):
        chat.append(
            ChatMessage(
                ts_ms=1000 + index,
                agent=author,
                message=f"{noise}\nmarker{index}x key-1234567890abcdef\tend",
            )
        )

    output = format_operator_notes_for_santa(chat, max_chars=20_000)

    assert_no_control_chars(output)
    assert "key-1234567890abcdef" not in output
    lines = output.splitlines()
    assert all(line.startswith("- [from the human operator]: ") for line in lines)
    human_indexes = [index for index, (author, _noise) in enumerate(events) if author == "you"]
    assert len(lines) == len(human_indexes)
    assert [int(re.search(r"\bmarker(\d+)x\b", line).group(1)) for line in lines] == human_indexes
    for index, (author, _noise) in enumerate(events):
        if author != "you":
            assert f"marker{index}x" not in output


@given(
    texts=st.lists(hostile_text(3), min_size=1, max_size=8),
    max_chars=st.integers(min_value=0, max_value=2_500),
)
def test_format_operator_notes_respects_max_chars_and_never_emits_control_chars(
    texts: list[str], max_chars: int
) -> None:
    chat = [
        ChatMessage(ts_ms=1000 + index, agent="you", message=f"{text} marker{index}")
        for index, text in enumerate(texts)
    ]

    output = format_operator_notes_for_santa(chat, max_chars=max_chars)

    assert len(output) <= max_chars
    assert_no_control_chars(output)
