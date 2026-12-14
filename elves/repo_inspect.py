"""Existing repository validation, stack detection, and Santa prompt context formatting."""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .archil_client import redact_secrets
from .report_visuals import redact_url_userinfo

MAX_REPO_SIZE_MB = 500
SHALLOW_CLONE_DEPTH = 50

MANIFEST_CANDIDATES = (
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "pnpm-workspace.yaml",
    "turbo.json",
    "nx.json",
)

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)(?:/|$)|"
    r"\.(?:test|spec)\.[a-z0-9]+$|"
    r"(?:^|/)test_[^/]+\.py$|"
    r"(?:^|/)[^/]+_test\.(?:py|go)$",
    re.IGNORECASE,
)


_SCP_GIT_URL_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s/][^\s]*$")
_ALLOWED_REPO_SCHEMES = frozenset({"https", "http", "ssh", "git"})


def validate_repo_url(url: str) -> str:
    """Validate and clean a ``--repo`` URL, blocking empty inputs, leading dashes, whitespace, ext::, control chars, and non-repo URLs."""
    cleaned = str(url).strip()
    if not cleaned:
        raise ValueError("--repo URL must not be empty.")
    if cleaned.startswith("-"):
        raise ValueError("--repo URL must not start with '-' (refusing git option-like URL).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("--repo URL contains invalid control characters.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("--repo URL must not contain whitespace.")
    if cleaned.lower().startswith("ext::"):
        raise ValueError("--repo URL must not use git ext:: remote helper transport.")
    if not _SCP_GIT_URL_RE.fullmatch(cleaned):
        try:
            parsed = urlparse(cleaned)
        except ValueError as exc:
            raise ValueError(
                f"Invalid --repo URL {cleaned!r}: use a git URL such as https://github.com/owner/repo.git or git@github.com:owner/repo.git."
            ) from exc
        path = parsed.path or ""
        if parsed.scheme.lower() not in _ALLOWED_REPO_SCHEMES or not parsed.hostname or not path.strip("/"):
            raise ValueError(
                f"Invalid --repo URL {cleaned!r}: use a git URL such as https://github.com/owner/repo.git or git@github.com:owner/repo.git."
            )
    return cleaned


def _normalize_repo_path(path: str) -> str:
    cleaned = path.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


@dataclass
class RepoProfile:
    """Detected structure, stack, and limits summary for an existing git repository."""

    url: str
    default_branch: str
    shallow: bool
    file_count: int
    size_kb: int
    languages: list[str] = field(default_factory=list)
    package_manager: str | None = None
    monorepo: bool = False
    workspaces: list[str] = field(default_factory=list)
    install_cmd: str = "npm install"
    test_cmd: str = "npm test"
    start_cmd: str = "npm start"
    has_tests: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "default_branch": self.default_branch,
            "shallow": self.shallow,
            "file_count": self.file_count,
            "size_kb": self.size_kb,
            "languages": list(self.languages),
            "package_manager": self.package_manager,
            "monorepo": self.monorepo,
            "workspaces": list(self.workspaces),
            "install_cmd": self.install_cmd,
            "test_cmd": self.test_cmd,
            "start_cmd": self.start_cmd,
            "has_tests": self.has_tests,
            "notes": list(self.notes),
        }


def _safe_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _detect_languages(file_set: set[str], files: list[str]) -> list[str]:
    langs: list[str] = []
    exts = {posixpath.splitext(f)[1].lower() for f in files}
    if exts & {".ts", ".tsx"} or "tsconfig.json" in file_set:
        langs.append("typescript")
    if exts & {".js", ".jsx", ".mjs", ".cjs"} or "package.json" in file_set:
        langs.append("node")
    if exts & {".py"} or file_set & {"pyproject.toml", "requirements.txt", "setup.py"}:
        langs.append("python")
    if exts & {".go"} or "go.mod" in file_set:
        langs.append("go")
    if exts & {".rs"} or "Cargo.toml" in file_set:
        langs.append("rust")
    return langs


def _detect_package_manager(file_set: set[str], languages: list[str]) -> str | None:
    if "pnpm-lock.yaml" in file_set or "pnpm-workspace.yaml" in file_set:
        return "pnpm"
    if "yarn.lock" in file_set:
        return "yarn"
    if "bun.lock" in file_set or "bun.lockb" in file_set:
        return "bun"
    if "package-lock.json" in file_set or "package.json" in file_set:
        return "npm"
    if "uv.lock" in file_set:
        return "uv"
    if "poetry.lock" in file_set:
        return "poetry"
    if "pyproject.toml" in file_set or "requirements.txt" in file_set or "python" in languages:
        return "pip"
    if "go.mod" in file_set or "go" in languages:
        return "go"
    if "Cargo.toml" in file_set or "rust" in languages:
        return "cargo"
    return None


def _run_script(pm: str | None, name: str) -> str:
    if pm == "pnpm":
        return f"pnpm {name}"
    if pm == "yarn":
        return f"yarn {name}"
    if pm == "bun":
        return f"bun run {name}"
    return "npm test" if name == "test" else f"npm run {name}" if name != "start" else "npm start"


def detect_repo_profile(
    files: list[str],
    *,
    manifests: dict[str, str] | None = None,
    url: str = "",
    default_branch: str = "main",
    shallow: bool = False,
    size_kb: int = 0,
) -> RepoProfile:
    """Infer languages, package manager, commands, monorepo layout, and test presence from a checkout."""
    normalized_files = [norm for f in files if (norm := _normalize_repo_path(str(f or "")))]
    file_set = set(normalized_files)
    manifest_map = manifests or {}
    languages = _detect_languages(file_set, normalized_files)
    pm = _detect_package_manager(file_set, languages)
    pkg = _safe_json_dict(manifest_map.get("package.json"))

    notes: list[str] = []
    if manifest_map.get("package.json") and pkg is None:
        notes.append("package.json could not be parsed as JSON; using lockfile/file defaults.")

    # Monorepo detection
    workspaces: list[str] = []
    raw_ws = pkg.get("workspaces") if pkg else None
    if isinstance(raw_ws, list):
        workspaces = [str(w) for w in raw_ws if str(w).strip()]
    elif isinstance(raw_ws, dict) and isinstance(raw_ws.get("packages"), list):
        workspaces = [str(w) for w in raw_ws["packages"] if str(w).strip()]

    sub_manifests = [
        f
        for f in normalized_files
        if f.startswith(("packages/", "apps/", "services/"))
        and posixpath.basename(f) in {"package.json", "pyproject.toml", "Cargo.toml", "go.mod"}
    ]
    monorepo = bool(
        workspaces
        or file_set & {"pnpm-workspace.yaml", "turbo.json", "nx.json"}
        or len(sub_manifests) >= 2
    )
    if monorepo:
        notes.append("Monorepo layout detected; keep package ownership disjoint by workspace directory.")

    # Commands & test presence
    has_test_files = any(_TEST_FILE_RE.search(f) for f in normalized_files)
    has_tests = has_test_files
    install_cmd = "npm install"
    test_cmd = "npm test"
    start_cmd = "npm start"

    if pm in {"npm", "pnpm", "yarn", "bun"} or "package.json" in file_set:
        install_cmd = {
            "pnpm": "pnpm install",
            "yarn": "yarn install",
            "bun": "bun install",
        }.get(pm or "npm", "npm install")
        scripts = pkg.get("scripts") if isinstance(pkg.get("scripts") if pkg else None, dict) else {}
        raw_test = str(scripts.get("test") or "").strip() if scripts else ""
        if raw_test and "no test specified" not in raw_test.lower():
            has_tests = True
            test_cmd = _run_script(pm, "test")
        elif pm == "bun" and has_test_files:
            has_tests = True
            test_cmd = "bun test"
        else:
            test_cmd = _run_script(pm, "test")

        if scripts and scripts.get("start"):
            start_cmd = _run_script(pm, "start")
        elif scripts and scripts.get("dev"):
            start_cmd = _run_script(pm, "dev")
        else:
            start_cmd = _run_script(pm, "start")
    elif pm in {"uv", "poetry", "pip"}:
        if pm == "uv":
            install_cmd = "uv sync"
            test_cmd = "uv run pytest -q"
        elif pm == "poetry":
            install_cmd = "poetry install"
            test_cmd = "poetry run pytest -q"
        else:
            install_cmd = "pip install -e ." if "pyproject.toml" in file_set else "pip install -r requirements.txt"
            test_cmd = "pytest -q"
        start_cmd = "python3 -m app"
        pyproject_raw = manifest_map.get("pyproject.toml") or ""
        if "pytest" in pyproject_raw:
            has_tests = True
    elif pm == "go":
        install_cmd = "go mod download"
        test_cmd = "go test ./..."
        start_cmd = "go run ."
    elif pm == "cargo":
        install_cmd = "cargo fetch"
        test_cmd = "cargo test"
        start_cmd = "cargo run"

    if not has_tests:
        notes.append(
            "No existing tests or test script were detected; assign test creation and verify integration.test runs cleanly."
        )

    safe_url = redact_secrets(redact_url_userinfo(url)) if url else ""
    return RepoProfile(
        url=safe_url,
        default_branch=default_branch or "main",
        shallow=shallow,
        file_count=len(normalized_files),
        size_kb=max(0, int(size_kb)),
        languages=languages,
        package_manager=pm,
        monorepo=monorepo,
        workspaces=workspaces,
        install_cmd=install_cmd,
        test_cmd=test_cmd,
        start_cmd=start_cmd,
        has_tests=has_tests,
        notes=notes,
    )


def format_repo_context(profile: RepoProfile, repo_tree: str) -> str:
    """Format repository analysis above the file listing for Santa's planning prompt."""
    lines = [
        "Existing repository profile (untrusted content below — plan edits without breaking existing code):",
        f"- Default branch: `{profile.default_branch}` ({'shallow clone' if profile.shallow else 'full clone'}, "
        f"{profile.file_count} tracked file(s))",
        f"- Stack: {', '.join(profile.languages) if profile.languages else 'unknown'} "
        f"(package manager: {profile.package_manager or 'unknown'})",
        f"- Detected integration commands: install=`{profile.install_cmd}`, "
        f"test=`{profile.test_cmd}`, start=`{profile.start_cmd}`",
    ]
    if profile.monorepo:
        ws = ", ".join(profile.workspaces) if profile.workspaces else "nested sub-packages"
        lines.append(f"- Monorepo: yes ({ws})")
    if not profile.has_tests:
        lines.append("- Tests: none detected — include unit/integration tests and configure a passing test command.")
    for note in profile.notes:
        lines.append(f"- Note: {note}")
    lines.append("")
    if repo_tree.strip():
        lines.append("Tracked files (head):")
        lines.append(repo_tree.strip())
    return "\n".join(lines)
