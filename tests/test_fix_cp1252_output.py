"""A cp1252 stdout (a Windows redirect, pipe, Git Bash/mintty or CI) must never crash the CLI on agent text.

Python writes such a stdout as cp1252 with the ``surrogateescape`` handler (``strict`` under PYTHONIOENCODING=cp1252),
so a '→' or an emoji in an elf's commit subject or in Santa's plan raised UnicodeEncodeError: ``elves pull`` exited 1
after a complete checkout, and ``elves run`` failed the job right after the paid planning call.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_pull_hardening import _bundle

TESTS = Path(__file__).resolve().parent

# The real CLI entry, `elves pull job-vi DEST`, on an in-memory workshop disk holding one bundle: no network, no .env.
CHILD = """
import sys
from pathlib import Path

import elves.archil_client as archil_client
import elves.cli as cli
from elves.config import Settings
from elves.pull import bundle_key
from fakes import MemDisk

disk = MemDisk()
disk.put_object(bundle_key("job-vi"), Path(sys.argv[1]).read_bytes(), "application/octet-stream")
cli._checked_settings = lambda env_file: Settings(archil_api_key="key-test-0123456789", elves_disk_id="dsk-1")
archil_client.open_workshop_disk = lambda settings: disk
cli.app(["pull", "job-vi", sys.argv[2]])
"""


@pytest.mark.parametrize("io_encoding", ["cp1252", "cp1252:surrogateescape"])  # the latter: Windows' own default
def test_pull_to_a_cp1252_pipe_prints_an_elfs_arrow_and_emoji_as_question_marks(tmp_path, io_encoding):
    bundle = tmp_path / "job.bundle"
    bundle.write_bytes(_bundle(tmp_path, {"README.md": "# app\n"}, message="feat: wish list → board \U0001f384"))
    env = {key: value for key, value in os.environ.items() if key not in ("PYTHONUTF8", "PYTHONPATH")}
    env.update(PYTHONIOENCODING=io_encoding, PYTHONPATH=str(TESTS), COLUMNS="200")
    res = subprocess.run(
        [sys.executable, "-c", CHILD, str(bundle), str(tmp_path / "out")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=tmp_path,
        timeout=120,
        check=False,
    )
    out = res.stdout.decode("cp1252")
    assert res.returncode == 0, res.stderr.decode("cp1252", errors="replace")[-1200:]
    assert (tmp_path / "out" / "README.md").is_file()
    assert "feat: wish list ? board ?" in out  # the graph line the pull printed last raised before
    assert "Security: zero agent code was executed locally" in out
