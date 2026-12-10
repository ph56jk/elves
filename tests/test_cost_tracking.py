"""The orchestrator records every sandbox's lifetime and turns it into a cost estimate (offline, scripted fakes)."""

import io
import json

import pytest
from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.cost import hourly_rate_usd
from elves.mock_elf import build_mock_plan
from elves.orchestrator import run_job, santa_ttl_seconds

from fakes import FakeClient, MemDisk, ScriptedClient

TASK = "Build a tiny Secret Santa app"


def quiet():
    return Console(file=io.StringIO(), force_terminal=False, width=120)


@pytest.fixture
def wiring(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=3) for s in specs},
    )


def go(keep_alive_minutes=0, **kwargs):
    client, disk = ScriptedClient({}), MemDisk()
    result = run_job(Settings(), TASK, elves=2, client=client, disk=disk, console=quiet(), verify_url=False,
                     keep_alive_minutes=keep_alive_minutes, mock=False, **kwargs)
    return result, client, disk


def test_every_sandbox_gets_a_finished_usage_record_and_a_cost(wiring):
    result, client, disk = go()
    assert result.status == "done", result.error
    agents = [u.agent for u in result.sandbox_usage]
    assert agents == ["santa", "elf-1", "elf-2"]
    ids = {box.kwargs["labels"]["agent"]: box.id for box in client.created}
    for usage in result.sandbox_usage:
        assert usage.sandbox_id == ids[usage.agent]
        assert usage.vcpu == 2 and usage.mem_mib == 4096
        assert usage.ended_ms is not None and usage.ended_ms >= usage.started_ms
        assert usage.keep_alive_seconds == 0
    assert result.sandbox_usage[0].max_ttl_seconds == santa_ttl_seconds(1200, 0)
    assert result.cost_usd is not None and result.cost_usd >= 0 and result.keep_alive_cost_usd == 0
    meta = json.loads(disk.store[f"jobs/{result.job_id}/meta.json"])
    assert [u["agent"] for u in meta["sandboxes"]] == agents
    assert all(u["ended_ms"] for u in meta["sandboxes"])
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    cost = summary["cost_estimate"]
    assert cost["vcpu_hour_usd"] == 0.055 and cost["gib_hour_usd"] == 0.02 and "estimate" in cost["note"]
    assert cost["usd"] == result.cost_usd


def test_kept_santa_prices_the_keep_alive_separately(wiring):
    result, client, _ = go(keep_alive_minutes=10)
    santa = result.sandbox_usage[0]
    assert santa.agent == "santa" and santa.keep_alive_seconds == 600 and santa.ended_ms is not None
    assert santa.max_ttl_seconds == santa_ttl_seconds(1200, 10)
    assert result.keep_alive_cost_usd == pytest.approx(hourly_rate_usd(2, 4096) / 6, rel=1e-3)
    santa_box = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    assert not santa_box.deleted


def test_cleanup_happens_before_the_report_is_published(wiring, monkeypatch):
    seen = {}
    real_publish = orchestrator.publish_report

    def spy(disk, job_id):
        seen["meta"] = json.loads(disk.store[f"jobs/{job_id}/meta.json"])
        return real_publish(disk, job_id)

    monkeypatch.setattr(orchestrator, "publish_report", spy)
    result, client, _ = go()
    assert all(box.deleted for box in client.created)
    assert all(u["ended_ms"] for u in seen["meta"]["sandboxes"]), "report must see final sandbox lifetimes"
    assert result.report_url


def test_failed_setup_still_records_usage_for_the_sandboxes_that_existed():
    client, disk = FakeClient(fail_on="git clone -q"), MemDisk()
    result = run_job(Settings(), TASK, elves=2, client=client, disk=disk, console=quiet(), verify_url=False)
    assert result.status == "failed"
    assert sorted(u.agent for u in result.sandbox_usage) == ["elf-1", "elf-2", "santa"]
    assert all(u.ended_ms is not None for u in result.sandbox_usage)
    assert result.cost_usd is not None


def test_undeletable_sandbox_stays_open_and_is_reported_as_running(wiring, monkeypatch):
    monkeypatch.setattr(orchestrator, "safe_delete_sandbox", lambda box, **kw: False)
    monkeypatch.setattr(
        orchestrator,
        "cleanup_job_sandboxes",
        lambda client, job, keep_ids=None, run_token=None: ([], [b.id for b in client.created if b.id not in (keep_ids or set())]),
    )
    result, client, _ = go()
    assert all(u.ended_ms is None for u in result.sandbox_usage)
    assert result.cost_usd is not None  # still estimated: running sandboxes count up to now, capped by their TTL
