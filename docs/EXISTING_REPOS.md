# Working on Existing Repositories (`--repo`)

Elves can start from an existing git repository instead of a blank checkout:

```bash
uv run elves run "Add /api/health metrics and integration tests" --repo https://github.com/org/project.git --elves 3
uv run elves run --task-file examples/existing-repo.md --repo https://github.com/org/project.git --elves 3
```

You can also pair `--repo` with `--issue` when extending a project from a GitHub issue ([CLI reference](CLI.md)).

## What Elves does automatically with `--repo`

1. **URL validation before allocating sandboxes.** `validate_repo_url()` in [elves/repo_inspect.py](../elves/repo_inspect.py) requires a valid remote git URL (`https://`, `http://`, `ssh://`, or `git://` with host and repository path, or SCP-style `user@host:path` such as `git@github.com:org/repo.git`) and rejects empty values, whitespace, ASCII control characters, leading `-` characters (blocking git option-injection payloads such as `--upload-pack=...`), `ext::`, `ftp://`, and `file://` before any sandbox is created.
2. **Shallow bare clone with clean fallback.** Inside Santa's Archil sandbox (never on your laptop), Elves tries `git clone -q --bare --depth 50 --no-single-branch -- <url> /workshop/repo.git`. If the upstream remote rejects `--depth` (for example, dumb HTTP remotes), it falls back automatically to a full `git clone -q --bare`. A URL with credentials (`https://user:token@...`) is always cloned in full: that clone, before any agent code runs, is the only time the token enters a sandbox. A git bundle of shallow history cannot be cloned, so when the shallow clone of a URL without credentials left commits out, Santa fetches the rest of the history from the URL (`git fetch --unshallow`) into its own checkout just before it exports the bundle for `elves pull`. If that fetch fails (for example, the upstream is no longer reachable), Elves prints a warning and still exports the bundle, but `elves pull` cannot clone it.
3. **Credential scrubbing.** Any userinfo embedded in HTTPS URLs (`https://user:token@...`) is redacted via `git remote set-url origin` immediately after the clone so neither sandboxes nor reports retain credentials.
4. **Repository size cap (`500 MB`).** After bare cloning, Elves checks `du -sk` in Santa's sandbox and stops cleanly if the repository exceeds `MAX_REPO_SIZE_MB` (`500 MB`), avoiding slow copies across forked elf sandboxes. A URL with credentials is cloned with its full history (item 2), so the cap counts all of it, and every elf copies all of it. Each clone has 5 minutes (`300 s`); a clone that runs longer fails with a clone error before the cap is checked.
5. **Default-branch detection.** Elves detects the repository's default branch via `symbolic-ref --short HEAD` and confirms with `for-each-ref` that the branch exists. When HEAD is detached or names a branch that does not exist (a server where only other branches were pushed), it falls back to `main` -> `master` -> first branch and checks that branch out in Santa's checkout (if the checkout fails, the job stops with an error naming the branch), so `master`, `develop`, or `trunk` repos clone and merge cleanly.
6. **Automatic stack, package manager, monorepo, and test detection.** Elves inspects `git ls-files` and common manifests (`package.json`, `pyproject.toml`, `requirements.txt`, `go.mod`, `Cargo.toml`, `pnpm-workspace.yaml`, `turbo.json`, `nx.json`) inside Santa's sandbox to infer:
   - **Languages:** Node.js, TypeScript, Python, Go, Rust.
   - **Package manager & commands:** `pnpm`, `yarn`, `bun`, `npm`, `uv`, `poetry`, `pip`, `go`, `cargo` — extracting real `install`, `test`, and `start` commands for Santa's planning prompt.
   - **Monorepos:** `workspaces`, `pnpm-workspace.yaml`, `turbo.json`, `nx.json`, or multiple nested manifests under `packages/`, `apps/`, `services/`.
   - **Missing tests:** flags repositories with no test files or placeholder `"no test specified"` scripts so Santa assigns test creation explicitly.
   - **No forced `package.json` creation:** Santa's plan validator switches to `require_package_json=False` for `--repo` jobs so non-Node repositories or repos with pre-existing manifests pass validation without spurious ownership rules.
7. **The contract lands on the default branch.** Santa commits the plan's `CONTRACT.md` on top of the upstream code before the elves branch from it. It is added with `git add -f`, so a repository whose `.gitignore` covers it (for example `*.md`) still gets the contract.
8. **Report telemetry.** The detected `RepoProfile` (`url` redacted, branch, shallow/full clone mode, stack, monorepo workspaces, commands, notes) is stored on `meta.json` / `summary.json` (`repo_info`) and rendered in both the HTML and Markdown **Repository** sections.

## Limitations on existing repositories

- Clones happen inside Archil sandboxes, so your laptop's local SSH keys and credential helpers are not forwarded unless supplied in the repository URL (never pass private tokens on shared machines).
- Private GitHub repositories require a valid remote clone credential in the URL; for public open-source repos, plain HTTPS URLs work directly. A URL with credentials is cloned with its full history, so a private repository whose history exceeds the 500 MB cap is refused even when its last 50 commits would fit, and one whose full clone takes longer than 5 minutes fails with a clone error.
- While stack inspection detects Node, Python, Go, and Rust commands for Santa, Elves' QA acceptance runner and `examples/existing-repo.md` assume HTTP endpoints reachable on Santa's sandbox port (default `3000`).
