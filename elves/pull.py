"""Import finished job repositories from the shared Archil disk via a git bundle.

A git bundle stores objects and refs only (never hooks or scripts), so cloning it locally preserves Elves'
laptop security boundary: zero agent code executes on the user's machine.
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .workshop import ObjectTooLarge, job_prefix, read_object

BUNDLE_FILENAME = "repo.bundle"
# Any sandbox of the job can replace the bundle file, and get_object buffers it in memory: refuse anything bigger.
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024


# The bundle lives outside result/: Santa's sandbox serves result/ on the public live-dashboard port, and the bundle
# holds the whole repository (with --repo, every branch of a possibly private repository).
BUNDLE_DIR = "export"


def bundle_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}/{BUNDLE_DIR}/{BUNDLE_FILENAME}"


def legacy_bundle_key(job_id: str) -> str:
    """Where jobs from before the move kept their bundle (inside the publicly served result/ folder)."""
    return f"{job_prefix(job_id)}/result/{BUNDLE_FILENAME}"


def bundle_path_in_sandbox(mount: str = "/workshop") -> str:
    """The bundle path inside a sandbox that mounts ``jobs/<job_id>`` at ``mount`` (not under the served result/)."""
    return f"{mount.rstrip('/')}/{BUNDLE_DIR}/{BUNDLE_FILENAME}"


@dataclass
class PullResult:
    job_id: str
    dest: Path
    bundle_bytes: int
    commits: int
    branches: list[str]
    graph: str


def _git_output(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def pull_job(disk: Any, job_id: str, dest: Path | None = None) -> PullResult:
    """Download ``jobs/<job_id>/export/repo.bundle`` and clone it cleanly into ``dest`` (or ``./<job_id>``)."""
    key = bundle_key(job_id)
    bundle_bytes = None
    missing: Exception | None = None
    for candidate in (key, legacy_bundle_key(job_id)):
        try:
            bundle_bytes = read_object(disk, candidate, MAX_BUNDLE_BYTES)
            break
        except ObjectTooLarge as exc:
            raise ValueError(f"The git bundle of job {job_id} is too large to pull: {exc}") from exc
        except Exception as exc:
            missing = missing or exc
    if bundle_bytes is None:
        raise FileNotFoundError(
            f"No git bundle found for job {job_id} ({key}). Only jobs finished with bundle export can be pulled."
        ) from missing

    target = Path(dest).resolve() if dest is not None else (Path.cwd() / job_id).resolve()
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise FileExistsError(f"Destination {target} already exists and is not an empty directory.")

    with tempfile.TemporaryDirectory(prefix="elves-pull-") as tmpdir:
        bundle_file = Path(tmpdir) / BUNDLE_FILENAME
        bundle_file.write_bytes(bundle_bytes)
        cloned = subprocess.run(
            ["git", "clone", "--no-hardlinks", str(bundle_file), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if cloned.returncode != 0:
            detail = (cloned.stderr or cloned.stdout or "").strip() or f"exit {cloned.returncode}"
            raise RuntimeError(f"git clone of bundle failed: {detail}")

    count_text = _git_output(target, "rev-list", "--count", "HEAD")
    commits = int(count_text) if count_text.isdigit() else 0
    branches_raw = _git_output(target, "branch", "-a", "--format=%(refname:short)")
    branches = [line.strip() for line in branches_raw.splitlines() if line.strip()]
    graph = _git_output(target, "log", "--graph", "--oneline", "--decorate", "--all", "-n", "25")
    return PullResult(
        job_id=job_id,
        dest=target,
        bundle_bytes=len(bundle_bytes),
        commits=commits,
        branches=branches,
        graph=graph,
    )
