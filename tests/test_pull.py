"""Offline tests for `elves pull` and git bundle export in the orchestrator (#4)."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
from elves import orchestrator
from elves.brain_runner import BrainRunResult
from elves.cli import app
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.models import RunResult
from elves.orchestrator import run_job
from elves.live import result_dir_in_sandbox
from elves.pull import bundle_key, legacy_bundle_key, pull_job
from elves.run_summary import summary_rows
from fakes import MemDisk, ScriptedClient

runner = CliRunner()


def _make_real_bundle(work_dir: Path) -> bytes:
    repo = work_dir / "src"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "santa"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "santa@elves.local"], check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "chore: init"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "elf-1"], check=True)
    (repo / "server.js").write_text("console.log('ok');\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "feat: server"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "merge", "--no-ff", "-q", "-m", "Merge elf-1", "elf-1"], check=True)
    bundle = work_dir / "repo.bundle"
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(bundle), "--all"], check=True, capture_output=True)
    return bundle.read_bytes()


def test_pull_job_clones_real_git_bundle_into_default_and_custom_dest(tmp_path, monkeypatch):
    bundle_bytes = _make_real_bundle(tmp_path)
    disk = MemDisk()
    job_id = "20261210-demo-pull"
    disk.put_object(bundle_key(job_id), bundle_bytes, "application/octet-stream")

    dest = tmp_path / "exported"
    pulled = pull_job(disk, job_id, dest=dest)
    assert pulled.job_id == job_id
    assert pulled.dest == dest.resolve()
    assert pulled.bundle_bytes == len(bundle_bytes)
    assert pulled.commits == 3
    assert "main" in pulled.branches
    assert "Merge elf-1" in pulled.graph
    assert (dest / "server.js").read_text(encoding="utf-8") == "console.log('ok');\n"

    # Default destination is ./<job-id>
    work_cwd = tmp_path / "cwd"
    work_cwd.mkdir()
    monkeypatch.chdir(work_cwd)
    pulled_default = pull_job(disk, job_id)
    assert pulled_default.dest == (work_cwd / job_id).resolve()
    assert (work_cwd / job_id / "README.md").exists()


def test_pull_job_refuses_non_empty_destination_or_missing_bundle(tmp_path):
    bundle_bytes = _make_real_bundle(tmp_path)
    disk = MemDisk()
    disk.put_object(bundle_key("job-1"), bundle_bytes, "application/octet-stream")

    non_empty = tmp_path / "occupied"
    non_empty.mkdir()
    (non_empty / "existing.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(FileExistsError):
        pull_job(disk, "job-1", dest=non_empty)

    with pytest.raises(FileNotFoundError, match="No git bundle found for job missing-job"):
        pull_job(disk, "missing-job", dest=tmp_path / "out")


def test_cli_pull_prints_branches_graph_and_security_note(tmp_path, monkeypatch):
    bundle_bytes = _make_real_bundle(tmp_path)
    disk = MemDisk()
    disk.put_object(bundle_key("job-cli"), bundle_bytes, "application/octet-stream")

    monkeypatch.setattr(cli, "load_settings", lambda _p: Settings(archil_api_key="key-test", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda _s: disk)

    out_dir = tmp_path / "pulled-app"
    res = runner.invoke(app, ["pull", "job-cli", str(out_dir)])
    assert res.exit_code == 0, res.output
    assert "Pulled job job-cli" in res.output
    assert "3 commit(s)" in res.output
    assert "Merge elf-1" in res.output
    assert "zero agent code was executed locally" in res.output
    assert (out_dir / "server.js").is_file()


def test_run_job_exports_git_bundle_and_summary_lists_pull_command(monkeypatch):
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
        keep_alive_minutes=0,
        mock=False,
    )
    assert result.status == "done", result.error
    assert result.bundle_key == bundle_key(result.job_id)
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    assert any("git bundle create /workshop/export/repo.bundle --all" in cmd for cmd in santa.commands)
    summary = json.loads(disk.store[f"jobs/{result.job_id}/result/summary.json"])
    assert summary["bundle_key"] == bundle_key(result.job_id)
    rows = dict(summary_rows(RunResult(job_id="job-1", status="done", bundle_key="jobs/job-1/result/repo.bundle")))
    assert rows["Pull"] == "uv run elves pull job-1"


def _wire_offline(monkeypatch, heals: list | None = None):
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs},
    )

    def fake_heal(**kw):
        if heals is not None:
            heals.append(kw)
        return BrainRunResult(agent="santa", exit_code=0, tool_calls=1)

    monkeypatch.setattr(orchestrator, "heal_with_santa", fake_heal)


def _bundle_commands(box) -> list[str]:
    return [cmd for cmd in box.commands if "git bundle create" in cmd]


def test_bundle_is_never_written_into_the_publicly_served_result_folder(monkeypatch):
    # The live dashboard runs `http.server` over result/ on an exposed port; the bundle is the whole git history.
    _wire_offline(monkeypatch)
    client, disk = ScriptedClient({}), MemDisk()
    result = run_job(
        Settings(), "Build a tiny Secret Santa app", elves=2, client=client, disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False, keep_alive_minutes=0, mock=False, live_interval=0.05,
    )
    assert result.status == "done", result.error
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    served = result_dir_in_sandbox(result.job_id, orchestrator.MOUNT)
    assert any(f"--directory {served}" in cmd for cmd, _kw, _proc in santa.runs)  # the dashboard really serves it
    [command] = _bundle_commands(santa)
    assert f"{served}/" not in command
    assert not result.bundle_key.startswith(f"jobs/{result.job_id}/result/")


def test_pull_still_reads_a_bundle_stored_at_the_legacy_result_key(tmp_path):
    disk = MemDisk()
    disk.put_object(legacy_bundle_key("job-old"), _make_real_bundle(tmp_path), "application/octet-stream")
    pulled = pull_job(disk, "job-old", dest=tmp_path / "out")
    assert pulled.commits == 3 and (tmp_path / "out" / "server.js").is_file()


def test_bundle_is_exported_again_after_qa_repairs_commit_new_code(monkeypatch):
    heals: list = []
    _wire_offline(monkeypatch, heals)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    finding = {
        "severity": "major", "endpoint_or_area": "POST /api/draw", "summary": "draw returns 500",
        "expected": "200", "actual": "500", "suspected_files": ["server.js"],
    }

    def qa(prompt, url, plan, round_num):
        if round_num == 1:
            return {"passed": False, "checks_run": 3, "findings": [finding], "summary": "draw is broken"}
        return {"passed": True, "checks_run": 3, "findings": [], "summary": "fixed"}

    client, disk = ScriptedClient({}), MemDisk()
    result = run_job(
        Settings(), "Build a tiny Secret Santa app", elves=2, client=client, disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=True, keep_alive_minutes=0, mock=True, qa_runner=qa, live_interval=0.05,
    )
    assert result.status == "done", result.error
    assert len(heals) == 1
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    exports = [i for i, cmd in enumerate(santa.commands) if "git bundle create" in cmd]
    repair_pushes = [i for i, cmd in enumerate(santa.commands) if cmd.startswith("git push -q origin")]
    assert len(exports) == 2
    assert exports[-1] > repair_pushes[-1]  # the bundle `elves pull` gets includes the QA repair


def test_no_second_export_when_qa_passes_first_time(monkeypatch):
    _wire_offline(monkeypatch)
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))
    client = ScriptedClient({})
    result = run_job(
        Settings(), "Build a tiny Secret Santa app", elves=2, client=client, disk=MemDisk(),
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=True, keep_alive_minutes=0, mock=True, live_interval=0.05,
        qa_runner=lambda *a: {"passed": True, "checks_run": 1, "findings": [], "summary": "ok"},
    )
    assert result.status == "done", result.error
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    assert len(_bundle_commands(santa)) == 1


def test_failed_job_still_exports_bundle_on_disk_when_commits_exist(monkeypatch):
    _wire_offline(monkeypatch)
    client, disk = ScriptedClient({"test_fail_until_heals": 99}), MemDisk()
    result = run_job(
        Settings(), "Build a tiny Secret Santa app", elves=2, client=client, disk=disk,
        console=Console(file=io.StringIO(), force_terminal=False, width=300),
        verify_url=False, keep_alive_minutes=0, mock=False, live_interval=0.05,
    )
    assert result.status == "failed"
    assert result.integration_heal_rounds == 2 and result.heal_rounds == 2
    assert result.bundle_key == bundle_key(result.job_id)
    rows = dict(summary_rows(result))
    assert rows["Pull"] == f"uv run elves pull {result.job_id}"
    santa = next(b for b in client.created if b.kwargs["labels"]["agent"] == "santa")
    assert any("git bundle create /workshop/export/repo.bundle --all" in cmd for cmd in santa.commands)


def test_failed_e2e_job_exports_bundle_on_disk_when_commits_exist(monkeypatch):
    from fakes import E2EHarness

    e2e = E2EHarness(monkeypatch, faults={("santa", 1): "fail"})
    e2e.run()
    e2e_summary = e2e.assert_clean_exit("failed")
    assert e2e_summary["bundle_key"] == bundle_key(e2e.job_id)
    bundle = e2e.world.disk.text(bundle_key(e2e.job_id))
    assert "refs/heads/main" in bundle and "refs/remotes/origin/elf-1/store" in bundle


def test_pull_imports_the_elf_branches_santa_held_as_remote_tracking_refs(tmp_path):
    """Santa's bundle carries each elf branch as refs/remotes/origin/<branch> (he fetched them from repo.git).

    A plain clone copies only refs/heads/*, so the pull used to come with main alone and count "origin" (origin/HEAD)
    as a branch; the branches the report and the receipts name were missing from the pulled repository.
    """
    repo = tmp_path / "santa-work"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=santa", "-c", "user.email=santa@elves.local"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "chore: init"], check=True)
    subprocess.run([*git, "checkout", "-q", "-b", "elf-1/store"], check=True)
    (repo / "store.js").write_text("module.exports = {};\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "feat: store"], check=True)
    store = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "checkout", "-q", "main"], check=True)
    main = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    # what Santa's /work holds after `git fetch origin`: the elf branch only as a remote-tracking ref
    subprocess.run([*git, "update-ref", "refs/remotes/origin/elf-1/store", store], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/main", main], check=True)
    subprocess.run([*git, "branch", "-q", "-D", "elf-1/store"], check=True)
    bundle = tmp_path / "repo.bundle"
    subprocess.run([*git, "bundle", "create", str(bundle), "--all"], check=True, capture_output=True)

    disk = MemDisk()
    job_id = "20261210-demo-pull"
    disk.put_object(bundle_key(job_id), bundle.read_bytes(), "application/octet-stream")
    pulled = pull_job(disk, job_id, dest=tmp_path / "code")

    assert pulled.branches == ["main", "origin/elf-1/store", "origin/main"]
    shown = subprocess.run(
        ["git", "-C", str(pulled.dest), "show", "origin/elf-1/store:store.js"], check=True, capture_output=True, text=True
    )
    assert shown.stdout == "module.exports = {};\n"
    assert not (pulled.dest / "store.js").exists()  # only main is checked out
