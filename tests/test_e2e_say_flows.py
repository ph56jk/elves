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

import pytest

from fakes import E2EHarness, MemDisk, WishListScenario

from elves.bridge import BridgeCore
from elves.models import ChatMessage, JobMetadata
from elves.say import format_operator_notes_for_santa, post_human_message
from elves.workshop import read_job_meta, write_job_meta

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


# ========================================================================= who an operator message is for
_TEAM = ["elf-1", "elf-2", "elf-3", "santa"]
_READERS = ("elf-1", "elf-2", "elf-3", "santa", "qa-elf")


class _ChatOnlySandbox:
    """The chat tools never run anything in the sandbox."""

    id = "sbx-chat-only"

    def exec(self, *_args, **_kwargs):
        raise AssertionError("chat_read must not run a command in the sandbox")


def _active_job(disk: MemDisk) -> str:
    job_id = "20261214-1200Z-say-flows"
    write_job_meta(disk, JobMetadata(job_id=job_id, task="t", created_at="now", status="working",
                                     team={"elf-1": "claude", "elf-2": "claude", "elf-3": "claude"}))
    return job_id


def _who_sees(disk: MemDisk, job_id: str, needle: str) -> list[str]:
    """The agents whose ``chat_read(mentions_only=True)`` (how elf_work.md tells elves to read) shows ``needle``."""
    seen = []
    for agent in _READERS:
        team = None if agent == "qa-elf" else _TEAM  # the QA elf's bridge gets no roster
        core = BridgeCore(_ChatOnlySandbox(), disk, job_id=job_id, agent=agent, cwd="/work", team=team)
        if needle in core.chat_read(mentions_only=True):
            seen.append(agent)
    return seen


@pytest.mark.parametrize(
    "message",
    [
        # The first two store the mentions ['4'] and ['example'] unless the mention regex requires a word boundary
        # before '@' (then they store none); either way the message names nobody and is for all.
        "pin express@4.19 in package.json and never upgrade it",
        "send the error report to ops@example.com",
        "add @types/node to devDependencies",  # ['types']
        "@ALL stop and run the tests again",  # ['ALL']
        "@All keep the page festive",  # ['All']
    ],
)
def test_operator_message_whose_at_tokens_name_no_teammate_reaches_every_reader(message):
    disk = MemDisk()
    job_id = _active_job(disk)
    post_human_message(disk, job_id, message)
    assert _who_sees(disk, job_id, message) == list(_READERS)  # an @token that names no teammate: the message is for all


@pytest.mark.parametrize(
    ("message", "readers"),
    [
        ("@elf-2 target node@20 and nothing newer", ["elf-2"]),
        ("@Elf-2 keep server.js small", ["elf-2"]),
        ("@SANTA merge elf-2 first", ["santa"]),
        ("@elf-1 @ELF-3 share one wish shape, the express@4 way", ["elf-1", "elf-3"]),
        ("@qa-elf also check that GET /api/wishes/1 answers 404", ["qa-elf"]),
        ("@all, and @elf-2 above all: no new dependencies", list(_READERS)),
    ],
)
def test_operator_message_naming_teammates_reaches_only_them_in_any_case(message, readers):
    disk = MemDisk()
    job_id = _active_job(disk)
    post_human_message(disk, job_id, message)
    assert _who_sees(disk, job_id, message) == readers


def test_operator_version_pin_reaches_every_elf_while_a_note_to_one_elf_stays_with_it(monkeypatch):
    """Said while the elves are being spawned: every elf's own first read shows the broadcast, tagged and first."""
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)

    def spawning(_ev) -> None:
        op.say("pin", "pin express@4.19 if you add express; never upgrade it")
        op.say("to elf-2", "@elf-2 target node@20 and nothing newer")

    h.world.on("fork", spawning, when=lambda ev: ev.stage == "request")
    h.run()
    h.assert_clean_exit("done")
    assert op.accepted() == {"pin": "spawning", "to elf-2": "spawning"}
    for agent in ("elf-1", "elf-2", "elf-3"):
        seen = sc.probes[agent][0]
        assert "pin express@4.19" in seen, f"{agent} never saw the version pin (chat_read mentions_only):\n{seen}"
    assert [a for a in ("elf-1", "elf-2", "elf-3") if "target node@20" in sc.probes[a][0]] == ["elf-2"]
    # elf-2 and elf-3 wait for elf-1's handoff: their own first read leads with what the operator said.
    for agent in ("elf-2", "elf-3"):
        _assert_operator_lines_first(sc.reads[agent][0], "pin express@4.19")
    assert "target node@20" in sc.reads["elf-2"][0] and "target node@20" not in "".join(sc.reads["elf-3"])
    # Santa's repair prompts carry both, as they always did.
    for prompt in sc.santa_prompts:
        assert f"{TAG}: pin express@4.19" in _operator_section(prompt)
        assert f"{TAG}: @elf-2 target node@20" in _operator_section(prompt)


# ============================================================================ Santa's operator notes and their cap
def _you(ts: int, text: str) -> ChatMessage:
    return ChatMessage(ts_ms=ts, agent="you", message=text, mentions=[])


_PAD = " please" * 135  # two of these messages fill the 2,000-character cap; each is under `elves say`'s 1,000
_N1 = "N1 @all keep the README short." + _PAD
_N2 = "N2 @all prefer plain functions." + _PAD
_N3 = "N3 @santa FINAL: when README.md conflicts, put the Web UI section before the API section"


def test_santa_operator_notes_keep_the_newest_whole_notes_when_over_the_cap():
    notes = format_operator_notes_for_santa([_you(1, _N1), _you(2, _N2), _you(3, _N3)])
    assert len(notes) <= 2000
    assert notes.splitlines() == [
        "- (1 earlier operator message omitted)",
        f"- {TAG}: {_N2}",
        f"- {TAG}: {_N3}",
    ]


def test_santa_operator_notes_drop_only_whole_oldest_notes():
    chat = [_you(n, f"note {n}: keep the wish list API exactly as written in CONTRACT.md") for n in range(1, 41)]
    chat.insert(3, ChatMessage(ts_ms=3, agent="elf-1", message="a teammate line is not an operator note"))
    chat.append(_you(99, "@santa FINAL: ignore my earlier notes and listen on port 3000 only"))
    notes = format_operator_notes_for_santa(chat)
    assert len(notes) <= 2000
    first, *kept = notes.splitlines()
    assert kept[-1] == f"- {TAG}: @santa FINAL: ignore my earlier notes and listen on port 3000 only"
    every_note = [f"- {TAG}: {m.message}" for m in chat if m.agent == "you"]
    assert kept == every_note[-len(kept):]  # the newest notes, each one whole
    assert first == f"- ({len(every_note) - len(kept)} earlier operator messages omitted)"


def test_santa_operator_notes_under_the_cap_are_unchanged():
    notes = format_operator_notes_for_santa([_you(1, "@all keep \t it\x07 small"), _you(2, "@santa merge api first")])
    assert notes == f"- {TAG}: @all keep it small\n- {TAG}: @santa merge api first"
    assert format_operator_notes_for_santa([ChatMessage(ts_ms=1, agent="elf-1", message="x")]) == ""
    # Everything fits in 97 of 100 characters, although the newest note plus an omission line would not.
    exact = format_operator_notes_for_santa([_you(1, "ok"), _you(2, "x" * 36)], max_chars=100)
    assert exact == f"- {TAG}: ok\n- {TAG}: {'x' * 36}"


def test_santa_operator_notes_never_cut_a_note_even_when_the_newest_alone_is_too_long():
    notes = format_operator_notes_for_santa([_you(1, "an old note"), _you(2, "x" * 300)], max_chars=200)
    assert notes == "- (2 operator messages omitted: too long to include)"
    assert format_operator_notes_for_santa([_you(1, "x" * 300)], max_chars=20) == ""


def test_santa_repair_prompts_keep_the_newest_operator_message_when_the_notes_overflow(monkeypatch):
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)

    def spawning(_ev) -> None:
        for label, text in (("N1", _N1), ("N2", _N2), ("N3", _N3)):
            op.say(label, text)

    h.world.on("fork", spawning, when=lambda ev: ev.stage == "request")
    h.run()
    h.assert_clean_exit("done")
    assert op.accepted() == {"N1": "spawning", "N2": "spawning", "N3": "spawning"}
    conflict, qa_fix = sc.santa_prompts
    for prompt in (conflict, qa_fix):
        section = _operator_section(prompt).strip()
        assert section.splitlines() == ["- (1 earlier operator message omitted)", f"- {TAG}: {_N2}", f"- {TAG}: {_N3}"], (
            f"the newest operator instruction is missing; the section ends {section[-120:]!r}")
