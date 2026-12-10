"""Merge-time file ownership checks against planned ``owns`` entries (#9)."""

from __future__ import annotations

import re
from typing import Any


def normalize_rel_path(path: str) -> str:
    """Normalize a repository-relative path for ownership comparison."""
    cleaned = str(path or "").strip().replace("\\", "/")
    cleaned = re.sub(r"/+", "/", cleaned)
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def path_matches_owned(file_path: str, owned_entries: list[str]) -> bool:
    """True when ``file_path`` matches any exact file or directory prefix in ``owned_entries``."""
    target = normalize_rel_path(file_path)
    if not target:
        return True
    for raw_owned in owned_entries:
        owned = normalize_rel_path(raw_owned)
        if not owned:
            continue
        if target == owned or target.startswith(owned + "/"):
            return True
    return False


def evaluate_ownership(
    agent: str,
    branch: str,
    touched_files: list[str],
    owned_entries: list[str],
) -> dict[str, Any]:
    """Compare files touched on ``branch`` with ``owned_entries`` and return an audit record."""
    touched = sorted({normalize_rel_path(path) for path in touched_files if normalize_rel_path(path)})
    owned = [normalize_rel_path(entry) for entry in owned_entries if normalize_rel_path(entry)]
    violations = [path for path in touched if not path_matches_owned(path, owned)]
    return {
        "agent": agent,
        "branch": branch,
        "touched": touched,
        "owned": owned,
        "violations": violations,
        "clean": len(violations) == 0,
    }
