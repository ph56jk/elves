"""Shared pytest configuration: Hypothesis profiles for the property tests in ``tests/test_fuzz_*.py``.

The default ``ci`` profile is derandomized, so every run (and CI) tries the same examples and never flakes on a
new one. Search harder locally, with fresh randomness, through the ``fuzz`` profile::

    HYPOTHESIS_PROFILE=fuzz uv run pytest -q tests/test_fuzz_*.py
"""

from __future__ import annotations

import os

try:
    from hypothesis import HealthCheck, settings
except ImportError:  # a dev dependency: without it the fuzz modules skip themselves (pytest.importorskip)
    settings = None

if settings is not None:
    _QUIET = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]
    settings.register_profile(
        "ci", max_examples=150, deadline=None, derandomize=True, print_blob=True, suppress_health_check=_QUIET
    )
    settings.register_profile("fuzz", max_examples=5000, deadline=None, print_blob=True, suppress_health_check=_QUIET)
    settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
