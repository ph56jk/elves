"""Archil cost estimate for one job: sandbox minutes x hourly vCPU and memory rates.

This is an estimate for the demo, never a bill: it uses the sandbox sizes Elves requested and the time between
creating and deleting each sandbox as measured on the laptop. Storage, network and the shared disk are not included.
The two rates are Archil's published Developer and Team plan prices (https://archil.com/pricing, read 2026-12-14).
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass

from .models import SandboxUsage

VCPU_HOUR_USD = 0.055
GIB_HOUR_USD = 0.020

RATES_NOTE = (
    f"Estimate: sandbox minutes x (vCPUs x ${VCPU_HOUR_USD:.3f}/vCPU-hour + GiB x ${GIB_HOUR_USD:.3f}/GiB-hour). "
    "Storage and network are not included; this is not a bill."
)


@dataclass(frozen=True)
class CostEstimate:
    """Estimated Archil compute cost of a job.

    ``usd`` covers measured sandbox time (running sandboxes are counted up to now). ``keep_alive_usd`` is the
    most that sandboxes kept up after the run (Santa serving the demo app) can add on top.
    """

    usd: float
    sandbox_seconds: float
    sandboxes: int
    running: int = 0
    keep_alive_usd: float = 0.0

    @property
    def sandbox_minutes(self) -> float:
        return self.sandbox_seconds / 60


def hourly_rate_usd(vcpu: int, mem_mib: int) -> float:
    """USD per hour for one sandbox of the given size."""
    return max(0, vcpu) * VCPU_HOUR_USD + max(0, mem_mib) / 1024 * GIB_HOUR_USD


def sandbox_seconds(usage: SandboxUsage, now_ms: int) -> float:
    """Seconds a sandbox has run (up to ``now_ms`` while it is still running), capped by its TTL."""
    end = usage.ended_ms if usage.ended_ms is not None else now_ms
    seconds = max(0.0, (end - usage.started_ms) / 1000)
    if usage.max_ttl_seconds:
        seconds = min(seconds, float(usage.max_ttl_seconds))
    return seconds


def estimate_cost(usages: Iterable[SandboxUsage], *, now_ms: int | None = None) -> CostEstimate | None:
    """Estimate the cost of the given sandboxes; ``None`` when nothing was recorded (for example, old jobs)."""
    records = list(usages)
    if not records:
        return None
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    usd = seconds_total = keep_alive_usd = 0.0
    running = 0
    for usage in records:
        rate = hourly_rate_usd(usage.vcpu, usage.mem_mib)
        seconds = sandbox_seconds(usage, now_ms)
        seconds_total += seconds
        usd += rate * seconds / 3600
        keep_alive_usd += rate * max(0, usage.keep_alive_seconds) / 3600
        if usage.ended_ms is None:
            running += 1
    return CostEstimate(
        usd=usd, sandbox_seconds=seconds_total, sandboxes=len(records), running=running, keep_alive_usd=keep_alive_usd
    )


def format_usd(value: float) -> str:
    """Dollars with enough precision for cents-sized amounts."""
    if value <= 0:
        return "$0.00"
    if value < 0.001:
        return "<$0.001"
    return f"${value:.3f}" if value < 1 else f"${value:.2f}"


def approx_usd(value: float) -> str:
    """An approximate amount: ``~$0.072``, or ``<$0.001`` for amounts too small to show."""
    text = format_usd(value)
    return text if text.startswith("<") else f"~{text}"


def describe_cost(estimate: CostEstimate | None) -> str:
    """One line such as ``~$0.072 estimate · 4 sandboxes · 22.6 sandbox-min``; ``-`` when unknown."""
    if estimate is None:
        return "-"
    text = (
        f"{approx_usd(estimate.usd)} estimate · {estimate.sandboxes} sandbox"
        f"{'' if estimate.sandboxes == 1 else 'es'} · {estimate.sandbox_minutes:.1f} sandbox-min"
    )
    if estimate.running:
        text += f" ({estimate.running} still running)"
    if estimate.keep_alive_usd > 0:
        text += f" · keep-alive adds up to {approx_usd(estimate.keep_alive_usd)}"
    return text
