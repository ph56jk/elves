"""The zero-key commands start without loading the Archil SDK.

`elves demo` (no key, no sandbox, no LLM), `elves doctor --offline` and `elves --help` never talk to Archil, yet they
imported the whole SDK: most of Elves imports archil_client only for ``redact_secrets``, and archil_client imported
``archil`` (httpx, pydantic models, ...) at the top. ``python -X importtime`` on Windows 10 put it at 2.47 s of a
~3.5 s `elves demo` start with a warm cache; on a first run, with Defender scanning each new file, at 3.8 s. Each case
runs in a fresh interpreter, because this test process has long imported the SDK for other tests.
"""

from __future__ import annotations

import os
import subprocess
import sys

from elves import archil_client
from elves.config import Settings

ZERO_KEY_MODULES = ("elves.cli", "elves.demo", "elves.doctor", "elves.snapshot", "elves.watch", "elves.report")


def _fresh(code: str, cwd) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ARCHIL_")}
    env.update({"NO_COLOR": "1", "COLUMNS": "120", "PYTHONIOENCODING": "utf-8"})
    return subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=300
    )


def _cli(args: list[str]) -> str:
    return (
        "import sys\n"
        "from elves.cli import app\n"
        "try:\n"
        f"    app({args!r})\n"
        "except SystemExit as exc:\n"
        "    code = exc.code\n"
        "else:\n"
        "    code = 0\n"
        "print(f'\\nEXIT={code} ARCHIL_LOADED={\"archil\" in sys.modules}')\n"
    )


def test_importing_the_zero_key_commands_does_not_load_the_archil_sdk(tmp_path):
    code = "import importlib, sys\n" + "".join(f"importlib.import_module({name!r})\n" for name in ZERO_KEY_MODULES)
    code += "print('ARCHIL_LOADED=' + str('archil' in sys.modules))\n"
    result = _fresh(code, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "ARCHIL_LOADED=False" in result.stdout


def test_the_zero_key_demo_runs_without_loading_the_archil_sdk(tmp_path):
    result = _fresh(_cli(["demo", "--no-replay", "--no-open"]), tmp_path)
    assert "EXIT=0 ARCHIL_LOADED=False" in result.stdout, result.stdout[-2000:] + result.stderr[-2000:]
    assert (tmp_path / "elves-demo-report.html").is_file()


def test_help_does_not_load_the_archil_sdk(tmp_path):
    result = _fresh(_cli(["--help"]), tmp_path)
    assert "EXIT=0 ARCHIL_LOADED=False" in result.stdout, result.stdout[-2000:] + result.stderr[-2000:]


def test_the_sdk_is_still_there_for_the_commands_that_talk_to_archil(monkeypatch):
    import archil

    assert archil_client.archil is archil and archil_client._sdk() is archil  # PEP 562: the old attribute still works
    made = []
    monkeypatch.setattr(archil_client.archil, "Archil", lambda **kw: made.append(kw) or "client")
    assert archil_client.create_client(Settings(archil_api_key="key-test-123456789", archil_region="aws-us-east-1")) == "client"
    assert made == [{"api_key": "key-test-123456789", "region": "aws-us-east-1"}]
    fresh = _fresh(
        "import sys\nfrom elves import archil_client\nprint(type(archil_client._sdk().SandboxMountSpec).__name__, "
        "'archil' in sys.modules)\n",
        None,
    )
    assert fresh.returncode == 0, fresh.stderr
    assert fresh.stdout.split()[-1] == "True"
