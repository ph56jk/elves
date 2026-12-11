"""Offline tests for ``elves run --issue <GitHub issue URL>`` and report metadata rendering."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

import elves.cli as cli
import elves.preflight as preflight
from elves.cli import app
from elves.config import Settings
from elves.issue_loader import (
    MAX_COMMENTS,
    MAX_ISSUE_TASK_CHARS,
    GitHubIssue,
    IssueLoadError,
    fetch_github_issue,
    format_issue_as_task,
    is_canonical_github_issue_url,
    parse_github_issue_url,
    repo_matches_issue,
    sanitize_issue_text,
)
from elves.models import JobMetadata, RunResult
from elves.report import ReportData, render_report_html
from elves.report_md import render_report_markdown

runner = CliRunner()


@dataclass
class _FakeResponse:
    status_code: int
    payload: Any = None
    headers: dict[str, str] | None = None

    def json(self) -> Any:
        if isinstance(self.payload, ValueError):
            raise self.payload
        return self.payload


# ----------------------------------------------------------------------------- URL parsing & sanitization


def test_parse_github_issue_url_accepts_canonical_urls_with_trailing_slash_or_fragment() -> None:
    assert parse_github_issue_url("https://github.com/archildata/elves/issues/42") == ("archildata", "elves", 42)
    assert parse_github_issue_url("https://github.com/org/my.repo_1/issues/7/#issuecomment-1") == (
        "org",
        "my.repo_1",
        7,
    )


@pytest.mark.parametrize(
    ("bad", "needle"),
    [
        ("", "must not be empty"),
        ("http://github.com/org/repo/issues/1", "https://github.com"),
        ("https://user:pass@github.com/org/repo/issues/1", "credentials"),
        ("https://gitlab.com/org/repo/issues/1", "github.com URLs only"),
        ("https://github.com/org/repo/pull/12", "pull request"),
        ("https://github.com/org/repo/issues/abc", "issue number"),
        ("https://github.com/org/repo/issues/0", "issue number"),
        ("https://github.com/org/repo/issues/1\x1b[31m", "control"),
    ],
)
def test_parse_github_issue_url_rejects_invalid_and_unsafe_urls(bad: str, needle: str) -> None:
    with pytest.raises(IssueLoadError, match=needle):
        parse_github_issue_url(bad)


def test_sanitize_issue_text_strips_ansi_and_control_chars_and_truncates() -> None:
    raw = "\x1b[2J\x1b]52;c;abc\x07Hello\r\n\x00World\x7f"
    cleaned, truncated = sanitize_issue_text(raw, max_chars=200)
    assert cleaned == "Hello\nWorld"
    assert truncated is False

    long_raw = "a" * 80
    clipped, was_trunc = sanitize_issue_text(long_raw, max_chars=30)
    assert was_trunc is True
    assert len(clipped) <= 30
    assert clipped.endswith("[truncated]")


# ----------------------------------------------------------------------------- GitHub REST fetching (faked)


def test_fetch_github_issue_sends_no_token_and_loads_labels_and_comments() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_get(url: str, *, headers: dict[str, str], timeout: float, follow_redirects: bool) -> _FakeResponse:
        assert follow_redirects is False
        assert "Authorization" not in headers
        calls.append((url, headers))
        if url.endswith("/issues/9"):
            return _FakeResponse(
                200,
                {
                    "title": "\x1b[31mFix health endpoint",
                    "body": "Add `/api/health`\x1b]8;;evil\x07.",
                    "labels": [{"name": "bug"}, {"name": "good\x07first"}],
                    "comments": 6,
                },
            )
        return _FakeResponse(
            200,
            [{"user": {"login": f"u{i}"}, "body": f"Comment {i}\x1b[2J"} for i in range(MAX_COMMENTS + 3)],
        )

    issue = fetch_github_issue("https://github.com/org/proj/issues/9", http_get=fake_get)
    assert issue.title == "Fix health endpoint"
    assert issue.body == "Add `/api/health`."
    assert issue.labels == ["bug", "goodfirst"]
    assert len(issue.comments) == MAX_COMMENTS
    assert issue.comments[0] == ("u0", "Comment 0")
    assert len(calls) == 2

    task = format_issue_as_task(issue)
    assert len(task) <= MAX_ISSUE_TASK_CHARS
    assert "Source issue: https://github.com/org/proj/issues/9" in task
    assert "untrusted requirements" in task


def test_fetch_github_issue_handles_404_rate_limit_pr_and_network_errors() -> None:
    with pytest.raises(IssueLoadError, match="not found or repository is private"):
        fetch_github_issue("https://github.com/org/priv/issues/1", http_get=lambda *a, **k: _FakeResponse(404))

    with pytest.raises(IssueLoadError, match="rate limit exceeded.*2026"):
        fetch_github_issue(
            "https://github.com/org/pub/issues/1",
            http_get=lambda *a, **k: _FakeResponse(403, headers={"X-RateLimit-Reset": "1797000000"}),
        )

    with pytest.raises(IssueLoadError, match="pull request, not an issue"):
        fetch_github_issue(
            "https://github.com/org/pub/issues/1",
            http_get=lambda *a, **k: _FakeResponse(200, {"title": "PR", "pull_request": {}}),
        )

    def net_err(*_a: Any, **_k: Any) -> Any:
        raise httpx.ConnectError("dns down")

    with pytest.raises(IssueLoadError, match="Could not reach GitHub API"):
        fetch_github_issue("https://github.com/org/pub/issues/1", http_get=net_err)


def test_repo_matches_issue_supports_https_ssh_and_detects_forks() -> None:
    issue = GitHubIssue("ArchilData", "Elves", 5, "https://github.com/ArchilData/Elves/issues/5", "https://github.com/ArchilData/Elves.git", "t", "b")
    assert repo_matches_issue("https://github.com/archildata/elves.git", issue) is True
    assert repo_matches_issue("git@github.com:archildata/elves.git", issue) is True
    assert repo_matches_issue("https://github.com/someone-fork/elves.git", issue) is False


# ----------------------------------------------------------------------------- CLI integration


def test_cli_run_with_issue_mutual_exclusion_tip_and_repo_forwarding(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    captured: dict[str, Any] = {}
    env_file = tmp_path / ".env"
    env_file.write_text("ARCHIL_API_KEY=key-test\nELVES_DISK_ID=disk-test\n", encoding="utf-8")

    issue = GitHubIssue(
        owner="org",
        repo="srv",
        number=12,
        url="https://github.com/org/srv/issues/12",
        repo_url="https://github.com/org/srv.git",
        title="Expose metrics",
        body="Return metrics JSON",
        labels=["enhancement"],
        comments=[],
    )
    monkeypatch.setattr(cli, "load_settings", lambda *a: Settings(archil_api_key="key-test", elves_disk_id="disk-test"))
    monkeypatch.setattr(preflight, "check_run", lambda *a, **k: None)
    monkeypatch.setattr("elves.issue_loader.fetch_github_issue", lambda url: issue)

    def fake_run_job(settings, task_text, **kwargs):
        captured["task"] = task_text
        captured["kwargs"] = kwargs
        return RunResult(job_id="job-iss", status="done", source_issue=kwargs.get("source_issue"))

    monkeypatch.setattr("elves.orchestrator.run_job", fake_run_job)

    bad = runner.invoke(app, ["run", "inline", "--issue", issue.url])
    assert bad.exit_code == 1 and "cannot be combined" in bad.output

    ok_no_repo = runner.invoke(app, ["run", "--issue", issue.url, "--mock", "--env-file", str(env_file)])
    assert ok_no_repo.exit_code == 0, ok_no_repo.output
    assert "Tip: pass --repo https://github.com/org/srv.git" in ok_no_repo.output
    assert captured["kwargs"]["source_issue"]["repo_matched"] is False
    assert "Expose metrics" in captured["task"]

    ok_with_repo = runner.invoke(
        app,
        ["run", "--issue", issue.url, "--repo", "https://github.com/org/srv.git", "--mock", "--env-file", str(env_file)],
    )
    assert ok_with_repo.exit_code == 0, ok_with_repo.output
    assert "Tip: pass --repo" not in ok_with_repo.output
    assert captured["kwargs"]["source_issue"]["repo_matched"] is True


# ----------------------------------------------------------------------------- Report rendering


def test_reports_render_canonical_issue_link_and_block_non_github_urls() -> None:
    issue_meta = {
        "owner": "org",
        "repo": "srv",
        "number": 12,
        "url": "https://github.com/org/srv/issues/12",
        "title": "Fix bug <script>",
        "labels": ["bug"],
        "repo_matched": True,
    }
    data = ReportData(
        job_id="j1",
        task="Fix",
        meta=JobMetadata(job_id="j1", task="Fix", created_at="2026-12-10T10:00:00Z", source_issue=issue_meta),
        summary={"status": "done", "source_issue": issue_meta},
    )
    html_out = render_report_html(data)
    assert "<h2>Source issue</h2>" in html_out
    assert '<a href="https://github.com/org/srv/issues/12"' in html_out
    assert "<script>" not in html_out

    md_out = render_report_markdown(data)
    assert "## Source issue" in md_out
    assert "[https://github.com/org/srv/issues/12](https://github.com/org/srv/issues/12)" in md_out

    evil_data = ReportData(
        job_id="j2",
        task="Fix",
        summary={"status": "done", "source_issue": {"url": "javascript:alert(1)", "title": "xss", "number": 1}},
    )
    evil_html = render_report_html(evil_data)
    assert 'href="javascript:' not in evil_html
    assert "<code>javascript:alert(1)</code>" in evil_html


def test_issue_url_validators_reject_unicode_digits_leading_zero_and_bad_names() -> None:
    assert is_canonical_github_issue_url("https://github.com/archildata/elves/issues/42") is True
    for bad in (
        "https://github.com/-bad/repo/issues/1",
        "https://github.com/org/../issues/1",
        "https://github.com/org/./issues/1",
        "https://github.com/org/repo/issues/007",
        "https://github.com/org/repo/issues/1?x=1",
        "https://github.com/org/repo/issues/1#frag",
        "https://github.com/org/repo/issues/1/",
        "https://github.com/org/repo/issues/\u0661",
    ):
        assert is_canonical_github_issue_url(bad) is False

    for bad_parse in (
        "https://github.com/org/repo/issues/\u00b2",
        "https://github.com/org/repo/issues/\u0661",
        "https://github.com/org/repo/issues/007",
    ):
        with pytest.raises(IssueLoadError, match="issue number"):
            parse_github_issue_url(bad_parse)


def test_fetch_github_issue_ignores_malformed_comment_json() -> None:
    calls = 0

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        nonlocal calls
        calls += 1
        if url.endswith("/comments?per_page=" + str(MAX_COMMENTS)):
            return _FakeResponse(status_code=200, payload=ValueError("invalid json"))
        return _FakeResponse(
            status_code=200,
            payload={"title": "Main issue", "body": "Body text", "labels": [], "comments": 2},
        )

    loaded = fetch_github_issue("https://github.com/org/srv/issues/9", http_get=fake_get)
    assert calls == 2
    assert loaded.title == "Main issue"
    assert loaded.comments == []
