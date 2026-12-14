"""Offline end-to-end tests of `elves say` (the human operator's chat) during every phase of a real `elves run`.

The real orchestrator, bridge, planner, brain runner, heal and QA code run against the fakes in ``tests/fakes.py``
(``E2EHarness``, ``FakeArchil``, ``FakeClaude``, ``WishListScenario``). The operator speaks through the real
``elves.say.post_human_message`` (or the real ``elves say`` CLI) at exact points of the run: FakeArchil event hooks,
the scripted planner and QA elf, and scripted brain steps. Nothing sleeps to order events: every message is posted
synchronously by the thread that reaches the injection point, so it is on the disk before anything that happens
after that point in the same thread.

Nothing here talks to Archil or Claude.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fakes import E2EHarness, WishListScenario

from elves.bridge import BridgeCore
from elves.say import post_human_message
from elves.workshop import read_job_meta

HEADER = "# Human operator messages (high priority, subject to safety and ownership rules)"
TAG = "[from the human operator]"


# ============================================================================================ the say harness
def _job_id(h: E2EHarness) -> str:
    """The id of the job being run (``h.job_id`` is only set once ``run_job`` returns)."""
    ids = {key.split("/")[1] for key in list(h.world.disk.store) if key.startswith("jobs/")}
    assert len(ids) == 1, ids
    return next(iter(ids))


def _operator_section(prompt: str) -> str:
    """What a Santa prompt carries under its operator header ("" without one)."""
    return prompt.split(HEADER, 1)[1] if HEADER in prompt else ""


def _is_operator_line(line: str) -> bool:
    return f" you {TAG}: " in line


def _only_operator_lines(chat_out: str) -> bool:
    lines = [line for line in chat_out.splitlines() if line.strip()]
    return bool(lines) and all(_is_operator_line(line) for line in lines)


def _assert_operator_lines_first(chat_out: str, needle: str) -> list[str]:
    """The line holding ``needle`` is an operator line, and every operator line comes before any teammate line."""
    lines = chat_out.splitlines()
    hits = [line for line in lines if needle in line]
    assert hits and all(_is_operator_line(line) for line in hits), f"{needle!r} is not an operator line:\n{chat_out}"
    flags = [_is_operator_line(line) for line in lines]
    assert flags == sorted(flags, reverse=True), f"a teammate line comes before an operator line:\n{chat_out}"
    return lines


class Operator:
    """``elves say`` as the operator runs it: the job status when the message was sent and what came of it."""

    def __init__(self, h: E2EHarness) -> None:
        self.h = h
        self.log: list[tuple[str, str, object]] = []

    def say(self, label: str, text: str) -> object:
        disk = self.h.world.disk
        job_id = _job_id(self.h)
        status = read_job_meta(disk, job_id).status
        try:
            outcome: object = post_human_message(disk, job_id, text).message
        except ValueError as exc:
            outcome = exc
        self.log.append((label, status, outcome))
        return outcome

    def accepted(self) -> dict[str, str]:
        """``{label: job status}`` for every message ``elves say`` accepted."""
        return {label: status for label, status, outcome in self.log if isinstance(outcome, str)}


@dataclass
class SayScenario(WishListScenario):
    """The wish-list story plus injection points, and a record of what each brain was given.

    - ``hooks``: ``plan(prompt, attempt)`` runs inside the planning call, ``qa(session)`` inside a QA round and
      ``elf_start(session)`` as an elf brain starts, each in the thread that makes that call.
    - ``probes[agent]``: what ``chat_read(mentions_only=True)`` returns to that elf as its session starts, read by
      a second bridge so the elf's own read cursor does not move.
    - ``reads[agent]``: every ``chat_read`` the elf itself made, as the elf saw it.
    - ``obey[agent](session, chat_out)``: that elf follows elf_work.md step 4, one ``chat_read(mentions_only=True)``
      right before its final push, and acts on what the operator asked.
    - An elf woken by operator lines alone while it waits for a teammate keeps waiting (elf_work.md "keep waiting
      until they reply"), so an operator message never makes a scripted elf give up a handoff.
    """

    hooks: dict = field(default_factory=dict)
    probes: dict = field(default_factory=dict)
    reads: dict = field(default_factory=dict)
    obey: dict = field(default_factory=dict)
    qa_prompts: list = field(default_factory=list)
    santa_prompts: list = field(default_factory=list)

    def plan(self, claude, prompt, attempt):
        if "plan" in self.hooks:
            self.hooks["plan"](prompt, attempt)
        return super().plan(claude, prompt, attempt)

    def qa(self, s):
        self.qa_prompts.append(s.prompt)
        if "qa" in self.hooks:
            self.hooks["qa"](s)
        return super().qa(s)

    def santa_repair(self, s):
        self.santa_prompts.append(s.prompt)
        return super().santa_repair(s)

    def elf(self, s):
        if "elf_start" in self.hooks:
            self.hooks["elf_start"](s)
        probe = BridgeCore(s.box, s.world.disk, s.job_id, s.agent, s.bridge["cwd"])
        self.probes.setdefault(s.agent, []).append(probe.chat_read(since_ms=0, mentions_only=True))
        self._instrument(s)
        return super().elf(s)

    def _instrument(self, s) -> None:
        tool = s.tool  # BrainSession.ok/bash/read all call self.tool, so this wraps every tool call of the elf

        def recorded_tool(name, **args):
            out = tool(name, **args)
            if name == "chat_read":
                for _ in range(3):
                    if not (args.get("wait_seconds") and _only_operator_lines(out)):
                        break
                    out += "\n" + tool(name, **args)
                self.reads.setdefault(s.agent, []).append(out)
            return out

        s.tool = recorded_tool
        if s.agent not in self.obey:
            return
        bash = s.bash

        def bash_obeying_the_operator(command, *, expect=0):
            if command.startswith("git add -A") and "git push" in command:
                self.obey[s.agent](s, s.ok("chat_read", mentions_only=True))
            return bash(command, expect=expect)

        s.bash = bash_obeying_the_operator


def test_the_say_harness_leaves_the_wish_list_story_unchanged(monkeypatch):
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["merged_branches"] == ["elf-1/store", "elf-2/api", "elf-3/ui"]
    assert len(sc.plans) == 1 and len(sc.qa_prompts) == 2
    conflict, qa_fix = sc.santa_prompts
    assert "produced conflicts" in conflict and "QA findings" in qa_fix
    assert sorted(sc.probes) == ["elf-1", "elf-2", "elf-3"]
    for agent in ("elf-2", "elf-3"):
        assert any("src/store.js is pushed" in chunk for chunk in sc.handoffs_seen[agent])
    assert any("yes: 201" in answer for answer in sc.answers)
    # Without an operator message nobody is given an operator section or an operator line.
    assert not [m for m in h.chat() if m["agent"] == "you"]
    assert all(HEADER not in prompt for prompt in [*sc.plans, *sc.santa_prompts, *sc.qa_prompts])
    assert all(TAG not in out for outs in [*sc.probes.values(), *sc.reads.values()] for out in outs)
