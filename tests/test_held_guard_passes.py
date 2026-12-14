"""The held-commits guard decides a wave's successes together, so the plan's task order cannot decide what is merged.

Cycle-9 code judge (code-1), with a plan Santa's own validator accepts: a@elf-1, f@elf-3, c@elf-2 depends on f,
d@elf-4 depends on a. a merged an early commit of c, and c merged f after f's READY; f's first attempt fails. In the
plan order a, f, c, d the guard checked a while c still counted as running, so a was merged; c was set aside only
afterwards, and a's branch took c's turned-down commits into main. In the order f, c, a, d it set a aside.
"""

from __future__ import annotations

import itertools

import pytest

from elves.models import TaskSpec
from elves.santa import validate_plan
from fakes import guard_candidates, guard_keep
from test_scheduler_waves_e2e import _plan, run_plan

TASKS = {
    "a": TaskSpec(id="a", agent="elf-1", title="title a", instructions="a", owns=["a.js"], provides="a"),
    "f": TaskSpec(id="f", agent="elf-3", title="title f", instructions="f", owns=["f.js"], provides="f"),
    "c": TaskSpec(id="c", agent="elf-2", title="title c", instructions="c", owns=["c.js"], depends_on=["f"]),
    "d": TaskSpec(id="d", agent="elf-4", title="title d", instructions="d", owns=["package.json", "d.js"],
                  depends_on=["a"]),
}
# Every order of the four tasks that keeps f before c and a before d: the six a plan can list.
ORDERS = [list(order) for order in itertools.permutations("afcd")
          if order.index("f") < order.index("c") and order.index("a") < order.index("d")]
HELD = {("elf-1/a", "elf-2/c"), ("elf-2/c", "elf-3/f")}  # (branch, attempt whose commits it holds)


def _run(monkeypatch, order):
    tasks = [TASKS[task_id] for task_id in order]
    assert validate_plan(_plan(tasks), 4, require_package_json=True, require_handoff=True) == []
    return run_plan(
        monkeypatch,
        tasks,
        4,
        ["claude"],
        lambda task_id, attempt, brain: (task_id, attempt) != ("f", 1),
        soft_cross_elf=True,
        holds=lambda branch, other: (branch, other) in HELD,
    )


@pytest.mark.parametrize("order", ORDERS, ids=["".join(order) for order in ORDERS])
def test_no_plan_order_merges_a_branch_that_holds_a_turned_down_attempt(monkeypatch, order):
    result, client, attempts, batches = _run(monkeypatch, order)
    assert result.status == "done", result.error
    merged = set(result.merged_branches)
    turned_down = {run["branch"] for run in attempts} - merged
    assert not [(b, o) for b in merged for o in turned_down if (b, o) in HELD]
    # the same outcome whatever the order: f failed, c held f, a held c (all three run again, uncharged), d held
    # nothing and was merged in wave 1
    assert sorted(run["task"] for run in batches[0]) == ["a", "c", "d", "f"]
    assert sorted(run["task"] for run in batches[1]) == ["a", "c", "f"] and len(batches) == 2
    assert "elf-4/d" in merged and not merged & {"elf-1/a", "elf-2/c", "elf-3/f"}
    assert len(merged) == 4


def test_a_teammate_accepted_before_a_set_aside_attempt_is_checked_again_against_it(monkeypatch):
    """The judge's order: pass 1 checks a before c is settled, sets c aside, and pass 2 checks a against c."""
    result, client, _attempts, _batches = _run(monkeypatch, ["a", "f", "c", "d"])
    assert result.status == "done", result.error
    guards = [c for c in client.created[0].commands if "git merge-base --all" in c]
    assert [guard_candidates(c) for c in guards] == [
        ["elf-3/f"],  # wave 1, pass 1: a, while c is not settled yet
        ["elf-3/f"],  # c, which holds f: set aside
        ["elf-3/f", "elf-2/c"],  # d
        ["elf-3/f", "elf-2/c"],  # pass 2: a again, now against c, which it holds: set aside
        ["elf-1/a", "elf-3/f", "elf-2/c"],  # d again; pass 3 would ask d the same, so it keeps its answer
        ["elf-3/f", "elf-2/c"],  # wave 2: a-r2, f-r2 and c-r2, once each
        ["elf-1/a", "elf-2/c"],
        ["elf-1/a", "elf-3/f"],
    ]
    # an accepted teammate checked earlier in the same pass will be merged, as before: c's check keeps elf-1/a
    assert guard_keep(guards[1]) == {"elf-3/f": ["main", "elf-1/a"]}
    assert guard_keep(guards[3]) == {"elf-3/f": ["main"], "elf-2/c": ["main", "elf-3/f"]}
    a_first = result.elf_results["elf-1"]["tasks"][0]
    assert a_first["branch"] == "elf-1/a" and a_first["ok"] is False
    assert result.merged_branches == ["elf-1/a-r2", "elf-4/d", "elf-3/f-r2", "elf-2/c-r2"]
