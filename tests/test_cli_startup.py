"""``elves --help``/``--version`` must stay fast: importing the CLI must not load the Archil SDK.

``capacity.py`` only needs ``_is_gone`` when a capacity check actually runs, but it used to import
``archil_client`` at module import time. ``elves cli`` imports ``capacity`` for ``MAX_ELVES``, so even
``elves --help`` paid for the whole Archil SDK (measured 2.19 s -> 0.72 s by the v3.1 verifier).
These tests pin the structure, not a wall-clock time, so they cannot flake under load.
"""
from __future__ import annotations

import subprocess
import sys

_PROBE = (
    "import sys\n"
    "{body}\n"
    "print('archil_loaded=' + str('archil' in sys.modules))\n"
    "print('archil_client_loaded=' + str('elves.archil_client' in sys.modules))\n"
)


def _run_probe(body: str) -> dict[str, bool]:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE.format(body=body)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    values: dict[str, bool] = {}
    for line in result.stdout.splitlines():
        if "=" in line and line.split("=", 1)[0] in {"archil_loaded", "archil_client_loaded"}:
            key, _, raw = line.partition("=")
            values[key] = raw.strip() == "True"
    assert set(values) == {"archil_loaded", "archil_client_loaded"}, f"missing probe output in {result.stdout!r}"
    return values


def test_importing_the_cli_does_not_load_the_archil_sdk() -> None:
    values = _run_probe("import elves.cli")
    assert values["archil_client_loaded"] is False
    assert values["archil_loaded"] is False


def test_elves_help_does_not_load_the_archil_sdk() -> None:
    body = (
        "sys.argv = ['elves', '--help']\n"
        "from elves.cli import app\n"
        "try:\n"
        "    app()\n"
        "except SystemExit:\n"
        "    pass"
    )
    values = _run_probe(body)
    assert values["archil_client_loaded"] is False
    assert values["archil_loaded"] is False


def test_elves_version_does_not_load_the_archil_sdk() -> None:
    body = (
        "sys.argv = ['elves', '--version']\n"
        "from elves.cli import app\n"
        "try:\n"
        "    app()\n"
        "except SystemExit:\n"
        "    pass"
    )
    values = _run_probe(body)
    assert values["archil_client_loaded"] is False
    assert values["archil_loaded"] is False
