"""Santa merges what an elf pushed last, not an older head its mount still shows.

The elf prompt (elf_work.md) makes an upstream elf push twice: once for its READY handoff, once for its final commit.
A push from one sandbox can show on another's mount a moment later (``FakeArchil.push_lag``; the review flow already
waits for it with ``_fetch_until_ref_cmd``). The end-of-wave fetch only waited for each branch to EXIST on Santa's
mount, so when the final push lagged, Santa merged the handoff commit: the elf's final commit never reached main
while the run reported the branch merged, and in hard waves the dependents started from a main without it.

Offline end-to-end runs (tests/fakes.py): the real orchestrator and bridge, scripted brains.
"""

from __future__ import annotations

import re

from fakes import E2EHarness, WishListScenario

FINAL_MARK = "// the rest of the store task (final commit)"


class _TwoPushStore(WishListScenario):
    """elf-1 follows its prompt: push for the handoff, finish the task, push the final commit, then tell @santa."""

    lags: tuple[int, ...] = (4,)  # the lag of each final push, in order (none after the last)

    def elf(self, s, *, die_after_handoff=False):
        task = self._task_for(s)
        if task["id"] != "store":
            return super().elf(s, die_after_handoff=die_after_handoff)
        branch = re.search(r"branch `([^`]+)`", s.prompt).group(1)
        real_ok = s.ok

        def ok(name, **args):
            if name == "chat_say" and str(args.get("message", "")).startswith("@santa store is pushed"):
                text = s.read("src/store.js")
                real_ok("write_file", path="src/store.js", content=text.rstrip("\n") + "\n" + FINAL_MARK + "\n")
                lag, self.lags = (self.lags[0], self.lags[1:]) if self.lags else (0, ())
                s.box.world.push_lag[branch] = lag  # this push shows on the other mounts a moment later
                s.bash(f"git add -A && git commit -qm 'feat: finish the store' && git push -q origin {branch}")
            return real_ok(name, **args)

        s.ok = ok
        return super().elf(s, die_after_handoff=die_after_handoff)


def test_the_final_push_of_an_elf_reaches_main(monkeypatch):
    h = E2EHarness(monkeypatch, scenario=_TwoPushStore())
    h.run()
    summary = h.assert_clean_exit("done")
    repo = h.world.job_repo(h.job_id)
    assert h.world.lagged_fetches, "the lag never applied"
    assert "elf-1/store" in summary["merged_branches"]
    assert FINAL_MARK in h.main_tree()["src/store.js"], "Santa merged a stale origin/elf-1/store"
    assert h.world.is_ancestor(repo.refs["elf-1/store"], repo.refs["main"])


def test_a_later_wave_starts_from_the_upstreams_final_push(monkeypatch):
    """Hard waves: one lagged fetch (Santa's, right after elf-1 exits) was enough for _merge_intermediate_branches to
    merge the handoff commit and tell the dependents store was "already merged into /work"."""
    scenario = _TwoPushStore()
    scenario.lags = (1,)
    seen = {}
    real_elf = scenario.elf

    def elf(s, *, die_after_handoff=False):
        task = scenario._task_for(s)
        if task["id"] in ("api", "ui"):
            seen[task["id"]] = s.read("src/store.js")
        return real_elf(s, die_after_handoff=die_after_handoff)

    scenario.elf = elf
    h = E2EHarness(monkeypatch, scenario=scenario)
    h.run(soft_cross_elf=False)
    h.assert_clean_exit("done")
    assert set(seen) == {"api", "ui"}
    assert all(FINAL_MARK in text for text in seen.values()), "wave 2 started without elf-1's final commit"


def test_a_last_push_that_never_reaches_santa_is_retried_not_merged_stale(monkeypatch):
    scenario = _TwoPushStore()
    scenario.lags = (10_000,)  # Santa never sees the first attempt's final push; the retry's shows at once
    h = E2EHarness(monkeypatch, scenario=scenario)
    h.run()
    summary = h.assert_clean_exit("done")
    store = sorted(
        (t for r in summary["elf_results"].values() for t in r.get("tasks") or [] if t.get("task") == "store"),
        key=lambda t: t["attempt"],
    )
    assert [t["ok"] for t in store] == [False, True], store
    assert "never reached Santa" in (store[0].get("error") or ""), store
    assert FINAL_MARK in h.main_tree()["src/store.js"]  # the retry's push is the one merged
