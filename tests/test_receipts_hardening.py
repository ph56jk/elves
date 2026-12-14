"""Receipts on hostile or unusual input: it stays fast, and what is a claim stays checked."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from elves.models import BoardEntry, ChatMessage, LogEvent
from elves.receipts import _GRAPH_SHA_RE, _TEST_CMD_RE, BundleFacts, _cut_short_in_log, verify_job_receipts
from elves.report import ReportData

PASSED_20 = {"tests_passed": True, "test_counts": {"passed": 20, "failed": 0, "skipped": 0, "total": 20}}
FAILED_2 = {"tests_passed": False, "test_counts": {"passed": 10, "failed": 2, "skipped": 0, "total": 12}}
FILE_FACTS = BundleFacts(
    available=True, head_files=frozenset({"package.json", "server.js", "src/api.js", "tests/api.test.js"})
)


def _bash(agent: str, command: str) -> LogEvent:
    return LogEvent(ts_ms=500, agent=agent, tool="bash", args={"command": command}, ok=True)


def _receipts(*messages: str, agent: str = "elf-1", summary=None, logs=None, facts=None):
    data = ReportData(
        job_id="20261214-hardening",
        summary=summary or {},
        chat=[ChatMessage(ts_ms=1000 + i, agent=agent, message=m) for i, m in enumerate(messages)],
        tool_logs={agent: logs} if logs else {},
    )
    return verify_job_receipts(data, bundle_facts=facts)


def _seconds(fn) -> tuple[float, object]:
    start = time.perf_counter()
    result = fn()
    return time.perf_counter() - start, result


def _kind(rep, kind: str) -> list[tuple[str, str]]:
    return [(c.claim, c.verdict) for c in rep.claims if c.kind == kind]


# ----------------------------------------------------------------------------- test commands in the tool log: a linear scan, and more ways of running tests


@pytest.mark.parametrize(
    "planted",
    [
        ";a=" * 40_000,  # an env-assignment prefix that backtracked over the whole line: about 47 s
        "\n" * 120_000,  # every newline starts a match attempt; none may re-scan the newlines after it
        "time\n" * 24_000,
        "sudo -'" * 17_000,
        'a="' + ";b=" * 40_000,
        "./" + "a/" * 60_000,
    ],
    ids=["env-assignments", "newlines", "prefix-words", "prefix-flags", "open-quote", "path"],
)
def test_a_planted_tool_log_line_cannot_stall_the_test_command_scan(planted):
    # Any sandbox of the job can write logs/<agent>.jsonl (up to 16 MiB), and receipts run on every live refresh with
    # the GIL held, so the scan of one 120 KB line must stay linear.
    seconds, _ = _seconds(lambda: _TEST_CMD_RE.search(planted))
    assert seconds < 1.0
    seconds, rep = _seconds(lambda: _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", planted)]))
    assert seconds < 2.0
    assert [c.kind for c in rep.claims] == ["tests"]


@pytest.mark.parametrize(
    "command",
    [
        "time npm test",
        "env CI=1 npm test",
        "if npm test; then echo ok; fi",
        "{ npm test; } 2>&1 | tail -5",
        "! npm test",
        'for f in tests/*.js; do node --test "$f"; done',
        "npx -y jest",
        "npx --yes vitest run",
        "./node_modules/.bin/jest --ci",
        ".venv/bin/pytest -q",
        ".venv/bin/python -m pytest -q",
        "python3.12 -m pytest -q",
        "pnpm vitest run",
        "npm test>out.txt 2>&1",
        "sudo -E npm test",
        "nohup npm test &",
        'FOO="a b" npm test',
    ],
)
def test_more_ways_of_running_tests_are_test_runs(command):
    assert _TEST_CMD_RE.search(command), command
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", command)])
    assert [(c.verdict, c.evidence) for c in rep.claims if c.kind == "tests"] == [
        ("consistent", "own-branch claim; final integration run passed (20 passed); elf-1 ran a test command")
    ]


@pytest.mark.parametrize(
    "command",
    ["npm i -D jest", "grep -r jest src/ > out.txt", "pip install pytest", "yarn add -D vitest", "cat jest.config.js"],
)
def test_naming_a_test_runner_is_still_no_test_run(command):
    assert not _TEST_CMD_RE.search(command), command


# ----------------------------------------------------------------------------- commands the tool log cut short


def test_a_command_redacted_after_the_cut_still_counts_as_cut_short():
    # BridgeCore._audit cuts a string argument to 500 characters plus "..." first and redacts secrets afterwards, so a
    # cut command that held a secret is logged shorter than 500 characters. Its test step may be past the cut.
    logged = (
        "git -c http.extraHeader='Authorization: token [REDACTED]' fetch -q origin elf-2/store && "
        + "git merge -q --no-edit origin/elf-2/store && " * 8
        + "git mer..."
    )
    assert len(logged) < 500
    assert _cut_short_in_log(logged)
    assert not _cut_short_in_log("echo waiting...")  # a short command that merely ends in dots is complete
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", logged)])
    assert [c.verdict for c in rep.claims if c.kind == "tests"] == ["consistent"]


# ----------------------------------------------------------------------------- file claims: negated clauses, and a linear scan


def test_the_file_claim_scan_stays_linear_on_a_huge_message():
    # One message naming 8000 files took 19 s (one per line) and 35 s (one comma list) when every file token
    # re-split the whole text before it.
    names = [f"src/f{k}.js" for k in range(8000)]
    for message in ("pushed:\n" + "\n".join(names), "pushed " + ", ".join(names)):
        seconds, rep = _seconds(lambda message=message: _receipts(message, facts=FILE_FACTS))
        assert seconds < 5.0
        assert len(_kind(rep, "file")) == 8000


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "@santa waited 4 times for elf-1/store; it never arrived, so I pushed src/api.js and server.js with the "
            "store tests skipped.",
            [("src/api.js", "verified"), ("server.js", "verified")],
        ),
        (
            "@santa Waited for @elf-1 but store never landed, so elf-2/api has src/api.js and tests/api.test.js "
            "(store tests skip).",
            [("src/api.js", "verified"), ("tests/api.test.js", "verified")],
        ),
        ("@santa waited for elf-1/store, then pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        ("Never mind the flaky run, I pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        (
            "Didn't need package.json changes, pushed src/ghost.js and src/api.js",
            [("src/ghost.js", "contradicted"), ("src/api.js", "verified")],
        ),
        ("I did not touch src/a.js, but pushed src/api.js", [("src/api.js", "verified")]),
    ],
)
def test_a_delivery_claim_after_a_negation_in_the_same_sentence_is_still_checked(message, expected):
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    "message",
    [
        "@santa waited 4 times for elf-1/store to be pushed; it never arrived; tests that need src/store.js skip. "
        "Pushed src/api.js",
        "@santa waited 4 times for elf-1/store to be pushed. It never arrived. Tests that need src/store.js skip. "
        "Pushed src/api.js",
        "pushed src/api.js; still waiting on src/store.js",
        "I never pushed src/store.js, but pushed src/api.js",
    ],
)
def test_a_file_the_elf_waits_for_or_never_pushed_is_not_a_delivery_claim(message):
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == [("src/api.js", "verified")]


# ----------------------------------------------------------------------------- Santa's failure counts


def test_a_santa_failure_claim_is_verified_only_when_every_count_matches():
    assert _kind(_receipts("10 pass, 2 fail", agent="santa", summary=FAILED_2), "tests") == [
        ("10 pass, 2 fail", "verified")
    ]
    # The same failed count with other pass counts may be an earlier run of the heal loop: indirect evidence only.
    for message in ("5 pass, 2 fail", "15 tests, 13 passed, 2 failed"):
        assert [v for _, v in _kind(_receipts(message, agent="santa", summary=FAILED_2), "tests")] == ["consistent"]


# ----------------------------------------------------------------------------- a reviewer identity quotes test counts, it does not claim them


def test_a_reviewer_identity_quoting_test_counts_makes_no_test_claim():
    # The read-only reviewer-<slot> has no shell (elf_review.md): a count in its chat quotes the author.
    rep = _receipts(
        "@elf-1 reviewed elf-1/store: README.md says 40 passed, 0 failed but the suite has 12 tests; please fix.",
        agent="reviewer-elf-1",
        summary={"tests_passed": True, "test_counts": {"passed": 12, "failed": 0}},
    )
    assert _kind(rep, "tests") == []


# ----------------------------------------------------------------------------- wrong-shaped review data


@pytest.mark.parametrize("verdict", [["approve"], {"approve": True}, 3, None])
def test_a_review_with_a_wrong_shaped_verdict_does_not_crash_receipts(verdict):
    data = ReportData(
        job_id="20261214-review-shape",
        summary={"reviews": [{"reviewer": "reviewer-elf-1", "verdict": verdict}]},
        board=[BoardEntry(agent="reviewer-elf-1", status="done", summary="done")],
    )
    done = [(c.verdict, c.evidence) for c in verify_job_receipts(data).claims if c.kind == "done"]
    assert done == [("unverifiable", "no finished review by reviewer-elf-1 recorded")]


# ----------------------------------------------------------------------------- the merge graph: one line per newline, matched in linear time


def test_a_long_merge_graph_indent_is_matched_in_linear_time():
    seconds, _ = _seconds(lambda: _GRAPH_SHA_RE.match(" " * 100_000 + "x"))
    assert seconds < 0.5


@pytest.mark.parametrize("separator", ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_a_line_separator_in_a_commit_subject_cannot_forge_a_recorded_sha(separator):
    # git keeps these characters inside %s, and str.splitlines() splits on them: the subject "fix<sep>* c0ffee1"
    # would start a fake graph line led by a SHA that no commit has.
    graph = f"* f766aa1 (HEAD -> main) fix{separator}* c0ffee1 forged\n* 44e58f7 init"
    rep = _receipts("READY store c0ffee1", "merged f766aa1", summary={"merge_graph": graph})
    assert dict(_kind(rep, "commit")) == {"commit c0ffee1": "contradicted", "commit f766aa1": "verified"}


def test_an_octopus_merge_line_of_the_merge_graph_records_its_sha():
    graph = "*-.   3988ce4 (HEAD -> main) Merge three\n|\\ \\  \n| | * 1234abc c\n* | | 44e58f7 init"
    rep = _receipts("merged 3988ce4", summary={"merge_graph": graph})
    assert _kind(rep, "commit") == [("commit 3988ce4", "verified")]


# ----------------------------------------------------------------------------- commits_by_agent: one entry per commit


@pytest.mark.parametrize("separator", ["\r", "\x0b", "\x0c", "\x1c", "\x85", "\u2028"])
def test_commits_by_agent_keeps_one_entry_per_commit_whatever_its_subject(monkeypatch, separator):
    # `git log --format='%h %s'` prints one commit per "\n"; splitlines() made a forged entry of the subject's tail.
    import elves.orchestrator as orchestrator

    stdout = f"c640237 fix{separator}c0ffee1 forged\n44e58f7 init\n"
    monkeypatch.setattr(
        orchestrator, "exec_with_retry", lambda *_a, **_kw: SimpleNamespace(exit_code=0, stdout=stdout, stderr="")
    )
    entries = orchestrator._git_commits(SimpleNamespace(id="sbx-test"), "main..origin/elf-1/store")
    assert entries == [f"c640237 fix{separator}c0ffee1 forged", "44e58f7 init"]
    rep = _receipts("READY store c0ffee1", summary={"commits_by_agent": {"elf-1": entries}})
    assert _kind(rep, "commit") == [("commit c0ffee1", "contradicted")]


# ----------------------------------------------------------------------------- file claims against a big tree


def test_basename_file_claims_cost_no_sort_of_the_tree_per_message():
    # A capped HEAD listing holds up to 200k paths. "app.js" (a name without a folder) is matched by file name; that
    # match sorted every known path once per token, about 0.25 s per message for 200k paths.
    files = frozenset(f"src/m{i}/f{i}.js" for i in range(100_000)) | {"public/app.js"}
    facts = BundleFacts(available=True, head_files=files)
    data = ReportData(
        job_id="20261214-hardening",
        summary={},
        chat=[ChatMessage(ts_ms=i, agent="elf-1", message="pushed app.js and server.js") for i in range(100)],
    )
    seconds, rep = _seconds(lambda: verify_job_receipts(data, bundle_facts=facts))
    assert seconds < 3.0
    assert (rep.total, rep.consistent, rep.contradicted) == (200, 100, 100)
    assert {c.evidence for c in rep.claims if c.verdict == "consistent"} == {
        "only the file name matches public/app.js in bundle HEAD / touched files"
    }


# ----------------------------------------------------------------------------- the bridge's 500-character tool log


def _logged_command(command: str) -> str:
    """The bash command as the bridge's audit log keeps it (BridgeCore._audit), read back like receipts read it."""
    from elves.bridge import BridgeCore
    from elves.workshop import read_all_tool_logs
    from tests.fakes import MemDisk

    disk = MemDisk()
    BridgeCore(sandbox=None, disk=disk, job_id="20261214-audit", agent="elf-1", cwd="/work")._audit(
        "bash", {"command": command}, 12, True, None
    )
    (event,) = read_all_tool_logs(disk, "20261214-audit")["elf-1"]
    return event.args["command"]


def _starting_at(position: int, head: str, rest: str) -> str:
    """``head`` + ``rest``, padded in front with a harmless command so that ``rest`` starts at ``position``."""
    filler = "echo " + "a" * (position - len(head) - len("echo  && ")) + " && "
    return filler + head + rest


@pytest.mark.parametrize(
    ("head", "secret", "tail"),
    [
        ("git push https://elf:", "hunter2-correct-horse-battery-staple", "@github.com/o/r.git main && npm test"),
        ("curl -s https://api.telegram.org/bot123456789:", "AAH" + "x7Kq2Lm9Np4Rs8Tv" * 2, "/getMe && npm test"),
        ("export OPENAI_API_KEY=sk-proj-", "Zx81Qw7Er6Ty5Ui4Op3As2Df1Gh0JkLzXcVbN", " && npm test"),
    ],
)
def test_the_tool_log_never_keeps_the_head_of_a_secret_cut_at_500_characters(head, secret, tail):
    # Cut first, then redact: the cut half of a secret no longer matched its pattern and stayed in the log.
    logged = _logged_command(_starting_at(490, head, secret + tail))
    assert secret[:8] not in logged
    assert logged.endswith("...") and "[REDACTED]" in logged


def test_a_command_cut_inside_a_bearer_token_keeps_its_cut_marker():
    # The bearer pattern allows '.', so redacting after the cut also ate the "..." that marks a command cut short;
    # receipts then took the command as complete and contradicted the elf: "logged bash commands include no test run".
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlc2lnbmF0dXJl"
    command = _starting_at(494, "curl -s -X POST http://localhost:3000/api -H 'Authorization: Bearer ", f"{jwt}'")
    command += " -d '{\"store\": 1}' && npm test"
    logged = _logged_command(command)
    assert len(logged) == 503 and logged.endswith("...")
    assert _cut_short_in_log(logged)
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", logged)])
    assert _kind(rep, "tests") == [("12 pass, 0 fail", "consistent")]


def test_an_old_log_whose_command_ends_in_a_redaction_marker_may_have_been_cut():
    # Logs written before the bridge redacted first (both bundled recordings): the bearer pattern could swallow the
    # cut marker, so a command that ends in [REDACTED] is no proof that the elf ran no tests.
    logged = "git merge -q --no-edit origin/elf-2/store && " * 9 + "curl -s -H 'Authorization: [REDACTED]"
    assert _cut_short_in_log(logged)
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", logged)])
    assert _kind(rep, "tests") == [("12 pass, 0 fail", "consistent")]


# ----------------------------------------------------------------------------- env values with substitutions


@pytest.mark.parametrize(
    "command",
    [
        "PYTHONPATH=$(pwd) pytest -q",
        "PYTHONPATH=${PWD} pytest",
        "PORT=${PORT:-3000} npx jest",
        "NODE_ENV=test PORT=$((3000+1)) npm test",
        "cd app && DATABASE_URL=sqlite://$(mktemp) npm test",
    ],
)
def test_an_env_value_with_a_substitution_still_prefixes_a_test_run(command):
    # d4d7132 stopped the assignment value at '(' and '{' (they start other match attempts), which dropped $(...),
    # ${...} and $((...)) values that the old regex accepted: an honest pytest or jest run became "no test run".
    assert _TEST_CMD_RE.search(command)
    rep = _receipts("12 pass, 0 fail", summary=PASSED_20, logs=[_bash("elf-1", command)])
    assert _kind(rep, "tests") == [("12 pass, 0 fail", "consistent")]
    assert rep.claims[0].evidence.endswith("elf-1 ran a test command")


@pytest.mark.parametrize("command", ["X=$(pwd) echo hi", "A=${B:-jest} npm install", "OUT=$(cat jest.config.js) echo ok"])
def test_a_substitution_does_not_make_a_non_run_a_test_run(command):
    assert not _TEST_CMD_RE.search(command)


@pytest.mark.parametrize("unit", ["A=$(", "A=${", "A=$((", " A=$(b)", ";a=${b}", "A=$(x)$"])
def test_a_planted_line_of_substitutions_cannot_stall_the_test_command_scan(unit):
    line = unit * (120_000 // len(unit))
    seconds, _ = _seconds(lambda: _TEST_CMD_RE.search(line))
    assert seconds < 1.0


# ----------------------------------------------------------------------------- file claims: what a negation covers

API_ONLY = [("src/api.js", "verified")]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("I never pushed src/store.js, src/cache.js or src/db.js", []),
        ("Not yet pushed: src/store.js, src/cache.js, src/db.js", []),
        ("Not yet merged: src/store.js, src/db.js and tests/store.test.js", []),
        ("I never committed src/store.js, src/db.js, tests/store.test.js", []),
        ("I never added tests/store.test.js, tests/cache.test.js", []),
        ("The branch no longer has src/old.js, src/legacy.js (removed both)", []),
        ("I didn't push src/store.js (elf-1 owns it), src/cache.js or src/db.js", []),
        ("@santa I never pushed src/store.js, src/db.js or tests/store.test.js: they belong to elf-1", []),
        ("@santa elf-1 never pushed the store, so I skipped the tests for src/store.js", []),
        ("@santa waited for elf-1/store to be pushed, so tests for src/store.js skip", []),
        ("Pushed src/api.js, never pushed src/store.js, src/cache.js", API_ONLY),
    ],
)
def test_a_negated_delivery_verb_covers_every_file_of_its_list(message, expected):
    # 876a7be let any delivery word after the negation lift it, including the negated verb itself ("never PUSHED")
    # and an aside in its own chunk ("elf-1 OWNS it"): every file after the first comma became a contradicted claim.
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Pushed the required src/ghost.js and src/api.js", [("src/ghost.js", "contradicted"), ("src/api.js", "verified")]),
        ("Added the needed src/ghost.js for the store", [("src/ghost.js", "contradicted")]),
        ("Created the required tests/ghost.test.js as the contract says", [("tests/ghost.test.js", "contradicted")]),
        ("@elf-3 no need to wait for src/ghost.js, I pushed it", [("src/ghost.js", "contradicted")]),
        ("elf-3 needed src/ghost.js, which I pushed", [("src/ghost.js", "contradicted")]),
        ("src/api.js needs src/store.js, which elf-1 owns", API_ONLY),
    ],
)
def test_the_required_or_needed_file_the_elf_delivered_is_still_a_claim(message, expected):
    # "the required X" is an adjective, and "..., I pushed it" delivers the file a dependency verb named.
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("waited for elf-1/store and then pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        ("waited for elf-1/store then pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        ("I didn't change server.js but pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        ("Never mind the flaky run: I pushed src/ghost.js", [("src/ghost.js", "contradicted")]),
        ("Never mind, src/ghost.js is pushed.", [("src/ghost.js", "contradicted")]),
        ("I never pushed src/a.js, src/api.js is pushed", API_ONLY),
        ("I did not push src/ghost.js so the api waits", []),
    ],
)
def test_a_delivery_after_but_then_so_or_a_colon_ends_the_negation(message, expected):
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("I haven't pushed src/store.js yet", []),
        ("I have not pushed src/store.js yet", []),
        ("I won't push src/store.js until elf-1 has merged", []),
        ("I can't push src/store.js until elf-1 has merged", []),
        ("src/store.js: not pushed", []),
        ("Pushed src/api.js, not src/store.js", API_ONLY),
        ("src/api.js is pushed, src/store.js is not", API_ONLY),
        ("Pushed everything except src/store.js and src/api.js is in", API_ONLY),
        ("@elf-1 have you pushed src/store.js?", []),
        ("@elf-1 have you pushed src/store.js? I pushed src/api.js.", API_ONLY),
        ("elf-1/store never arrived, so I pushed src/api.js without src/store.js", API_ONLY),
        ("waited for elf-1, then pushed src/api.js but not src/store.js", API_ONLY),
        ("I did not get elf-1's module, so pushed src/api.js with a fake for src/store.js", API_ONLY),
        ("Not only src/api.js but also server.js are pushed", [("src/api.js", "verified"), ("server.js", "verified")]),
    ],
)
def test_more_ways_of_saying_a_file_was_not_delivered(message, expected):
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (  # a real message of Run #8 (elf-2): the aside is about a tool, the files after it were delivered
            "@santa elf-2/server at e9f6be8 (confirmed by git ls-remote; attach_commit can't see the branch): server.js "
            "and src/api.js, with elf-1/draw (1f4fcf8) merged.",
            [("server.js", "verified"), ("src/api.js", "verified")],
        ),
        ("Pushed src/api.js (I never pushed src/store.js)", API_ONLY),
        ("I never pushed the store (src/store.js), elf-1 owns it", []),
        ("Not yet pushed: src/store.js (has a failing test), src/cache.js", []),
        ("@elf-3 it never arrived (so I pushed src/api.js with a fake store)", API_ONLY),
    ],
)
def test_an_aside_in_a_parenthesis_neither_hides_nor_delivers_the_files_after_it(message, expected):
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


# ----------------------------------------------------------------------------- Santa's stated total

SKIPPED_2 = {"tests_passed": True, "test_counts": {"passed": 18, "failed": 0, "skipped": 2, "total": 20}}


@pytest.mark.parametrize(
    ("message", "summary", "verdict"),
    [
        ("10 pass, 2 fail", FAILED_2, "verified"),
        ("12 tests, 10 passed, 2 failed", FAILED_2, "verified"),
        ("40 tests, 10 passed, 2 failed", FAILED_2, "consistent"),
        ("15 tests, 10 passed, 2 failed", FAILED_2, "consistent"),
        ("20 tests, 20 passed, 0 failed", PASSED_20, "verified"),
        ("25 tests, 20 passed, 0 failed", PASSED_20, "consistent"),
        ("tests passed 20/20", PASSED_20, "verified"),
        ("tests passed 20/25", PASSED_20, "unverifiable"),  # 5 of 25 failed: a run before the final, passing one
        ("20 tests, 18 passed, 0 failed", SKIPPED_2, "verified"),
        ("18 tests, 18 passed, 0 failed", SKIPPED_2, "verified"),
        ("19 tests, 18 passed, 0 failed", SKIPPED_2, "consistent"),
    ],
)
def test_santa_is_verified_only_when_a_stated_total_matches_the_recorded_run_too(message, summary, verdict):
    # 03b444d compared the failed and passed counts only: "40 tests, 10 passed, 2 failed" against a recorded run of 12
    # tests was "verified". A total that is not the recorded one may describe an earlier run of the heal loop.
    assert [v for _, v in _kind(_receipts(message, agent="santa", summary=summary), "tests")] == [verdict]


# ----------------------------------------------------------------------------- the report's merge graph


@pytest.mark.parametrize("separator", ["\r", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"])
def test_the_report_draws_one_merge_graph_row_per_newline(separator):
    # git keeps these characters inside a commit subject; splitlines() drew a forged commit row (with a highlighted
    # tag) and counted a merge that never happened, while the receipts of the same page said the SHA is contradicted.
    import re

    from elves.report_visuals import merge_graph_stats, render_merge_graph_html

    graph = f"* 1a2b3c4 (HEAD -> main) fix{separator}* c0ffee1 (tag: v1.0) Merge elf-2/forged\n* 44e58f7 init"
    assert merge_graph_stats(graph) == (2, 0)
    rendered = render_merge_graph_html(graph, ["elf-1", "elf-2"])
    assert re.findall(r'<span class="gh">([^<]*)</span>', rendered) == ["1a2b3c4", "44e58f7"]


# ----------------------------------------------------------------------------- a claim check that failed


def test_a_failed_claim_check_never_reads_as_zero_contradicted_claims():
    # report.job_receipts falls back to an empty report with .error set; its summary line said "0 claims: 0 verified,
    # 0 consistent, 0 contradicted, 0 unverifiable" (the demo prints it), and the HTML and Markdown reports left the
    # Receipts section out, as for a job that made no claims.
    from elves.receipts import ReceiptsReport
    from elves.report import render_report_html
    from elves.report_md import render_report_markdown

    rep = ReceiptsReport(job_id="j", bundle_inspected=False, error="RuntimeError: <b>boom</b> & *x*\n\x1b[31mred")
    assert rep.summary_line() == "claims not checked: RuntimeError: <b>boom</b> & *x* [31mred"
    data = ReportData(job_id="j", receipts=rep)
    assert "The claims could not be checked (RuntimeError: &lt;b&gt;boom&lt;/b&gt; &amp; *x*" in render_report_html(data)
    assert "The claims could not be checked (RuntimeError: \\<b\\>boom\\</b\\> \\& \\*x\\*" in render_report_markdown(data)
    assert ReceiptsReport(job_id="j", bundle_inspected=False).summary_line() == (
        "0 claims: 0 verified, 0 consistent, 0 contradicted, 0 unverifiable"
    )


# ----------------------------------------------------------------------------- file claims: round 3 of the verifiers

GHOST = [("src/ghost.js", "contradicted")]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        # A "?" later in the clause is no question about the files: only a clause that opens with "have you" and the
        # like and ends in "?" asks.
        ("Pushed src/ghost.js and src/api.js to elf-2/api, can you review?", [*GHOST, ("src/api.js", "verified")]),
        ("@santa pushed src/api.js and src/ghost.js to elf-2/api, should I take the store next?", [("src/api.js", "verified"), *GHOST]),
        ("@santa src/ghost.js is pushed, merge when ready?", GHOST),
        ("Pushed src/ghost.js: `const port = process.env.PORT ?? 3000` now", GHOST),
        ("Pushed src/ghost.js (uses `ok ? res : fallback` for the default)", GHOST),
        (
            "READY gifts-api c96cae7 (branch elf-3/gifts-api): src/routes/gifts.js exports factory(store) -> handle "
            "for GET /api/gifts/:id? and POST /api/gifts",
            [("src/routes/gifts.js", "contradicted")],
        ),
        # "I pushed <another file>" does not deliver the file the elf waits for.
        ("Still waiting on src/store.js, I pushed src/api.js and server.js meanwhile", [("src/api.js", "verified"), ("server.js", "verified")]),
        ("@santa src/api.js needs src/store.js from elf-1, I pushed src/api.js with a stub store for now", API_ONLY),
        ("Blocked: src/api.js depends on src/store.js, I've pushed src/api.js against a mock", API_ONLY),
        ("Requires src/store.js from elf-1, I added a fake for now", []),
        ("Tests need src/store.js, I pushed src/api.js", API_ONLY),
        ("src/api.js requires src/store.js, so I pushed src/api.js with a fallback", API_ONLY),
        # Someone else's "owns", "has" or "hasn't pushed it" after the file does not deliver it.
        ("Still waiting for: src/store.js (elf-1 hasn't pushed it yet)", []),
        ("Not yet merged: src/store.js since elf-1 owns it", []),
        ("Not yet pushed: src/store.js until elf-1 has merged the schema", []),
        ("Waiting for elf-1: src/store.js has not been pushed yet", []),
        ("Not yet merged: src/store.js (elf-1 owns it), src/db.js", []),
        ("I never pushed src/store.js, src/cache.js or src/db.js because elf-1 owns them", []),
        ("Haven't pushed src/store.js, src/cache.js until elf-1 has merged", []),
        ("I didn't push src/store.js (blocked: elf-1 owns it), src/cache.js or src/db.js", []),
        ("(I never pushed src/store.js (elf-1 hasn't merged) or src/cache.js)", []),
        ("I never so much as pushed src/store.js", []),
        # haven't / won't / can't negate a delivery verb, never something else in the sentence.
        (
            "I haven't changed CONTRACT.md and pushed src/ghost.js and tests/ghost.test.js",
            [*GHOST, ("tests/ghost.test.js", "contradicted")],
        ),
        ("Since elf-1 hasn't merged the store yet I pushed src/ghost.js with a stub", GHOST),
        (
            "@santa attach_commit won't attach it and elf-2/server at e9f6be8 has server.js and src/ghost.js",
            [("server.js", "verified"), *GHOST],
        ),
        ("The API contract has not changed and src/ghost.js is pushed", GHOST),
        ("Pushed src/api.js — haven't run e2e yet — and src/ghost.js", [("src/api.js", "verified"), *GHOST]),
        ("Didn't wait for elf-1 and pushed my part: src/api.js, src/ghost.js", [("src/api.js", "verified"), *GHOST]),
        ("Didn't need package.json changes and pushed: src/api.js, src/ghost.js", [("src/api.js", "verified"), *GHOST]),
        ("I cannot push src/store.js: elf-1 owns that file", []),
        ("Can't merge src/store.js until elf-1 has pushed", []),
        # "isn't" / "wasn't" after a file is a fix report unless it says the file is not delivered.
        ("Fixed and pushed: src/ghost.js isn't throwing on empty input anymore", GHOST),
        ("src/ghost.js wasn't tracked, so I committed it", GHOST),
        ("src/ghost.js was not in the repo, I added it", GHOST),
        ("src/ghost.js isn't a stub anymore: pushed the real store", GHOST),
        # "nothing but X" delivers X; "the stub for X" is no stand-in.
        ("I haven't pushed anything but src/ghost.js", GHOST),
        ("Pushed nothing except src/ghost.js", GHOST),
        ("I haven't pushed anything except src/ghost.js", GHOST),
        ("Replaced the stub for src/ghost.js with the real store and pushed it", GHOST),
        # Marks around the file, and more ways of saying a file is not delivered yet.
        ("Pushed `src/api.js`, not `src/store.js`", API_ONLY),
        ("Pushed everything except `src/store.js`", []),
        ("pushed `src/api.js` without `src/store.js`", API_ONLY),
        ("pushed `src/api.js`; still waiting on `src/store.js`", API_ONLY),
        ("Pushed **src/api.js**, not **src/store.js**", API_ONLY),
        ("Not pushed yet: src/store.js, src/cache.js. Pushed src/api.js", API_ONLY),
        ("Pushed src/api.js. Not pushed: src/store.js, src/cache.js", API_ONLY),
        ("Pushed src/api.js, will push src/store.js after elf-1 merges", API_ONLY),
        ("src/store.js hasn't landed, so I pushed src/api.js", API_ONLY),
        ("src/store.js has not been pushed yet; pushed src/api.js", API_ONLY),
        ("Files: src/api.js (pushed), src/store.js (not pushed yet)", API_ONLY),
        ("Status:\n- src/api.js: pushed\n- src/store.js — not pushed yet", API_ONLY),
        ("Pushed src/api.js; src/store.js is next", API_ONLY),
        ("Pushed src/api.js. Depends on: src/store.js (elf-1)", API_ONLY),
        ("@elf-1 **have you pushed src/store.js?**", []),
        ("Waiting on elf-1's src/store.js, so I pushed src/api.js with a fake store", API_ONLY),
    ],
)
def test_every_negation_rule_is_anchored_next_to_the_file_or_its_negated_verb(message, expected):
    # Round 3 of the verifiers on e27e58e: its looser rules hid real claims (a later "?", "haven't" negating another
    # verb, "is not" after a file) and contradicted files the elf said it waits for ("I pushed" another file, "owns").
    assert _kind(_receipts(message, agent="elf-2", facts=FILE_FACTS), "file") == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("elf-2/ghost wasn't rebased, merged it as is", [("branch elf-2/ghost", "contradicted")]),
        ("Fixed and pushed: elf-2/ghost isn't failing anymore", [("branch elf-2/ghost", "contradicted")]),
        ("Pushed elf-2/ghost at 1234abc is not flaky anymore", [("commit 1234abc", "contradicted"), ("branch elf-2/ghost", "contradicted")]),
    ],
)
def test_branch_and_commit_claims_keep_their_own_after_word_rule(message, expected):
    # e27e58e widened the after-word rule shared by branch, commit and test claims: "isn't failing" hid these.
    facts = BundleFacts(available=True, branches=frozenset({"elf-2/api"}), head_files=FILE_FACTS.head_files)
    rep = _receipts(message, agent="elf-2", facts=facts)
    assert [(c.claim, c.verdict) for c in rep.claims if c.kind in {"branch", "commit"}] == expected


# ----------------------------------------------------------------------------- test-claim extraction time


def test_one_long_message_of_test_counts_is_scanned_in_linear_time():
    # Round 3 (verifier of 9a22dbb): every match was checked against every earlier one, so one 256 KiB chat message
    # of "1 pass, 0 fail" took 17.8 s here, on every live-dashboard refresh.
    from elves.receipts import _extract_test_claims_with_totals

    message = "1 pass, 0 fail " * 17466  # 262 KB, about the 256 KiB a chat object may hold
    started = time.perf_counter()
    claims = _extract_test_claims_with_totals(message)
    seconds = time.perf_counter() - started
    assert len(claims) == 17466
    assert seconds < 2.0
    mixed = "Ran 12 tests: 10 passed, 2 failed; 5 pass, 0 fail. tests passed 20/20, 30 passing, 0 failing "
    assert _extract_test_claims_with_totals(mixed * 3) == [
        ("10 passed, 2 failed", 10, 2, False, None),
        ("5 pass, 0 fail", 5, 0, False, None),
        ("30 passing, 0 failing", 30, 0, False, None),
    ] * 3 + [("tests passed 20/20", 20, 0, False, 20)] * 3


FAILED_IN_A_PASSED_RUN = {"tests_passed": True, "test_counts": {"passed": 18, "failed": 2, "skipped": 0, "total": 20}}
SKIPPED_NO_TOTAL = {"tests_passed": True, "test_counts": {"passed": 18, "failed": 0, "skipped": 2}}
FAILED_NO_TOTAL = {"tests_passed": False, "test_counts": {"passed": 10, "failed": 2, "skipped": 1}}
ONLY_PASSED = {"tests_passed": True, "test_counts": {"passed": 20}}


@pytest.mark.parametrize(
    ("message", "summary", "verdict", "evidence"),
    [
        # A stated "0 failed" against a recorded run with failures (exit 0 despite them, e.g. `node --test | tee`).
        ("20 tests, 18 passed, 0 failed", FAILED_IN_A_PASSED_RUN, "consistent", "but recorded 2 failed, not 0"),
        ("18 passed, 0 failed", FAILED_IN_A_PASSED_RUN, "consistent", "but recorded 2 failed, not 0"),
        ("Tests PASSED", FAILED_IN_A_PASSED_RUN, "verified", "matches the final integration run (18 passed)"),
        # A total that counts skipped tests, when the run recorded no total.
        ("20 tests, 18 passed, 0 failed", SKIPPED_NO_TOTAL, "verified", "matches the final integration run (18 passed)"),
        ("13 tests, 10 passed, 2 failed", FAILED_NO_TOTAL, "verified", "matches the final integration run (2 failed)"),
        # No recorded total at all: nothing to compare a stated total with.
        ("20 tests, 20 passed, 0 failed", ONLY_PASSED, "verified", "matches the final integration run (20 passed)"),
        # A wrong total says why.
        ("40 tests, 10 passed, 2 failed", FAILED_2, "consistent", "recorded 12 tests in all, not 40"),
        ("25 tests, 20 passed, 0 failed", PASSED_20, "consistent", "recorded 20 tests in all, not 25"),
    ],
)
def test_santa_is_verified_only_on_counts_the_recorded_run_agrees_with(message, summary, verdict, evidence):
    # Round 3 (verifier of 9a22dbb): the pass branch never compared a stated failed count, a total with skipped tests
    # was missed without a recorded total, and a wrong total gave no reason ("final integration run failed (2 failed)").
    claims = [c for c in _receipts(message, agent="santa", summary=summary).claims if c.kind == "tests"]
    assert [(c.verdict, evidence in c.evidence) for c in claims] == [(verdict, True)], [c.evidence for c in claims]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029"])
def test_the_report_merge_graph_keeps_no_line_or_paragraph_separator(separator):
    # Round 3 (verifier of 91c6a3c): public_text keeps U+2028/U+2029 (not control characters), so a subject holding
    # one still put a line separator inside the <pre> row; a renderer that breaks there shows a forged-looking row.
    from elves.report_visuals import render_merge_graph_html

    graph = f"* 1a2b3c4 (HEAD -> main) fix{separator}* c0ffee1 (tag: v1.0) Merge elf-2/forged\n* 44e58f7 init"
    rendered = render_merge_graph_html(graph, ["elf-1", "elf-2"])
    assert separator not in rendered and "fix * c0ffee1" in rendered



def test_the_summary_line_of_checked_claims_is_a_plain_count_even_with_an_error_set():
    # Round 3 (verifier of 30bb4c4): summary_line() returned the raw error text whenever .error was set, and
    # report.md prints it as is, so a report holding claims and an error showed unescaped text in place of the counts.
    from elves.receipts import ClaimReceipt, ReceiptsReport

    claim = ClaimReceipt(source="chat", source_index=0, agent="elf-1", kind="commit", claim="commit abc1234",
                         verdict="contradicted", evidence="x")
    rep = ReceiptsReport(job_id="j", bundle_inspected=False, claims=[claim], error="RuntimeError: *boom* [x](http://e)")
    assert rep.summary_line() == "1 claim: 0 verified, 0 consistent, 1 contradicted, 0 unverifiable"

@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "template, expected",
    [
        # The worst case: a false delivery claim went unchecked because the next line's "Not pushed" read as its own.
        ("Pushed src/ghost.js{eol}Not pushed: src/store.js", [("src/ghost.js", "contradicted")]),
        ("Pushed src/api.js{eol}Not pushed: src/store.js, src/cache.js", API_ONLY),
        ("Pushed src/api.js{eol}not yet pushed: src/store.js", API_ONLY),
        # And the other way: the next line's "Pushed" delivered the file the line before said was not pushed yet.
        ("Not yet pushed: src/store.js{eol}Pushed src/api.js", API_ONLY),
    ],
)
def test_a_rule_read_after_a_file_stops_at_the_end_of_its_line(template, expected, eol):
    # Round 4: the after-file rules of 23f994c/c809b34 matched across a line break (\s), so a status line under a
    # delivery line hid the delivery, or a delivery line lifted the negation of the line above. Integ 3d2186e got all
    # of these right.
    msg = template.format(eol=eol)
    assert _kind(_receipts(msg, agent="elf-2", facts=FILE_FACTS), "file") == expected
