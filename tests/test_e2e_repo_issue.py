"""Offline end-to-end tests of `elves run --repo` and `elves run --issue`.

The real orchestrator, planner, bridge and CLI run on FakeArchil + FakeClaude (``tests/fakes.py``). ``--repo`` URLs
are cloned from upstream repositories seeded with ``tests/fakes_repo.py``; the GitHub API answers from the harness's
``FakeNet`` (``h.net``), so httpx never reaches the network. Nothing here talks to Archil, GitHub or a model.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

from fakes import SHALLOW_BUNDLE_MARK, FakeArchil, E2EHarness, FakeResult, MemDisk, WishListScenario
from fakes_repo import seed_upstream

REPO_URL = "https://github.com/octo/legacy.git"
ISSUE_URL = "https://github.com/octo/legacy/issues/7"
API_URL = "https://api.github.com/repos/octo/legacy/issues/7"

UPSTREAM_PKG = json.dumps(
    {"name": "legacy-app", "version": "0.9.0", "private": True,
     "scripts": {"start": "node server.js", "test": "node --test tests/*.test.js"}},
    indent=2,
) + "\n"

JS_FILES = {
    "README.md": "# Legacy app\n\nAn existing project.\n",
    ".gitignore": "node_modules/\n.env\n",
    "package.json": UPSTREAM_PKG,
    "src/legacy.js": "module.exports = { legacy: () => 'still here' };\n",
}

PY_FILES = {
    "README.md": "# Python service\n",
    ".gitignore": "__pycache__/\nnode_modules/\n",
    "pyproject.toml": "[project]\nname = 'svc'\n\n[tool.pytest.ini_options]\naddopts = '-q'\n",
    "svc/app.py": "def handler():\n    return 'ok'\n",
}

# Escape sequences, OSC 52 (clipboard) and BEL in every field: none of it may reach a prompt or the terminal.
ISSUE_PAYLOAD = {
    "title": "Fix \x1b[31mred\x1b[0m wishes\x07",
    "body": "Empty wishes are accepted.\r\n\x1b]52;c;ZXZpbA==\x07Steps:\r\n1. POST {\"text\": \"\"}\r\n2. see 201",
    "labels": [{"name": "bug"}, {"name": "\x1b[1mhelp wanted\x1b[0m"}],
    "comments": 1,
}
ISSUE_COMMENTS = [{"user": {"login": "octo\x1b[2J"}, "body": "Same here\x1b[0m, please return 400."}]

ELF_BRANCHES = ("elf-1/store", "elf-2/api", "elf-3/ui")


def santa(h: E2EHarness):
    return h.world.find(h.result.santa_sandbox_id)


def tree_of(h: E2EHarness, sha: str) -> dict[str, str]:
    return {path: data.decode() for path, data in h.world.commits[sha].tree.items()}


def contract_commits(h: E2EHarness) -> list:
    return [c for c in h.world.commits.values() if c.subject == "chore: add CONTRACT.md"]


def assert_no_job_started(h: E2EHarness) -> None:
    assert [b for b in h.world.boxes if not getattr(b, "bystander", False)] == [], "a sandbox was created"
    assert not [k for k in h.world.disk.store if k.startswith("jobs/")], "the job wrote to the disk"


def run_cli(monkeypatch, h: E2EHarness, tmp_path, *args: str):
    """`elves run ARGS` through the real CLI on the harness's fakes; ``h`` can check the run afterwards."""
    import elves.orchestrator
    import elves.preflight
    from elves.cli import app

    monkeypatch.setattr(elves.orchestrator, "create_client", lambda settings: h.world)
    monkeypatch.setattr(elves.orchestrator, "open_workshop_disk", lambda settings: h.world.disk)
    monkeypatch.setattr(elves.preflight, "bridge_command", lambda: "elves")
    real_run_job = elves.orchestrator.run_job

    def recording_run_job(settings, task, **kwargs):
        h.result = real_run_job(settings, task, **kwargs)
        h.job_id = h.result.job_id
        return h.result

    monkeypatch.setattr(elves.orchestrator, "run_job", recording_run_job)  # cli.run imports it at call time
    env = tmp_path / "e2e.env"
    env.write_text("ARCHIL_API_KEY=key-e2e-cli-00000000\nELVES_DISK_ID=disk-e2e\n", encoding="utf-8")
    h.signals_before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    return CliRunner().invoke(
        app,
        ["run", *args, "--keep-alive", "0", "--timeout", "300", "--no-keep-awake", "--env-file", str(env)],
        catch_exceptions=False,
    )


def flat(text: str) -> str:
    return " ".join(text.split())


# ============================================================================================ the harness itself
def test_harness_keeps_httpx_off_the_network(monkeypatch):
    from elves.issue_loader import IssueLoadError, fetch_github_issue
    from elves.models import RunResult
    from elves.notify import parse_notify_target, send_notification

    h = E2EHarness(monkeypatch)
    with pytest.raises(IssueLoadError, match="not found"):  # nothing routed: GitHub's 404
        fetch_github_issue(ISSUE_URL)
    assert h.net.github_calls() == [API_URL]
    h.net.add_issue(ISSUE_URL, {"title": "Routed", "body": "from the fake store", "comments": 0})
    assert fetch_github_issue(ISSUE_URL).title == "Routed"
    with pytest.raises(httpx.ConnectError, match="blocks network access to example.com"):
        httpx.get("https://example.com/")

    async def async_get():
        async with httpx.AsyncClient() as client:
            await client.get("https://example.org/")

    with pytest.raises(httpx.ConnectError):
        asyncio.run(async_get())
    send_notification(parse_notify_target("ntfy:elves-e2e"), RunResult(job_id="j-1", status="done"))
    assert [p["url"] for p in h.net.posts] == ["https://ntfy.sh/elves-e2e"]
    assert h.net.posts[0]["headers"]["title"] == "Elves done: j-1" and h.net.posts[0]["body"] == b"Status: done"


def test_harness_shell_rejects_a_paren_glued_to_a_word_like_real_shells():
    world = FakeArchil()
    box = world._register(name="probe", labels={"app": "elves", "job": "j", "agent": "santa", "run": "r"},
                          mounts=[], kwargs={})
    ok = box.exec("echo a && (echo b) && echo $(echo c) '%(refname)' \"%(x)\"")
    assert (ok.exit_code, ok.stdout, world.violations) == (0, "a\nb\nc %(refname) %(x)\n", [])
    bad = box.exec("git --git-dir=/r.git for-each-ref --format=%(refname:short) refs/heads/")
    assert bad.exit_code == 2 and "syntax error near unexpected token `('" in bad.stderr
    assert len(world.violations) == 1 and "a real shell rejects this command" in world.violations[0]


# ============================================================================================ --repo
def test_repo_on_main_builds_on_the_upstream_code(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    up = seed_upstream(h.world, REPO_URL, JS_FILES, head="main", branches={"feature/x": {"x.txt": "x\n"}})
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    clones = [c for c in santa(h).commands if c.startswith("git clone -q --bare")]
    assert clones == [f"git clone -q --bare --depth 50 --no-single-branch -- {REPO_URL} /workshop/repo.git"]
    repo = h.world.job_repo(h.job_id)
    assert repo.head == "main" and repo.refs["feature/x"] == up.refs["feature/x"]  # every upstream branch came along
    # CONTRACT.md is committed on top of the upstream tip, the elves branch from it, and everything lands on main.
    [contract] = contract_commits(h)
    assert contract.parents == (up.tip,) and h.world.is_ancestor(contract.sha, repo.refs["main"])
    for branch in ELF_BRANCHES:
        assert h.world.is_ancestor(contract.sha, repo.refs[branch]), branch
    main = h.main_tree()
    assert main["src/legacy.js"] == JS_FILES["src/legacy.js"] and main[".gitignore"] == JS_FILES[".gitignore"]
    assert "CONTRACT: Holiday wish list" in main["CONTRACT.md"]
    assert {"src/store.js", "src/api.js", "server.js", "public/index.html"} <= set(main)
    info = summary["repo_info"]
    assert info == h.meta()["repo_info"] == h.result.repo_info
    assert (info["url"], info["default_branch"], info["shallow"], info["package_manager"], info["file_count"]) == (
        REPO_URL, "main", True, "npm", 4)
    plan_prompt = h.scenario.plans[0]
    assert "Default branch: `main`" in plan_prompt and "src/legacy.js" in plan_prompt
    assert "<h2>Repository</h2>" in h.report_html() and "main (shallow clone, 4 files)" in h.report_html()
    notes = h.world.disk.text(f"jobs/{h.job_id}/result/PATCH_NOTES.md")
    assert "## PR description" in notes and "Base branch: `main`" in notes


def test_repo_on_master_pushes_everything_to_master(monkeypatch):
    """The whole story (README conflict repair, QA finding and repair) on a repo whose default branch is master."""
    h = E2EHarness(monkeypatch)
    up = seed_upstream(h.world, REPO_URL, JS_FILES, head="master")
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    repo = h.world.job_repo(h.job_id)
    assert "main" not in repo.refs, f"a 'main' branch appeared in a master repository: {sorted(repo.refs)}"
    [contract] = contract_commits(h)
    assert contract.parents == (up.tip,) and h.world.is_ancestor(contract.sha, repo.refs["master"])
    for branch in ELF_BRANCHES:
        assert h.world.is_ancestor(contract.sha, repo.refs[branch]), branch
    master = h.main_tree()
    assert master == h.main_tree("master") and master["src/legacy.js"] == JS_FILES["src/legacy.js"]
    assert "## API" in master["README.md"] and "## Web UI" in master["README.md"]  # the conflict repair
    assert "if (!text)" in master["src/api.js"]  # the QA repair was pushed to master too
    assert summary["merge_conflicts"] == ["elf-3"] and [q["status"] for q in summary["qa_rounds"]] == [
        "failed", "passed"]
    assert summary["repo_info"]["default_branch"] == "master" == h.meta()["repo_info"]["default_branch"]
    bundle = h.world.disk.text(f"jobs/{h.job_id}/export/repo.bundle")
    assert f"{repo.refs['master']} refs/heads/master" in bundle and "refs/heads/main" not in bundle
    assert "Default branch: `master`" in h.scenario.plans[0]
    assert "master (shallow clone, 4 files)" in h.report_html()
    assert "Base branch: `master`" in h.world.disk.text(f"jobs/{h.job_id}/result/PATCH_NOTES.md")
    assert santa(h).commands.count("git push -q origin master") >= 2  # the merges and the QA repair


def test_repo_on_master_with_create_spawn(monkeypatch):
    h = E2EHarness(monkeypatch, fork=False, qa_bug=False, conflict=False)
    up = seed_upstream(h.world, REPO_URL, JS_FILES, head="master")
    h.run(repo_url=REPO_URL)
    h.assert_clean_exit("done")
    assert h.result.spawn_mode == "create"
    repo = h.world.job_repo(h.job_id)
    assert "main" not in repo.refs and h.world.is_ancestor(up.tip, repo.refs["master"])
    for branch in ELF_BRANCHES:
        assert h.world.is_ancestor(up.tip, repo.refs[branch]), branch
    assert {"src/legacy.js", "src/store.js", "src/api.js"} <= set(h.main_tree())


def test_repo_without_package_json(monkeypatch):
    """A Python service on `trunk`: no package.json upstream, and the --repo plan validation does not insist."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, PY_FILES, head="trunk")
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    info = summary["repo_info"]
    assert info["default_branch"] == "trunk" and "python" in info["languages"] and info["file_count"] == 4
    assert "main" not in h.world.job_repo(h.job_id).refs
    trunk = h.main_tree()
    assert trunk["svc/app.py"] == PY_FILES["svc/app.py"] and trunk["pyproject.toml"] == PY_FILES["pyproject.toml"]
    assert "package.json" in trunk  # the elves added the Node app next to the Python code


class NoPackageOwner(WishListScenario):
    """The wish list, but nobody owns package.json: fine on a repo that already has one, rejected otherwise."""

    TASKS = tuple({**t, "owns": [p for p in t["owns"] if p != "package.json"]} for t in WishListScenario.TASKS)
    FILES_BY_TASK = {**WishListScenario.FILES_BY_TASK, "store": ("src/store.js", "tests/store.test.js")}


def test_repo_plan_need_not_assign_the_existing_package_json(monkeypatch):
    h = E2EHarness(monkeypatch, scenario=NoPackageOwner(qa_bug=False, conflict=False))
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main")
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    assert [a["problems"] for a in summary["plan_attempts"]] == [[]]  # require_package_json=False for --repo
    assert h.main_tree()["package.json"] == UPSTREAM_PKG  # the project's own manifest, used as it is


def test_fresh_repo_plan_must_assign_package_json(monkeypatch):
    """Control for the test above: without --repo the same plan is rejected twice and the job fails."""
    h = E2EHarness(monkeypatch, scenario=NoPackageOwner(qa_bug=False, conflict=False))
    h.run()
    summary = h.assert_clean_exit("failed")
    assert all(any("package.json" in p for p in a["problems"]) for a in summary["plan_attempts"])


def test_repo_that_refuses_a_shallow_clone_is_cloned_in_full(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main", reject_depth=True)
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    clones = [c for c in santa(h).commands if c.startswith("git clone -q --bare")]
    assert [("--depth" in c) for c in clones] == [True, False]
    assert summary["repo_info"]["shallow"] is False and "full clone" in h.report_html()


@pytest.mark.parametrize("bad", ["-uhttps://x", "--upload-pack=touch /tmp/pwn", "ext::sh -c id", "https://a b",
                                 "https://github.com/o/r.git\x07", "   "])
def test_repo_unsafe_url_is_rejected_before_any_sandbox(monkeypatch, bad):
    from elves.orchestrator import OrchestratorError

    h = E2EHarness(monkeypatch)
    with pytest.raises(OrchestratorError):
        h.run(repo_url=bad)
    assert_no_job_started(h)


def test_repo_clone_failure_fails_cleanly_and_names_the_repo(monkeypatch):
    url = "https://github.com/octo/does-not-exist.git"  # nothing seeded there: both clone attempts fail
    h = E2EHarness(monkeypatch)
    h.run(repo_url=url)
    summary = h.assert_clean_exit("failed")
    assert summary["error"].startswith("OrchestratorError: clone --repo failed (exit 128)")
    assert url in summary["error"] and url in h.console_text() and url in h.report_html()
    assert len([c for c in santa(h).commands if c.startswith("git clone -q --bare")]) == 2  # shallow, then full
    assert h.claude.calls == [], "Santa planned although there was no repository"


@pytest.mark.parametrize(("url", "why"), [
    (REPO_URL, ""),
    ("https://x-access-token:ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz0123456789@github.com/octo/private.git",
     "; a URL with credentials is cloned with its full history"),  # so the cap counts all of it
], ids=["public", "with-credentials"])
def test_repo_over_the_size_cap_fails_cleanly(monkeypatch, url, why):
    h = E2EHarness(monkeypatch)
    seed_upstream(h.world, url, JS_FILES, head="main", size_kb=600 * 1024)
    h.run(repo_url=url)
    summary = h.assert_clean_exit("failed")
    assert f"Repository exceeds the 500 MB limit (600 MB cloned{why})." in summary["error"]
    assert h.claude.calls == []


def test_repo_url_credentials_are_scrubbed_everywhere(monkeypatch):
    token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz0123456789"
    url = f"https://x-access-token:{token}@github.com/octo/private.git"
    redacted = "https://[REDACTED]@github.com/octo/private.git"
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, url, JS_FILES, head="main")
    h.run(repo_url=url)
    summary = h.assert_clean_exit("done")
    assert f"git --git-dir=/workshop/repo.git remote set-url origin '{redacted}'" in santa(h).commands
    assert h.world.job_repo(h.job_id).origin_url == redacted  # the shared repo.git/config keeps no token
    assert summary["repo_info"]["url"] == redacted
    assert [k for k, v in h.world.disk.store.items() if token.encode() in bytes(v)] == []
    assert token not in h.console_text()
    assert all(token not in s.prompt for s in h.claude.sessions) and all(token not in p for p in h.scenario.plans)


def test_repo_clone_failure_with_credentials_stays_redacted(monkeypatch):
    token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz0123456789"
    h = E2EHarness(monkeypatch)
    h.run(repo_url=f"https://bob:{token}@github.com/octo/gone.git")
    summary = h.assert_clean_exit("failed")
    assert summary["error"].startswith("OrchestratorError: clone --repo (a URL with credentials is cloned with its "
                                       "full history, within 300 s) failed (exit 128)")  # no shallow try
    assert "https://[REDACTED]@github.com/octo/gone.git" in summary["error"]
    assert token not in summary["error"] and token not in h.console_text()
    assert [k for k, v in h.world.disk.store.items() if token.encode() in bytes(v)] == []


def test_repo_info_survives_a_later_planning_failure(monkeypatch):
    h = E2EHarness(monkeypatch, plan_rejections=2)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="master")
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("failed")
    assert "could not produce a valid plan" in summary["error"]
    assert summary["repo_info"]["default_branch"] == "master" == h.meta()["repo_info"]["default_branch"]
    assert "<h2>Repository</h2>" in h.report_html()


# ------------------------------------------------------------------------------- --repo: which branch to build on
def test_repo_with_a_detached_head_builds_on_master(monkeypatch):
    """The upstream HEAD is detached at master~1, where no branch points. Santa lists the branches with a command
    a real shell accepts (an unquoted `--format=%(refname:short)` is a syntax error), picks master and checks it
    out: the elves build on master's tip and the result is pushed to master."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    up = seed_upstream(h.world, REPO_URL, JS_FILES, head="master", history=3, detached=True)
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    assert summary["repo_info"]["default_branch"] == "master" and summary["repo_info"]["file_count"] == 4
    [contract] = contract_commits(h)
    assert contract.parents == (up.tip,)  # master's tip, not the detached commit
    repo = h.world.job_repo(h.job_id)
    assert "main" not in repo.refs and h.world.is_ancestor(contract.sha, repo.refs["master"])
    assert "git checkout -q master" in santa(h).commands
    assert {"src/legacy.js", "src/store.js", "src/api.js"} <= set(h.main_tree())


def test_repo_whose_head_names_a_missing_branch_builds_on_the_existing_one(monkeypatch):
    """A server created with `git init --bare` (HEAD -> main) where only `trunk` was ever pushed: symbolic-ref
    still answers `main`. Santa must not start the job from that empty, unborn branch."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    up = seed_upstream(h.world, REPO_URL, JS_FILES, head="main", head_missing=True, branches={"trunk": None})
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    info = summary["repo_info"]
    assert (info["default_branch"], info["file_count"], info["package_manager"]) == ("trunk", 4, "npm")
    assert "Default branch: `trunk`" in h.scenario.plans[0] and "src/legacy.js" in h.scenario.plans[0]
    [contract] = contract_commits(h)
    assert contract.parents == (up.refs["trunk"],)  # on top of the upstream code, not a new root commit
    repo = h.world.job_repo(h.job_id)
    assert "main" not in repo.refs and h.world.is_ancestor(contract.sha, repo.refs["trunk"])
    assert {"src/legacy.js", "src/store.js", "src/api.js"} <= set(h.main_tree())


# ------------------------------------------------------------------------------------- --repo: CONTRACT.md
CONTRACT_COMMIT = "git add CONTRACT.md && git commit -q -m 'chore: add CONTRACT.md' && git push -q origin main"


def test_repo_whose_gitignore_covers_the_contract_still_commits_it(monkeypatch):
    """The upstream ignores `*.md` (except README.md): `git add CONTRACT.md` refuses an ignored path, so the --repo
    CONTRACT.md step must force it in."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, {**JS_FILES, ".gitignore": "node_modules/\n.env\n*.md\n!README.md\n"})
    h.run(repo_url=REPO_URL)
    h.assert_clean_exit("done")
    assert "CONTRACT: Holiday wish list" in h.main_tree()["CONTRACT.md"]
    assert CONTRACT_COMMIT.replace("git add ", "git add -f ") in santa(h).commands


def test_fresh_run_commits_the_contract_with_the_same_command_as_ever(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    h.run()
    h.assert_clean_exit("done")
    assert CONTRACT_COMMIT in santa(h).commands


# ----------------------------------------------------------------------------- --repo: a bundle `elves pull` can use
def bundle_text(h: E2EHarness) -> str:
    return h.world.disk.text(f"jobs/{h.job_id}/export/repo.bundle")


def lose_upstream_after_the_clone(h: E2EHarness, url: str) -> None:
    """The upstream becomes unreachable once Santa has cloned it (deleted, made private, network down)."""
    h.world.on("exec", lambda ev: h.world.upstreams.pop(url), when=lambda ev: "chore: add CONTRACT.md" in ev.command)


def test_repo_bundle_of_a_deep_history_can_be_cloned(monkeypatch):
    """More upstream commits than the `--depth 50` clone keeps: a bundle of that shallow history names parents it
    lacks, so `elves pull` (a git clone of the bundle) fails. Santa fetches the rest of the history from the
    original URL before bundling; the job's shared repo.git stays a fast shallow clone."""
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main", history=60)
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    assert summary["repo_info"]["shallow"] is True and h.world.job_repo(h.job_id).shallow
    assert summary["bundle_key"] and SHALLOW_BUNDLE_MARK not in bundle_text(h)
    assert len([c for c in santa(h).commands if "--unshallow" in c]) == 1
    assert "Could not fetch" not in h.console_text()


def test_a_private_repo_is_cloned_in_full_so_its_token_never_returns_to_a_sandbox(monkeypatch):
    """A URL with credentials is cloned in full: that clone, before any agent code runs, is the only time the token
    enters a sandbox. A shallow clone needed the token again to complete the history for the bundle, after the elves'
    install and test commands had run in Santa's sandbox (and, on the QA re-export, while their app still ran there):
    anything they left running could read it from that command's environment."""
    import fakes

    token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz0123456789"
    url = f"https://x-access-token:{token}@github.com/octo/private.git"
    sent: list[tuple[str, str, str]] = []  # (sandbox, how, command) for every exec and process given the token
    bundles: list[str] = []  # Santa's bundle exports: after the first QA round, then the final one
    for how in ("exec", "run"):
        real = getattr(fakes.ArchilSandbox, how)

        def spy(self, command, *args, _real=real, _how=how, **kwargs):
            env = kwargs.get("env") or {}
            if token in command or any(token in str(v) for v in env.values()):
                sent.append((self.agent, _how, command))
            if self.agent == "santa" and "git bundle create" in command:
                bundles.append(command)
            return _real(self, command, *args, **kwargs)

        monkeypatch.setattr(fakes.ArchilSandbox, how, spy)
    h = E2EHarness(monkeypatch)  # QA finds a bug and Santa repairs it: the QA re-export runs, the app still up
    seed_upstream(h.world, url, JS_FILES, head="main", history=60)  # only reachable with the credentials
    h.run(repo_url=url)
    summary = h.assert_clean_exit("done")

    assert len(bundles) == 2
    assert sent == [("santa", "exec", f"git clone -q --bare -- {shlex.quote(url)} /workshop/repo.git")]
    assert summary["repo_info"]["shallow"] is False and not h.world.job_repo(h.job_id).shallow
    assert summary["bundle_key"] and SHALLOW_BUNDLE_MARK not in bundle_text(h)  # complete: `elves pull` can clone it
    assert h.world.job_repo(h.job_id).origin_url == "https://[REDACTED]@github.com/octo/private.git"
    assert [k for k, v in h.world.disk.store.items() if token.encode() in bytes(v)] == []
    assert token not in h.console_text() and "Could not fetch" not in h.console_text()


def test_the_bundle_export_never_sends_a_url_with_credentials_into_santas_sandbox():
    """Even for a shallow clone of a URL with credentials (no run makes one any more): by the bundle export the elves'
    install and test commands have run in Santa's sandbox, so the history is not completed with the token; the bundle
    keeps the shallow history and the console says that `elves pull` cannot clone it."""
    from elves.orchestrator import _complete_repo_history

    token = "ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz0123456789"
    santa_box = SimpleNamespace(commands=[], exec=lambda command, **kwargs: santa_box.commands.append(command))
    run = SimpleNamespace(repo_url=f"https://x-access-token:{token}@github.com/octo/private.git", santa=santa_box)
    console = Console(file=io.StringIO(), width=300)
    _complete_repo_history(run, SimpleNamespace(repo_info={"shallow": True}), console, timeout=300)

    assert santa_box.commands == []
    out = console.file.getvalue()
    assert "carries credentials" in out and "`elves pull` cannot clone it" in out and token not in out


def test_repo_bundle_after_a_failed_run_can_be_cloned(monkeypatch):
    h = E2EHarness(monkeypatch, plan_rejections=2)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main", history=60)
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("failed")
    assert summary["bundle_key"] and SHALLOW_BUNDLE_MARK not in bundle_text(h)


def test_repo_bundle_warns_when_the_full_history_cannot_be_fetched(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main", history=60)
    lose_upstream_after_the_clone(h, REPO_URL)
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    console = flat(h.console_text())
    assert "Could not fetch the full --repo history for the git bundle" in console
    assert f"fatal: repository '{REPO_URL}' not found" in console and "`elves pull` cannot clone" in console
    assert summary["bundle_key"]  # still exported: the code is in it, and `git fetch` into a clone can use it


def test_repo_bundle_of_a_short_history_needs_no_fetch(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main", history=50)  # --depth 50 holds all of it
    lose_upstream_after_the_clone(h, REPO_URL)  # a fetch would fail and warn
    h.run(repo_url=REPO_URL)
    summary = h.assert_clean_exit("done")
    assert summary["bundle_key"] and SHALLOW_BUNDLE_MARK not in bundle_text(h)
    assert "Could not fetch" not in h.console_text()


def test_fresh_run_never_deepens_its_history(monkeypatch):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    h.run()
    h.assert_clean_exit("done")
    assert [c for c in santa(h).commands if "shallow" in c] == []


class AnsweringSandbox:
    """Answers each command with the first ``answers`` entry whose key it contains; anything else succeeds."""

    def __init__(self, answers: dict[str, tuple[int, str, str]]) -> None:
        self.answers, self.commands = answers, []

    def exec(self, command, **kwargs):
        self.commands.append(command)
        for needle, (code, out, err) in self.answers.items():
            if needle in command:
                return FakeResult(exit_code=code, stdout=out, stderr=err)
        return FakeResult(stdout="")


NOT_A_SYMREF = (128, "", "fatal: ref HEAD is not a symbolic ref\n")


def test_repo_branch_listing_failure_is_not_mistaken_for_no_branches():
    from elves.orchestrator import OrchestratorError, _clone_and_inspect_repo

    box = AnsweringSandbox({"symbolic-ref": NOT_A_SYMREF, "for-each-ref": (128, "", "fatal: bad object HEAD\n")})
    with pytest.raises(OrchestratorError, match=r"list --repo branches failed \(exit 128\): fatal: bad object"):
        _clone_and_inspect_repo(box, "/workshop/repo.git", REPO_URL)


def test_repo_checkout_failure_names_the_branch():
    from elves.orchestrator import OrchestratorError, _clone_and_inspect_repo

    box = AnsweringSandbox({
        "symbolic-ref": NOT_A_SYMREF,
        "for-each-ref": (0, "refs/heads/master\n", ""),
        "git checkout": (1, "", "error: pathspec 'master' did not match any file(s) known to git\n"),
    })
    with pytest.raises(OrchestratorError, match=r"check out --repo branch master failed \(exit 1\): error: pathspec"):
        _clone_and_inspect_repo(box, "/workshop/repo.git", REPO_URL)


# ============================================================================================ --issue (CLI)
def test_cli_issue_with_repo_end_to_end(monkeypatch, tmp_path):
    from elves.report import collect_report_data
    from elves.report_md import render_report_markdown

    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main")
    h.net.add_issue(ISSUE_URL, ISSUE_PAYLOAD, ISSUE_COMMENTS)
    out = run_cli(monkeypatch, h, tmp_path, "--issue", ISSUE_URL, "--repo", REPO_URL)
    assert out.exit_code == 0, out.output
    summary = h.assert_clean_exit("done")
    assert "Tip: pass --repo" not in out.output
    # Two unauthenticated GitHub API calls: the issue and its first comments.
    assert h.net.github_calls() == [API_URL, API_URL + "/comments?per_page=5"]
    assert all("authorization" not in {k.lower() for k in r.headers} for r in h.net.requests)
    # The sanitised issue is the task: in Santa's planning prompt and the elves' prompts, without control bytes.
    plan_prompt = h.scenario.plans[0]
    for needle in ("# Fix red wishes", f"Source issue: {ISSUE_URL}", "Labels: bug, help wanted", "### @octo",
                   "Same here, please return 400.", "Default branch: `main`"):
        assert needle in plan_prompt, needle
    prompts = [plan_prompt] + [s.prompt for s in h.claude.sessions]
    assert all("\x1b" not in p and "\x07" not in p for p in prompts)
    assert any("Fix red wishes" in s.prompt for s in h.claude.sessions if s.kind == "elf")
    expected = {"owner": "octo", "repo": "legacy", "number": 7, "url": ISSUE_URL, "repo_url": REPO_URL,
                "title": "Fix red wishes", "labels": ["bug", "help wanted"], "comments_count": 1,
                "truncated": False, "repo_matched": True}
    assert summary["source_issue"] == h.meta()["source_issue"] == expected
    assert summary["repo_info"]["default_branch"] == "main"
    html = h.report_html()
    assert "<h2>Source issue</h2>" in html and f'href="{ISSUE_URL}"' in html and "<h2>Repository</h2>" in html
    md = render_report_markdown(collect_report_data(h.world.disk, h.job_id))
    assert "## Source issue" in md and "## Repository" in md
    notes = h.world.disk.text(f"jobs/{h.job_id}/result/PATCH_NOTES.md")
    assert notes.startswith("# Patch Notes: Fix red wishes") and "## PR description" in notes


def test_cli_issue_without_repo_prints_the_tip_and_starts_fresh(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch, qa_bug=False, conflict=False)
    h.net.add_issue(ISSUE_URL, {**ISSUE_PAYLOAD, "comments": 0})
    out = run_cli(monkeypatch, h, tmp_path, "--issue", ISSUE_URL)
    assert out.exit_code == 0, out.output
    summary = h.assert_clean_exit("done")
    assert f"Tip: pass --repo {REPO_URL} to start from that repository." in flat(out.output)
    assert h.net.github_calls() == [API_URL]  # no comments to fetch
    assert "# Fix red wishes" in h.scenario.plans[0]
    assert summary["source_issue"]["repo_matched"] is False and summary["source_issue"]["number"] == 7
    assert summary["repo_info"] is None and h.main_tree()["README.md"].startswith("# # Fix red wishes")
    assert "--repo matched" in h.report_html()


@pytest.mark.parametrize("task_source", ["inline", "file"])
def test_cli_issue_with_another_task_source_is_rejected(monkeypatch, tmp_path, task_source):
    h = E2EHarness(monkeypatch)
    h.net.add_issue(ISSUE_URL, ISSUE_PAYLOAD, ISSUE_COMMENTS)
    task_file = tmp_path / "task.md"
    task_file.write_text("Build it\n", encoding="utf-8")
    extra = ["Build a wish list"] if task_source == "inline" else ["--task-file", str(task_file)]
    out = run_cli(monkeypatch, h, tmp_path, *extra, "--issue", ISSUE_URL)
    assert out.exit_code == 1, out.output
    assert "Pass exactly one task source" in flat(out.output) and "Traceback" not in out.output
    assert h.net.requests == []
    assert_no_job_started(h)


@pytest.mark.parametrize(
    "answer, needle",
    [
        (httpx.Response(404, json={"message": "Not Found"}), "GitHub issue not found or repository is private"),
        (httpx.Response(403, json={"message": "API rate limit exceeded"}, headers={"X-RateLimit-Reset": "1767225600"}),
         f"rate limit exceeded fetching {ISSUE_URL} (resets around 2026-01-01 00:00 UTC)"),
        (httpx.Response(429, json={}), "GitHub API rate limit exceeded"),
        (httpx.ReadTimeout("timed out"), "Could not reach GitHub API (ReadTimeout)"),
        (httpx.ConnectError("dns down"), "Could not reach GitHub API (ConnectError)"),
        (httpx.Response(200, content=b"<html>", headers={"Content-Type": "application/json"}),
         "GitHub API returned invalid JSON"),
        ({**ISSUE_PAYLOAD, "pull_request": {}}, "URL points to a pull request"),
        (httpx.Response(301, headers={"Location": "https://api.github.com/repositories/1/issues/7"}),
         "unexpected redirect HTTP 301"),
    ],
    ids=["404", "403-rate-limit", "429", "timeout", "connect-error", "invalid-json", "pull-request", "redirect"],
)
def test_cli_issue_fetch_failure_stops_before_any_sandbox(monkeypatch, tmp_path, answer, needle):
    h = E2EHarness(monkeypatch)
    seed_upstream(h.world, REPO_URL, JS_FILES, head="main")
    h.net.routes[API_URL] = answer
    out = run_cli(monkeypatch, h, tmp_path, "--issue", ISSUE_URL, "--repo", REPO_URL)
    assert out.exit_code == 1, out.output
    assert needle in flat(out.output) and "Traceback" not in out.output
    assert h.net.github_calls() == [API_URL]  # one call, and a redirect is not followed
    assert_no_job_started(h)
    assert h.claude.calls == []


@pytest.mark.parametrize("bad", ["https://github.com/octo/legacy/pull/7", "http://github.com/octo/legacy/issues/7",
                                 "https://gitlab.com/octo/legacy/issues/7", "https://tok@github.com/o/r/issues/1"])
def test_cli_bad_issue_url_never_reaches_the_network(monkeypatch, tmp_path, bad):
    h = E2EHarness(monkeypatch)
    out = run_cli(monkeypatch, h, tmp_path, "--issue", bad)
    assert out.exit_code == 1, out.output
    assert h.net.requests == [] and "Traceback" not in out.output
    assert_no_job_started(h)


def test_cli_issue_metadata_survives_a_clone_failure(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch)
    h.net.add_issue(ISSUE_URL, ISSUE_PAYLOAD, ISSUE_COMMENTS)
    out = run_cli(monkeypatch, h, tmp_path, "--issue", ISSUE_URL, "--repo", REPO_URL)  # REPO_URL is not seeded
    assert out.exit_code == 1, out.output
    summary = h.assert_clean_exit("failed")
    assert "clone --repo failed" in summary["error"] and REPO_URL in summary["error"]
    assert summary["source_issue"]["number"] == 7 == h.meta()["source_issue"]["number"]
    assert "<h2>Source issue</h2>" in h.report_html()


def test_cli_unsafe_repo_is_rejected_before_any_sandbox(monkeypatch, tmp_path):
    h = E2EHarness(monkeypatch)
    out = run_cli(monkeypatch, h, tmp_path, "Build a wish list", "--repo=--upload-pack=touch /tmp/pwn")
    assert out.exit_code == 1, out.output
    assert "Traceback" not in out.output and "--repo" in out.output
    assert_no_job_started(h)


# ============================================================================================ real git and sh
# The product's --repo functions through `sh -c` with real git on local upstreams in tmp_path (what an Archil
# sandbox does with them): no network, no Archil. They pin down what the fakes above model.
SH, GIT = shutil.which("sh"), shutil.which("git")
needs_git = pytest.mark.skipif(not (SH and GIT), reason="needs sh and git")


def _git_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", HOME=str(home), GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="santa", GIT_AUTHOR_EMAIL="santa@elves.local",
               GIT_COMMITTER_NAME="santa", GIT_COMMITTER_EMAIL="santa@elves.local")
    return env


class LocalShellSandbox:
    """``exec`` is ``sh -c`` on this machine. A relative ``cwd`` resolves against ``base``: the product interpolates
    ``WORK`` unquoted, so its stand-in is the space-free relative path ``work`` (tmp_path may contain spaces)."""

    def __init__(self, base: Path) -> None:
        self.base, self.home = base, base / "home"
        self.home.mkdir()
        self.commands: list[tuple[str, int, str]] = []  # (command, exit code, end of stderr)

    def exec(self, command, *, cwd=None, env=None, timeout_seconds=None, **_):
        done = subprocess.run([SH, "-c", command], cwd=self.base / cwd if cwd else self.base,
                              env={**_git_env(self.home), **(env or {})}, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_seconds or 120)
        self.commands.append((command, done.returncode, done.stderr[-300:]))
        return FakeResult(exit_code=done.returncode, status="completed", stdout=done.stdout, stderr=done.stderr)


def posix(path: Path) -> str:
    return str(path).replace("\\", "/")


@pytest.fixture
def real(tmp_path, monkeypatch):
    from elves import orchestrator

    mount = tmp_path / "workshop"  # stands in for the /workshop mount
    mount.mkdir()
    monkeypatch.setattr(orchestrator, "WORK", "work")
    monkeypatch.setattr(orchestrator, "MOUNT", posix(mount))
    box = LocalShellSandbox(tmp_path)
    return SimpleNamespace(sb=box, tmp=tmp_path, home=box.home, work=tmp_path / "work", mount=mount,
                           repo=posix(mount / "repo.git"))


def git(real, *args: str, cwd: Path | None = None) -> str:
    done = subprocess.run([GIT, *args], cwd=cwd or real.tmp, env=_git_env(real.home), capture_output=True,
                          text=True, encoding="utf-8", check=True)
    return done.stdout


def make_upstream(real, *, branch: str = "main", commits: int = 1, files: dict[str, str] | None = None,
                  head: str | None = None) -> str:
    """A bare upstream with ``commits`` linear commits on ``branch`` (one `git fast-import`) and HEAD naming
    ``head`` (default: ``branch``); returns its ``file://`` URL."""
    bare = real.tmp / "upstream.git"
    git(real, "init", "-q", "--bare", "-b", head or branch, str(bare))
    files = files if files is not None else {"package.json": UPSTREAM_PKG, "README.md": "# legacy\n"}
    stream = []
    for n in range(1, commits + 1):
        message = f"upstream commit {n}"
        stream.append(f"commit refs/heads/{branch}\nmark :{n}\n"
                      f"committer Upstream Dev <dev@example.com> {1700000000 + n} +0000\n"
                      f"data {len(message)}\n{message}\n" + (f"from :{n - 1}\n" if n > 1 else ""))
        for path, text in ({**files, "history.txt": "1\n"} if n == 1 else {"history.txt": f"{n}\n"}).items():
            stream.append(f"M 100644 inline {path}\ndata {len(text.encode())}\n{text}\n")
    subprocess.run([GIT, "fast-import", "--quiet"], input="".join(stream).encode(), cwd=bare,
                   env=_git_env(real.home), check=True, capture_output=True)
    return "file://" + posix(bare)


@needs_git
def test_real_git_detached_upstream_head_falls_back_to_master(real):
    from elves.orchestrator import _clone_and_inspect_repo

    url = make_upstream(real, branch="master", commits=3)
    upstream = url.removeprefix("file://")
    git(real, "--git-dir", upstream, "update-ref", "--no-deref", "HEAD", "master~1")
    tip = git(real, "--git-dir", upstream, "rev-parse", "master").strip()
    main_branch, _tree, info = _clone_and_inspect_repo(real.sb, real.repo, url)
    assert (main_branch, info["default_branch"], info["file_count"]) == ("master", "master", 3), real.sb.commands
    assert [c for c in real.sb.commands if c[1] == 2] == [], "a shell syntax error"
    assert git(real, "symbolic-ref", "--short", "HEAD", cwd=real.work).strip() == "master"
    assert git(real, "rev-parse", "HEAD", cwd=real.work).strip() == tip  # the branch tip, not the detached commit


@needs_git
def test_real_git_head_naming_a_missing_branch_falls_back_to_an_existing_one(real):
    from elves.orchestrator import _clone_and_inspect_repo

    url = make_upstream(real, branch="trunk", commits=2, head="main")  # HEAD -> refs/heads/main, never created
    main_branch, tree, info = _clone_and_inspect_repo(real.sb, real.repo, url)
    assert (main_branch, info["file_count"], "package.json" in tree) == ("trunk", 3, True), real.sb.commands
    assert git(real, "symbolic-ref", "--short", "HEAD", cwd=real.work).strip() == "trunk"
    assert git(real, "ls-files", cwd=real.work).split() == ["README.md", "history.txt", "package.json"]


@needs_git
def test_real_git_adds_an_ignored_contract_only_with_force(real):
    """What the fake git models for the CONTRACT.md step of a --repo run whose .gitignore covers CONTRACT.md."""
    from elves.orchestrator import _clone_and_inspect_repo

    url = make_upstream(real, files={".gitignore": "*.md\n!README.md\n", "README.md": "# legacy\n"})
    _clone_and_inspect_repo(real.sb, real.repo, url)
    (real.work / "CONTRACT.md").write_text("# CONTRACT\n", encoding="utf-8")
    refused = real.sb.exec("git add CONTRACT.md", cwd="work")
    assert refused.exit_code == 1, refused.stderr
    assert "The following paths are ignored by one of your .gitignore files:\nCONTRACT.md\n" in refused.stderr
    assert real.sb.exec("git add -f CONTRACT.md && git commit -q -m 'chore: add CONTRACT.md'", cwd="work").exit_code == 0


def santa_flow(real, branch: str) -> None:
    """What run_job does in /work after the clone: CONTRACT.md, an elf branch, its merge and the pushes."""
    (real.work / "CONTRACT.md").write_text("# CONTRACT\n", encoding="utf-8")
    for args in (("add", "CONTRACT.md"), ("commit", "-q", "-m", "chore: add CONTRACT.md"),
                 ("push", "-q", "origin", branch), ("checkout", "-q", "-b", "elf-1/store")):
        git(real, *args, cwd=real.work)
    (real.work / "store.js").write_text("module.exports = {};\n", encoding="utf-8")
    for args in (("add", "-A"), ("commit", "-q", "-m", "feat: store"), ("push", "-q", "origin", "elf-1/store"),
                 ("checkout", "-q", branch), ("fetch", "-q", "--prune", "origin"),
                 ("merge", "--no-ff", "-q", "-m", "Merge elf-1/store (store)", "origin/elf-1/store"),
                 ("push", "-q", "origin", branch)):
        git(real, *args, cwd=real.work)


@needs_git
def test_real_git_bundle_of_a_deep_repo_can_be_pulled(real):
    """`elves pull` and the receipts clone the bundle: with more than 50 upstream commits that only works if the
    bundle holds the full history (a bundle of a shallow clone fails: "remote did not send all necessary objects")."""
    import io

    from rich.console import Console

    from elves.models import RunResult
    from elves.orchestrator import _clone_and_inspect_repo, _export_bundle
    from elves.pull import bundle_key, pull_job
    from elves.receipts import inspect_bundle_facts

    url = make_upstream(real, branch="master", commits=60)
    main_branch, _tree, info = _clone_and_inspect_repo(real.sb, real.repo, url)
    assert info["shallow"] is True and git(real, "rev-parse", "--is-shallow-repository", cwd=real.work) == "true\n"
    santa_flow(real, main_branch)
    job_id = "20261214-0900Z-deep-repo"
    console = io.StringIO()
    run = SimpleNamespace(santa=real.sb, job_id=job_id, console=Console(file=console), repo_url=url)
    result = RunResult(job_id=job_id, status="running", repo_info=info)
    _export_bundle(run, result)
    assert result.bundle_key == bundle_key(job_id) and console.getvalue() == ""
    disk = MemDisk()
    disk.put_object(bundle_key(job_id), (real.mount / "export" / "repo.bundle").read_bytes(), "application/octet-stream")
    try:
        pulled = pull_job(disk, job_id, dest=real.tmp / "pulled")
    except RuntimeError as exc:
        pytest.fail(f"elves pull could not clone the bundle: {str(exc).splitlines()[-1]}")
    assert pulled.commits == 63 and (real.tmp / "pulled" / "store.js").exists()  # 60 upstream + CONTRACT, elf, merge
    assert inspect_bundle_facts(disk, job_id).available is True
    assert git(real, "--git-dir", real.repo, "rev-parse", "--is-shallow-repository") == "true\n"  # still fast
