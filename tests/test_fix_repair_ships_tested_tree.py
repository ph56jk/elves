"""A Santa repair round is verified on his working tree, but only commits ship (``git push``, the bundle that
``elves pull`` reads). Whatever install and tests passed on must be what main holds, every branch recorded as merged
must still be in it, and the job's test record must describe the suite that ships.

Offline end-to-end runs (tests/fakes.py): the real orchestrator and bridge, scripted Santa brains.
"""

from __future__ import annotations

import re

import fakes
from elves.report import collect_report_data
from fakes import QA_FIX_NEW, QA_FIX_OLD, E2EHarness, WishListScenario

STRAY = "// TODO remove before merge\n"
REGRESSION_TEST = (
    "const test = require('node:test');\nconst assert = require('node:assert');\n"
    "const { handle } = require('../src/api');\n\n"
    "test('an empty wish answers 400', () => assert.ok(handle));\n"
    '// expect: src/api.js contains "if (!text)"\n'
)


def _main_fails_after_the_merge(monkeypatch) -> None:
    """elf-2 ships a stray line that only elf-3's test rejects: each branch passes alone, main fails after the merge."""
    monkeypatch.setitem(fakes.WISH_FILES, "src/api.js", fakes.WISH_FILES["src/api.js"] + STRAY)
    monkeypatch.setitem(
        fakes.WISH_FILES,
        "tests/ui.test.js",
        fakes.WISH_FILES["tests/ui.test.js"] + '// expect: src/api.js lacks "TODO remove before merge"\n',
    )


class _UncommittedTestFix(WishListScenario):
    """The tests-failed repair fixes the working tree, then its commit never happens (the bash tool's timeout cut the
    prompt's `install && test && git add && git commit` chain, a hook refused it, or the brain stopped early)."""

    def santa_repair(self, s):
        if "tests failed" in s.prompt:
            s.ok("board_update", status="working", summary="repairing")
            s.bash("git status --short; git diff --name-only --diff-filter=U; git log --oneline -8")
            api = s.read("src/api.js")
            s.ok("write_file", path="src/api.js", content=api.replace(STRAY, ""))
            s.bash("npm install && npm test")
            s.ok("chat_say", message="@elf-2 removed the stray line in src/api.js; npm test passes.")
            return s.finish("fixed")
        return super().santa_repair(s)


class _UncommittedQAFix(WishListScenario):
    """The QA repair edits src/api.js and runs the tests, but never commits."""

    def santa_repair(self, s):
        if "QA findings" in s.prompt:
            s.ok("board_update", status="working", summary="repairing")
            s.bash("git status --short; git diff --name-only --diff-filter=U; git log --oneline -8")
            s.ok("edit_file", path="src/api.js", old_string=QA_FIX_OLD, new_string=QA_FIX_NEW)
            s.bash("npm install && npm test")
            s.ok("chat_say", message="@elf-2 src/api.js now answers 400 for an empty wish; npm test passes.")
            return s.finish("QA finding fixed")
        return super().santa_repair(s)


class _BacksOutTheLastMerge(WishListScenario):
    """Asked to make the failing test pass, Santa drops the merge that brought the failing test in."""

    def santa_repair(self, s):
        if "tests failed" in s.prompt:
            s.ok("board_update", status="working", summary="repairing")
            s.bash("git status --short; git diff --name-only --diff-filter=U; git log --oneline -8")
            s.bash("git reset -q --hard HEAD~1 && npm install && npm test")
            s.ok("chat_say", message="Backed out the last merge: npm test passes.")
            return s.finish("tests pass")
        return super().santa_repair(s)


class _QARepairBacksOutAMerge(WishListScenario):
    """The QA repair "fixes" the finding by dropping the last merge; the remaining tests still pass."""

    def santa_repair(self, s):
        if "QA findings" in s.prompt:
            s.ok("board_update", status="working", summary="repairing")
            s.bash("git reset -q --hard HEAD~1 && npm install && npm test")
            s.ok("chat_say", message="Backed out the last merge.")
            return s.finish("QA finding fixed")
        return super().santa_repair(s)


class _QARepairAddsATest(WishListScenario):
    """The QA repair fixes the finding and adds the regression test for it, as a careful repair does."""

    def santa_repair(self, s):
        if "QA findings" in s.prompt:
            s.ok("board_update", status="working", summary="repairing")
            s.ok("edit_file", path="src/api.js", old_string=QA_FIX_OLD, new_string=QA_FIX_NEW)
            s.ok("write_file", path="tests/empty-wish.test.js", content=REGRESSION_TEST)
            _, out = s.bash(
                "npm install && npm test && git add -A "
                "&& (git diff --cached --quiet || git commit -qm 'fix: reject empty wishes with 400')"
            )
            passed = re.search(r"# pass (\d+)", out).group(1)
            s.ok("chat_say", message=f"@elf-2 src/api.js now answers 400 for an empty wish; npm test: {passed} passed, "
                                     "0 failed.")
            return s.finish("QA finding fixed")
        return super().santa_repair(s)


def _pushed_main_problems(h: E2EHarness) -> list[str]:
    main = {path: text.encode() for path, text in h.main_tree().items()}
    return [p for rel in sorted(main) if rel.endswith(".test.js") for p in h.world.test_problems(main, rel)]


def test_an_uncommitted_integration_repair_is_committed_before_main_is_pushed(monkeypatch):
    _main_fails_after_the_merge(monkeypatch)
    h = E2EHarness(monkeypatch, scenario=_UncommittedTestFix(conflict=False, qa_bug=False))
    h.run()
    summary = h.assert_clean_exit("done")
    assert summary["integration_heal_rounds"] == 1 and summary["tests_passed"] is True
    assert _pushed_main_problems(h) == [], "summary.json says tests passed, but the pushed main fails them"
    assert STRAY not in h.main_tree()["src/api.js"]
    repo = h.world.job_repo(h.job_id)
    commits = [h.world.commits[sha] for sha in h.world.ancestors(repo.refs["main"])]
    orchestrator_commits = [c for c in commits if c.subject == "fix: commit the repair Santa tested"]
    assert [c.author for c in orchestrator_commits] == ["santa"], "Santa's tested tree is committed once, as Santa"
    assert orchestrator_commits[0].sha[:7] in " ".join(summary["commits_by_agent"]["santa"])


def test_an_uncommitted_qa_repair_ships_the_tree_qa_verified(monkeypatch):
    h = E2EHarness(monkeypatch, scenario=_UncommittedQAFix())
    h.run()
    summary = h.assert_clean_exit("done")
    rounds = summary["qa_rounds"]
    assert [q["status"] for q in rounds] == ["failed", "passed"]
    assert rounds[0]["findings"][0]["repaired"] is True
    assert QA_FIX_NEW in h.main_tree()["src/api.js"], "the finding is reported repaired: main must hold the repair"


def test_a_repair_that_backs_out_a_merge_fails_the_job_before_the_push(monkeypatch):
    _main_fails_after_the_merge(monkeypatch)
    h = E2EHarness(monkeypatch, scenario=_BacksOutTheLastMerge(conflict=False, qa_bug=False))
    h.run()
    h.assert_clean_exit("failed")  # also: meta.json records the integration's tests like summary.json does
    assert h.result.error == "OrchestratorError: Santa's repair took merged branch(es) out of main: elf-3/ui"
    repo = h.world.job_repo(h.job_id)
    assert "main" not in repo.refs or not h.world.is_ancestor(repo.refs["elf-1/store"], repo.refs["main"]), (
        "the backed-out integration must never be pushed"
    )


def test_a_qa_repair_that_backs_out_a_merge_is_not_shipped(monkeypatch):
    h = E2EHarness(monkeypatch, scenario=_QARepairBacksOutAMerge())
    h.run()
    summary = h.assert_clean_exit("done")  # QA never fails a job whose integration passed
    assert [q["status"] for q in summary["qa_rounds"]] == ["failed"]
    assert summary["qa_rounds"][0]["findings"][0]["repaired"] is False
    repo = h.world.job_repo(h.job_id)
    missing = [b for b in summary["merged_branches"] if not h.world.is_ancestor(repo.refs[b], repo.refs["main"])]
    assert missing == [], f"the pushed main lost {missing}"
    assert "the QA repair is not shipped" in h.console_text()


def test_the_test_record_describes_the_suite_a_qa_repair_ships(monkeypatch):
    h = E2EHarness(monkeypatch, scenario=_QARepairAddsATest())
    h.run()
    summary = h.assert_clean_exit("done")
    assert [q["status"] for q in summary["qa_rounds"]] == ["failed", "passed"]
    assert "tests/empty-wish.test.js" in h.main_tree()
    assert summary["test_counts"] == {"passed": 5, "failed": 0, "skipped": 0, "total": 5}
    receipts = collect_report_data(h.world.disk, h.job_id).receipts
    claims = [c for c in receipts.claims if c.agent == "santa" and c.kind == "tests" and "5 passed" in c.claim]
    assert claims and all(c.verdict != "contradicted" for c in claims), [c.to_dict() for c in claims]


def test_meta_records_failed_integration_tests(monkeypatch):
    _main_fails_after_the_merge(monkeypatch)
    # The scenario's tests-failed repair runs the tests once more and gives up (exit 1).
    h = E2EHarness(monkeypatch, scenario=WishListScenario(conflict=False, qa_bug=False))
    h.run()
    h.assert_clean_exit("failed")
    assert h.summary()["tests_passed"] is False and h.meta()["tests_passed"] is False
