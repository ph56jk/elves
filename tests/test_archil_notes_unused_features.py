"""The unused-feature notes in ARCHIL_NOTES stay grounded in the installed archil 0.27.0 package."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from typing import get_args

import archil
from archil import CreatedSandboxPortToken, Disk, Sandbox, SandboxPortToken
from archil._sandboxes import _Sandboxes
from archil.git import ArchilGit, Repos, Tokens, verify_webhook

ROOT = Path(__file__).resolve().parents[1]


def _unused_features_section() -> str:
    notes = (ROOT / "docs" / "ARCHIL_NOTES.md").read_text(encoding="utf-8")
    title = "## Archil features Elves does not use yet, and why"
    assert title in notes
    return notes.split(title, 1)[1].split("\n## ", 1)[0]


def test_documented_unused_features_are_absent_from_production_code() -> None:
    # AST rather than raw text: comments and docstrings may mention these features, but production calls/imports may not.
    method_calls: set[str] = set()
    keywords: set[str] = set()
    attribute_names: set[str] = set()
    names: set[str] = set()
    imported_modules: set[str] = set()
    getattr_names: set[str] = set()
    disk_grep_calls: list[str] = []
    archil_git_attributes: list[str] = []

    for path in sorted((ROOT / "elves").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.add(node.module)
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                attribute_names.add(node.attr)
                if node.attr == "git" and isinstance(node.value, ast.Name) and node.value.id == "archil":
                    archil_git_attributes.append(f"{path}:{node.lineno}")
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    method_calls.add(node.func.attr)
                    if node.func.attr == "grep":
                        base = ast.unparse(node.func.value)
                        if base in {"disk", "Disk"} or base.endswith(".disk") or base.endswith("_disk"):
                            disk_grep_calls.append(f"{path}:{node.lineno}: {base}.grep")
                elif isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
                    if isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                        getattr_names.add(node.args[1].value)
                keywords.update(keyword.arg for keyword in node.keywords if keyword.arg is not None)

    for forbidden in ("create_port_token", "list_port_tokens", "delete_port_token", "pause", "resume"):
        assert forbidden not in method_calls
        assert forbidden not in getattr_names
    assert "idle_ttl_seconds" not in keywords
    assert "idle_ttl_seconds" not in attribute_names
    assert "git_endpoint" not in keywords
    assert "ARCHIL_GIT_URL" not in names
    assert "ArchilGit" not in names
    assert not any(module == "archil.git" or module.startswith("archil.git.") for module in imported_modules)
    assert not archil_git_attributes
    assert not disk_grep_calls


def test_unused_features_section_covers_the_four_documented_archil_features() -> None:
    section = _unused_features_section()

    assert "not live measurements" in section
    assert "**Port tokens**" in section
    assert "**Pause and idle TTL**" in section
    assert "**`Disk.grep`**" in section
    assert "**`archil.git`**" in section

    rows = [line for line in section.splitlines() if line.startswith("| **")]
    assert len(rows) == 4
    assert all(len(re.findall(r"(?<!\\)\|", row)) == 4 for row in rows)  # border + two column separators, no broken cells


def test_port_token_row_matches_the_sdk_docstring() -> None:
    section = _unused_features_section()
    create_doc = inspect.getdoc(Sandbox.create_port_token) or ""
    metadata_doc = inspect.getdoc(SandboxPortToken) or ""
    delete_doc = inspect.getdoc(Sandbox.delete_port_token) or ""

    assert "without making it public" in create_doc
    assert "X-Archil-Token" in create_doc
    assert "only returned" in create_doc and "on creation" in create_doc
    assert "secret and hostname are returned only on creation" in metadata_doc
    assert {"hostname", "token"} <= set(CreatedSandboxPortToken.__annotations__)
    assert "existing connections remain open" in delete_doc.lower()
    for text in ("without making it public", "X-Archil-Token", "secret and hostname are returned only on creation"):
        assert text in section
    assert "delete_port_token" in section and "existing connections remain open" in section


def test_pause_and_idle_ttl_row_matches_the_sdk_signatures_and_desktop_docstring() -> None:
    section = _unused_features_section()
    create_parameters = inspect.signature(archil.create_sandbox).parameters
    set_timeout_parameters = inspect.signature(Sandbox.set_timeout).parameters
    create_doc = inspect.getdoc(_Sandboxes.create) or ""

    assert "idle_ttl_seconds" in create_parameters and "on_timeout" in create_parameters
    assert "idle_ttl_seconds" in set_timeout_parameters
    assert "no idle expiry" in create_doc and "viewer traffic doesn't count as activity" in create_doc
    for text in ("idle_ttl_seconds", "`on_timeout` (`'pause'` or `'delete'`)", "viewer traffic that does not count as activity"):
        assert text in section
    assert "can update the TTL values later" in section  # set_timeout does not change on_timeout
    assert 'on_timeout="delete"' in section and "_bound_fork_lifetime()" in section


def test_disk_grep_row_matches_the_sdk_docstring() -> None:
    section = _unused_features_section()
    doc = inspect.getdoc(Disk.grep) or ""
    stopped_reasons = set(get_args(archil.GrepStoppedReason))

    assert "Constant-time parallel grep" in doc
    assert "ripgrep syntax" in doc
    assert "stopped_reason" in doc
    assert stopped_reasons == {"completed", "incomplete", "max_results", "deadline", "list_failed"}
    assert "stopped_reason" in archil.GrepResult.__annotations__
    for text in ("constant-time parallel grep", "ripgrep syntax", "stopped_reason", "max_results", "max_duration_seconds"):
        assert text in section
    for reason in stopped_reasons:
        assert f"`{reason}`" in section
    assert "local `/work`" in section and "not a replacement for the sandbox bridge's `grep`" in section


def test_archil_git_row_matches_the_sdk_docstrings() -> None:
    section = _unused_features_section()
    client_doc = " ".join((inspect.getdoc(ArchilGit) or "").split())
    commit_doc = " ".join((inspect.getdoc(Repos.commit) or "").split())
    fork_doc = " ".join((inspect.getdoc(Repos.fork) or "").split())
    token_doc = " ".join((inspect.getdoc(Tokens.mint) or "").split())
    webhook_doc = " ".join((inspect.getdoc(verify_webhook) or "").split())

    assert "Enable it in the Archil console" in client_doc
    assert "not_configured" in client_doc
    assert ".aio" in client_doc
    assert "without a clone" in commit_doc and "serializes with pushes" in commit_doc
    assert "refuses the commit unless it is the branch's head" in commit_doc
    assert "expected_head" in inspect.signature(Repos.commit).parameters
    assert "copy-on-write" in fork_doc
    assert "scoped, expiring token" in token_doc
    assert "returns the parsed event" in webhook_doc
    for text in (
        "Archil(git_endpoint=...)",
        "ARCHIL_GIT_URL",
        "not_configured",
        "optional `expected_head` refuses a commit unless it is the branch head",
        ".aio",
    ):
        assert text in section
    assert "/workshop/repo.git" in section and "single-job transport" in section
    assert "unshallowed first for shallow `--repo` runs" in section
