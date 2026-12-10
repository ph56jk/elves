"""Regression tests: the git bundle is never written into the folder the public live dashboard serves.

Santa's sandbox runs ``python3 -m http.server 8080 --directory /workshop/result`` behind ``expose_port`` (public,
no auth) for the whole run and the keep-alive window. The bundle used to be written to
``/workshop/result/repo.bundle``, so anyone with the dashboard URL could download the whole repository: with
``--repo`` every branch and the full history of a possibly private repository.
"""

from __future__ import annotations

import io
import posixpath
import shlex
import subprocess
from pathlib import Path

from rich.console import Console

from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.live import result_dir_in_sandbox, result_prefix, serve_command
from elves.mock_elf import build_mock_plan
from elves.orchestrator import run_job
from elves.pull import bundle_key, bundle_path_in_sandbox, legacy_bundle_key, pull_job
from fakes import MemDisk, ScriptedClient


def _served_dir(job_id: str) -> str:
    args = shlex.split(serve_command(job_id))
    return args[args.index("--directory") + 1]


def test_bundle_key_and_sandbox_path_are_outside_the_served_result_folder():
    job_id = "job-1"
    served = _served_dir(job_id)
    path = bundle_path_in_sandbox("/workshop")
    assert posixpath.commonpath([served, path]) != served
    assert not bundle_key(job_id).startswith(result_prefix(job_id) + "/")
    assert served == result_dir_in_sandbox(job_id, "/workshop")


def test_run_job_writes_the_bundle_outside_the_served_folder(monkeypatch):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs},
    )
    client, disk = ScriptedClient({}), MemDisk()
    result = run_job(
        Settings(),
        "Build a tiny Secret Santa app",
        elves=2,
        client=client,
        disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False,
        keep_alive_minutes=30,
        mock=False,
    )
    assert result.status == "done", result.error
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    served = _served_dir(result.job_id)
    assert any(served in command for command, _kwargs, _proc in santa.runs)  # the dashboard really is served
    bundle_commands = [cmd for cmd in santa.commands if "git bundle create" in cmd]
    assert bundle_commands
    for cmd in bundle_commands:
        assert f"{served}/" not in cmd
    assert result.bundle_key == bundle_key(result.job_id)


def _bundle(tmp_path: Path) -> bytes:
    repo = tmp_path / "src"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=s", "-c", "user.email=s@e", "commit", "-q", "-m", "init"], check=True
    )
    out = tmp_path / "b.bundle"
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(out), "--all"], check=True, capture_output=True)
    return out.read_bytes()


def test_pull_still_finds_a_bundle_from_an_older_job_in_the_legacy_location(tmp_path):
    disk = MemDisk()
    disk.put_object(legacy_bundle_key("old-job"), _bundle(tmp_path), "application/octet-stream")
    pulled = pull_job(disk, "old-job", dest=tmp_path / "out")
    assert pulled.commits == 1 and (tmp_path / "out" / "a.txt").is_file()
