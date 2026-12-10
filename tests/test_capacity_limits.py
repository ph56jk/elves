"""Offline tests for capacity limits: Archil's sandbox states, the 19-elf ceiling and ELVES_MAX_BRAINS."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from elves import capacity, santa
from elves.brains import parse_team_spec
from elves.capacity import ARCHIL_DEFAULT_SANDBOX_LIMIT, MAX_ELVES, check_sandbox_capacity
from elves.scheduler import brain_batches


def _listing(*statuses):
    boxes = [SimpleNamespace(id=f"sbx-{i}", status=status) for i, status in enumerate(statuses)]
    return SimpleNamespace(sandboxes=SimpleNamespace(list=lambda: boxes))


def test_sandboxes_archil_is_deleting_do_not_use_up_capacity():
    """Right after `elves cleanup` Archil still lists the deleted sandboxes; they must not block a run."""
    client = _listing(*(["deleting"] * 10 + ["deleted"] * 8 + ["running"]))
    result = check_sandbox_capacity(client, 2, limit=ARCHIL_DEFAULT_SANDBOX_LIMIT)
    assert result.active_count == 1
    assert result.available == 19 and result.ok


@pytest.mark.parametrize("status", ["pending", "running", "pausing", "paused", "stopping", "stopped", "exited", "failed"])
def test_every_other_archil_state_still_counts(status):
    result = check_sandbox_capacity(_listing(status), 1, limit=2)
    assert result.active_count == 1 and result.ok is False


def test_nineteen_elves_fill_an_empty_account_exactly():
    empty = _listing()
    assert check_sandbox_capacity(empty, MAX_ELVES).ok is True
    assert check_sandbox_capacity(empty, MAX_ELVES).requested_sandboxes == ARCHIL_DEFAULT_SANDBOX_LIMIT
    assert check_sandbox_capacity(_listing("running"), MAX_ELVES).ok is False


def test_the_elf_ceiling_is_the_same_everywhere():
    assert MAX_ELVES == ARCHIL_DEFAULT_SANDBOX_LIMIT - 1 == santa.MAX_ELVES
    assert inspect.signature(parse_team_spec).parameters["max_elves"].default == MAX_ELVES
    assert len(parse_team_spec(f"claude:{MAX_ELVES}")) == MAX_ELVES
    with pytest.raises(ValueError):
        parse_team_spec(f"claude:{MAX_ELVES + 1}")


@pytest.mark.parametrize(("elves", "max_brains", "queued"), [(19, 8, 11), (8, 8, 0), (3, 1, 2)])
def test_brain_concurrency_warning_and_batches_agree(elves, max_brains, queued):
    warnings = capacity.check_brain_concurrency(
        elves, max_brains, resources=capacity.HostResources(total_ram_gb=16, available_ram_gb=8, cpu_count=8)
    )
    assert bool(warnings) == bool(queued)
    if queued:
        assert f"{queued} elf brain" in warnings[0]
    assert brain_batches(elves, max_brains) == -(-elves // max_brains)
