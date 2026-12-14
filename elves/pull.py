"""Import finished job repositories from the shared Archil disk via a git bundle.

A git bundle carries objects and refs only: never hooks, config or scripts. ``pull_job`` keeps it that way on the
laptop, where the security boundary is "zero agent code executes here":

- git runs with the user's and the system's git configuration switched off (no filter driver such as git-lfs, no
  fsmonitor, no hooks path, no template hooks, no inherited ``GIT_*`` variables), so a ``.gitattributes`` or
  ``.lfsconfig`` inside the bundle has nothing to trigger;
- objects are fsck-checked on the way in, and the tree is inspected before a single file is written: paths that
  collide on case-insensitive file systems (Windows, macOS) and ``.git`` look-alikes are refused;
- a folder that git would take for a repository of its own (``HEAD`` with ``objects`` and ``refs``, or ``HEAD`` with
  ``commondir``) is refused, in HEAD's tree and in the tree of every other imported ref: git honours such a folder's
  config the moment anyone runs git inside it, and ``core.fsmonitor`` there runs a command on a plain ``git status``
  (a shell prompt or an editor runs that on its own);
- a bundle without a HEAD commit (``elves hands --repo`` of an empty repository writes one: the snapshot branch, HEAD
  unborn) is imported refs-only, with nothing checked out, and the tree of every ref is inspected;
- symlinks are checked out as plain files (they can never point outside the destination) and submodules are never
  fetched;
- if anything fails, the destination is left exactly as it was found.
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .workshop import ObjectTooLarge, _is_missing_object, job_prefix, read_object

BUNDLE_FILENAME = "repo.bundle"
# Any sandbox of the job can replace the bundle file, and get_object buffers it in memory: refuse anything bigger.
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024

# Not ``result/``: Santa's live dashboard serves that folder on a public port, and the bundle holds the whole history.
BUNDLE_DIR = "export"
EXPORT_DIR = BUNDLE_DIR

_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
_MAX_SYMLINK_NOTES = 20
GIT_TIMEOUT_SECONDS = 120.0

# Command-line config wins over everything else git might read; the environment below already drops user and
# system config, so these also hold on git versions that predate GIT_CONFIG_GLOBAL.
_HARDENING = (
    "core.symlinks=false",
    "core.fsmonitor=false",
    "core.protectNTFS=true",
    "core.protectHFS=true",
    "transfer.fsckObjects=true",
    "protocol.allow=never",
    "protocol.file.allow=always",  # the bundle itself is a local file
    "submodule.recurse=false",
)


class UnsafeBundleError(RuntimeError):
    """The bundle's tree cannot be checked out safely; the destination was left untouched."""


def bundle_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}/{BUNDLE_DIR}/{BUNDLE_FILENAME}"


def legacy_bundle_key(job_id: str) -> str:
    """Where jobs from before the move kept their bundle (inside the publicly served ``result/`` folder)."""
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
    warnings: list[str] = field(default_factory=list)
    patch_notes_path: Path | None = None


def validate_job_id(job_id: str) -> str:
    """Job ids name a disk prefix and the default destination folder: no separators, no ``..``, no leading dash."""
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id) or ".." in job_id:
        raise ValueError(f"Invalid job id {job_id!r}: use the id printed by `elves run` or `elves jobs`.")
    return job_id


def _download_bundle(disk: Any, job_id: str) -> bytes:
    keys = (bundle_key(job_id), legacy_bundle_key(job_id))
    for key in keys:
        try:
            return read_object(disk, key, MAX_BUNDLE_BYTES)
        except ObjectTooLarge as exc:
            raise ValueError(f"The git bundle of job {job_id} is too large to pull: {exc}") from exc
        except Exception as exc:
            if not _is_missing_object(exc):
                raise
    raise FileNotFoundError(
        f"No git bundle found for job {job_id} ({keys[0]}). Only jobs that reached the merge step can be pulled."
    )


def _git_env(home: Path) -> dict[str, str]:
    """The caller's environment without any ``GIT_*`` variable, and with every git config file switched off."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    empty_config = home / "gitconfig"
    empty_config.write_bytes(b"")
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=str(empty_config),
        GIT_ATTR_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
        HOME=str(home),  # older git reads ~/.gitconfig and $XDG_CONFIG_HOME/git/config instead of GIT_CONFIG_GLOBAL
        XDG_CONFIG_HOME=str(home),
    )
    return env


def _git_executable() -> str | None:
    """git's absolute path, from the absolute ``PATH`` entries only: never from the current directory.

    Windows (CreateProcess, and ``shutil.which`` even when given ``path=``) looks in the current directory before
    ``PATH``, and ``elves pull JOB .`` has just checked agent-written files out there: a committed ``git.exe`` would
    run on the laptop for every later git call.
    """
    name = "git.exe" if os.name == "nt" else "git"
    path = os.environ.get("PATH")
    if path is None:  # unset (`env -i`, a stripped service): search the default path, as exec and shutil.which do
        try:
            path = os.confstr("CS_PATH")
        except (AttributeError, ValueError):
            path = os.defpath
    for entry in (path or "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if entry and os.path.isabs(entry):  # an empty or relative entry means the current directory
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


class _Git:
    def __init__(self, home: Path, *, executable: str = "git", timeout: float = GIT_TIMEOUT_SECONDS) -> None:
        hooks = home / "no-hooks"
        hooks.mkdir()
        self.executable = executable
        self.timeout = timeout
        self.env = _git_env(home)
        self.config = [arg for item in (*_HARDENING, f"core.hooksPath={hooks}") for arg in ("-c", item)]

    def run(self, *args: str, repo: Path | None = None, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        where = ["-C", str(repo)] if repo is not None else []
        feed: dict[str, Any] = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
        return subprocess.run(
            [self.executable, *self.config, *where, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
            timeout=self.timeout,
            check=False,
            **feed,
        )

    def output(self, repo: Path, *args: str) -> str:
        res = self.run(*args, repo=repo)
        return res.stdout.strip() if res.returncode == 0 else ""

    def must(self, repo: Path | None, *args: str, what: str, stdin: str | None = None) -> str:
        try:
            res = self.run(*args, repo=repo, stdin=stdin)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{what} timed out after {int(self.timeout)}s") from exc
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()[-600:] or f"exit {res.returncode}"
            raise RuntimeError(f"{what} failed: {detail}")
        return res.stdout


def _fold(path: str) -> str:
    """How a case-insensitive file system (NTFS, APFS, HFS+) sees ``path``."""
    stripped = "".join(ch for ch in path if unicodedata.category(ch) != "Cf")
    return "/".join(unicodedata.normalize("NFC", part).casefold().rstrip(" .") for part in stripped.split("/"))


def _tree_entries(git: _Git, repo: Path) -> list[tuple[str, str, str]]:
    """``(mode, object, path)`` for every entry of HEAD's tree."""
    raw = git.must(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD", what="git ls-tree")
    entries = []
    for record in raw.split("\0"):
        if not record:
            continue
        info, _, path = record.partition("\t")
        mode, _type, obj = (info.split(" ") + ["", "", ""])[:3]
        entries.append((mode, obj, path))
    return entries


def embedded_git_dirs(paths: Iterable[str]) -> list[str]:
    """Folders (never the root, where the real ``.git`` wins) that git would discover as a repository of their own.

    git takes a folder for a repository when it holds a ``HEAD`` and, beside it, ``objects`` and ``refs``, or a
    ``commondir`` naming where those live (the folder's ``objects`` or ``refs`` may even be plain files on Windows).
    Names are compared as a case-insensitive file system sees them, which also covers the exact names elsewhere.
    """
    children: dict[str, set[str]] = {}
    shown: dict[str, str] = {}
    for path in paths:
        parts = path.split("/")
        folded = _fold(path).split("/")  # the same parts: _fold works part by part and never drops a "/"
        for depth in range(1, len(parts)):
            folder = "/".join(folded[:depth])
            shown.setdefault(folder, "/".join(parts[:depth]))
            children.setdefault(folder, set()).add(folded[depth])
    return sorted(shown[folder] for folder, names in children.items() if _holds_a_git_dir(names))


def _holds_a_git_dir(folded_names: set[str]) -> bool:
    return "head" in folded_names and ({"objects", "refs"} <= folded_names or "commondir" in folded_names)


def _embedded_git_dir_problem(folder: str, where: str = "") -> str:
    return (
        f"embedded git repository {folder}/{where} (git would read its config, which can run a command, as soon as "
        "git runs inside that folder)"
    )


_HEX_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_MAX_TREE_DEPTH = 2048  # git's own core.maxTreeDepth default


def _read_trees(git: _Git, repo: Path, oids: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    """``tree -> [(mode, name, object)]`` for every tree in ``oids``, read by a single ``git cat-file --batch``."""
    try:
        res = subprocess.run(
            [git.executable, *git.config, "-C", str(repo), "cat-file", "--batch"],
            input="".join(f"{oid}\n" for oid in oids).encode("ascii"),
            capture_output=True,
            env=git.env,
            timeout=git.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git cat-file timed out after {int(git.timeout)}s") from exc
    if res.returncode != 0:
        raise RuntimeError(f"git cat-file failed: {res.stderr.decode('utf-8', 'replace').strip()[-600:]}")
    out, pos, trees = res.stdout, 0, {}
    while pos < len(out):
        end = out.index(b"\n", pos)
        header, pos = out[pos:end].split(b" "), end + 1
        if len(header) != 3:  # "<object> missing"
            continue
        oid, kind, size = header[0].decode("ascii"), header[1], int(header[2])
        body, pos = out[pos : pos + size], pos + size + 1
        if kind != b"tree":
            continue
        width, entries, at = len(oid) // 2, [], 0
        while at < len(body):
            space = body.index(b" ", at)
            nul = body.index(b"\0", space)
            name = body[space + 1 : nul].decode("utf-8", "replace")  # as _tree_entries decodes HEAD's names
            entries.append((body[at:space].decode("ascii"), name, body[nul + 1 : nul + 1 + width].hex()))
            at = nul + 1 + width
        trees[oid] = entries
    return trees


def _ref_tree_problems(git: _Git, repo: Path) -> list[str]:
    """Embedded git repositories in the tree of every imported ref but HEAD's (``inspect_tree`` reads that one whole).

    The elves' branches arrive with the code and a clone brings the tags: a later ``git switch`` to any of them, or a
    ``git checkout REF -- .`` of a ref that names a tree, must not plant a repository either. Refs are peeled to their
    trees by one ``git cat-file --batch-check`` (by object id: a ref's name need not be UTF-8), and each tree is read
    once, however many refs share it, by one ``git cat-file --batch`` per folder depth. Older commits of a branch are not
    read. A tree nested deeper than git itself will walk (``core.maxTreeDepth``) is refused, so the walk stays bounded.
    """
    listing = git.must(
        repo, "for-each-ref", "--format=%(objectname) %(refname)%00%(refname:short)", what="git for-each-ref"
    )
    refs = []
    for line in listing.split("\n"):
        head, sep, name = line.partition("\0")
        oid, _space, ref = head.partition(" ")  # a refname holds no space
        if sep and _HEX_OID.fullmatch(oid):
            refs.append((oid, f"{'tag' if ref.startswith('refs/tags/') else 'branch'} {name}"))
    if not refs:
        return []
    peeled = git.must(
        repo, "cat-file", "--batch-check=%(objectname)", what="git cat-file",
        stdin="".join(f"{oid}^{{tree}}\n" for oid, _where in refs) + "HEAD^{tree}\n",
    ).split("\n")
    head_tree = peeled[len(refs)].strip() if len(peeled) > len(refs) else ""
    roots: dict[str, str] = {}
    for (_oid, where), line in zip(refs, peeled):
        tree = line.strip()  # "<object>^{tree} missing" for a ref that names a blob
        if _HEX_OID.fullmatch(tree) and tree != head_tree:
            roots.setdefault(tree, where)
    problems: list[str] = []
    trees: dict[str, list[tuple[str, str, str]]] = {}
    seen: set[str] = set()
    level = [(tree, "", where) for tree, where in roots.items()]
    for _depth in range(_MAX_TREE_DEPTH + 1):
        if not level:
            break
        unread = sorted({tree for tree, _path, _where in level if tree not in trees})
        if unread:
            trees.update(_read_trees(git, repo, unread))
        deeper = []
        for tree, path, where in level:
            entries = trees.get(tree, [])
            if path and _holds_a_git_dir({_fold(name) for _mode, name, _oid in entries}):
                problems.append(_embedded_git_dir_problem(path, f" in {where}"))
            for mode, name, child in entries:
                if mode == "40000" and child not in seen:
                    seen.add(child)
                    deeper.append((child, f"{path}/{name}" if path else name, where))
        level = deeper
    if level:
        _tree, path, where = level[0]
        problems.append(f"{path}/ in {where} is nested deeper than {_MAX_TREE_DEPTH} folders (git refuses to walk it)")
    return problems


def _symlink_escapes(link_path: str, target: str) -> bool:
    if not target or target.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", target):
        return True
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(link_path), target.replace("\\", "/")))
    return resolved == ".." or resolved.startswith("../")


def inspect_tree(entries: list[tuple[str, str, str]]) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Return ``(problems, warnings, symlinks)`` for a tree; any problem means the tree must not be checked out."""
    problems: list[str] = []
    warnings: list[str] = []
    symlinks: list[tuple[str, str]] = []
    first_seen: dict[str, str] = {}
    collisions: dict[str, set[str]] = {}
    for mode, obj, path in entries:
        parts = path.split("/")
        folded_parts = [_fold(part) for part in parts]
        if (
            not path
            or path.startswith("/")
            or "\\" in path
            or ":" in path
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
            or any(part in ("", ".", "..") for part in parts)
            or any(part in (".git", "git~1") for part in folded_parts)
        ):
            problems.append(f"unsafe path {path!r}")
            continue
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            seen = first_seen.setdefault(_fold(prefix), prefix)
            if seen != prefix:
                collisions.setdefault(_fold(prefix), {seen}).add(prefix)
        if mode == "120000":
            symlinks.append((path, obj))
        elif mode == "160000":
            warnings.append(f"Submodule {path} was not fetched (pull never fetches submodules).")
    for group in collisions.values():
        problems.append("paths that differ only in case or trailing dots: " + ", ".join(sorted(group)))
    problems += [_embedded_git_dir_problem(folder) for folder in embedded_git_dirs(path for _m, _o, path in entries)]
    return problems, warnings, symlinks


def _describe_symlinks(git: _Git, repo: Path, symlinks: list[tuple[str, str]]) -> str:
    notes = []
    for path, obj in symlinks[:_MAX_SYMLINK_NOTES]:
        target = git.output(repo, "cat-file", "blob", obj)
        flag = " (points outside the repository)" if _symlink_escapes(path, target) else ""
        notes.append(f"{path} -> {target}{flag}")
    more = f", and {len(symlinks) - _MAX_SYMLINK_NOTES} more" if len(symlinks) > _MAX_SYMLINK_NOTES else ""
    return (
        f"{len(symlinks)} symlink(s) checked out as plain files holding the link text, so none can reach outside "
        f"the destination: {'; '.join(notes)}{more}. Review them before running `git config core.symlinks true`."
    )


def _force_remove(func: Any, path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)  # git writes read-only pack files, which Windows refuses to delete
    func(path)


def _discard(target: Path, *, created: bool) -> None:
    """Undo a failed pull: remove what this pull wrote, never anything that was there before (it was empty)."""
    if not target.exists():
        return
    if created:
        shutil.rmtree(target, onexc=_force_remove)
        return
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, onexc=_force_remove)
        else:
            child.unlink()


def _prepare_target(job_id: str, dest: Path | None) -> tuple[Path, bool]:
    target = Path(dest).resolve() if dest is not None else (Path.cwd() / job_id).resolve()
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise FileExistsError(f"Destination {target} already exists and is not an empty directory.")
        return target, False
    return target, True


def _claim_target(target: Path) -> bool:
    """Create ``target`` (True), or take an empty directory already there (False); refuse anything else.

    Decided only after the download, by an atomic mkdir: another pull, or the user, may have made or filled the
    folder meanwhile, and the rollback of a failed pull must never remove what this pull did not write.
    """
    try:
        target.mkdir(parents=True)
    except FileExistsError:
        if not target.is_dir() or any(target.iterdir()):
            raise FileExistsError(f"Destination {target} already exists and is not an empty directory.") from None
        return False
    return True


def pull_job(disk: Any, job_id: str, dest: Path | None = None) -> PullResult:
    """Download the job's git bundle and clone it into ``dest`` (or ``./<job_id>``) without running repository code."""
    validate_job_id(job_id)
    git_exe = _git_executable()
    if git_exe is None:
        raise RuntimeError("git was not found on PATH; `elves pull` needs git to import the bundle.")
    target, _ = _prepare_target(job_id, dest)  # fail fast; who owns the folder is decided after the download
    bundle_bytes = _download_bundle(disk, job_id)

    with tempfile.TemporaryDirectory(prefix="elves-pull-") as tmpdir:
        work = Path(tmpdir)
        bundle_file = work / BUNDLE_FILENAME
        bundle_file.write_bytes(bundle_bytes)
        git = _Git(work, executable=git_exe)
        warnings: list[str] = []
        created = _claim_target(target)
        try:
            # Objects and refs only: no checkout yet, no template hooks.
            git.must(
                None, "clone", "--no-checkout", "--template=", "--no-hardlinks", str(bundle_file), str(target),
                what="git clone of bundle",
            )
            # Santa's bundle holds the elves' branches as his remote-tracking refs (refs/remotes/origin/elf-1/...),
            # which a clone leaves out; fetch them too, so the branches the report and the receipts name exist here.
            git.must(
                target, "fetch", "-q", "--no-tags", "--no-recurse-submodules", str(bundle_file),
                "+refs/remotes/origin/*:refs/remotes/origin/*", what="git fetch of the elf branches",
            )
            # Persisted before anything else is decided: every branch checked out later gets plain-file symlinks too.
            git.must(target, "config", "core.symlinks", "false", what="git config")
            # No HEAD commit: `elves hands --repo` of an empty repository saves its snapshot branch while HEAD stays
            # unborn. Nothing is checked out then; the branches, which the user checks out by hand, are inspected below.
            has_head = git.run("rev-parse", "--verify", "-q", "HEAD^{commit}", repo=target).returncode == 0
            problems: list[str] = []
            symlinks: list[tuple[str, str]] = []
            if has_head:
                problems, warnings, symlinks = inspect_tree(_tree_entries(git, target))
            if not problems:  # every other ref, or every ref when there is no HEAD commit
                problems = _ref_tree_problems(git, target)
            if problems:
                raise UnsafeBundleError(
                    f"Refusing to check out job {job_id}: " + "; ".join(problems[:10]) + ". Nothing was written."
                )
            if has_head:
                if symlinks:
                    warnings.append(_describe_symlinks(git, target, symlinks))
                git.must(target, "reset", "-q", "--hard", "HEAD", what="git checkout")
        except BaseException:
            _discard(target, created=created)
            raise

        count_text = git.output(target, "rev-list", "--count", "HEAD")
        commits = int(count_text) if (count_text.isascii() and count_text.isdigit()) else 0
        # main, then the elves' branches as origin/<branch>; origin/HEAD only points at origin/main, so it is left out
        refs = git.output(target, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
        branches = [ref.split("/", 2)[2] for ref in refs.splitlines() if ref.count("/") >= 2 and not ref.endswith("/HEAD")]
        graph = git.output(target, "log", "--graph", "--oneline", "--decorate", "--all", "-n", "25")

    patch_notes_path: Path | None = None
    try:
        from .patch_notes import PATCH_NOTES_FILENAME, read_patch_notes

        notes_text = read_patch_notes(disk, job_id)
    except Exception:
        notes_text = None
    if notes_text:
        candidate = target / PATCH_NOTES_FILENAME
        if not candidate.exists():
            candidate.write_text(notes_text, encoding="utf-8")
            patch_notes_path = candidate

    return PullResult(
        job_id=job_id,
        dest=target,
        bundle_bytes=len(bundle_bytes),
        commits=commits,
        branches=branches,
        graph=graph,
        warnings=warnings,
        patch_notes_path=patch_notes_path,
    )
