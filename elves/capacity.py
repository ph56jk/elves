"""Preflight capacity checks for Archil sandboxes and local Claude brain processes."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ARCHIL_DEFAULT_SANDBOX_LIMIT = 20
MAX_ELVES = 19  # one sandbox in the default account limit is reserved for Santa
DEFAULT_MAX_BRAINS = 8
DEFAULT_LOW_RAM_GB = 3.0

_KIB_PER_GIB = 1024.0 * 1024.0


@dataclass
class SandboxCapacity:
    """Result of the account-wide Archil sandbox capacity preflight."""

    active_count: int
    requested_sandboxes: int
    limit: int
    available: int
    ok: bool
    message: str


def _count_active_sandboxes(client: Any) -> int:
    """Sandboxes that still count against the account limit (not deleted, and not on their way out).

    Right after ``elves cleanup`` the listing still shows sandboxes in Archil's ``deleting``/``deleted``
    states; counting them would refuse a run that has room. Same rule as the cleanup (``_is_gone``).
    """
    # ``archil_client`` imports the Archil SDK, which costs seconds on a slow machine; import it
    # lazily so ``elves --help``/``--version`` (which only need ``MAX_ELVES``) stay fast.
    from .archil_client import _is_gone

    sandboxes_api = getattr(client, "sandboxes", None)
    list_sandboxes = getattr(sandboxes_api, "list", None)
    if callable(list_sandboxes):
        sandboxes = list_sandboxes() or []
    else:
        sandboxes = getattr(client, "created", []) or []
    return sum(1 for sandbox in sandboxes if not _is_gone(sandbox))


def check_sandbox_capacity(
    client: Any,
    requested_elves: int,
    *,
    limit: int = ARCHIL_DEFAULT_SANDBOX_LIMIT,
) -> SandboxCapacity:
    """Check whether the account has room for the requested elves plus Santa.

    Real Archil clients are queried through ``client.sandboxes.list()``. Small fake clients used
    in tests often only record created sandboxes, so those are counted as a fallback.
    """
    active_count = _count_active_sandboxes(client)
    needed = max(1, requested_elves) + 1
    available = max(0, limit - active_count)
    ok = needed <= available
    message = ""
    if not ok:
        message = (
            "Sandbox capacity is insufficient: "
            f"active_count={active_count}, needed={needed}, limit={limit}, available={available}. "
            "Run `elves cleanup` or lower --elves/--team."
        )
    return SandboxCapacity(
        active_count=active_count,
        requested_sandboxes=needed,
        limit=limit,
        available=available,
        ok=ok,
        message=message,
    )


@dataclass
class HostResources:
    """Small snapshot of the laptop resources relevant to local brain processes."""

    total_ram_gb: float
    available_ram_gb: float | None
    cpu_count: int


def _parse_meminfo_kib(text: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for line in text.splitlines():
        key, separator, rest = line.partition(":")
        if not separator:
            continue
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            values[key] = float(parts[0])
        except ValueError:
            continue
    return values


def read_host_resources(meminfo_path: str | Path = "/proc/meminfo") -> HostResources:
    """Read memory information from Linux ``meminfo`` without failing on other platforms."""
    cpu_count = os.cpu_count() or 1
    try:
        text = Path(meminfo_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return HostResources(total_ram_gb=0.0, available_ram_gb=None, cpu_count=cpu_count)

    values = _parse_meminfo_kib(text)
    total_ram_gb = values.get("MemTotal", 0.0) / _KIB_PER_GIB
    available_kib = values.get("MemAvailable")
    if available_kib is None:
        available_kib = values.get("MemFree")
    available_ram_gb = available_kib / _KIB_PER_GIB if available_kib is not None else None
    return HostResources(
        total_ram_gb=total_ram_gb,
        available_ram_gb=available_ram_gb,
        cpu_count=cpu_count,
    )


def check_brain_concurrency(
    requested_elves: int,
    max_brains: int = DEFAULT_MAX_BRAINS,
    *,
    resources: HostResources | None = None,
    low_ram_gb: float = DEFAULT_LOW_RAM_GB,
) -> list[str]:
    """Return human-readable warnings about local brain concurrency and memory pressure."""
    if resources is None:
        resources = read_host_resources()
    warnings: list[str] = []

    available = resources.available_ram_gb
    if available is not None and available < low_ram_gb:
        warnings.append(
            f"Low available RAM: {available:.1f} GB is below the {low_ram_gb:.1f} GB safety "
            "threshold; concurrent brains and other Orca processes may run out of memory. "
            "Consider lowering --elves/--team or closing other applications."
        )

    if requested_elves > max_brains:
        queued = requested_elves - max_brains
        noun = "elf brain" if queued == 1 else "elf brains"
        verb = "queues" if queued == 1 else "queue"
        warnings.append(
            f"requested_elves={requested_elves} exceeds max_brains={max_brains}: at most "
            f"{max_brains} brains run concurrently on the laptop, so {queued} {noun} "
            f"{verb} for slots."
        )
    return warnings


class BrainSlotPool:
    """Thread-safe bounded pool used to cap concurrently running local brain processes."""

    def __init__(self, max_brains: int = DEFAULT_MAX_BRAINS) -> None:
        self._max_slots = max(1, int(max_brains))
        self._semaphore = threading.BoundedSemaphore(self._max_slots)
        self._lock = threading.Lock()
        self._active_count = 0

    @property
    def max_slots(self) -> int:
        return self._max_slots

    @property
    def active_count(self) -> int:
        with self._lock:
            return self._active_count

    @contextmanager
    def acquire_slot(self) -> Iterator[None]:
        """Acquire one brain slot, blocking until a slot is available."""
        self._semaphore.acquire()
        with self._lock:
            self._active_count += 1
        try:
            yield
        finally:
            with self._lock:
                self._active_count -= 1
            self._semaphore.release()
