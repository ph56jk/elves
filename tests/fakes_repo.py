"""Upstream repositories for the offline E2E harness: what ``elves run --repo URL`` clones.

``seed_upstream(world, url, files, ...)`` puts a repository behind a clone URL in a ``FakeArchil`` world
(``world.upstreams``); nothing is fetched from anywhere. ``tests/fakes.py`` hands the git commands of the ``--repo``
code path to the functions below, which model the parts of real git that code depends on:

- ``git clone -q --bare [--depth N] [--no-single-branch] -- URL DEST`` (``bare_clone``): copies the upstream's
  branches into a repository (the job's ``/workshop/repo.git``). Like git it keeps a detached HEAD, or a HEAD that
  names a branch that does not exist; it fails with exit 128 for an unknown URL and for ``--depth`` on a remote
  that refuses shallow clones (dumb HTTP); and the clone is shallow when ``--depth`` cut the history.
- Clones of a shallow repository are shallow too: ``git rev-parse --is-shallow-repository`` says so and
  ``git fetch --unshallow URL`` (``unshallow``) completes the history from the upstream.
- ``git [--git-dir=R] for-each-ref [--format=F] [PATTERN...]`` (``for_each_ref``), ``du -sk PATH``
  (``disk_usage``) and the manifest-reading script of the stack detection (``read_manifests``).

This module deliberately does not import ``fakes`` (some tests import it as ``tests.fakes``): it works on the
harness objects it is handed.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
from typing import Any

DEFAULT_SIZE_KB = 2048
UPSTREAM_AUTHOR = ("Upstream Dev", "dev@example.com")


def _resolve(cwd: str, path: str) -> str:
    return posixpath.normpath(posixpath.join(cwd or "/", path))


class Upstream:
    """A repository behind a clone URL (the attributes ``fakes.BareRepo`` has, plus how the remote behaves).

    ``history`` lists the commits of the seeded linear history on ``head`` (oldest first) and ``tip`` is the newest;
    ``detached`` is the commit HEAD points at when it is detached; ``reject_depth`` makes the remote refuse
    ``--depth``; ``size_kb`` is what ``du -sk`` reports for a clone of it.
    """

    def __init__(self, url: str, head: str = "main") -> None:
        self.url = url
        self.head = head
        self.refs: dict[str, str] = {}
        self.detached: str | None = None
        self.shallow = False
        self.origin_url: str | None = None
        self.reject_depth = False
        self.size_kb = DEFAULT_SIZE_KB
        self.history: list[str] = []
        self.tip: str | None = None


def seed_upstream(
    world: Any,
    url: str,
    files: dict[str, str | bytes],
    *,
    head: str = "main",
    history: int = 1,
    branches: dict[str, dict[str, str | bytes] | None] | None = None,
    detached: bool = False,
    head_missing: bool = False,
    reject_depth: bool = False,
    size_kb: int = DEFAULT_SIZE_KB,
) -> Upstream:
    """Make ``url`` clonable in ``world``: ``history`` linear commits of ``files`` on branch ``head``.

    ``branches`` adds one commit per extra branch on top of that history (with extra files). ``detached`` points
    HEAD at ``head~1`` (no branch tip, so clones are detached too); ``head_missing`` leaves HEAD naming ``head``
    without creating that branch (a ``git init --bare`` server where only other branches were pushed).
    """
    if history < 1 or (detached and history < 2):
        raise ValueError("seed_upstream needs history >= 1, and >= 2 for a detached HEAD (it points at head~1)")
    tree = {path: data.encode() if isinstance(data, str) else bytes(data) for path, data in files.items()}
    up = Upstream(url, head)
    sha = None
    for n in range(1, history + 1):
        sha = world.new_commit((sha,) if sha else (), tree, f"upstream commit {n}", *UPSTREAM_AUTHOR).sha
        up.history.append(sha)
    up.tip = sha
    if not head_missing:
        up.refs[head] = sha
    for name, extra in (branches or {}).items():
        branch_tree = {**tree, **{p: d.encode() if isinstance(d, str) else bytes(d) for p, d in (extra or {}).items()}}
        up.refs[name] = world.new_commit((sha,), branch_tree, f"work on {name}", *UPSTREAM_AUTHOR).sha
    up.detached = up.history[-2] if detached else None
    up.reject_depth = reject_depth
    up.size_kb = size_kb
    world.upstreams[url] = up
    return up


def checkout_target(repo: Any) -> tuple[str | None, str | None]:
    """What a clone of ``repo`` checks out, as ``(branch, commit)``.

    HEAD's branch (``commit`` is None when that branch does not exist: an empty checkout); for a detached HEAD, a
    branch at the same commit, ``main`` first (git's guess_remote_head), else the commit itself with no branch.
    """
    if repo.detached is None:
        return repo.head, repo.refs.get(repo.head)
    same = sorted(name for name, sha in repo.refs.items() if sha == repo.detached)
    if same:
        return ("main" if "main" in same else same[0]), repo.detached
    return None, repo.detached


def cut_by_depth(world: Any, tips: set[str], depth: int) -> bool:
    """True when a ``--depth depth`` fetch of ``tips`` leaves commits out (the clone is then shallow)."""
    frontier, seen = {t for t in tips if t}, set()
    for _ in range(depth):
        seen |= frontier
        frontier = {p for sha in frontier for p in world.commits[sha].parents} - seen
        if not frontier:
            return False
    return bool(frontier)


def bare_clone(git: Any, args: list[str]) -> int:
    """``git clone [-q] --bare [--depth N] [--no-single-branch] [--] URL DEST`` of an upstream in the world."""
    opts: dict[str, Any] = {}
    pos: list[str] = []
    items = iter(args)
    for x in items:
        if x == "--":
            pos.extend(items)
            break
        if x in ("-q", "--quiet", "--bare", "--no-single-branch"):
            opts[x] = True
        elif x == "--depth":
            opts["depth"] = int(next(items))
        elif x.startswith("--depth="):
            opts["depth"] = int(x.split("=", 1)[1])
        elif x.startswith("-"):
            return git.unsupported()
        else:
            pos.append(x)
    if len(pos) != 2:
        return git.unsupported()
    url, dest = pos[0], _resolve(git.cwd, pos[1])
    world, box = git.world, git.box
    up = world.upstreams.get(url)
    if up is None:
        git.err(f"fatal: repository '{url}' not found\n")
        return 128
    depth = opts.get("depth")
    if depth is not None and up.reject_depth:
        git.err("fatal: dumb http transport does not support shallow capabilities\n")
        return 128
    if world.repo_at(box, dest) is not None or box.files_under(dest):
        git.err(f"fatal: destination path '{pos[1]}' already exists and is not an empty directory.\n")
        return 128
    branch, commit = checkout_target(up)
    refs = dict(up.refs)
    if depth is not None and "--no-single-branch" not in opts:  # --depth implies --single-branch
        refs = {branch: refs[branch]} if branch in refs else {}
    repo = world.create_repo(box, dest, branch or up.head)
    repo.refs.update(refs)
    repo.detached = None if branch else commit
    repo.origin_url = url
    repo.size_kb = up.size_kb
    tips = set(refs.values()) | ({commit} if commit and not branch else set())
    repo.shallow = depth is not None and cut_by_depth(world, tips, depth)
    if repo.detached:  # the marker object create_repo wrote says what HEAD holds
        kind, key = box._route(posixpath.join(dest, "HEAD"))
        if kind == "disk":
            world.disk.put_object(key, f"{repo.detached}\n".encode())
    return 0


def unshallow(git: Any, wt: Any, args: list[str]) -> int:
    """``git fetch [-q] --unshallow [--] [URL]`` in a clone: completes its history from the upstream at ``URL``."""
    if any(x.startswith("-") and x not in ("-q", "--quiet", "--unshallow", "--") for x in args):
        return git.unsupported()
    pos = [x for x in args if not x.startswith("-")]
    if len(pos) > 1:
        return git.unsupported()  # refspecs: not used with --unshallow by Elves
    if not wt.shallow:
        git.err("fatal: --unshallow on a complete repository does not make sense\n")
        return 128
    source = pos[0] if pos else "origin"
    up = git.world.upstreams.get(source)
    if up is None:
        if source == "origin":  # the job's own (shallow) repository cannot fill the gap: "as much as possible"
            return 0
        git.err(f"fatal: repository '{source}' not found\n")
        return 128
    if up.reject_depth:
        git.err("fatal: dumb http transport does not support shallow capabilities\n")
        return 128
    wt.shallow = False  # every commit of the upstream is now there; refs are not touched (FETCH_HEAD only)
    return 0


def for_each_ref(git: Any, args: list[str]) -> int:
    """``git [--git-dir=R] for-each-ref [--format=F] [PATTERN...]`` with ``%(refname)``, ``%(refname:short)`` and
    ``%(objectname)`` (sorted by ref name, like git)."""
    fmt, patterns = "%(objectname) commit\t%(refname)", []
    for x in args:
        if x.startswith("--format="):
            fmt = x.split("=", 1)[1]
        elif x.startswith("-"):
            return git.unsupported()
        else:
            patterns.append(x)
    if git.git_dir:
        repo = git.repo()
        if repo is None:
            git.err(f"fatal: not a git repository: '{git.git_dir}'\n")
            return 128
        refs = {f"refs/heads/{name}": sha for name, sha in git.mounted_refs(repo).items()}  # as this mount shows them
    else:
        wt = git.wt()
        if wt is None:
            return 128
        refs = {**{f"refs/heads/{name}": sha for name, sha in wt.branches.items()},
                **{f"refs/remotes/origin/{name}": sha for name, sha in wt.remote_refs.items()}}

    def wanted(ref: str) -> bool:
        return not patterns or any(
            ref == p or ref.startswith(p if p.endswith("/") else p + "/") or fnmatch.fnmatchcase(ref, p)
            for p in patterns
        )

    for ref in sorted(r for r in refs if wanted(r)):
        short = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
        line = fmt.replace("%(refname:short)", short).replace("%(refname)", ref).replace("%(objectname)", refs[ref])
        if "%(" in line:
            return git.unsupported()
        git.out(line + "\n")
    return 0


def disk_usage(box: Any, argv: list[str], ctx: Any, out: Any) -> int:
    """``du -sk PATH``: a repository reports its ``size_kb``, anything else the size of its files."""
    flags = "".join(sorted(a.lstrip("-") for a in argv[1:] if a.startswith("-")))
    paths = [a for a in argv[1:] if not a.startswith("-")]
    if sorted(flags) != ["k", "s"] or len(paths) != 1:
        return box._unsupported(argv, out)
    path = _resolve(ctx.cwd, paths[0])
    repo = box.world.repo_at(box, path)
    if repo is not None:
        size_kb = repo.size_kb
    else:
        files = box.files_under(path)
        if not files and box.read(path) is None and not box.is_dir(path):
            out.err.append(f"du: cannot access '{paths[0]}': No such file or directory\n")
            return 1
        size_kb = 4 + sum(len(data) for data in files.values()) // 1024
    out.out.append(f"{size_kb}\t{paths[0]}\n")
    return 0


def read_manifests(box: Any, ctx: Any, out: Any) -> int:
    """``elves.orchestrator._MANIFEST_READ_SCRIPT``: the manifests named in ``$ELVES_MANIFESTS`` that exist, as JSON."""
    found = {}
    for name in json.loads(ctx.vars["ELVES_MANIFESTS"]):
        data = box.read(_resolve(ctx.cwd, name))
        if data is not None:
            found[name] = data.decode("utf-8", "replace")[:65536]
    out.out.append(json.dumps(found) + "\n")
    return 0
