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

import io
import json
import threading
from dataclasses import dataclass, field

import pytest
from rich.console import Console
from typer.testing import CliRunner

from fakes import E2EHarness, MemDisk, WishListScenario

import elves.archil_client as archil_client
import elves.cli as cli
from elves.bridge import BridgeCore
from elves.config import Settings
from elves.models import ChatMessage, JobMetadata
from elves.report import collect_report_data
from elves.report_md import render_report_markdown
from elves.say import format_operator_notes_for_santa, post_human_message
from elves.watch import fetch_watch_snapshot, render_watch_view
from elves.workshop import read_chat, read_job_meta, write_job_meta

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


# ======================================================================================== say in every phase
def _human_divs(html: str) -> int:
    return html.count('<div class="msg" data-human="1">')  # the CSS also has [data-human="1"]: count the divs


def test_say_is_accepted_in_every_active_phase_and_refused_once_the_job_is_done(monkeypatch):
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)
    h.world.on("exec", lambda ev: op.say("S1", "S1 @all prefer small focused commits"),
               when=lambda ev: ev.box.agent == "santa" and "git init -q --bare" in ev.command)
    sc.hooks["plan"] = lambda prompt, attempt: attempt == 1 and op.say("S2", "S2 @all name things after wishes")
    h.world.on("fork", lambda ev: op.say("S3", "S3 keep CONTRACT.md exactly as written"),
               when=lambda ev: ev.stage == "request")
    sc.hooks["elf_start"] = lambda s: s.agent == "elf-1" and s.attempt == 1 and op.say("S4", "S4 @elf-1 keep store.js tiny")
    h.world.on("exec", lambda ev: op.say("S5", "S5 @santa keep both README sections"),
               when=lambda ev: ev.box.agent == "santa" and ev.command.startswith("git merge --no-ff"))
    sc.hooks["qa"] = lambda s: s.attempt == 1 and op.say("S6", "S6 @santa reject empty wishes with 400")
    h.run()
    h.assert_clean_exit("done")
    late = op.say("S7", "S7 one more thing")

    assert op.accepted() == {"S1": "starting", "S2": "planning", "S3": "spawning", "S4": "working",
                             "S5": "integrating", "S6": "showtime"}, op.log
    assert isinstance(late, ValueError) and "not running (status: done)" in str(late)
    # Santa's plan prompt has what was said before planning started; S2 was said during that planning call.
    assert f"{TAG}: S1 @all" in _operator_section(sc.plans[0]) and "S2" not in sc.plans[0]
    # Each repair prompt carries every operator message said before it was written, tagged.
    conflict, qa_fix = sc.santa_prompts
    for label in ("S1", "S2", "S3", "S4", "S5"):
        assert f"{TAG}: {label} " in _operator_section(conflict), label
    assert "S6" not in conflict
    for label in ("S1", "S2", "S3", "S4", "S5", "S6"):
        assert f"{TAG}: {label} " in _operator_section(qa_fix), label
    # Every elf starts with the broadcasts in front of its teammates' lines; S4 is for elf-1 alone.
    for agent in ("elf-1", "elf-2", "elf-3"):
        first = sc.probes[agent][0]
        for needle in ("S1 @all prefer", "S2 @all name", "S3 keep CONTRACT.md"):
            _assert_operator_lines_first(first, needle)
        assert ("S4 @elf-1 keep store.js tiny" in first) == (agent == "elf-1"), first
    # The report and its Markdown show each operator message once, as the operator; nothing verifies or counts it.
    html = h.report_html()
    assert _human_divs(html) == 6 and "you &middot; operator" in html
    data = collect_report_data(h.world.disk, h.job_id)
    md = render_report_markdown(data)
    assert md.count("| you (human operator) |") == 6 and "S3 keep CONTRACT.md exactly as written" in md
    assert not [claim for claim in data.receipts.claims if claim.agent == "you"]
    patch_notes = h.world.disk.text(f"jobs/{h.job_id}/result/PATCH_NOTES.md")
    assert "S1 @all" not in patch_notes and "### you" not in patch_notes


# ============================================================================================== while Santa plans
def _planning_run(monkeypatch) -> tuple[SayScenario, E2EHarness, Operator]:
    """S is said as the job starts; P during the first planning call, which is rejected and asked again."""
    sc = SayScenario(plan_rejections=1)
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)
    h.world.on("exec", lambda ev: op.say("S", "@all S: plain CommonJS modules only"),
               when=lambda ev: ev.box.agent == "santa" and "git init -q --bare" in ev.command)
    sc.hooks["plan"] = lambda prompt, attempt: attempt == 1 and op.say("P", "@santa P: keep the store and the API apart")
    h.run()
    h.assert_clean_exit("done")
    return sc, h, op


def test_operator_message_said_while_santa_plans(monkeypatch):
    sc, h, op = _planning_run(monkeypatch)
    assert op.accepted() == {"S": "starting", "P": "planning"}
    assert [a["attempt"] for a in h.result.plan_attempts] == [1, 2]
    first, replan = sc.plans
    # The first planning prompt was written before P: it carries S only, under the operator header.
    assert _operator_section(first).strip() == f"- {TAG}: @all S: plain CommonJS modules only"
    # The re-plan keeps that section and adds the rejection (P is missing: see the xfail test below).
    assert f"{TAG}: @all S: plain CommonJS" in _operator_section(replan) and "Your previous plan was rejected" in replan
    # Santa's repair prompts carry both, in the order they were said.
    for prompt in sc.santa_prompts:
        section = _operator_section(prompt)
        assert section.index("@all S: plain CommonJS") < section.index("@santa P: keep the store and the API apart")
    # The elves see the broadcast; P is addressed to Santa only.
    for agent in ("elf-1", "elf-2", "elf-3"):
        assert "S: plain CommonJS" in sc.probes[agent][0] and "P: keep the store" not in sc.probes[agent][0]


@pytest.mark.xfail(
    strict=True,
    reason="run_job reads the operator notes once, before the first planning call, and the re-plan reuses them",
)
def test_operator_message_said_while_santa_plans_reaches_the_replan_prompt(monkeypatch):
    sc, _h, op = _planning_run(monkeypatch)
    assert op.accepted()["P"] == "planning"
    assert "@santa P: keep the store and the API apart" in _operator_section(sc.plans[1])


# ===================================================================================================== mid-work
def test_operator_message_during_work_reaches_the_addressed_elf_first_and_it_acts_on_it(monkeypatch):
    """Said while elf-1 runs its tests: elf-1's next read (elf_work.md step 4, before its final push) leads with
    the operator line, elf-1 does what it asks in a file it owns and acknowledges it; nobody else is told."""
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)
    ask = '@elf-1 add "license": "MIT" to package.json'
    h.world.on("exec", lambda ev: op.say("W", ask),
               when=lambda ev: ev.box.agent == "elf-1" and ev.command.startswith("npm install"))

    def add_license(s, chat_out: str) -> None:
        if not any(_is_operator_line(line) and '"license": "MIT"' in line for line in chat_out.splitlines()):
            return
        package = json.loads(s.read("package.json"))
        s.ok("write_file", path="package.json", content=json.dumps({**package, "license": "MIT"}, indent=2) + "\n")
        s.ok("chat_say", message='@you elf-1 added "license": "MIT" to package.json.')

    sc.obey["elf-1"] = add_license
    h.run()
    summary = h.assert_clean_exit("done")
    assert op.accepted() == {"W": "working"}
    step4 = sc.reads["elf-1"][-1]
    lines = _assert_operator_lines_first(step4, ask)
    assert lines[0].endswith(f"you {TAG}: {ask}") and "santa: Plan ready" in "\n".join(lines[1:])
    assert json.loads(h.main_tree()["package.json"])["license"] == "MIT"  # merged into main with elf-1's branch
    assert summary["merged_branches"] == ["elf-1/store", "elf-2/api", "elf-3/ui"]
    ack = [m for m in h.chat() if m["agent"] == "elf-1" and m["message"].startswith("@you ")]
    assert len(ack) == 1 and ack[0]["mentions"] == ["you"]
    for agent in ("elf-2", "elf-3"):
        assert not any("license" in out for out in [*sc.probes[agent], *sc.reads[agent]])
    for prompt in sc.santa_prompts:
        assert f"{TAG}: {ask}" in _operator_section(prompt)


def test_mid_work_broadcast_reaches_the_waiting_elves_first(monkeypatch):
    """Said as elf-1 pushes, while elf-2 and elf-3 wait in chat_read(wait_seconds, mentions_only=True) for its
    handoff: the read that brings the operator line has it first, and the handoff still arrives."""
    sc = SayScenario(chat_wait_seconds=20)  # a wait returns as soon as a line lands; 20 s only guards slow machines
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)
    say = "@all mid-work: keep every wish under 80 characters"
    h.world.on("exec", lambda ev: op.say("M", say),
               when=lambda ev: ev.box.agent == "elf-1" and "git push -q origin elf-1/store" in ev.command)
    h.run()
    h.assert_clean_exit("done")
    assert op.accepted() == {"M": "working"}
    for agent in ("elf-2", "elf-3"):
        brought = [out for out in sc.reads[agent] if say in out]
        assert len(brought) == 1, f"{agent} was shown the operator line {len(brought)} times: {sc.reads[agent]}"
        _assert_operator_lines_first(brought[0], say)
        assert any("src/store.js is pushed" in chunk for chunk in sc.handoffs_seen[agent])
    assert any("yes: 201" in answer for answer in sc.answers)  # the elves' own conversation went on as usual
    for prompt in sc.santa_prompts:
        assert f"{TAG}: {say}" in _operator_section(prompt)
    buf = io.StringIO()
    snapshot = fetch_watch_snapshot(h.world.disk, h.job_id)
    Console(file=buf, width=200, force_terminal=False).print(render_watch_view(snapshot, chat_lines=80, live=False))
    assert f"YOU [operator]: {say}" in buf.getvalue()


# ============================================================================================ Santa's repair rounds
def test_operator_messages_reach_each_santa_repair_round_said_before_it(monkeypatch):
    """R0 is said as Santa merges, R1 inside the conflict repair, R2 inside the QA-fix repair."""
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)

    def in_santa_brain(ev, command: str) -> bool:
        return (ev.box.agent == "santa" and ev.command.startswith(command)
                and threading.current_thread().name == "fake-brain-santa")

    h.world.on("exec", lambda ev: op.say("R0", "@santa R0: keep both README sections"),
               when=lambda ev: ev.box.agent == "santa" and ev.command.startswith("git merge --no-ff"))
    h.world.on("exec", lambda ev: op.say("R1", "@santa R1: say in chat which files you changed"),
               when=lambda ev: in_santa_brain(ev, "git status --short; git diff"))
    h.world.on("exec", lambda ev: op.say("R2", "@santa R2: thanks, ship it"),
               when=lambda ev: in_santa_brain(ev, "npm install && npm test && git add -A"))
    h.run()
    h.assert_clean_exit("done")
    assert op.accepted() == {"R0": "integrating", "R1": "integrating", "R2": "showtime"}, op.log
    conflict, qa_fix = sc.santa_prompts
    assert "produced conflicts" in conflict and "QA findings" in qa_fix
    assert _operator_section(conflict).strip() == f"- {TAG}: @santa R0: keep both README sections"
    assert _operator_section(qa_fix).strip().splitlines() == [
        f"- {TAG}: @santa R0: keep both README sections",
        f"- {TAG}: @santa R1: say in chat which files you changed",
    ]
    # Inside the QA-fix round Santa reads the chat itself: the operator lines come first, oldest first.
    fixer = [s for s in h.claude.sessions if s.agent == "santa" and "QA findings" in s.prompt]
    reads = [out for name, _args, out in fixer[0].transcript if name == "chat_read"]
    lines = _assert_operator_lines_first(reads[0], "R1: say in chat")
    assert [line.split(f"{TAG}: ", 1)[1] for line in lines[:2]] == [
        "@santa R0: keep both README sections", "@santa R1: say in chat which files you changed"]
    # R2 came after the last repair prompt was written, and the QA prompts carry no operator messages.
    assert len(sc.santa_prompts) == 2 and not any("R2" in prompt for prompt in sc.qa_prompts)


# ================================================================================================== QA showtime
def test_operator_message_during_qa_is_accepted_but_reaches_santa_not_the_qa_prompt(monkeypatch):
    """Said during QA round 1 (status showtime). The QA elf's own bridge would show it, tagged, but the QA prompt
    never mentions the chat or the operator; Santa's QA-fix repair is where it lands."""
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    op = Operator(h)
    say = "@qa-elf also check that GET /api/wishes/1 answers 404"
    qa_chat: list[str] = []

    def qa_round(s) -> None:
        if s.attempt == 1:
            op.say("Q", say)
        else:
            probe = BridgeCore(s.box, s.world.disk, s.job_id, s.agent, s.bridge["cwd"])
            qa_chat.append(probe.chat_read(since_ms=0, mentions_only=True))

    sc.hooks["qa"] = qa_round
    h.run()
    h.assert_clean_exit("done")
    assert op.accepted() == {"Q": "showtime"}
    assert len(sc.qa_prompts) == 2 and not any("api/wishes/1" in prompt for prompt in sc.qa_prompts)
    assert not any(HEADER in prompt or TAG in prompt for prompt in sc.qa_prompts)
    _assert_operator_lines_first(qa_chat[0], say)
    assert [s.agent for s in h.claude.sessions if s.kind == "qa"] == ["qa-elf", "qa-elf"]
    assert f"{TAG}: {say}" in _operator_section(sc.santa_prompts[1])


# ================================================================================================ the elves say CLI
def test_cli_say_end_to_end_against_the_fake_disk(monkeypatch, tmp_path):
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    monkeypatch.setattr(cli, "load_settings", lambda _path: Settings(archil_api_key="key-cli-test-00000000",
                                                                    elves_disk_id="disk-e2e"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _settings: h.world.disk)
    env = ["--env-file", str(tmp_path / ".env")]
    runner = CliRunner()
    said = "@all \x1b]52;c;ZXZpbA==\x07keep both README sections, token sk-ant-api03-zzzzzzzz9999\x1b[2J"
    during: dict[str, object] = {}

    def while_planning(_prompt, attempt) -> None:
        if attempt == 1:
            job_id = _job_id(h)
            during["ok"] = runner.invoke(cli.app, ["say", job_id, said, *env], catch_exceptions=False)
            during["unknown"] = runner.invoke(cli.app, ["say", "20991231-0000Z-nope", "hi", *env])
            during["invalid"] = runner.invoke(cli.app, ["say", "../etc", "hi", *env])
            during["empty"] = runner.invoke(cli.app, ["say", job_id, "  \x1b\x07  ", *env])

    sc.hooks["plan"] = while_planning
    h.run()
    h.assert_clean_exit("done")
    after = runner.invoke(cli.app, ["say", h.job_id, "one more thing", *env])

    ok = during["ok"]
    assert ok.exit_code == 0 and f"Posted to {h.job_id} as you at " in ok.output, ok.output
    assert "\x1b" not in ok.output
    assert during["unknown"].exit_code == 1 and "was not found" in during["unknown"].output
    assert during["invalid"].exit_code == 1 and "Invalid job id" in during["invalid"].output
    assert during["empty"].exit_code == 1 and "must not be empty" in during["empty"].output
    assert after.exit_code == 1 and "not running (status: done)" in after.output
    stored = [m for m in read_chat(h.world.disk, h.job_id) if m.agent == "you"]
    assert len(stored) == 1, stored
    cleaned = stored[0].message
    assert "keep both README sections" in cleaned and "[REDACTED]" in cleaned
    assert not any(ch in cleaned for ch in "\x1b\x07") and "sk-ant-api03" not in cleaned
    # The elves and Santa get the cleaned text, never the escape or the secret.
    for agent in ("elf-1", "elf-2", "elf-3"):
        seen = sc.probes[agent][0]
        _assert_operator_lines_first(seen, cleaned)
        assert "\x1b" not in seen and "sk-ant-api03" not in seen
    for prompt in sc.santa_prompts:
        section = _operator_section(prompt)
        assert "keep both README sections, token [REDACTED]" in section
        assert "\x1b" not in section and "sk-ant-api03" not in section
    # The final report and its Markdown show it as the operator's message.
    html = h.report_html()
    assert _human_divs(html) == 1 and "keep both README sections, token [REDACTED]" in html
    assert "sk-ant-api03" not in html
    md = render_report_markdown(collect_report_data(h.world.disk, h.job_id))
    row = [line for line in md.splitlines() if "| you (human operator) |" in line]
    assert len(row) == 1 and "keep both README sections, token" in row[0] and "REDACTED" in row[0]
    assert "sk-ant-api03" not in md


def test_say_is_refused_while_santa_keeps_the_finished_app_alive(monkeypatch):
    sc = SayScenario()
    h = E2EHarness(monkeypatch, scenario=sc)
    h.run(keep_alive_minutes=1)
    h.assert_clean_exit("done", keep_alive_minutes=1)  # Santa's sandbox still serves the app
    with pytest.raises(ValueError, match=r"not running \(status: done\)"):
        post_human_message(h.world.disk, h.job_id, "@santa one more thing")
    assert not [m for m in h.chat() if m["agent"] == "you"]
