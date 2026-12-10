"""Offline tests for reusing elf sandboxes across DAG waves: clean checkouts and TTLs that outlive the waves."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from elves import orchestrator

# ----------------------------------------------------------------------------- reusing a checkout


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)


class LocalGitSandbox:
    """Runs sandbox commands with bash in a local clone standing in for ``/work``."""

    def __init__(self, work, root):
        self.work, self.root, self.commands = work, root, []

    def exec(self, command, cwd=None, **kwargs):
        del kwargs
        self.commands.append(command)
        real_cwd = self.work if cwd == orchestrator.WORK else self.root
        proc = subprocess.run(["bash", "-lc", command], cwd=real_cwd, capture_output=True, text=True)
        return SimpleNamespace(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@pytest.fixture
def repos(tmp_path):
    """A bare remote, Santa's clone (pushes main) and an elf clone that worked on ``elf-1/a``."""
    bare, santa, work = tmp_path / "repo.git", tmp_path / "santa", tmp_path / "work"
    _git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    for clone, name in ((santa, "santa"), (work, "elf-1")):
        if clone == santa:
            _git("clone", "-q", str(bare), str(clone), cwd=tmp_path)
        _git_config = {"user.name": name, "user.email": f"{name}@elves.local"}
        if clone == santa:
            for key, value in _git_config.items():
                _git("config", key, value, cwd=clone)
            (clone / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
            (clone / "app.js").write_text("v1\n", encoding="utf-8")
            _git("add", "-A", cwd=clone)
            _git("commit", "-q", "-m", "init", cwd=clone)
            _git("push", "-q", "origin", "main", cwd=clone)
    _git("clone", "-q", str(bare), str(work), cwd=tmp_path)
    _git("config", "user.name", "elf-1", cwd=work)
    _git("config", "user.email", "elf-1@elves.local", cwd=work)
    _git("checkout", "-q", "-b", "elf-1/a", cwd=work)
    (work / "node_modules").mkdir()
    (work / "node_modules" / "cache.txt").write_text("keep me\n", encoding="utf-8")
    return SimpleNamespace(tmp=tmp_path, bare=bare, santa=santa, work=work)


def _advance_main(santa):
    """Another elf's merged wave: main changes app.js and adds lib.js."""
    (santa / "app.js").write_text("v2 from main\n", encoding="utf-8")
    (santa / "lib.js").write_text("lib from main\n", encoding="utf-8")
    _git("add", "-A", cwd=santa)
    _git("commit", "-q", "-m", "wave 1 merged", cwd=santa)
    _git("push", "-q", "origin", "main", cwd=santa)


def _leave_dirty_tree(r):
    (r.work / "app.js").write_text("half-written by a stalled brain\n", encoding="utf-8")
    (r.work / "lib.js").write_text("untracked, in the way of main's lib.js\n", encoding="utf-8")
    (r.work / "scratch.tmp").write_text("junk\n", encoding="utf-8")


def _leave_merge_in_progress(r):
    (r.work / "app.js").write_text("elf's own app.js\n", encoding="utf-8")
    _git("commit", "-q", "-am", "elf work", cwd=r.work)
    _git("fetch", "-q", "origin", cwd=r.work)
    merge = subprocess.run(["git", "merge", "origin/main"], cwd=r.work, capture_output=True, text=True)
    assert merge.returncode != 0 and (r.work / ".git" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("leftovers", [_leave_dirty_tree, _leave_merge_in_progress], ids=["dirty-tree", "merge-in-progress"])
def test_reused_sandbox_discards_a_failed_attempts_leftovers(repos, leftovers):
    """Before the fix ``git checkout -B`` refused here, failing the whole run instead of retrying the task."""
    _advance_main(repos.santa)
    leftovers(repos)
    box = LocalGitSandbox(repos.work, repos.tmp)
    fake_run = SimpleNamespace(elves={"elf-1": box})

    orchestrator._prepare_slot_for_branch(fake_run, "elf-1", "elf-1/b", "main", already_used=True)

    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repos.work).stdout.strip() == "elf-1/b"
    assert _git("status", "--porcelain", cwd=repos.work).stdout == ""
    assert not (repos.work / ".git" / "MERGE_HEAD").exists()
    assert (repos.work / "app.js").read_text(encoding="utf-8") == "v2 from main\n"
    assert (repos.work / "lib.js").read_text(encoding="utf-8") == "lib from main\n"
    assert not (repos.work / "scratch.tmp").exists()
    assert (repos.work / "node_modules" / "cache.txt").exists(), "ignored dependency cache should stay"
    head = _git("rev-parse", "HEAD", cwd=repos.work).stdout
    assert head == _git("rev-parse", "origin/main", cwd=repos.work).stdout


# ----------------------------------------------------------------------------- TTLs across waves


class TimedBox:
    def __init__(self, sandbox_id, fail=False):
        self.id, self.fail, self.timeouts = sandbox_id, fail, []

    def set_timeout(self, seconds):
        if self.fail:
            raise RuntimeError("archil said no")
        self.timeouts.append(seconds)


def _run_with_boxes(monkeypatch, *, elf_age_s, santa_age_s, elf_ttl, santa_ttl, fail=False):
    import io

    from rich.console import Console

    from elves.config import Settings

    now_ms = 10_000_000_000
    monkeypatch.setattr(orchestrator, "_now_ms", lambda: now_ms)
    out = io.StringIO()
    run = orchestrator._Run(Settings(), None, None, "job-1", Console(file=out, width=200))
    run.santa = TimedBox("sbx-santa", fail=fail)
    run.record_start("santa", run.santa, now_ms - santa_age_s * 1000, santa_ttl)
    for slot in ("elf-1", "elf-2"):
        box = TimedBox(f"sbx-{slot}", fail=fail)
        run.track_elf(slot, box, started_ms=now_ms - elf_age_s * 1000, max_ttl_seconds=elf_ttl)
    return run, out


def test_wave_extends_elf_and_santa_ttls_when_the_wave_would_outlive_them(monkeypatch):
    bt = 1200
    elf_ttl = orchestrator.elf_ttl_seconds(bt)
    run, _ = _run_with_boxes(monkeypatch, elf_age_s=2700, santa_age_s=3300, elf_ttl=elf_ttl, santa_ttl=4000)

    orchestrator._extend_wave_ttls(run, ["elf-1"], batches=3, brain_timeout=bt)

    wanted_elf = 2700 + 3 * 2 * bt + orchestrator.WAVE_SLACK_S
    assert run.elves["elf-1"].timeouts == [wanted_elf]
    assert run.elves["elf-2"].timeouts == []  # not in this wave
    assert run.usage["elf-1"].max_ttl_seconds == wanted_elf  # the cost estimate's cap follows
    santa_after = (
        orchestrator.INSTALL_TEST_BUDGET_S
        + orchestrator.MAX_HEAL_ROUNDS * (orchestrator.REPAIR_BRAIN_S + orchestrator.INSTALL_TEST_BUDGET_S)
        + orchestrator.SLACK_S
    )
    assert run.santa.timeouts == [3300 + 3 * 2 * bt + santa_after]


def test_first_wave_of_a_small_run_needs_no_ttl_call(monkeypatch):
    bt = 1200
    run, _ = _run_with_boxes(
        monkeypatch,
        elf_age_s=60,
        santa_age_s=400,
        elf_ttl=orchestrator.elf_ttl_seconds(bt),
        santa_ttl=orchestrator.santa_ttl_seconds(bt, 30),
    )
    orchestrator._extend_wave_ttls(run, ["elf-1", "elf-2"], batches=1, brain_timeout=bt)
    assert run.elves["elf-1"].timeouts == run.elves["elf-2"].timeouts == run.santa.timeouts == []


def test_ttl_extension_is_best_effort(monkeypatch):
    run, out = _run_with_boxes(monkeypatch, elf_age_s=5000, santa_age_s=5000, elf_ttl=1800, santa_ttl=1800, fail=True)
    orchestrator._extend_wave_ttls(run, ["elf-1"], batches=1, brain_timeout=1200)
    assert run.usage["elf-1"].max_ttl_seconds == 1800  # unchanged when Archil refuses
    assert "could not extend elf-1's sandbox TTL" in out.getvalue()


def test_nineteen_elves_with_eight_brains_get_three_brain_rounds_of_ttl(monkeypatch):
    """19 elves, ELVES_MAX_BRAINS=8: the last 3 brains start ~2 rounds late; their sandboxes must outlive that."""
    from elves.scheduler import brain_batches

    bt = 1200
    run, _ = _run_with_boxes(monkeypatch, elf_age_s=120, santa_age_s=500, elf_ttl=orchestrator.elf_ttl_seconds(bt), santa_ttl=9300)
    orchestrator._extend_wave_ttls(run, ["elf-1", "elf-2"], batches=brain_batches(19, 8), brain_timeout=bt)
    for slot in ("elf-1", "elf-2"):
        (ttl,) = run.elves[slot].timeouts
        assert ttl >= 120 + 3 * 2 * bt  # three back-to-back brain rounds, each up to two attempts
