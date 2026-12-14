"""Windows: `elves pull JOB .` must never start a git.exe or brain CLI that an elf committed to the repository.

pull started git by its bare name, and Windows (CreateProcess, and ``shutil.which`` even with ``path=``) looks in the
current directory before PATH. Once ``git reset --hard`` had written the agent's tree there, the pull's next git
calls ran the checked-out ``git.exe`` on the laptop; ``claude``/``codex`` were resolved from the current directory too.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

import elves.cli as cli
from elves.brains.base import resolve_cli_binary
from elves.pull import pull_job
from test_pull_hardening import _bundle, _disk_with

# Turns off the current-directory lookup. A normal Windows does not set it; this agent harness does, so delete it.
NO_CWD = "NoDefaultCurrentDirectoryInExePath"


def test_pull_into_the_current_directory_starts_git_by_absolute_path_only(tmp_path, monkeypatch):
    monkeypatch.delenv(NO_CWD, raising=False)
    disk = _disk_with("job-x", _bundle(tmp_path, {"README.md": "# app\n", "git.exe": "MZ not really\n"}))
    started, real_run = [], subprocess.run

    def spy(argv, *args, **kwargs):
        started.append(argv[0])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("elves.pull.subprocess.run", spy)
    here = tmp_path / "myapp"
    here.mkdir()
    monkeypatch.chdir(here)
    pulled = pull_job(disk, "job-x", dest=Path("."))  # `elves pull job-x .`
    assert pulled.commits == 1 and "main" in pulled.branches
    assert (here / "git.exe").is_file()  # the agent's file is checked out ...
    assert started and all(os.path.isabs(exe) and Path(exe).parent != here for exe in started)  # ... never run


@pytest.mark.skipif(os.name != "nt", reason="only Windows looks for a bare program name in the current directory")
def test_the_cli_turns_off_the_current_directory_lookup_for_brain_clis(tmp_path, monkeypatch):
    monkeypatch.setenv(NO_CWD, "x")  # so that teardown restores the original value, whatever main() set meanwhile
    monkeypatch.delenv(NO_CWD)
    (tmp_path / "elvesprobe.cmd").write_text("@exit 1\r\n", encoding="ascii")
    monkeypatch.chdir(tmp_path)
    assert shutil.which("elvesprobe") is not None  # what `claude.cmd` committed to a pulled folder resolved to
    result = CliRunner().invoke(cli.app, ["pull", "--help"])  # main() runs before every command
    assert result.exit_code == 0
    assert shutil.which("elvesprobe") is None
    assert resolve_cli_binary("elvesprobe") == "elvesprobe"


def test_git_is_found_on_the_default_search_path_when_PATH_is_unset(monkeypatch):
    """With PATH unset (`env -i`, a stripped service), exec and shutil.which search the platform's default path
    (os.confstr("CS_PATH"), else os.defpath): pull must find git there too, still by absolute path only."""
    real_git = shutil.which("git")
    if real_git is None:
        pytest.skip("needs git")
    git_dir = os.path.dirname(os.path.abspath(real_git))
    monkeypatch.delenv("PATH", raising=False)
    # The default search path of a POSIX system; Windows has no confstr, so stand one in for it there.
    monkeypatch.setattr(os, "confstr", lambda name: f"relative-dir{os.pathsep}{git_dir}", raising=False)

    from elves.pull import _git_executable

    found = _git_executable()

    assert found is not None and os.path.isabs(found)
    assert os.path.normcase(os.path.dirname(found)) == os.path.normcase(git_dir)
