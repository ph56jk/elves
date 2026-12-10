import json
from datetime import datetime, timezone

from elves.archil_client import redact_secrets
from elves.models import JobMetadata, LogEvent, TaskSpec, WorkshopPlan
from elves.workshop import (
    append_log_event,
    list_jobs,
    make_job_id,
    next_ts_ms,
    post_chat,
    read_board,
    read_chat,
    read_job_meta,
    read_latest_logs,
    read_plan,
    repo_path_in_sandbox,
    update_board,
    write_job_meta,
    write_plan,
    write_task,
)

from fakes import MemDisk


def test_make_job_id():
    now = datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc)
    assert make_job_id("Build a tiny Node app!", now) == "20261210-0830Z-build-a-tiny-node-app"
    assert make_job_id("!!!", now) == "20261210-0830Z-job"
    assert len(make_job_id("x" * 200, now)) <= 16 + 30


def test_repo_path_in_sandbox_is_directly_under_the_job_mount():
    assert repo_path_in_sandbox("any-job") == "/workshop/repo.git"
    assert repo_path_in_sandbox("any-job", "/mnt/workshop/") == "/mnt/workshop/repo.git"


def test_plan_and_meta_roundtrip():
    disk = MemDisk()
    plan = WorkshopPlan(
        summary="s", contract="c", tasks=[TaskSpec(id="api", agent="elf-1", title="t", instructions="i", owns=["a"])]
    )
    write_plan(disk, "j1", plan)
    assert read_plan(disk, "j1") == plan
    assert read_plan(disk, "missing") is None
    meta = JobMetadata(job_id="j1", task="t", created_at="now")
    write_job_meta(disk, meta)
    assert read_job_meta(disk, "j1").status == "running"
    write_task(disk, "j1", "do it")
    assert b"do it" in disk.store["jobs/j1/task.md"]


def test_chat_is_one_atomic_file_per_message_with_mentions_and_order():
    disk = MemDisk()
    a = post_chat(disk, "j1", "elf-1", "hello @elf-2 and @santa")
    b = post_chat(disk, "j1", "elf-2", "reply")
    assert b.ts_ms > a.ts_ms > 0
    keys = [k for k in disk.store if "/chat/" in k]
    assert len(keys) == 2 and keys[0].endswith(f"{a.ts_ms}-elf-1.json")
    assert a.mentions == ["elf-2", "santa"]
    msgs = read_chat(disk, "j1")
    assert [m.message for m in msgs] == ["hello @elf-2 and @santa", "reply"]
    assert [m.message for m in read_chat(disk, "j1", since_ms=a.ts_ms)] == ["reply"]
    assert read_chat(disk, "other") == []


def test_next_ts_is_strictly_increasing():
    values = [next_ts_ms() for _ in range(50)]
    assert values == sorted(set(values))


def test_board_roundtrip_sorted():
    disk = MemDisk()
    update_board(disk, "j1", "elf-2", "working", "ui")
    update_board(disk, "j1", "elf-1", "done", "api", task_id="api")
    board = read_board(disk, "j1")
    assert [b.agent for b in board] == ["elf-1", "elf-2"]
    assert board[0].status == "done" and board[0].task_id == "api"


def test_logs_redact_secrets_and_latest_skips_stream_events():
    disk = MemDisk()
    append_log_event(disk, "j1", LogEvent(ts_ms=1, agent="elf-1", tool="bash", args={"command": "echo key-ABCDEFGH12345"}))
    append_log_event(disk, "j1", LogEvent(ts_ms=2, agent="elf-1", tool="chat_say", duration_ms=40))
    append_log_event(disk, "j1", LogEvent(ts_ms=3, agent="elf-1", tool="result", kind="stream"))
    raw = disk.store["jobs/j1/logs/elf-1.jsonl"].decode()
    assert "ABCDEFGH12345" not in raw and "[REDACTED]" in raw
    latest = read_latest_logs(disk, "j1")
    assert latest["elf-1"][-1].tool == "chat_say"
    assert read_latest_logs(disk, "j1", tail=2)["elf-1"][0].tool == "bash"
    # a corrupt line must not break reading
    disk.append_object("jobs/j1/logs/elf-1.jsonl", b"not json\n")
    assert read_latest_logs(disk, "j1")["elf-1"][-1].tool == "chat_say"


def test_make_job_id_is_always_utc():
    from datetime import timedelta

    local = datetime(2026, 12, 10, 15, 30, tzinfo=timezone(timedelta(hours=7)))
    assert make_job_id("x", local) == "20261210-0830Z-x"


def test_list_jobs_modern_first_newest_first_then_legacy():
    disk = MemDisk()
    write_job_meta(disk, JobMetadata(job_id="20261210-0900Z-a", task="old", created_at="2026-12-10T09:00:00+00:00", status="done"))
    write_job_meta(disk, JobMetadata(job_id="20261210-1000Z-b", task="new", created_at="2026-12-10T10:00:00+00:00"))
    disk.put_object("jobs/20261209-0800-c/task.md", "# Task\n\nlegacy thing")
    disk.put_object("jobs/20261211-0800-d/chat/1-x.json", "{}")
    jobs = list_jobs(disk)
    assert [j.job_id for j in jobs] == ["20261210-1000Z-b", "20261210-0900Z-a", "20261211-0800-d", "20261209-0800-c"]
    assert [j.status for j in jobs][2:] == ["legacy", "legacy"]
    assert jobs[-1].task == "legacy thing" and jobs[-1].mode == "-"
    assert "jobs/20261209-0800-c/task.md" in disk.store  # nothing is deleted


def test_read_result_and_all_tool_logs():
    from elves.workshop import read_all_tool_logs, read_result, write_result

    disk = MemDisk()
    assert read_result(disk, "j") is None
    write_result(disk, "j", {"a": 1})
    assert read_result(disk, "j") == {"a": 1}
    for i in range(5):
        append_log_event(disk, "j", LogEvent(ts_ms=i, agent="elf-1", tool=f"t{i}"))
    append_log_event(disk, "j", LogEvent(ts_ms=9, agent="elf-1", tool="s", kind="stream"))
    assert [e.tool for e in read_all_tool_logs(disk, "j")["elf-1"]] == ["t0", "t1", "t2", "t3", "t4"]


def test_redact_secrets_patterns():
    text = "a sk-ant-api03-abcdefgh12 b key-0123456789abcd c Bearer abcdefgh.ijkl d ghp_abcdefghijkl e safe key-short"
    out = redact_secrets(text)
    for secret in ("abcdefgh12", "0123456789abcd", "abcdefgh.ijkl", "ghp_abcdefghijkl"):
        assert secret not in out
    assert "safe key-short" in out
    assert json.dumps(out)


def test_unique_job_id_never_reuses_an_existing_job():
    from elves.workshop import unique_job_id

    disk = MemDisk()
    now = datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc)
    assert unique_job_id(disk, "My task", now) == "20261210-0830Z-my-task"
    disk.put_object("jobs/20261210-0830Z-my-task/task.md", "x")
    assert unique_job_id(disk, "My task", now) == "20261210-0830Z-my-task-2"
    disk.put_object("jobs/20261210-0830Z-my-task-2/meta.json", "{}")
    assert unique_job_id(disk, "My task", now) == "20261210-0830Z-my-task-3"
