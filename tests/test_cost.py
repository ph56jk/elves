"""Offline checks for the Archil cost estimate."""

import pytest

from elves.cost import (
    GIB_HOUR_USD,
    RATES_NOTE,
    VCPU_HOUR_USD,
    approx_usd,
    describe_cost,
    estimate_cost,
    format_usd,
    hourly_rate_usd,
    sandbox_seconds,
)
from elves.models import JobMetadata, SandboxUsage


def usage(agent="elf-1", start=0, end=None, **kw):
    return SandboxUsage(agent=agent, sandbox_id=f"sbx-{agent}", started_ms=start, ended_ms=end, **kw)


def test_rates_are_the_documented_ones():
    assert VCPU_HOUR_USD == 0.055 and GIB_HOUR_USD == 0.020
    # the default Elves sandbox: 2 vCPU and 4096 MiB = 2 x 0.055 + 4 x 0.020 = 0.19 USD per hour
    assert hourly_rate_usd(2, 4096) == pytest.approx(0.19)
    assert hourly_rate_usd(1, 1024) == pytest.approx(0.075)
    assert "$0.055/vCPU-hour" in RATES_NOTE and "$0.020/GiB-hour" in RATES_NOTE and "not a bill" in RATES_NOTE


def test_four_default_sandboxes_for_six_minutes_cost_about_seven_cents():
    six_minutes = 6 * 60 * 1000
    est = estimate_cost([usage(f"a{i}", 0, six_minutes) for i in range(4)], now_ms=10**12)
    assert est.sandboxes == 4 and est.running == 0
    assert est.sandbox_minutes == pytest.approx(24)
    assert est.usd == pytest.approx(0.076)


def test_running_sandboxes_count_up_to_now_and_are_capped_by_their_ttl():
    running = usage("santa", 0, None)
    assert sandbox_seconds(running, now_ms=90_000) == 90
    capped = usage("elf-1", 0, None, max_ttl_seconds=60)
    assert sandbox_seconds(capped, now_ms=10**9) == 60
    est = estimate_cost([running, capped], now_ms=90_000)
    assert est.running == 2 and est.sandbox_seconds == 150


def test_clock_skew_never_gives_negative_time():
    assert sandbox_seconds(usage("elf-1", 5_000, 1_000), now_ms=0) == 0


def test_keep_alive_is_estimated_separately():
    santa = usage("santa", 0, 60_000, keep_alive_seconds=600)
    est = estimate_cost([santa], now_ms=10**12)
    assert est.usd == pytest.approx(0.19 / 60)
    assert est.keep_alive_usd == pytest.approx(0.19 / 6)


def test_unknown_usage_has_no_estimate():
    assert estimate_cost([]) is None
    assert describe_cost(None) == "-"


@pytest.mark.parametrize(
    ("value", "text"),
    [(0, "$0.00"), (0.0004, "<$0.001"), (0.0761, "$0.076"), (0.5, "$0.500"), (1.234, "$1.23"), (12, "$12.00")],
)
def test_format_usd(value, text):
    assert format_usd(value) == text


def test_approx_usd_never_prints_approximately_less_than():
    assert approx_usd(0.0761) == "~$0.076" and approx_usd(0.0004) == "<$0.001" and approx_usd(0) == "~$0.00"


def test_describe_cost_is_labelled_as_an_estimate():
    est = estimate_cost(
        [usage("santa", 0, None, keep_alive_seconds=600), usage("elf-1", 0, 60_000)], now_ms=120_000
    )
    text = describe_cost(est)
    assert text.startswith("~$") and "estimate" in text
    assert "2 sandboxes" in text and "3.0 sandbox-min" in text and "1 still running" in text
    assert "keep-alive adds up to ~$0.032" in text
    single = describe_cost(estimate_cost([usage("santa", 0, 60_000)], now_ms=0))
    assert "1 sandbox ·" in single


def test_job_metadata_round_trips_sandbox_usage_and_accepts_old_meta():
    meta = JobMetadata(job_id="j", task="t", created_at="", sandboxes=[usage("santa", 1, 2)], dashboard_url="https://d")
    again = JobMetadata.model_validate_json(meta.model_dump_json())
    assert again.sandboxes[0].agent == "santa" and again.dashboard_url == "https://d"
    old = JobMetadata.model_validate({"job_id": "j", "task": "t", "created_at": ""})
    assert old.sandboxes == [] and old.dashboard_url is None
