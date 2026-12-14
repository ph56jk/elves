"""In-process tests for the mock elf's contract with the brain runner and its retry/ack logic.

Mock elves run as subprocesses in the end-to-end tests, which exercises them without making their
behavior visible to coverage or to fast failure diagnosis: the stream-json emit protocol, the git push
retry loop, the operator-message acknowledgement and ``main()``'s exit codes are pinned here directly.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import elves.archil_client
import elves.bridge
from elves.mock_elf import MockElf, files_for_task, main, own_test_command, push_command


class _Core:
    """The smallest BridgeCore stand-in: every tool succeeds, bash results are scriptable."""

    def __init__(self, *, bash_results: list[str] | None = None, chats: list[str] | None = None) -> None:
        self.bash_results = list(bash_results or [])
        self.bash_calls: list[str] = []
        self.chats = list(chats or [""])
        self.posted: list[str] = []
        self.board: list[str] = []

    def board_update(self, status: str = "", summary: str = "", **_kw) -> str:
        self.board.append(f"{status}:{summary}")
        return "Board updated"

    def read_file(self, **_kw) -> str:
        return "# Contract"

    def write_file(self, **_kw) -> str:
        return "Wrote"

    def bash(self, command: str = "", **_kw) -> str:
        self.bash_calls.append(command)
        if self.bash_results:
            return self.bash_results.pop(0)
        return "exit_code: 0\nok"

    def chat_read(self, **_kw) -> str:
        return self.chats.pop(0) if len(self.chats) > 1 else self.chats[0]

    def chat_say(self, message: str = "", **_kw) -> str:
        self.posted.append(message)
        return "Posted"


def _emit_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


# ----------------------------------------------------------------------------- the emit protocol the brain runner parses


def test_every_tool_call_emits_assistant_tool_use_and_a_truncated_tool_result(capsys):
    core = _Core()
    MockElf(core, "elf-1", "api", ["elf-2"]).run()
    events = _emit_lines(capsys)

    uses = [e for e in events if e["type"] == "assistant"]
    results = [e for e in events if e["type"] == "user"]
    assert uses and len(uses) == len(results)
    first = uses[0]["message"]["content"][0]
    assert first["type"] == "tool_use" and first["name"].startswith("mcp__elves__")
    assert len(results[0]["message"]["content"][0]["content"]) <= 300  # the brain runner sees at most 300 chars


def test_tool_results_are_cut_at_300_characters_in_the_emit(capsys):
    core = _Core()
    core.read_file = lambda **_kw: "x" * 1000
    elf = MockElf(core, "elf-1", "api", ["elf-2"])
    elf.call("read_file", path="CONTRACT.md")
    result = [e for e in _emit_lines(capsys) if e["type"] == "user"][0]
    assert len(result["message"]["content"][0]["content"]) == 300


# ----------------------------------------------------------------------------- the git push retry loop


def test_push_is_retried_until_it_succeeds(monkeypatch, capsys):
    sleeps: list[float] = []
    monkeypatch.setattr("elves.mock_elf.time.sleep", sleeps.append)
    push = push_command("api", "elf-1")
    core = _Core(
        bash_results=[
            "exit_code: 0\ntests pass",  # own tests
            "exit_code: 1\npush rejected",  # push attempt 1
            "exit_code: 1\npush rejected",  # push attempt 2
            "exit_code: 0\npushed",  # push attempt 3
        ]
    )
    MockElf(core, "elf-1", "api", ["elf-2"]).run()
    capsys.readouterr()

    pushes = [cmd for cmd in core.bash_calls if cmd == push]
    assert len(pushes) == 3
    assert sleeps == [2, 4]  # backoff between attempts: 2*1s, then 2*2s
    assert core.board[-1] == "done:api committed and pushed"


def test_push_failing_three_times_fails_the_elf(monkeypatch, capsys):
    monkeypatch.setattr("elves.mock_elf.time.sleep", lambda s: None)
    core = _Core(
        bash_results=[
            "exit_code: 0\ntests pass",
            "exit_code: 1\nrejected",
            "exit_code: 1\nrejected",
            "exit_code: 1\nrejected",
        ]
    )
    with pytest.raises(RuntimeError, match="git push failed"):
        MockElf(core, "elf-1", "api", ["elf-2"]).run()
    capsys.readouterr()
    assert not any(status.startswith("done") for status in core.board)  # never claims done without the push


def test_own_tests_failing_stops_the_elf_before_any_push(capsys):
    core = _Core(bash_results=["exit_code: 1\n1 failed"])
    with pytest.raises(RuntimeError, match="own tests failed"):
        MockElf(core, "elf-1", "api", ["elf-2"]).run()
    capsys.readouterr()
    assert len(core.bash_calls) == 1  # the failing test run itself; no push attempted


# ----------------------------------------------------------------------------- operator message acknowledgement


def test_no_operator_message_means_no_ack_and_a_second_chat_read(capsys):
    core = _Core(chats=["[100] santa: plan ready"])
    MockElf(core, "elf-1", "api", ["elf-2"]).run()
    capsys.readouterr()
    assert not any("acknowledged operator message" in m for m in core.posted)


def test_operator_message_arriving_mid_work_is_acked_after_the_push(capsys):
    # the first read (before pushing) is quiet; the second (after pushing) carries the operator note
    core = _Core(chats=["[100] santa: hi", "[200] you [from the human operator]: @all stay festive"])
    MockElf(core, "elf-1", "api", ["elf-2"]).run()
    capsys.readouterr()
    acks = [m for m in core.posted if "acknowledged operator message" in m]
    assert len(acks) == 1 and acks[0].startswith("@you elf-1")
    ready = next(i for i, m in enumerate(core.posted) if "ready to merge" in m)
    ack = core.posted.index(acks[0])
    assert ack > ready  # the late ack comes after the merge-ready announcement


# ----------------------------------------------------------------------------- task files and test commands


def test_files_for_task_rejects_an_unknown_task():
    with pytest.raises(KeyError, match="unknown mock task"):
        files_for_task("no-such-task")


def test_extra_tasks_get_a_numbered_module_and_matching_test_command():
    files = files_for_task("extra-3")
    assert set(files) == {"src/extra_3.js", "tests/extra_3.test.js"}
    assert "extra module 3" in files["src/extra_3.js"]
    assert own_test_command("extra-3") == "node --test tests/extra_3.test.js"


def test_own_test_commands_cover_api_and_ui():
    assert own_test_command("api") == "node --test tests/api.test.js"
    assert own_test_command("ui") == "node --test tests/ui.test.js"


# ----------------------------------------------------------------------------- main(): exit codes and the result emit


def _wire_main(monkeypatch, core) -> None:
    client = SimpleNamespace(sandboxes=SimpleNamespace(get=lambda sandbox_id: SimpleNamespace(id=sandbox_id)))
    monkeypatch.setattr(elves.archil_client, "create_client", lambda settings: client)
    monkeypatch.setattr(elves.archil_client, "open_workshop_disk", lambda settings: object())
    monkeypatch.setattr(elves.bridge, "BridgeCore", lambda *a, **kw: core)


def test_main_returns_zero_and_emits_a_success_result(monkeypatch, capsys, tmp_path):
    _wire_main(monkeypatch, _Core())
    rc = main(["--job", "job-1", "--agent", "elf-1", "--sandbox", "sb-1", "--task-id", "api",
               "--env-file", str(tmp_path / ".env"), "--peers", "elf-2"])
    assert rc == 0
    results = [e for e in _emit_lines(capsys) if e.get("type") == "result"]
    assert results == [{"type": "result", "is_error": False, "result": "elf-1 finished api"}]


def test_main_returns_one_and_emits_the_error_when_the_elf_crashes(monkeypatch, capsys, tmp_path):
    core = _Core(bash_results=["exit_code: 1\nboom"])
    _wire_main(monkeypatch, core)
    rc = main(["--job", "job-1", "--agent", "elf-1", "--sandbox", "sb-1", "--task-id", "api"])
    assert rc == 1
    captured = capsys.readouterr()
    events = [json.loads(line) for line in captured.out.splitlines() if line.startswith("{")]
    results = [e for e in events if e.get("type") == "result"]
    assert results and results[0]["is_error"] is True
    assert "own tests failed" in results[0]["result"]
    assert "mock elf failed" in captured.err
