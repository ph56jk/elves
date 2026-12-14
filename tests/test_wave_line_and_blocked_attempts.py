"""Cycle-9 code judge (code-6): with a one-brain team, the wave line said "2 retrying on another brain"; a dependent
that its upstream's final failure blocked was counted as retrying too; and that dependent's clean attempt stayed in
summary.json as passed although Santa never merged it (ARCHITECTURE.md: "the summary records each turned-down attempt
as failed, with the reason")."""

from __future__ import annotations

import pytest

from elves import orchestrator
from test_scheduler_waves_e2e import STORE_API, run_plan


@pytest.fixture
def wave_lines(monkeypatch):
    lines: list[str] = []
    real = orchestrator.wave_finished_text

    def spy(*args, **kwargs):
        lines.append(real(*args, **kwargs))
        return lines[-1]

    monkeypatch.setattr(orchestrator, "wave_finished_text", spy)
    return lines


@pytest.mark.parametrize("api_attempt_2_ok", [True, False], ids=["api-r2-clean", "api-r2-failed"])
def test_a_dependent_blocked_by_its_upstreams_final_failure_is_counted_and_recorded_as_blocked(
    monkeypatch, wave_lines, api_attempt_2_ok
):
    # store fails both attempts; api fails in wave 1 and runs again beside store's retry in wave 2 (soft handoff).
    result, _client, _attempts, batches = run_plan(
        monkeypatch,
        STORE_API,
        2,
        ["claude"],
        lambda task_id, attempt, brain: api_attempt_2_ok and task_id == "api" and attempt == 2,
        soft_cross_elf=True,
    )
    assert [[item["task"] for item in batch] for batch in batches] == [["store", "api"], ["store", "api"]]
    assert result.status == "failed" and "elf-1 (store)" in result.error
    assert wave_lines == [
        "wave 1 finished in 0s: 0 pushed, 2 retrying (0/2 tasks done)",
        "wave 2 finished in 0s: 0 pushed, 1 failed, 1 blocked (0/2 tasks done)",
    ]
    api = result.elf_results["elf-2"]["tasks"][-1]
    assert (api["task"], api["attempt"], api["ok"]) == ("api", 2, False)
    assert api["branch"] not in result.merged_branches
    if api_attempt_2_ok:
        assert api["error"] == "not merged: api is blocked by failed dependency 'store'"
    else:
        assert api["error"] == "rate limited: 429", "a failed attempt keeps its brain's own error"
