"""Offline tests for --repo validation, inspection, shallow clone/size limits, and report rendering."""

from __future__ import annotations

import json
from typing import Any

import pytest

import elves.orchestrator as orchestrator
import elves.preflight as preflight
from elves.brain_runner import BrainRunResult
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.models import JobMetadata, RunResult
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.repo_inspect import _normalize_repo_path, detect_repo_profile, format_repo_context, validate_repo_url
from fakes import FakeResult, MemDisk, ScriptedClient, ScriptedSandbox


def _clean_settings() -> Settings:
    return Settings(archil_api_key="key-test", archil_region="aws-us-east-1", elves_disk_id="disk-test")


def _wire_offline_brains(monkeypatch: pytest.MonkeyPatch, plan_calls: list[dict[str, Any]] | None = None) -> None:
    monkeypatch.setattr(preflight, "claude_notices", lambda: [])
    monkeypatch.setattr(orchestrator, "claude_notices", lambda: [])
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")

    def fake_plan(task: str, repo_tree: str, elves_count: int | str, model: str, **kw: Any):
        if plan_calls is not None:
            plan_calls.append({"repo_tree": repo_tree, **kw})
        return build_mock_plan(task, 2)

    monkeypatch.setattr(orchestrator, "plan_with_santa", fake_plan)
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=2) for s in specs
        },
    )


def _client_with_sandbox(sandbox_cls: type[ScriptedSandbox], state: dict[str, Any]) -> ScriptedClient:
    client = ScriptedClient(state)

    class _Boxes:
        def create(self, **kwargs: Any) -> ScriptedSandbox:
            box = sandbox_cls(state, **kwargs)
            box.kwargs = kwargs
            client.created.append(box)
            return box

    client.sandboxes = _Boxes()
    return client


# ----------------------------------------------------------------------------- validate_repo_url


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "--upload-pack=evil",
        "-c foo=bar https://x",
        "https://a\nb",
        "https://a\x00b",
        "https://github.com/org/repo.git --config",
        "https://github.com/org/repo\t.git",
        "ext::sh -c id",
        "EXT::echo pwned",
        "not-a-url",
        "ftp://example.com/org/repo.git",
        "file:///etc/passwd",
        "https://github.com/",
        "https://",
    ],
)
def test_validate_repo_url_rejects_empty_options_and_control_chars(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_repo_url(bad)


def test_validate_repo_url_strips_valid_urls() -> None:
    assert validate_repo_url("  https://github.com/org/repo.git  ") == "https://github.com/org/repo.git"
    assert validate_repo_url("git@github.com:org/repo.git") == "git@github.com:org/repo.git"
    assert validate_repo_url("ssh://git@github.com/org/repo.git") == "ssh://git@github.com/org/repo.git"


# ----------------------------------------------------------------------------- detect_repo_profile


def test_detect_repo_profile_identifies_pnpm_monorepo_with_workspaces() -> None:
    files = [
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "package.json",
        "tsconfig.json",
        "apps/web/package.json",
        "apps/web/src/index.ts",
        "packages/core/package.json",
        "packages/core/test/core.test.ts",
    ]
    pkg = json.dumps(
        {
            "name": "mono",
            "workspaces": ["apps/*", "packages/*"],
            "scripts": {"test": "vitest run", "dev": "vite"},
        }
    )
    profile = detect_repo_profile(
        files,
        manifests={"package.json": pkg, "pnpm-workspace.yaml": "packages:\n  - apps/*\n"},
        url="https://user:ghp_secret@github.com/org/mono.git",
        default_branch="main",
        shallow=True,
        size_kb=2048,
    )
    assert profile.package_manager == "pnpm"
    assert "typescript" in profile.languages and "node" in profile.languages
    assert profile.monorepo is True
    assert profile.workspaces == ["apps/*", "packages/*"]
    assert profile.install_cmd == "pnpm install"
    assert profile.test_cmd == "pnpm test"
    assert profile.start_cmd == "pnpm dev"
    assert profile.has_tests is True
    assert "ghp_secret" not in profile.url
    assert "[REDACTED]@github.com/org/mono.git" in profile.url


def test_detect_repo_profile_handles_missing_tests_and_bad_package_json() -> None:
    files = ["package.json", "package-lock.json", "index.js"]
    profile = detect_repo_profile(files, manifests={"package.json": "{not json"})
    assert profile.package_manager == "npm"
    assert profile.has_tests is False
    assert any("could not be parsed" in note for note in profile.notes)
    assert any("No existing tests" in note for note in profile.notes)

    placeholder_pkg = json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})
    profile2 = detect_repo_profile(files, manifests={"package.json": placeholder_pkg})
    assert profile2.has_tests is False


@pytest.mark.parametrize(
    ("files", "manifests", "lang", "pm", "install_cmd", "test_cmd"),
    [
        (["uv.lock", "pyproject.toml", "app/main.py", "tests/test_app.py"], {"pyproject.toml": "[tool.pytest]"}, "python", "uv", "uv sync", "uv run pytest -q"),
        (["requirements.txt", "main.py"], {}, "python", "pip", "pip install -r requirements.txt", "pytest -q"),
        (["go.mod", "main.go", "main_test.go"], {}, "go", "go", "go mod download", "go test ./..."),
        (["Cargo.toml", "src/main.rs"], {}, "rust", "cargo", "cargo fetch", "cargo test"),
    ],
)
def test_detect_repo_profile_handles_python_go_and_rust(
    files: list[str],
    manifests: dict[str, str],
    lang: str,
    pm: str,
    install_cmd: str,
    test_cmd: str,
) -> None:
    profile = detect_repo_profile(files, manifests=manifests)
    assert lang in profile.languages
    assert profile.package_manager == pm
    assert profile.install_cmd == install_cmd
    assert profile.test_cmd == test_cmd


def test_format_repo_context_includes_summary_and_file_tree() -> None:
    profile = detect_repo_profile(["pyproject.toml", "src/app.py"], default_branch="develop", shallow=False)
    context = format_repo_context(profile, "pyproject.toml\nsrc/app.py")
    assert "Default branch: `develop` (full clone" in context
    assert "src/app.py" in context


# ----------------------------------------------------------------------------- Orchestrator --repo wiring


def test_orchestrator_rejects_oversized_repo_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire_offline_brains(monkeypatch)
    state: dict[str, Any] = {}

    class BigRepoSandbox(ScriptedSandbox):
        def exec(self, command: str, **kwargs: Any) -> FakeResult:
            if command.startswith("du -sk "):
                self.commands.append(command)
                return FakeResult(stdout=f"{600 * 1024}\t/workshop/repo.git\n")
            return super().exec(command, **kwargs)

    client = _client_with_sandbox(BigRepoSandbox, state)
    disk = MemDisk()
    res = orchestrator.run_job(
        _clean_settings(),
        "inspect",
        elves=2,
        repo_url="https://github.com/org/huge.git",
        mock=False,
        keep_alive_minutes=0,
        client=client,
        disk=disk,
        verify_url=False,
    )
    assert res.status == "failed"
    assert res.error is not None and "500 MB" in res.error
    assert client.created and client.created[0].deleted is True


def test_orchestrator_shallow_fallback_non_main_branch_and_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_plan_calls: list[dict[str, Any]] = []
    _wire_offline_brains(monkeypatch, plan_calls=captured_plan_calls)
    state: dict[str, Any] = {}

    class InspectSandbox(ScriptedSandbox):
        def exec(self, command: str, **kwargs: Any) -> FakeResult:
            if "--depth 50" in command:
                self.commands.append(command)
                return FakeResult(exit_code=128, stderr="dumb http does not support shallow capabilities")
            if command.startswith("du -sk "):
                self.commands.append(command)
                return FakeResult(stdout="512\t/workshop/repo.git\n")
            if "symbolic-ref --short HEAD" in command:
                self.commands.append(command)
                return FakeResult(exit_code=1, stderr="not a symbolic ref")
            if "for-each-ref" in command:
                self.commands.append(command)
                return FakeResult(stdout="master\nfeature/x\n")
            if command == "git ls-files":
                self.commands.append(command)
                return FakeResult(stdout="pyproject.toml\nuv.lock\nsrc/app.py\ntests/test_app.py\n")
            if 'python3 -c "$ELVES_SCRIPT"' in command and "ELVES_MANIFESTS" in (kwargs.get("env") or {}):
                self.commands.append(command)
                return FakeResult(stdout=json.dumps({"pyproject.toml": "[tool.pytest.ini_options]\n"}))
            return super().exec(command, **kwargs)

    client = _client_with_sandbox(InspectSandbox, state)
    disk = MemDisk()
    result = orchestrator.run_job(
        _clean_settings(),
        "Add endpoint",
        elves=2,
        repo_url="https://github.com/org/python-app.git",
        mock=False,
        keep_alive_minutes=0,
        client=client,
        disk=disk,
        verify_url=False,
    )
    assert result.status == "done", result.error
    assert result.repo_info is not None
    assert result.repo_info["default_branch"] == "master"
    assert result.repo_info["shallow"] is False
    assert result.repo_info["package_manager"] == "uv"
    assert result.repo_info["has_tests"] is True
    assert any("git clone -q --bare -- " in c for c in client.created[0].commands)
    assert captured_plan_calls[-1]["require_package_json"] is False
    assert "Default branch: `master`" in captured_plan_calls[-1]["repo_tree"]


# ----------------------------------------------------------------------------- HTML / Markdown reporting


def test_reports_render_escaped_repo_metadata_without_links() -> None:
    repo_info = {
        "url": "https://github.com/org/app.git?<script>",
        "default_branch": "master",
        "shallow": True,
        "file_count": 42,
        "languages": ["node"],
        "package_manager": "npm",
        "monorepo": False,
        "install_cmd": "npm install",
        "test_cmd": "npm test",
        "start_cmd": "npm start",
        "has_tests": True,
        "notes": [],
    }
    meta = JobMetadata(job_id="j1", task="work", created_at="2026-12-10T10:00:00Z", repo_info=repo_info)
    data = ReportData(
        job_id="j1",
        task="work",
        meta=meta,
        summary=RunResult(job_id="j1", status="done", repo_info=repo_info).model_dump(),
    )
    html_out = render_report_html(data)
    assert "<h2>Repository</h2>" in html_out
    assert "master (shallow clone, 42 files)" in html_out
    assert "<script>" not in html_out
    assert "https://github.com/org/app.git" in html_out
    assert 'href="https://github.com/org/app.git' not in html_out

    md_out = render_report_markdown(data)
    assert "## Repository" in md_out
    assert "master (shallow clone, 42 files)" in md_out


def test_detect_repo_profile_and_context_preserve_dotfiles() -> None:
    assert _normalize_repo_path("./.github/workflows/ci.yml") == ".github/workflows/ci.yml"
    assert _normalize_repo_path(".env.example") == ".env.example"
    assert _normalize_repo_path("/src/app.py") == "src/app.py"
    profile = detect_repo_profile(
        ["./.github/workflows/ci.yml", ".env.example", "./tests/test_app.py", "pyproject.toml"],
        manifests={"pyproject.toml": "[tool.pytest.ini_options]\n"},
        url="https://github.com/org/dotfiles-app.git",
    )
    assert profile.file_count == 4
    assert profile.has_tests is True
    rendered = format_repo_context(profile, "\n".join(["./.github/workflows/ci.yml", ".env.example"]))
    assert "./.github/workflows/ci.yml" in rendered and ".env.example" in rendered
