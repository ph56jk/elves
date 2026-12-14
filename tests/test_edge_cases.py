"""Deep deterministic edge-case tests for the offline Elves implementation."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone

import pytest

from elves.bridge import BridgeCore, truncate_output
from elves.mock_elf import build_mock_plan
from elves.models import BoardEntry, ChatMessage, JobMetadata, TaskSpec, WorkshopPlan
from elves.orchestrator import sandbox_name
from elves.report import ReportData, render_report_html
from elves.santa import PlanningError, extract_structured_json, validate_plan
from elves.workshop import list_jobs, make_job_id, post_chat, read_chat, unique_job_id, write_job_meta

from fakes import MemDisk, ScriptedSandbox

UTC_MINUTE = datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Unicode, chat and report rendering
# ---------------------------------------------------------------------------


def test_make_job_id_slugs_unicode_and_emoji_to_safe_ascii():
    first = make_job_id("Build café 🎄 app!!!", UTC_MINUTE)
    second = make_job_id("🎄🎅🤶🦌", UTC_MINUTE)
    third = make_job_id("Crème brûlée — ーー", UTC_MINUTE)

    assert first == "20261210-0830Z-build-caf-app"
    assert second == "20261210-0830Z-job"
    assert re.fullmatch(r"20261210-0830Z-[a-z0-9-]+", third)
    assert all(ord(ch) < 128 for ch in first + second + third)
    assert make_job_id("x" * 200, UTC_MINUTE) == "20261210-0830Z-" + "x" * 30


def test_post_chat_read_chat_preserves_unicode_emoji_and_mentions():
    disk = MemDisk()
    messages = [
        "café, naïve, and emoji 🎄🚀 — exact text",
        "combining accents: cafe\u0301; zero-width joiner family 👨‍👩‍👧‍👦",
        "@elf-2 please keep <xml> and snow ☃ intact",
    ]
    posted = [post_chat(disk, "unicode-job", "elf-1", message) for message in messages]

    assert len({msg.ts_ms for msg in posted}) == len(posted)
    keys = sorted(key for key in disk.store if "/chat/" in key)
    assert len(keys) == len(messages)
    assert all(key.endswith("-elf-1.json") for key in keys)
    assert json.loads(disk.store[keys[0]].decode("utf-8"))["message"] == messages[0]

    got = read_chat(disk, "unicode-job")
    assert [msg.message for msg in got] == messages
    assert got[2].mentions == ["elf-2"]
    assert all(msg.agent == "elf-1" for msg in got)


def test_render_report_html_preserves_unicode_and_escapes_contract_html():
    contract = (
        "# CONTRACT — café 🎄\n"
        "POST /api/omikuji returns {\"fortune\":\"\u5927\u5409\"}.\n"
        "Do not trust markup: </pre><script>alert('contract')</script>."
    )
    plan = WorkshopPlan(
        summary="Unicode plan — \u96ea\u3060\u308b\u307e 🎁",
        contract=contract,
        tasks=[
            TaskSpec(
                id="ui",
                agent="elf-1",
                title="Festive UI 🎄",
                instructions="Render café text, emoji 👨‍👩‍👧‍👦 and <b>literal markup</b> safely.",
                owns=["public/index.html"],
            )
        ],
    )
    data = ReportData(
        job_id="unicode-report",
        task="Build café 🎄 <script>alert('task')</script>",
        meta=JobMetadata(job_id="unicode-report", task="unicode", created_at="2026-12-10T08:30:00+00:00"),
        plan=plan,
        summary={"status": "done", "tests_passed": True},
        board=[BoardEntry(agent="elf-1", status="done", summary="\u6e96\u5099 ready ☃")],
        chat=[
            ChatMessage(
                ts_ms=1_700_000_000_000,
                agent="elf-1",
                message="@santa café 🎄 done; literal <script>alert('chat')</script>",
                mentions=["santa"],
            )
        ],
    )

    html = render_report_html(data)
    assert '<meta charset="utf-8">' in html
    assert "Build café 🎄" in html and "\u96ea\u3060\u308b\u307e 🎁" in html and "\u6e96\u5099 ready ☃" in html
    assert "café 🎄 done" in html and "\u5927\u5409" in html
    assert "<script>alert('task')</script>" not in html
    assert "<script>alert('chat')</script>" not in html
    assert "<script>alert('contract')</script>" not in html
    assert "&lt;script&gt;alert" in html


# ---------------------------------------------------------------------------
# Concurrent chat writes
# ---------------------------------------------------------------------------


def test_post_chat_eight_parallel_writers_same_agent_get_distinct_timestamps_and_lose_nothing():
    disk = MemDisk()
    barrier = threading.Barrier(8)
    results: dict[int, object] = {}
    errors: dict[int, BaseException] = {}

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=5)
            results[index] = post_chat(disk, "parallel-job", "elf-1", f"parallel message {index} 🎄")
        except BaseException as exc:  # collected so the assertion can report every failure together
            errors[index] = exc

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert set(results) == set(range(8))
    timestamps = [msg.ts_ms for msg in results.values()]
    assert len(set(timestamps)) == 8
    assert all(b > a for a, b in zip(sorted(timestamps), sorted(timestamps)[1:]))

    chat = read_chat(disk, "parallel-job")
    assert len(chat) == 8
    assert {msg.message for msg in chat} == {f"parallel message {index} 🎄" for index in range(8)}
    assert [msg.ts_ms for msg in chat] == sorted(msg.ts_ms for msg in chat)


# ---------------------------------------------------------------------------
# truncate_output boundaries and Unicode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("max_chars", [200, 1000, 30_000])
def test_truncate_output_exact_length_and_one_over_boundary(max_chars):
    exact = "x" * max_chars
    assert truncate_output(exact, max_chars) == exact

    over = exact + "y"
    out = truncate_output(over, max_chars)
    assert out != over
    assert "[truncated" in out
    assert len(out) < len(over)
    assert out.endswith("y")


def test_truncate_output_multibyte_text_at_and_over_boundary():
    max_chars = 200
    exact = "é" * 199 + "🎄"
    assert len(exact) == max_chars
    assert truncate_output(exact, max_chars) == exact

    over = exact + "❄"
    out = truncate_output(over, max_chars)
    assert "[truncated" in out
    assert "\ufffd" not in out
    assert out.startswith("é" * 20)
    assert out.endswith("🎄❄")


def test_truncate_output_small_max_does_not_duplicate_the_input():
    text = "x" * 101
    out = truncate_output(text, max_chars=100)
    assert len(out) < len(text)
    assert "[truncated 101 chars]" in out and "x" not in out  # nothing kept, nothing duplicated


# ---------------------------------------------------------------------------
# Bridge file tools: line endings, empty files, offsets and long lines
# ---------------------------------------------------------------------------


@pytest.fixture
def bridge():
    sandbox = ScriptedSandbox({})
    disk = MemDisk()
    return BridgeCore(sandbox, disk, job_id="edge-job", agent="elf-1", cwd="/work"), sandbox


def uploaded(sandbox, name: str) -> bytes:
    return sandbox.files.uploaded[f"/work/{name}"]


def test_write_file_preserves_crlf_empty_files_and_missing_trailing_newline(bridge):
    core, sandbox = bridge
    crlf = "café 🎄\r\nsecond line\r\n"
    assert "Wrote" in core.write_file("crlf.txt", crlf)
    assert uploaded(sandbox, "crlf.txt") == crlf.encode("utf-8")

    assert "Wrote 0 bytes" in core.write_file("empty.txt", "")
    assert uploaded(sandbox, "empty.txt") == b""

    assert "Wrote" in core.write_file("bare.txt", "last line without newline")
    assert uploaded(sandbox, "bare.txt") == b"last line without newline"
    assert not uploaded(sandbox, "bare.txt").endswith(b"\n")


def test_read_file_handles_crlf_empty_and_no_trailing_newline(bridge):
    core, _ = bridge
    core.write_file("crlf.txt", "one\r\ntwo\r\nthree")
    out = core.read_file("crlf.txt")
    assert "1\tone" in out and "2\ttwo" in out and "3\tthree" in out
    assert "\r" not in out

    core.write_file("empty.txt", "")
    assert core.read_file("empty.txt") == "(empty: 0 lines in file)"

    core.write_file("bare.txt", "alpha\nomega")
    assert "2\tomega" in core.read_file("bare.txt")


def test_read_file_offset_and_limit_beyond_file_length(bridge):
    core, _ = bridge
    core.write_file("lines.txt", "alpha\nbeta\ngamma")
    assert core.read_file("lines.txt", offset=1, limit=99) == "2\tbeta\n3\tgamma"
    assert core.read_file("lines.txt", offset=3, limit=10) == "(empty: 3 lines in file)"
    assert core.read_file("lines.txt", offset=99, limit=10) == "(empty: 3 lines in file)"
    assert core.read_file("lines.txt", offset=0, limit=0) == "(empty: 3 lines in file)"


def test_read_file_very_long_single_line_is_truncated_with_line_number(bridge):
    core, _ = bridge
    line = "A" * 45_000 + "MIDDLE" + "Z" * 45_000
    core.write_file("long.txt", line)
    out = core.read_file("long.txt")
    assert out.startswith("1\t" + "A" * 20)
    assert "[truncated" in out
    assert "MIDDLE" not in out
    assert out.endswith("Z" * 20)
    assert len(out) < 31_000


def test_edit_file_crlf_matches_lf_line_breaks_and_preserves_other_endings(bridge):
    core, sandbox = bridge
    original = "one\r\ntwo\r\nthree\r\n"
    core.write_file("crlf-edit.txt", original)

    # read_file shows these lines without "\r", so an LF line break in old_string matches the file's CRLF
    assert "1 replacement" in core.edit_file("crlf-edit.txt", "two\n", "TWO\n")
    assert uploaded(sandbox, "crlf-edit.txt") == b"one\r\nTWO\r\nthree\r\n"

    assert "1 replacement" in core.edit_file("crlf-edit.txt", "TWO\r\n", "two\r\n")
    assert uploaded(sandbox, "crlf-edit.txt") == original.encode()


def test_edit_file_empty_file_and_file_without_trailing_newline(bridge):
    core, sandbox = bridge
    core.write_file("empty-edit.txt", "")
    assert "ERROR" in core.edit_file("empty-edit.txt", "anything", "new")
    assert uploaded(sandbox, "empty-edit.txt") == b""

    core.write_file("bare-edit.txt", "alpha beta")
    assert "1 replacement" in core.edit_file("bare-edit.txt", "beta", "gamma")
    assert uploaded(sandbox, "bare-edit.txt") == b"alpha gamma"
    assert not uploaded(sandbox, "bare-edit.txt").endswith(b"\n")


def test_edit_file_very_long_single_line_exact_replacement(bridge):
    core, sandbox = bridge
    needle = "needle-🎄"
    line = "x" * 20_000 + needle + "y" * 20_000
    core.write_file("long-edit.txt", line)
    assert "1 replacement" in core.edit_file("long-edit.txt", needle, "replaced-❄")
    updated = uploaded(sandbox, "long-edit.txt").decode()
    assert updated == "x" * 20_000 + "replaced-❄" + "y" * 20_000


# ---------------------------------------------------------------------------
# validate_plan team sizes and ownership path normalization
# ---------------------------------------------------------------------------


def plain_plan(count: int) -> WorkshopPlan:
    contract = "# Contract\n" + "Routes, data shapes and file interfaces are fixed. " * 3
    return WorkshopPlan(
        summary="edge plan",
        contract=contract,
        tasks=[
            TaskSpec(
                id=f"task-{index}",
                agent=f"elf-{index}",
                title=f"task {index}",
                instructions="implement it",
                owns=[f"module-{index}.js", f"tests/module-{index}.test.js"],
            )
            for index in range(1, count + 1)
        ],
    )


@pytest.mark.parametrize("count", [1, 10])
def test_validate_plan_accepts_one_and_ten_elf_plans(count):
    assert validate_plan(build_mock_plan("edge case app", count), count) == []


@pytest.mark.parametrize("owned", ["./src", "src/"])
def test_validate_plan_normalizes_dot_slash_and_trailing_slash_before_overlap_checks(owned):
    plan = plain_plan(2)
    plan.tasks[0].owns = [owned]
    plan.tasks[1].owns = ["src/app.js"]
    assert any("overlapping ownership" in problem for problem in validate_plan(plan, 2))


def test_validate_plan_treats_duplicate_slashes_as_the_same_path():
    plan = plain_plan(2)
    plan.tasks[0].owns = ["src//x"]
    plan.tasks[1].owns = ["src/x"]
    assert any("overlapping ownership" in problem for problem in validate_plan(plan, 2))


@pytest.mark.parametrize("owned", ["/etc/x", "//etc/x", "src/../../x", "src/./../x", "./", ".//.", "//"])
def test_path_normalization_never_turns_an_invalid_owned_path_into_a_valid_one(owned):
    plan = plain_plan(2)
    plan.tasks[0].owns = [owned]
    assert any("owns an invalid path" in problem for problem in validate_plan(plan, 2))


@pytest.mark.parametrize("other", ["src2", "src2/app.js", "src-other/file.js"])
def test_validate_plan_prefix_trap_src_is_not_parent_of_src2(other):
    plan = plain_plan(2)
    plan.tasks[0].owns = ["src"]
    plan.tasks[1].owns = [other]
    assert validate_plan(plan, 2) == []


def test_validate_plan_still_catches_real_child_paths_after_prefix_trap():
    plan = plain_plan(2)
    plan.tasks[0].owns = ["src"]
    plan.tasks[1].owns = ["src/app.js"]
    assert any("overlapping ownership" in problem for problem in validate_plan(plan, 2))


# ---------------------------------------------------------------------------
# extract_structured_json noise and nested fences
# ---------------------------------------------------------------------------


def small_plan(nested_fence: bool = False) -> dict:
    contract = "# Contract\nRoutes and shapes."
    if nested_fence:
        contract += "\nExample:\n```json\n{\"route\":\"/api/health\",\"ok\":true}\n```\nEnd."
    return {"summary": "s", "contract": contract, "tasks": []}


def test_extract_structured_json_ignores_log_noise_before_and_after_envelope():
    plan = small_plan()
    envelope = json.dumps({"type": "result", "is_error": False, "result": json.dumps(plan)})
    raw = "[startup] loading local plugins\n" + envelope + "\n[shutdown] cleanup complete"
    assert extract_structured_json(raw) == plan


def test_extract_structured_json_ignores_log_noise_even_when_logs_contain_braces():
    plan = small_plan()
    envelope = json.dumps({"type": "result", "is_error": False, "result": json.dumps(plan)})
    raw = 'warning {"startup":true}\n' + envelope + '\nmetrics {"seconds":1}'
    assert extract_structured_json(raw) == plan


def test_extract_structured_json_still_reports_a_claude_error_hidden_between_braced_log_lines():
    envelope = json.dumps({"type": "result", "is_error": True, "result": "Credit balance is too low"})
    raw = 'warning {"startup":true}\n' + envelope + '\nmetrics {"seconds":1}'
    with pytest.raises(PlanningError, match="Claude reported an error: Credit balance is too low"):
        extract_structured_json(raw)


def test_extract_structured_json_without_any_json_object_is_still_a_planning_error():
    with pytest.raises(PlanningError, match="not valid JSON"):
        extract_structured_json("claude crashed {before writing anything")


def test_extract_structured_json_with_nested_fenced_block_inside_plan_text():
    plan = small_plan(nested_fence=True)
    markdown = "noise before\n```json\n" + json.dumps(plan, indent=2) + "\n```\nnoise after"
    assert extract_structured_json(json.dumps({"result": markdown})) == plan
    assert extract_structured_json(markdown) == plan


def test_extract_structured_json_still_rejects_noise_without_a_json_object():
    with pytest.raises(PlanningError):
        extract_structured_json("log before\nno object here\nlog after")


# ---------------------------------------------------------------------------
# Job listing and collision handling at scale
# ---------------------------------------------------------------------------


def test_list_jobs_with_fifty_jobs_keeps_modern_order_then_legacy_order():
    disk = MemDisk()
    base_time = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    for index in range(40):
        job_id = f"modern-{index:02d}"
        meta = JobMetadata(
            job_id=job_id,
            task=f"modern task {index}",
            created_at=(base_time + timedelta(minutes=index)).isoformat(timespec="seconds"),
            status="done" if index % 2 else "failed",
        )
        write_job_meta(disk, meta)
    for index in range(10):
        disk.put_object(f"jobs/legacy-{index:02d}/task.md", f"# Task\n\nlegacy task {index}")

    jobs = list_jobs(disk)
    assert len(jobs) == 50
    assert [job.job_id for job in jobs[:40]] == [f"modern-{index:02d}" for index in range(39, -1, -1)]
    assert [job.job_id for job in jobs[40:]] == [f"legacy-{index:02d}" for index in range(9, -1, -1)]
    assert [job.status for job in jobs[40:]] == ["legacy"] * 10
    assert jobs[40].task == "legacy task 9"
    assert len(disk.store) == 50  # listing never deletes or rewrites job data


def test_unique_job_id_with_many_collisions_and_similar_prefixes():
    disk = MemDisk()
    base = make_job_id("collision task", UTC_MINUTE)
    disk.put_object(f"jobs/{base}/task.md", "original")
    disk.put_object(f"jobs/{base}-extra/task.md", "similar prefix but not a collision")
    for suffix in range(2, 26):
        disk.put_object(f"jobs/{base}-{suffix}/meta.json", "{}")

    assert unique_job_id(disk, "collision task", UTC_MINUTE) == f"{base}-26"
    assert f"jobs/{base}-26/meta.json" not in disk.store


# ---------------------------------------------------------------------------
# Archil sandbox names for odd job ids
# ---------------------------------------------------------------------------


ARCHIL_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@pytest.mark.parametrize(
    "job_id",
    [
        "A" * 120,
        "UPPERCASE_JOB_ID_WITH_SYMBOLS!!!***",
        "20261210-0830Z-" + "x" * 100,
        "weird___symbols###%%%+++",
        "unicode-é-🎄-UPPERCASE",
        "---starts-and-ends---",
    ],
)
def test_sandbox_name_odd_job_ids_stay_within_archil_rules(job_id):
    for agent in ("santa", "elf-10"):
        name = sandbox_name(job_id, agent)
        assert 1 <= len(name) <= 63
        assert ARCHIL_NAME.fullmatch(name), name
        assert name == name.lower()


def test_sandbox_name_preserves_agent_distinction_for_very_long_job_ids():
    job_id = "20261210-0830Z-" + "x" * 80
    names = {sandbox_name(job_id, agent) for agent in ("santa", "elf-1", "elf-2")}
    assert len(names) == 3
    assert all(name.endswith(("-santa", "-elf-1", "-elf-2")) and len(name) == 63 for name in names)


def test_sandbox_name_is_unchanged_for_ordinary_job_ids():
    assert sandbox_name("20261210-0830Z-todo-api", "elf-2") == "elves-20261210-0830z-todo-api-elf-2"
    assert sandbox_name("20261210-0830Z-todo-api", "santa") == "elves-20261210-0830z-todo-api-santa"
