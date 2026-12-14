"""Shared pytest configuration: Hypothesis profiles for the property tests in ``tests/test_fuzz_*.py``.

The default ``ci`` profile is derandomized, so every run (and CI) tries the same examples and never flakes on a
new one. Search harder locally, with fresh randomness, through the ``fuzz`` profile::

    HYPOTHESIS_PROFILE=fuzz uv run pytest -q tests/test_fuzz_*.py

Every test also runs as if no real brain CLI (``claude``, ``codex``, ``devin``, ``pi``) were installed (see
``_hide_installed_brain_clis``).
"""

from __future__ import annotations

import os
import shutil

import pytest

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

_REAL_WHICH = shutil.which
_BRAIN_CLIS = frozenset({"claude", "codex", "devin", "pi"})  # every adapter's binary_name (devin is on this PC too)


@pytest.fixture(autouse=True)
def _hide_installed_brain_clis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a test find a real brain CLI installed on the developer's machine.

    On Windows ``resolve_cli_binary`` turns ``claude`` into the full path of an installed ``claude.CMD`` shim, so
    the offline fakes (which expect the bare name) stop matching and the suite fails, or worse, could reach a real
    brain. Tests that need a resolved path still monkeypatch ``shutil.which`` themselves, which overrides this.
    """

    def which(cmd: str, mode: int = os.F_OK | os.X_OK, path: str | None = None) -> str | None:
        if str(cmd).lower() in _BRAIN_CLIS:
            return None
        return _REAL_WHICH(cmd, mode, path)

    monkeypatch.setattr(shutil, "which", which)
