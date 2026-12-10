"""Offline tests for sandbox capacity and local brain concurrency guards."""

from types import SimpleNamespace
import threading

import pytest

from elves.capacity import (
    ARCHIL_DEFAULT_SANDBOX_LIMIT,
    DEFAULT_LOW_RAM_GB,
    DEFAULT_MAX_BRAINS,
    MAX_ELVES,
    BrainSlotPool,
    HostResources,
    check_brain_concurrency,
    check_sandbox_capacity,
    read_host_resources,
)
import elves.capacity as capacity_module

from fakes import FakeClient, FakeSandbox


def _client_with_listed_sandboxes(sandboxes):
    return SimpleNamespace(sandboxes=SimpleNamespace(list=lambda: sandboxes))


def test_capacity_constants_match_the_account_and_host_defaults():
    assert ARCHIL_DEFAULT_SANDBOX_LIMIT == 20
    assert MAX_ELVES == 19
    assert DEFAULT_MAX_BRAINS == 8
    assert DEFAULT_LOW_RAM_GB == 3.0


@pytest.mark.parametrize(
    ("active_count", "requested_elves", "limit", "expected_available"),
    [
        (2, 2, 10, 8),  # comfortably below the limit
        (7, 2, 10, 3),  # exactly enough room for two elves plus Santa
    ],
    ids=["under-limit", "at-limit"],
)
def test_sandbox_capacity_under_and_at_limit(active_count, requested_elves, limit, expected_available):
    sandboxes = [SimpleNamespace(deleted=False) for _ in range(active_count)]
    result = check_sandbox_capacity(_client_with_listed_sandboxes(sandboxes), requested_elves, limit=limit)

    assert result.active_count == active_count
    assert result.requested_sandboxes == requested_elves + 1
    assert result.limit == limit
    assert result.available == expected_available
    assert result.ok is True
    assert result.message == ""


def test_sandbox_capacity_over_limit_explains_the_shortfall():
    sandboxes = [SimpleNamespace(deleted=False) for _ in range(8)]
    result = check_sandbox_capacity(_client_with_listed_sandboxes(sandboxes), 2, limit=10)

    assert result.active_count == 8
    assert result.requested_sandboxes == 3
    assert result.available == 2
    assert result.ok is False
    assert "active_count=8" in result.message
    assert "needed=3" in result.message
    assert "limit=10" in result.message
    assert "elves cleanup" in result.message
    assert "--elves" in result.message
    assert "--team" in result.message


def test_sandbox_capacity_listing_ignores_deleted_sandboxes():
    sandboxes = [SimpleNamespace(deleted=False), SimpleNamespace(deleted=True), SimpleNamespace(deleted=False)]
    result = check_sandbox_capacity(_client_with_listed_sandboxes(sandboxes), 1, limit=10)

    assert result.active_count == 2
    assert result.available == 8


def test_sandbox_capacity_falls_back_to_created_when_the_fake_cannot_list():
    client = SimpleNamespace(
        sandboxes=SimpleNamespace(),  # no list method, like the small fakes used in this repository
        created=[SimpleNamespace(), SimpleNamespace(deleted=True)],
    )

    result = check_sandbox_capacity(client, 1, limit=10)

    assert result.active_count == 1
    assert result.requested_sandboxes == 2
    assert result.available == 9
    assert result.ok is True


def test_sandbox_capacity_fake_client_honors_deleted_created_sandboxes():
    client = FakeClient()
    active = FakeSandbox()
    deleted = FakeSandbox()
    deleted.deleted = True
    client.created.extend([active, deleted])

    result = check_sandbox_capacity(client, 3, limit=10)

    assert result.active_count == 1
    assert result.requested_sandboxes == 4
    assert result.available == 9
    assert result.ok is True


def test_sandbox_capacity_needs_at_least_one_elf_plus_santa():
    result = check_sandbox_capacity(_client_with_listed_sandboxes([]), 0, limit=20)

    assert result.requested_sandboxes == 2
    assert result.ok is True


def _write_meminfo(tmp_path, text):
    path = tmp_path / "meminfo"
    path.write_text(text, encoding="utf-8")
    return path


def test_read_host_resources_reads_total_and_available_memory(tmp_path):
    path = _write_meminfo(
        tmp_path,
        "MemTotal:       16777216 kB\n"
        "MemFree:         1048576 kB\n"
        "MemAvailable:    8388608 kB\n"
        "Buffers:          524288 kB\n",
    )

    resources = read_host_resources(path)

    assert resources.total_ram_gb == pytest.approx(16.0)
    assert resources.available_ram_gb == pytest.approx(8.0)
    assert resources.cpu_count >= 1


def test_read_host_resources_reads_low_memory_values(tmp_path):
    path = _write_meminfo(
        tmp_path,
        "MemTotal:        4194304 kB\nMemAvailable:    2621440 kB\n",
    )

    resources = read_host_resources(path)

    assert resources.total_ram_gb == pytest.approx(4.0)
    assert resources.available_ram_gb == pytest.approx(2.5)


def test_read_host_resources_falls_back_to_memfree(tmp_path):
    path = _write_meminfo(
        tmp_path,
        "MemTotal:        8388608 kB\nMemFree:         1048576 kB\n",
    )

    resources = read_host_resources(path)

    assert resources.total_ram_gb == pytest.approx(8.0)
    assert resources.available_ram_gb == pytest.approx(1.0)


def test_read_host_resources_handles_a_nonexistent_path_without_crashing(tmp_path):
    resources = read_host_resources(tmp_path / "does-not-exist")

    assert resources.total_ram_gb == 0.0
    assert resources.available_ram_gb is None
    assert resources.cpu_count >= 1


def test_read_host_resources_ignores_malformed_memory_lines(tmp_path):
    path = _write_meminfo(
        tmp_path,
        "MemTotal:        not-a-number kB\nMemAvailable:    1048576 kB\nBroken line\n",
    )

    resources = read_host_resources(path)

    assert resources.total_ram_gb == 0.0
    assert resources.available_ram_gb == pytest.approx(1.0)


def test_brain_concurrency_warns_about_low_available_ram():
    resources = HostResources(total_ram_gb=4.0, available_ram_gb=2.5, cpu_count=8)

    warnings = check_brain_concurrency(2, resources=resources, low_ram_gb=3.0)

    assert len(warnings) == 1
    warning = warnings[0].lower()
    assert "low available ram" in warning
    assert "2.5 gb" in warning
    assert "3.0 gb" in warning
    assert "concurrent brains" in warning
    assert "orca processes" in warning


def test_brain_concurrency_warns_when_elves_queue_for_brain_slots():
    resources = HostResources(total_ram_gb=16.0, available_ram_gb=12.0, cpu_count=8)

    warnings = check_brain_concurrency(10, max_brains=4, resources=resources)

    assert len(warnings) == 1
    warning = warnings[0]
    assert "requested_elves=10" in warning
    assert "max_brains=4" in warning
    assert "4 brains run concurrently on the laptop" in warning
    assert "6 elf brains queue for slots" in warning


def test_brain_concurrency_can_return_ram_and_queue_warnings_together():
    resources = HostResources(total_ram_gb=4.0, available_ram_gb=1.0, cpu_count=4)

    warnings = check_brain_concurrency(6, max_brains=2, resources=resources)

    assert len(warnings) == 2
    assert "Low available RAM" in warnings[0]
    assert "queue for slots" in warnings[1]


def test_brain_concurrency_returns_no_warnings_when_capacity_is_comfortable():
    resources = HostResources(total_ram_gb=16.0, available_ram_gb=12.0, cpu_count=8)

    assert check_brain_concurrency(4, max_brains=8, resources=resources) == []


def test_brain_concurrency_reads_host_resources_when_none_are_injected(monkeypatch):
    monkeypatch.setattr(
        capacity_module,
        "read_host_resources",
        lambda: HostResources(total_ram_gb=4.0, available_ram_gb=1.0, cpu_count=4),
    )

    warnings = capacity_module.check_brain_concurrency(1)

    assert len(warnings) == 1
    assert "Low available RAM" in warnings[0]


def test_brain_slot_pool_normalizes_the_slot_count_and_releases_slots():
    pool = BrainSlotPool(0)
    assert pool.max_slots == 1
    assert pool.active_count == 0

    with pool.acquire_slot():
        assert pool.active_count == 1

    assert pool.active_count == 0


def test_brain_slot_pool_releases_a_slot_when_the_brain_raises():
    pool = BrainSlotPool(1)

    with pytest.raises(RuntimeError, match="brain crashed"):
        with pool.acquire_slot():
            assert pool.active_count == 1
            raise RuntimeError("brain crashed")

    assert pool.active_count == 0


def test_brain_slot_pool_caps_active_slots_under_multithreaded_load():
    pool = BrainSlotPool(2)
    condition = threading.Condition()
    release = threading.Event()
    active_inside = 0
    peak_inside = 0
    errors = []

    def worker():
        nonlocal active_inside, peak_inside
        try:
            with pool.acquire_slot():
                with condition:
                    active_inside += 1
                    peak_inside = max(peak_inside, active_inside)
                    condition.notify_all()
                try:
                    if not release.wait(timeout=2.0):
                        raise RuntimeError("timed out waiting for release")
                finally:
                    with condition:
                        active_inside -= 1
        except BaseException as exc:  # collect thread failures for the main test thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, name=f"brain-test-{index}") for index in range(6)]
    for thread in threads:
        thread.start()

    with condition:
        assert condition.wait_for(lambda: active_inside == 2, timeout=1.0)
    assert pool.active_count == 2
    with condition:
        assert active_inside == 2
        assert peak_inside == 2

    release.set()
    for thread in threads:
        thread.join(timeout=2.0)

    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
    assert peak_inside == 2
    assert pool.active_count == 0
