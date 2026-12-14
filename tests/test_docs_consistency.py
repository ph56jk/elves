"""Keep docs/ in step with the code they describe.

Each test pins one documented fact to the behaviour or constant that makes it true, so a code change that
invalidates a doc claim fails here instead of silently leaving the docs wrong. Everything is offline.
"""

from __future__ import annotations

import inspect
import os
import re
from pathlib import Path

import pytest
import typer

import elves.brain_runner as brain_runner
import elves.orchestrator as orchestrator
from elves.archil_client import create_elf_sandbox
from elves.cli import app
from elves.config import load_settings
from elves.models import JobMetadata
from elves.report import SHARE_SECONDS, ReportData, render_report_html
from elves.report_md import render_report_markdown
from elves.santa import PlanningError, heal_with_santa, plan_with_santa

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def _doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def _cli():
    return typer.main.get_command(app)


def _section(text: str, command: str) -> str:
    """The body of the ``## `elves <command> ...`` section of docs/CLI.md."""
    match = re.search(rf"^## `elves {re.escape(command)}\b.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"docs/CLI.md has no section for `elves {command}`"
    return match.group(0)


# Typer bundles its own copy of click, so match parameters by kind instead of by click class.
def _options(command) -> list:
    options = [p for p in command.params if p.param_type_name == "option" and "--help" not in p.opts]
    assert options or command.name == "jobs", f"no options found for `elves {command.name}`"
    return options


def _arguments(command) -> list:
    return [p for p in command.params if p.param_type_name == "argument"]


def _without_code(markdown: str) -> str:
    """Drop fenced blocks and inline code so regexes and shell snippets are not mistaken for links."""
    markdown = re.sub(r"^```.*?^```", "", markdown, flags=re.M | re.S)
    return re.sub(r"`[^`\n]*`", "", markdown)


# ----------------------------------------------------------------------------- links and coverage


@pytest.mark.parametrize("doc", sorted([ROOT / "README.md", *DOCS.glob("*.md")]), ids=lambda p: p.name)
def test_every_relative_markdown_link_resolves(doc: Path):
    for target in re.findall(r"\]\(([^)\s]+)\)", _without_code(doc.read_text(encoding="utf-8"))):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#", 1)[0]
        assert (doc.parent / path).exists(), f"{doc.name} links to missing {target}"


def test_architecture_component_table_lists_every_module():
    text = _doc("ARCHITECTURE.md")
    modules = sorted(p.name for p in (ROOT / "elves").glob("*.py") if p.name != "__init__.py")
    missing = [m for m in modules if f"`elves/{m}`" not in text]
    assert not missing, f"docs/ARCHITECTURE.md does not describe: {missing}"


def test_cli_reference_documents_every_command_option_and_default():
    text = _doc("CLI.md")
    group = _cli()
    assert "## `elves --version`" in text
    for name, command in group.commands.items():
        section = _section(text, name)
        for param in _arguments(command):
            assert param.name.upper() in section, f"`elves {name}` argument {param.name} is undocumented"
        for option in _options(command):
            flag = option.opts[0]
            rows = [line for line in section.splitlines() if re.match(rf"\| `{re.escape(flag)}[ `]", line)]
            assert rows, f"`elves {name} {flag}` is missing from docs/CLI.md"
            if option.default not in (None, False, "") and not option.is_flag:
                assert f"`{option.default}`" in rows[0], f"`elves {name} {flag}` default {option.default!r} differs"


def test_readme_mentions_every_user_facing_option():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    commands = _cli().commands
    missing = [
        f"{name} {option.opts[0]}"
        for name in ("run", "watch", "report", "cleanup")
        for option in _options(commands[name])
        if option.opts[0] not in readme
    ]
    assert not missing, f"README.md does not mention: {missing}"


# ----------------------------------------------------------------------------- environment claims


def test_security_doc_env_allowlist_matches_the_code():
    line = next(
        line for line in _doc("SECURITY.md").splitlines() if "`clean_claude_env()` builds a minimal allowlist" in line
    )
    listed = re.findall(r"`([A-Za-z_]+\*?)`", line.split("for planning", 1)[0])
    exact = {name for name in listed if not name.endswith("*")}
    prefixes = {name[:-1] for name in listed if name.endswith("*")}
    assert exact == set(brain_runner._KEEP_ENV_EXACT)
    assert prefixes == set(brain_runner._KEEP_ENV_PREFIXES)
    # "the same names" for the wave elves: filter_env() plus the brain's own config folder
    from elves.brains import base

    assert base._ENV_EXACT | {"CLAUDE_CONFIG_DIR"} == exact
    assert set(base._ENV_PREFIXES) == prefixes


def test_subprocesses_read_archil_settings_from_child_env_file_without_exposing_to_brains(tmp_path, monkeypatch):
    """Documented in ARCHITECTURE/SECURITY/TROUBLESHOOTING/CLI: brains never see ARCHIL_*; children use child.env."""
    monkeypatch.setenv("ARCHIL_API_KEY", "key-exportedonly123")
    monkeypatch.setenv("ARCHIL_REGION", "exported-region")
    monkeypatch.setenv("ELVES_DISK_ID", "disk-from-env")
    child_env = brain_runner.clean_claude_env()
    assert "ARCHIL_API_KEY" not in child_env and "ARCHIL_REGION" not in child_env
    assert child_env["ELVES_DISK_ID"] == "disk-from-env"

    settings = load_settings(tmp_path / ".env")
    assert (settings.archil_api_key, settings.archil_region) == ("key-exportedonly123", "exported-region")
    resolved_env_file = orchestrator.write_child_env_file(settings, str(tmp_path))
    if os.name != "nt":
        assert (resolved_env_file.stat().st_mode & 0o777) == 0o600

    # Reproduce the bridge / mock-elf process: only the allowlisted environment plus the --env-file path.
    for name in list(os.environ):
        if name not in child_env and not name.startswith("PYTEST_"):
            monkeypatch.delenv(name, raising=False)
    child_settings = load_settings(resolved_env_file)
    assert (child_settings.archil_api_key, child_settings.archil_region) == ("key-exportedonly123", "exported-region")

    config = brain_runner.write_mcp_config(
        tmp_path,
        elves_bin="elves",
        job_id="j",
        agent="elf-1",
        sandbox_id="sb",
        cwd="/work",
        env_file=str(resolved_env_file),
    )
    text = config.read_text(encoding="utf-8")
    assert "--env-file" in text and "key-exportedonly123" not in text


# ----------------------------------------------------------------------------- timing claims


def test_planning_timeout_counts_as_a_failed_attempt_and_is_retried_once():
    calls: list[int] = []

    def slow_runner(prompt: str, schema: str, model: str, timeout_seconds: int) -> str:
        calls.append(timeout_seconds)
        raise PlanningError(f"Santa took longer than {timeout_seconds}s to plan")

    with pytest.raises(PlanningError) as exc:
        plan_with_santa("tiny app", "README.md", 2, "opus", runner=slow_runner)
    assert calls == [600, 600]
    message = "Santa could not produce a valid plan: Santa took longer than 600s to plan"
    assert str(exc.value) == message
    troubleshooting = _doc("TROUBLESHOOTING.md")
    assert message in troubleshooting and "about **twenty** minutes" in troubleshooting


def test_documented_timeouts_and_lifetimes_match_the_code():
    architecture = _doc("ARCHITECTURE.md")
    run_defaults = {o.opts[0]: o.default for o in _options(_cli().commands["run"])}
    integrate_source = inspect.getsource(orchestrator._integrate)
    make_elf_source = inspect.getsource(orchestrator._make_elf)
    run_job_source = inspect.getsource(orchestrator.run_job)

    assert inspect.signature(plan_with_santa).parameters["timeout_seconds"].default == 600
    assert "600 s per call, at most 2 calls" in architecture
    assert inspect.signature(heal_with_santa).parameters["timeout_seconds"].default == 600
    assert "timeout_seconds=600" in integrate_source and "600 s per round" in architecture
    assert orchestrator.MAX_HEAL_ROUNDS == 2 and "`MAX_HEAL_ROUNDS = 2`" in architecture
    assert integrate_source.count("timeout_seconds=300") == 2 and "120 s / 300 s / 300 s" in architecture
    assert "max_ttl_seconds=ttl" in make_elf_source and "elf_ttl_seconds(brain_timeout)" in run_job_source
    assert inspect.signature(create_elf_sandbox).parameters["max_ttl_seconds"].default == 1800
    assert "`elf_ttl_seconds(brain_timeout)`" in architecture
    assert "santa_ttl_seconds(brain_timeout, keep_alive_minutes)" in run_job_source
    assert "`santa_ttl_seconds(brain_timeout, keep_alive_minutes)`" in architecture
    assert SHARE_SECONDS == 604800 and "604800 s (7 days)" in architecture
    assert run_defaults["--timeout"] == 1200 and "default 1200 s" in architecture
    assert run_defaults["--keep-alive"] == 30 and run_defaults["--elves"] == "auto"


# ----------------------------------------------------------------------------- report claims


def test_report_emits_links_only_for_validated_http_app_url():
    app_url = "https://3000-abc.prod-aws-us-east-1-green.archil.app"
    other_url = "https://evil.example.invalid/phish"
    html = render_report_html(
        ReportData(
            job_id="j",
            task=f"Build app see {other_url}",
            meta=JobMetadata(job_id="j", task="t", created_at="now", app_url=app_url, report_url=other_url),
            summary={"app_url": app_url},
        )
    )
    assert f'<a class="app-btn" href="{app_url}"' in html
    assert f'href="{other_url}"' not in html
    js_html = render_report_html(
        ReportData(
            job_id="j",
            task="t",
            meta=JobMetadata(job_id="j", task="t", created_at="now", app_url="javascript:alert(1)"),
            summary={"app_url": "javascript:alert(1)"},
        )
    )
    assert "<a " not in js_html and "href=" not in js_html
    security = _doc("SECURITY.md")
    assert "hyperlinks are emitted only for a validated `http://` or `https://` `app_url`" in security


def test_reports_do_not_show_brain_retry_counters_so_docs_point_to_summary_json():
    summary = {"status": "failed", "elf_results": {"elf-1": {"ok": False, "tool_calls": 0, "retries": 1}}}
    data = ReportData(job_id="j", task="t", summary=summary)
    for rendered in (render_report_html(data), render_report_markdown(data)):
        assert "retries" not in rendered and "tool_calls" not in rendered
    troubleshooting = _doc("TROUBLESHOOTING.md")
    assert "elf_results.<elf>.retries" in troubleshooting
    assert "Check the `retries` field in the report" not in troubleshooting


def test_deliberate_non_goals_cite_existing_code_and_tests():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    security = _doc("SECURITY.md")
    heading = "## What Elves deliberately does NOT do"
    assert heading in readme
    assert heading in security
    assert readme.index(heading) < readme.index("<details>")

    ref_re = re.compile(r"`((?:elves|tests)/[A-Za-z0-9_./-]+?)(?:::([A-Za-z0-9_]+))?`")
    for text in (readme, security):
        after = text.split(heading, 1)[1]
        section = after.split("\n## ", 1)[0]
        matches = ref_re.findall(section)
        assert matches
        for rel_path, symbol in matches:
            target = root / rel_path
            assert target.is_file(), f"Cited file does not exist: {rel_path}"
            if symbol:
                content = target.read_text(encoding="utf-8")
                assert (
                    f"def {symbol}" in content or f"class {symbol}" in content or f"{symbol} =" in content
                ), f"Cited symbol {symbol!r} not found in {rel_path}"


_PLACEHOLDER_URLS = frozenset({"VIDEO_URL_HERE", "X_POST_URL_HERE"})


def _github_heading_slug(raw_heading: str) -> str:
    text = re.sub(r"<[^>]+>", "", raw_heading).strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s", "-", text)


def _markdown_anchors(text: str) -> set[str]:
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    cleaned = re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)
    for line in cleaned.splitlines():
        heading_match = re.match(r"^#{1,6}\s+(.*)$", line)
        if heading_match:
            base = _github_heading_slug(heading_match.group(1))
            count = seen.get(base, 0)
            seen[base] = count + 1
            anchors.add(base if count == 0 else f"{base}-{count}")
        for anchor_match in re.finditer(r"""<a\s+[^>]*\bid=["']([^"']+)["']""", line):
            anchors.add(anchor_match.group(1))
    return anchors


def test_all_internal_doc_and_landing_links_and_anchors_resolve():
    from html.parser import HTMLParser

    md_files = sorted(
        {
            ROOT / "README.md",
            ROOT / "SUBMISSION.md",
            *DOCS.glob("*.md"),
            *(DOCS / "video").glob("*.md"),
        }
    )
    anchor_cache: dict[Path, set[str]] = {}
    html_id_cache: dict[Path, set[str]] = {}

    def md_anchors(path: Path) -> set[str]:
        if path not in anchor_cache:
            anchor_cache[path] = _markdown_anchors(path.read_text(encoding="utf-8"))
        return anchor_cache[path]

    def html_ids(path: Path) -> set[str]:
        if path not in html_id_cache:
            raw = path.read_text(encoding="utf-8")
            html_id_cache[path] = set(re.findall(r"""\bid=["']([^"']+)["']""", raw))
        return html_id_cache[path]

    def check_target(source_file: Path, raw_target: str) -> None:
        target = raw_target.strip()
        if not target or target in _PLACEHOLDER_URLS:
            return
        if target.startswith(("http://", "https://", "mailto:", "data:", "javascript:")):
            return
        if target.startswith("#"):
            fragment = target[1:]
            if not fragment:
                return
            valid = html_ids(source_file) if source_file.suffix == ".html" else md_anchors(source_file)
            assert fragment in valid, f"{source_file.relative_to(ROOT)}: broken local anchor #{fragment}"
            return
        path_part, _, fragment = target.partition("#")
        dest = (source_file.parent / path_part).resolve()
        assert dest.exists(), f"{source_file.relative_to(ROOT)}: missing target {target!r}"
        if fragment and dest.is_file():
            if dest.suffix == ".md":
                assert fragment in md_anchors(dest), (
                    f"{source_file.relative_to(ROOT)}: missing anchor #{fragment} in {dest.relative_to(ROOT)}"
                )
            elif dest.suffix == ".html":
                assert fragment in html_ids(dest), (
                    f"{source_file.relative_to(ROOT)}: missing HTML id #{fragment} in {dest.relative_to(ROOT)}"
                )

    class _AttrExtractor(HTMLParser):
        def __init__(self, source_file: Path) -> None:
            super().__init__()
            self.source_file = source_file

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            del tag
            for name, val in attrs:
                if not val:
                    continue
                if name in ("href", "src"):
                    check_target(self.source_file, val)
                elif name == "srcset":
                    for item in val.split(","):
                        part = item.strip().split()
                        if part:
                            check_target(self.source_file, part[0])

    for md_path in md_files:
        raw_md = md_path.read_text(encoding="utf-8")
        stripped = _without_code(raw_md)
        for target in re.findall(r"\]\(([^)\s]+)\)", stripped):
            check_target(md_path, target)
        for ref_target in re.findall(r"^\s*\[[^\]]+\]:\s*(\S+)", stripped, flags=re.M):
            check_target(md_path, ref_target)
        _AttrExtractor(md_path).feed(stripped)

    index_html = DOCS / "index.html"
    _AttrExtractor(index_html).feed(index_html.read_text(encoding="utf-8"))
