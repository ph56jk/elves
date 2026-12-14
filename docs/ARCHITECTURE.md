# Elves architecture

Elves is a Python 3.12/3.13 command line program that turns one coding task into a small parallel team:

- **Brains run on the laptop.** In real mode each brain is a non-interactive Claude Code process; in mock mode it is a deterministic Python process. Brains decide what to do, but they have no agent-invokable shell or file tool that acts on the laptop.
- **Hands run in Archil sandboxes.** Every agent gets its own Linux sandbox. Shell commands, tests, file writes, git commits and the final application all execute there.
- **The shared Archil disk is the workbench.** It stores job state as objects, carries chat/board/log traffic, and contains the bare git repository through which the agents exchange code.

The important consequence is that the laptop orchestrates and thinks, while untrusted or model-written code executes only inside Archil infrastructure.

```text
+--------------------------- laptop ---------------------------+
| elves CLI -> orchestrator -> Claude/mock brain processes     |
|                              | MCP stdio                     |
|                              v                               |
|                         elves bridge                         |
+------------------------------|-------------------------------+
                               | Archil API
+------------------------------|-------------------------------+
| Archil                                                       |
|   sandbox "santa"  --fork-->  sandbox "elf-1" ... "elf-N"    |
|        \                        /                /           |
|         +-- job prefix jobs/<id> mounted at /workshop --+     |
|             repo.git/ and result/ inside /workshop            |
+--------------------------------------------------------------+
```

## Components

| Module | Role |
|---|---|
| `elves/cli.py` | Typer entry point. Provides `elves init`, `run`, `hands`, `doctor`, `ps`, `disk`, `pull`, `watch`, `jobs`, `report`, `receipts`, `say`, `bench`, `cleanup`, and the internal `elves bridge` command (full option list: [CLI reference](CLI.md)). Runs preflight checks via `elves/preflight.py` and ends `elves run` with the summary box from `elves/run_summary.py`. |
| `elves/run_summary.py` | Renders the ASCII/Unicode summary box at the end of `elves run` (status, QA rounds, app, dashboard, report, time and per-phase times, cost estimate, keep-alive status, and a black-on-white QR code of the live app in interactive terminals). |
| `elves/keep_awake.py` | Best-effort idle-sleep inhibition during `elves run` and `elves hands` using `systemd-inhibit` (Linux), `caffeinate` (macOS), or `SetThreadExecutionState` (Windows), with `--no-keep-awake` opt-out and automatic cleanup on exit or `Ctrl+C`. |
| `elves/notify.py` | Opt-in completion alerts for `elves run --notify` (`ntfy:<topic>` or `telegram`), with strict target validation, env-only Telegram credentials, redirect rejection, and token redaction. |
| `elves/patch_notes.py` | Deterministic `PATCH_NOTES.md` generator built from board, commits, ownership checks, test counts, QA rounds, and optional `--repo` PR description (stored in `result/PATCH_NOTES.md`, embedded in HTML reports, and written by `elves pull`). |
| `elves/receipts.py` | Verifies agent chat and board claims (`Receipts`) against stored git bundles (`repo.bundle`), tool logs, ownership checks, QA rounds, and test counts; renders report sections/badges and `elves receipts`. |
| `elves/say.py` | Human-in-the-loop chat (`elves say JOB MESSAGE`): validates active jobs, sanitizes/redacts messages authored by `you`, prioritizes them in bridge `chat_read`, and injects them into Santa prompts. |
| `elves/review.py` | Opt-in cross-brain read-only branch review (`--review`): chooses a cross-brain reviewer when available, parses JSON verdicts, drives at most one revision round on `request_changes`, and fails open as `skipped`. |
| `elves/run_progress.py` | Progress output of `elves run`: numbered phase headers (`2/6 PLAN · 14s`), `>>` step lines, wave and test detail lines, a planning heartbeat (spinner on terminals, a line every 30 s in logs), and library warnings shown once as dim notes instead of raw stderr lines. |
| `elves/bench.py` | `elves bench`: runs example tasks one after another through `run_job`, reads each job's `result/summary.json` and `meta.json`, runs the acceptance checks against the live app URL, and writes `docs/RESULTS.md` and `docs/RESULTS.json` after every job. |
| `elves/acceptance.py` | The curl-style acceptance-check language of the `acceptance` blocks in `examples/*.md` (`METHOD /path [body] -> STATUS [assertions]`, jq-style paths, saved `$variables`) and its runner: plain HTTP requests from the laptop that report redirects instead of following them. |
| `elves/preflight.py` | Fast local preflight checks (`.env`, `ARCHIL_API_KEY`, `ARCHIL_REGION`, bridge binary, Ctrl+C cleanup guard, disk lookup/save helpers) before any sandbox is created. |
| `elves/capacity.py` | Archil account sandbox capacity preflight (`ARCHIL_DEFAULT_SANDBOX_LIMIT=20`, `MAX_ELVES=19`) and local concurrency bounds (`ELVES_MAX_BRAINS`). |
| `elves/hands.py` | Safe-hands mode (`elves hands`, [guide](SAFE_HANDS.md)): one labelled, TTL-limited sandbox as the only hands of an interactive Claude Code session (`--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`, run from an empty private directory), or `--print-config` JSON for other MCP clients. At exit it snapshots `/work` to a git bundle for `elves pull` and deletes the sandbox. |
| `elves/doctor.py` | Offline and live brain isolation verification (`claude`, `codex`, disabled adapters) reporting `isolated` vs `contained` behavior. |
| `elves/orchestrator.py` | The job state machine (`run_job`). Creates and tracks sandboxes, writes `child.env`, runs planning, drives wave execution, integrates branches, runs QA verification, starts and verifies the app, publishes the report, and performs guarded cleanup in `finally`. |
| `elves/scheduler.py` | Deterministic dependency-aware DAG scheduler (`TaskQueue`, cycle/unknown-dep validation, failure cascading) driving wave execution across elf slots. |
| `elves/santa.py` | Santa's planning and repair logic. Defines the plan JSON schema, renders prompts, extracts Claude's structured output, validates ownership/DAG rules (`depends_on`, `provides`, reserved `DASHBOARD_PORT`), retries one invalid plan, and runs Santa's repair brain. |
| `elves/qa.py` | Automated post-showtime QA elf prompt/schema/parser attributing live-app findings to owning `@elf-N` slots for up to `MAX_QA_ROUNDS = 2` repair rounds. |
| `elves/brain_runner.py` | Runs brain processes concurrently on the laptop. Builds exact Claude Code command lines, writes per-agent MCP configs, builds a minimal allowlisted environment via `clean_claude_env()` (no Anthropic tokens, no `ARCHIL_*` variables, no unrelated local secrets), checks the Claude login method, enforces timeouts/cancellation, retries the zero-tool startup flake once, and redacts stream logs. Dispatches multi-brain adapters in `elves/brains/`. |
| `elves/bridge.py` | The MCP stdio server that is the agents' only tool interface. It exposes nine tools (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, `board_update`), implements them cleanly against the sandbox or shared disk, bounds/truncates output, enforces `O_NONBLOCK`/`fstat` read caps, and writes per-tool audit events. stdout is reserved for MCP; operational logs go to stderr. |
| `elves/mock_elf.py` | Deterministic Claude stand-in. It uses the real `BridgeCore` and real sandboxes, writes a fixed dependency-free Node application, runs tests, chats, commits and pushes. Mock mode exercises the whole infrastructure without LLM calls or Claude quota. |
| `elves/workshop.py` | The shared-disk data layer. Owns job ids, object keys, JSON encoding/decoding, atomic one-file-per-chat-message writes, board state, append-only JSONL logs, results, `render_disk_tree()` for `elves disk`, and job listing. |
| `elves/pull.py` | Safely downloads `jobs/<id>/export/repo.bundle` (kept outside the publicly served `result/` folder; capped at 1 GiB) via `disk.get_object` and clones it locally with zero agent code execution: isolated git config, fsck, tree inspection before checkout, and symlinks checked out as plain files (`elves pull`). |
| `elves/ownership.py` | Compares merged branch `git diff --name-only` paths against planned `owns` rules during integration (`ownership_checks`). |
| `elves/watch.py`, `elves/watch_format.py` | Terminal live view (`elves watch`) reading shared disk state only (chat objects are fetched once, tool logs only when they grow): one row per agent with brain badge, sandbox id, status and live latest tool call, a phase strip, wave and task-DAG progress, QA status, and rows that fold to fit the terminal at 80 or 160 columns. Formatting helpers cover activity text, status glyphs with an ASCII fallback, and a palette that keeps 3:1 contrast on light and dark terminals. |
| `elves/term.py` | Makes agent-written text safe to print: strips C0/C1 control characters (ESC, BEL, OSC 52/OSC 8/CSI sequences) and wraps it in Rich `Text` so it is never parsed as markup. Used by `watch`, `jobs`, `pull`, `disk`, `doctor`, `report --markdown`, the summary box and orchestrator warnings. |
| `elves/report.py`, `elves/report_md.py`, `elves/report_styles.py` | Build self-contained HTML (`result/report.html`) and Markdown (`elves report --markdown`) reports (including SVG timeline swimlane, `git log --graph` merge graph, parsed test counts, and app QR code) and mint seven-day share links. Free text is redacted with `public_text()` and escaped; only a validated `http(s)://` `app_url` emits a clickable link. |
| `elves/report_visuals.py` | Parses pass/fail/skip counts from `node --test`, `npm test`, pytest, jest, vitest, mocha, unittest, cargo, bun, deno, `go test -v` and TAP output, and renders the inline SVG timeline swimlane (with run phases) and the colored merge graph for HTML reports. |
| `elves/snapshot.py` | Job snapshots for offline replay: `export_job_snapshot` copies `jobs/<id>/` (minus the bare `repo.git/` internals; `export/repo.bundle` keeps the history) into one secret-redacted, gzip-compressed JSON file (`elves export`), and `SnapshotDisk` serves it back read-only through the disk object API (`get_object`, `head_object`, `list_objects`; every write raises). Loading validates format, keys and sizes. |
| `elves/demo.py` | `elves demo`: replays a recorded run through `SnapshotDisk` with the same read paths a finished job uses (annotated disk layout, `watch --replay` dashboard, receipts, a locally written HTML report, optional hardened `pull`): no key, no sandbox, no LLM call. |
| `elves/archil_ledger.py` | Derives the best-effort per-job Archil ledger from recorded metadata, summaries, audited bridge logs and one recursive object listing: sandbox totals and the created/forked split implied by `spawn_mode`, minimum exec/upload counts, disk objects/bytes, exposed ports, and share links. The HTML report and `elves disk` label these as recorded lower bounds rather than exact SDK billing totals. |
| `elves/report_sample.py` | Builds a deterministic fake job and renders `docs/sample-report.html` (`uv run python -m elves.report_sample`); tests also use it for 1- and 19-elf layouts. |
| `elves/qr.py` | Generates terminal Unicode and inline SVG QR codes for validated live `app_url` endpoints. |
| `elves/live.py` | The live web dashboard. A background thread re-renders the report as `result/live.html` (plus a LIVE banner and a 3-second meta refresh) every few seconds; Santa's sandbox serves `/workshop/result` on port 8080 (`DASHBOARD_PORT`). At the end the page becomes the final report. |
| `elves/cost.py` | The Archil cost estimate: recorded sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour). Used by the report, `elves watch`, the dashboard and the summary box. Always labelled as an estimate. |
| `elves/task_loader.py` | Resolves the task from the inline argument or `--task-file` (exactly one; UTF-8; at most 20,000 characters; stripped and non-empty). |
| `elves/issue_loader.py` | Strictly parses `https://github.com/owner/repo/issues/N` URLs, fetches public GitHub issues and up to 5 comments without tokens via `httpx`, strips ANSI/control characters, enforces length bounds, and matches `--repo` origins for `--issue`. |
| `elves/repo_inspect.py` | Validates `--repo` URLs (blocking leading dashes and control characters), infers stack/package manager/monorepo/test presence from tracked files and manifests, enforces `MAX_REPO_SIZE_MB`, and formats repository context for Santa's planning prompt ([existing repo guide](EXISTING_REPOS.md)). |
| `elves/errors.py` | Turns exceptions into short, single-line, secret-redacted CLI messages with an actionable hint (`format_friendly_error()`). |
| `elves/prompts/*.md` | Prompt templates: `santa_plan.md` (planning), `elf_work.md` (each elf), `elf_review.md` (read-only peer review), `santa_integrate.md` (repair rounds), and `qa_elf.md` (QA elf). |
| `elves/archil_client.py` | Thin Archil SDK helpers: create/open/find the workshop disk, create labelled TTL-limited sandboxes with per-job `SandboxMountSpec`, retry transient `exec` connection errors, redact secrets, expose ports as full URLs, stop/delete sandboxes, and clean up by label/run token. |
| `elves/config.py`, `elves/models.py` | Supporting configuration and pydantic schemas. `config.py` loads `.env` via `dotenv_values()` and atomically updates only `ELVES_DISK_ID=` via `tempfile.mkstemp()` + `os.replace()`; `models.py` defines plan, chat, board, log, usage, metadata and result shapes. |

## Job lifecycle

The orchestrator implements the phases below. Metadata statuses visible through `elves watch` are more granular (`starting`, `planning`, `spawning`, `working`, `integrating`, `showtime`, then `done`, `failed` or `cancelled`).

### 1. INIT

1. In real Claude mode, before any sandbox is created, `claude_login_method()` runs `claude auth status` with the same minimal allowlisted environment used for brains (so Anthropic token variables are not visible to it). The job is rejected unless Claude reports `loggedIn` with `authMethod` `claude.ai`.
2. The CLI settings are validated, an Archil client and the workshop disk are opened, and a unique job id is generated. Job ids look like `20261210-0830Z-build-a-tiny-node-app`; if the minute/slug already exists, `-2`, `-3`, ... is appended.
3. `task.md` and initial `meta.json` are written to the disk.
4. Santa's sandbox is created with labels `app=elves`, `job=<job_id>`, `agent=santa`, `run=<token>`, `subdirectory=f"jobs/{job_id}"` mounted at `/workshop`, `on_timeout=delete`, and initial TTL `santa_ttl_seconds(brain_timeout, keep_alive_minutes)`.
5. Inside Santa's sandbox git is configured with a local `santa@elves.local` identity and `/workshop/result` is created.
6. The live dashboard starts (best effort; a failure only prints a warning). `index.html` and a first `live.html` are written to `jobs/<job_id>/result/`, a background thread keeps rewriting `live.html` every 3 seconds, `sandbox.run("python3 -m http.server 8080 --bind 0.0.0.0 --directory /workshop/result")` serves the folder from Santa's sandbox, and `expose_port(8080)` gives its public URL. The CLI prints `https://<hostname>/live.html` before planning starts and stores it as `dashboard_url` in `meta.json`.
7. If `--repo` was supplied, it is cloned as a bare repository from inside Santa's sandbox (so local SSH keys and git credential helpers are not available), any URL userinfo is scrubbed from the stored `origin` URL, the main branch is taken from the bare repository's `HEAD` (it may be `master`), `/work` is cloned from it, and Santa's planning prompt receives the first 200 paths of `git ls-files`. Otherwise a new bare repository is created at `/workshop/repo.git`, `/work` is initialized, seeded with `README.md` and `.gitignore`, committed, and pushed to `main`.

Every sandbox's request and deletion time is recorded (`SandboxUsage`) and kept in `meta.json` as `sandboxes`, which is what the cost estimate is computed from.

### 2. PLAN

- In `--mock` mode the plan is deterministic and ignores the task text (except in the plan summary): `elf-1` builds a tiny Node HTTP API, `elf-2` (if present) a wish-list UI, and every further elf a placeholder `src/extra_N.js` module.
- In real mode `plan_with_santa()` invokes Claude Code with `--tools ""`, `--output-format json`, `--json-schema`, `--strict-mcp-config` with an empty MCP config from a fresh temporary directory, `--disable-slash-commands`, `--no-session-persistence`, `--effort` from `ELVES_SANTA_EFFORT` (default `medium`), and the configured Santa model (`opus` by default). Each planning call has a fixed 600 second timeout.
- The answer is parsed through several possible Claude JSON envelopes, validated as a `WorkshopPlan`, and checked by `validate_plan()`: team assignments (`1-19` elves or `auto`), unique task ids that are lowercase slugs of at most 48 characters, non-empty relative non-overlapping ownership (nobody may own `CONTRACT.md`, and in real planning exactly one elf must own `package.json`), a contract of at least 80 characters, a valid port in 1-65535 (never the reserved live dashboard port `8080`), non-empty single-line printable `install`/`test`/`start` commands, and acyclic task-ID `depends_on` entries (with non-empty `provides` when another task depends on it). Santa gets one corrective retry; a timeout, an unparsable answer and a validation failure all count as a failed attempt (worst case about 2 x 600 seconds). Every attempt's duration, output tokens and turns are kept in `plan_attempts`.
- `plan.json` is written. Santa writes `CONTRACT.md` into `/work`, commits it and pushes it to the bare repository.
- The plan is announced in chat, Santa's board entry is updated, and every elf receives a `queued` board entry.

### 3. SPAWN

The elf sandboxes are prepared in parallel, preferably by forking Santa (`spawn_mode` in `summary.json` records which path ran).

**Fork (preferred, `_spawn_elves_via_fork()`).** Used when Santa's sandbox object offers `fork`, `stop` and `start`, as the `archil` 0.27 SDK does. Santa has already committed `CONTRACT.md` in `/work`. The orchestrator then:

1. stops Santa's sandbox once;
2. calls `santa.fork(name=..., labels={app, job, agent: elf-N, run}, wait=True)` for every elf slot in parallel. The labels replace Santa's, so cleanup by `agent` still works;
3. starts each fork if it came back stopped, and calls `set_timeout(elf_ttl_seconds(brain_timeout))` (`_bound_fork_lifetime()`); if that call fails, or the fork reports an `on_timeout` other than `delete`, the fork spawn fails and Elves falls back to fresh sandboxes;
4. in each fork, sets the elf's git identity and `safe.directory` and runs `git checkout -B elf-N` in the inherited `/work` clone, so there is no clone and no wait;
5. starts Santa again and restarts the dashboard's `http.server`;
6. posts `Forked myself into @elf-1 ... in N.Ns` in chat.

A fork inherits Santa's image, size and per-job `/workshop` mount.

**Fresh sandboxes (fallback, `_make_elf()`).** If stopping Santa or any fork step raises, the terminal prints a yellow `Fork spawn unavailable (...); falling back to fresh sandboxes.`, deletes any forks that were made (also any fork Archil created but never returned), and creates the elves from scratch. If Santa's sandbox does not start again, there is no fallback: the job fails (`SantaRestartError`). Each sandbox:

- is named according to Archil's lowercase DNS-like rules;
- uses `node:24-bookworm`, 2 vCPUs and 4096 MiB RAM by default;
- is labelled `app=elves`, `job=<job_id>`, `agent=<elf-N>`, `run=<token>`;
- mounts only `jobs/<job_id>` at `/workshop` and uses `max_ttl_seconds=elf_ttl_seconds(brain_timeout)`, `on_timeout=delete`;
- configures git identity and `safe.directory`;
- waits until `CONTRACT.md` is visible in the bare repository (the shared disk can need a moment to propagate);
- clones `/workshop/repo.git` into `/work`, checks out the main branch, then creates branch `elf-N`.

See [ARCHIL_NOTES.md](ARCHIL_NOTES.md) for fork SDK semantics, lifetime bounds, and live measurements.

### 4. WORK

The plan's tasks run in **dependency waves** (`_execute_task_waves()` with `scheduler.TaskQueue`).

- **Waves.** A task becomes ready only when every task in its `depends_on` has completed. Each wave runs the ready tasks on free elf slots at once.
- **Between waves.** When a later task depends on one of the wave's finished branches, Santa merges every branch that wave finished into the main branch (a conflict there fails the job; the repair round runs only at the final integration), and the next wave's slots are reset onto that merged main before their brains start.
- **Real plans (`soft_cross_elf=True`).** They connect tasks through `depends_on` (`santa._validate_handoffs()`). `run_job` passes `soft_cross_elf=True` (the `TaskQueue` class itself defaults to hard waves, `False`), so cross-elf `depends_on` edges act as soft handoffs so distinct elf slots start concurrently in Wave 1 and pull prerequisite commits via chat + `/workshop/repo.git`; a 3-task plan on 3 elves (such as Runs `#8` and `#9`) finishes in a single parallel wave, while extra waves run when tasks outnumber free elf slots (for example, 8 tasks across 6 elves in Run `#10`) or when `soft_cross_elf=False`. A soft handoff lets a dependent merge a branch before that attempt is known to succeed, so before Santa merges a finished task it checks that the task's branch holds no commit of another task's attempt that is not merged (`_branches_holding`: a commit the two branches share is that attempt's own unless main, a branch that will be merged or a branch of that task's upstreams has it too; every merge base is checked, `git merge-base --all`). Siblings that merged the same finished upstream, or a retry that resumed its own attempt, therefore hold nothing of a failed teammate. A wave's failures settle before any of its tasks is checked, so a task that merged a teammate it does not depend on is checked after that teammate failed. Its successes are then judged together before any is merged (`_settle_held_attempts`): setting one aside discards its branch for every teammate, so the check repeats over the tasks still accepted until a pass sets nothing more aside, and the plan's task order cannot decide what is merged. The one shape left uncaught is an upstream that merged its own dependent's branch. A task that merged a same-wave attempt which then failed runs again on a fresh branch on top of the upstream's retry (`TaskQueue.requeue`, not counted against its own retry), and its prompt names the branches never to merge; holding an attempt discarded in an earlier wave fails the attempt. A dependent that merged nothing of it (the upstream was rate-limited before pushing, say) is merged as it is, and a final upstream failure blocks its dependents.
- **Mock plans.** They have no dependencies, so all mock elves run in one wave on branches named `elf-N`.

Within a wave, one brain process per elf is started concurrently on the laptop.

Real mode uses a Claude Code command equivalent to:

```text
claude -p <prompt> --tools "" --mcp-config <mcp-elf-N.json> --strict-mcp-config \
  --allowedTools "mcp__elves__*" --model sonnet --output-format stream-json --verbose
```

The prompt tells the elf which files it owns, includes the full contract, requires chat/board updates, tests on its own branch, and a final `git push origin elf-N`. Built-in Claude tools are disabled; the only available tools are the nine MCP bridge tools. The MCP config starts `<python-bin-dir>/elves bridge --job ... --agent ... --sandbox ... --cwd /work --env-file <absolute .env path>` (the `elves` executable next to the running Python interpreter, for example `.venv/bin/elves`), so every tool call is bound to that elf's own sandbox.

Mock mode starts `python -m elves.mock_elf` instead. A mock elf deliberately uses the same bridge operations: read `CONTRACT.md`, write its files, run its tests, chat, commit and push.

Both the bridge and the mock elf run with the minimal brain environment, which excludes `ARCHIL_*` variables. During `elves run`, the orchestrator writes the resolved Archil settings (`ARCHIL_API_KEY`, `ARCHIL_REGION`, `ELVES_DISK_ID`) to a private mode-`0600` temporary file (`child.env` inside `brain_dir`) via `write_child_env_file()` and passes its `--env-file` path to every bridge and mock elf, then deletes the directory in `finally`. So exported `ARCHIL_*` values work in `elves run` without exposing credentials to brain processes.

The brain runner captures stream-json, counts tool calls, redacts output, appends `tool_use` and final `result` stream events (with `kind="stream"`, which the reports do not show) to `logs/<agent>.jsonl`, enforces the per-brain timeout (default 1200 seconds per elf attempt), supports cancellation, and retries once with a fresh full timeout if Claude finished without calling any tool (a known first-run MCP startup flake). A failed attempt (brain error, no push, or a branch holding commits Santa will not merge) is retried once on a fresh branch, on another brain kind when the team has one, and a dependent set aside for merging a teammate's failed same-wave attempt runs again without using its retry; the summary records each turned-down attempt as failed, with the reason. The job fails when a task's last attempt fails, after blocking its dependents; branches merged between earlier waves stay in main. Per-elf `exit_code`, `seconds`, `tool_calls`, `retries`, `tasks`, and `error` are stored in `result/summary.json` under `elf_results`.

### 5. INTEGRATE

Integration happens in Santa's sandbox, in `/work`:

1. `git fetch origin`.
2. Santa records the commits on each `origin/elf-N` branch.
3. Before each merge the orchestrator checks that `refs/remotes/origin/elf-N` exists; if an elf never pushed, the job fails with `elf-N did not push origin/elf-N; nothing to merge`. It then runs the **ownership guard** (`ownership.evaluate_ownership()`): the branch's `git diff --name-only` against its merge base is compared with the task's `owns` paths and recorded in `ownership_checks`. A violation is posted in chat and shown in the report, but it does not block the merge.
4. Each elf branch is merged into the main branch with `git merge --no-ff` and a shell-quoted message `Merge elf-N (<task id>)`.
5. If a merge conflicts in real mode, the orchestrator starts a Santa repair round. A failed merge that leaves no merge in progress and no unmerged files is not a conflict and fails the job immediately. The repair brain is a Claude process (the Santa model, fixed 600 second timeout, retried once after zero tool calls) whose MCP bridge is pointed at Santa's sandbox. It inspects the conflict, edits files, commits the resolution and reports in chat. The orchestrator verifies that no unmerged files remain and commits a leftover `MERGE_HEAD` itself.
6. After every merge the orchestrator requires a clean worktree (`git status --porcelain` empty) and that `origin/elf-N` is an ancestor of `HEAD`.
7. After all branches are merged, it runs the plan's `install` command and then its `test` command (300 second timeout each).
8. Install/test failures also trigger Santa repair rounds in real mode. There are at most **two** repair rounds total (`MAX_HEAL_ROUNDS = 2`) across merge conflicts and test failures. Mock mode does not repair; it fails fast because its output is deterministic. After a test repair round the worktree and current branch are **not** re-verified, so a repair that is not committed on `main` is not detected (see SECURITY.md, P1-2).
9. The test summary (`report_visuals.parse_test_counts()`) of the last test run is parsed into `test_counts` (passed, failed and skipped).
10. When tests pass, Santa's integration commits and `git log --graph --oneline --decorate -n 30` (`merge_graph`) are recorded, and `main` is pushed back to the bare repository.
11. The orchestrator runs `git bundle create /workshop/export/repo.bundle --all` in Santa's `/work` (best effort; a failure prints a warning), outside the publicly served `result/` folder, and re-exports it after QA repairs. `elves pull` downloads this bundle later.

### 6. SHOWTIME

1. The plan's `start` command is launched inside Santa's sandbox with `sandbox.run(...)` as a background process.
2. The orchestrator probes `http://127.0.0.1:<port>/` from inside the sandbox in a loop of up to 25 attempts, sleeping one second between attempts. Any HTTP status below 500 counts as listening, because an API-only app may legitimately return 404 for `/`.
3. For a positive `keep_alive` value (the CLI default is 30 minutes), the orchestrator calls `sandbox.set_timeout(keep_alive_minutes * 60)` best-effort (a failure only prints a warning) and disconnects the process handle so the app keeps running after the CLI exits. This happens last in SHOWTIME, after the public URL check (step 5) and the QA elf (step 7).
4. `sandbox.expose_port(port)` returns a bare hostname; `expose_port_url()` normalizes it to `https://<hostname>`.
5. Unless disabled by tests, the laptop performs an HTTP GET against the public URL with retries.
6. The URL is stored in `meta.json`/the result, and announced in chat and on the board.
7. **QA elf** (real mode, unless `--no-qa`): `_run_qa_loop()` runs a Claude QA brain (`elves/prompts/qa_elf.md`, structured JSON output, 300 s timeout) whose MCP bridge points at Santa's sandbox. It checks the public URL and posts its findings as `qa-elf`, attributed to the owning `@elf-N`. If it fails, Santa gets one repair round (counted in `heal_rounds`). Then install, test, push, re-export the bundle, restart the app, and run a second QA round (`MAX_QA_ROUNDS = 2`). QA problems are recorded in `qa_rounds` but never fail the job.
8. The job status becomes `done`.

### 7. CLEANUP

Cleanup is in the orchestrator's `finally` path and runs **before** the report is published, so sandboxes stop costing money as early as possible and the report sees their real lifetimes. It is deliberate and layered:

- a cancel event is set so running brain processes terminate instead of waiting for their full timeout, and the dashboard thread stops refreshing;
- elf sandboxes are stopped and deleted in parallel (`safe_delete_sandbox()` retries transient and `409`/conflict delete errors);
- Santa's sandbox is also stopped and deleted, except after a successful run with positive `--keep-alive`, when it intentionally remains (serving the app and the dashboard) until Archil's timeout deletes it;
- the job's labels are then reconciled inside an interrupt-protected section: `cleanup_job_sandboxes()` lists sandboxes matching `app=elves, job=<job_id>` (scoped to `run=<token>`) and deletes leftovers in up to four rounds; every sandbox that is gone gets its end time recorded, a kept Santa is recorded with its keep-alive window so the estimate shows it separately, and any survivors are printed and recorded as `remaining_sandboxes` in `summary.json`;
- SIGINT and SIGTERM both lead through the same guarded `finally` cleanup path in the main thread;
- every sandbox still has `on_timeout=delete` as the infrastructure-level safety net, and `elves cleanup` can delete anything left behind by selecting labels `app=elves` and optionally `job=<id>`.

### 8. REPORT, FINAL DASHBOARD AND SUMMARY

Success, failure and cancellation all attempt to leave a report (after cleanup, so it reflects true sandbox lifetimes):

1. The cost estimate is computed and `summary.json` (with a `cost_estimate` block) and final metadata are written.
2. `publish_report()` reads task, metadata, plan, summary, board, chat and tool logs back from the disk.
3. It renders a self-contained HTML report and writes it twice: to `jobs/<id>/result/report.html` for the dashboard, and to `shared-reports/<id>/report.html`, outside the prefix every sandbox of the job mounts, so no elf can swap the published page. `disk.share(..., expires_in=604800)` signs that second copy (seven days), and the URL is stored in both `meta.json` and `summary.json`.
4. Report failure is non-fatal.
5. Final `summary.json` (now including `report_s`, `total_s` and `remaining_sandboxes`) and `meta.json` are written, then `live.html` is replaced by the final report without the refresh tag. `brain_dir` (`child.env` + MCP configs) is removed last, in a `finally` that also runs when a second Ctrl+C or a SIGTERM ends the cleanup early.
6. `elves run` prints the summary box (`print_run_summary`): status, app URL, dashboard URL, report link, time and the cost estimate. URLs to a deleted Santa are marked offline.

`elves report <job>` can later rebuild the HTML from the disk and mint a fresh seven-day link; `elves report <job> --markdown` prints a Markdown version to the terminal without publishing anything.

## Timeouts and lifetimes

| What | Limit | Where it is set |
|---|---|---|
| `claude auth status` preflight | 30 s | `brain_runner.claude_login_method()` |
| Santa planning call | 600 s per call, at most 2 calls | `santa.plan_with_santa()` |
| Elf wait for `CONTRACT.md` in the bare repo (fresh-sandbox fallback only) | 40 polls, 1 s apart | `orchestrator._make_elf()` |
| Fork spawn git setup per elf | 90 s | `orchestrator._fork_one_elf()` |
| Elf brain | `--timeout` (default 1200 s) per attempt; one retry with a fresh timeout after zero tool calls | `cli.run`, `brain_runner.run_brain()` |
| Santa repair brain | 600 s per round, at most 2 rounds (each can be retried once after zero tool calls) | `orchestrator._integrate()` |
| Each merge / `install` / `test` command | 120 s / 300 s / 300 s | `orchestrator._integrate()` |
| Bridge `bash` tool | 120 s by default; agent-chosen timeout capped at 600 s | `bridge.BridgeCore.bash()` |
| App start probe | 25 attempts, 1 s apart | `orchestrator._wait_for_app()` |
| Public URL check | 6 tries, 2 s apart | `orchestrator.http_check()` |
| QA elf | 300 s per round, at most 2 rounds with at most 1 Santa repair between them | `orchestrator._run_live_qa()`, `_run_qa_loop()` |
| Elf sandbox | `elf_ttl_seconds(brain_timeout)` = `max(1800, 2 * brain_timeout + 600)` s | `orchestrator.elf_ttl_seconds()` |
| Santa sandbox | `santa_ttl_seconds(brain_timeout, keep_alive_minutes)` s, then `set_timeout(keep_alive * 60)` once the app answers | `orchestrator.santa_ttl_seconds()` |
| Report share link | 604800 s (7 days) | `report.SHARE_SECONDS` |

`elf_ttl_seconds(brain_timeout)` automatically gives an elf sandbox enough headroom for both `--timeout` attempts plus setup slack, and `santa_ttl_seconds()` covers the worst-case pipeline plus `--keep-alive`.

## Exact shared-disk layout

The control-plane state uses Archil disk object keys under `jobs/<id>/`. Inside every sandbox, `SandboxMountSpec(disk=disk, path="/workshop", subdirectory=f"jobs/{job_id}")` mounts only that job's prefix at `/workshop`, so its bare git repository and served result folder appear as `/workshop/repo.git` and `/workshop/result`.

```text
jobs/<id>/
├── task.md                         # Markdown: "# Task" plus the original user task
├── plan.json                       # validated WorkshopPlan JSON
├── meta.json                       # JobMetadata JSON, rewritten as status changes
├── repo.git/                       # bare git repository, visible as /workshop/repo.git
│   ├── objects/                    # git object database (implementation detail of git)
│   └── refs/                       # branch refs such as main and elf-N
├── board/
│   ├── santa.json                  # one JSON object per agent, last write wins
│   ├── elf-1.json
│   └── elf-N.json
├── chat/
│   ├── <epoch_ms>-santa.json       # exactly one chat message per object
│   ├── <epoch_ms>-elf-1.json
│   └── <epoch_ms>-elf-N.json
├── logs/
│   ├── santa.jsonl                 # append-only JSON Lines audit/stream events
│   ├── elf-1.jsonl
│   └── elf-N.jsonl
├── export/
│   └── repo.bundle                 # git bundle of every ref in Santa's /work (elves pull); kept out of the served result/
└── result/                         # served on port 8080 by Santa's sandbox while it is alive
    ├── summary.json                # machine-readable final outcome
    ├── report.html                 # self-contained human-readable report
    ├── live.html                   # live dashboard page; the final report once the job ends
    └── index.html                  # redirects the bare dashboard URL to live.html

shared-reports/<id>/report.html     # the copy disk.share() signs; outside jobs/<id>/, so no sandbox mounts it
```

### Object contents

- `task.md`: the original task text written once at INIT.
- `plan.json`: `summary`, `contract`, `tasks`, `integration`. Each task has `id`, `agent`, `title`, `instructions`, `owns`, `depends_on` (task ids that must finish first) and `provides` (what it hands to downstream tasks); integration has `install`, `test`, `start` and `port` (3000; 8080 is reserved for the live dashboard).
- `meta.json`: `job_id`, `task`, `created_at`, `mode` (`mock` or `claude`), `elves_count`, `team`, `contained_brains`, `status`, optional `app_url`, `santa_sandbox_id`, `duration_seconds`, `tests_passed`, `report_url`, `dashboard_url`, `wave` and `task_states` (the scheduler wave and each task's state, for `elves watch`), and `sandboxes`: one `SandboxUsage` per sandbox (`agent`, `sandbox_id`, `vcpu`, `mem_mib`, `started_ms`, `ended_ms` or null while running, `max_ttl_seconds`, `keep_alive_seconds`).
- `board/<agent>.json`: `agent`, `status`, `summary`, `updated_ms`, and optionally `task_id`, `title`, and `brain` when written by the orchestrator.
- `chat/<ms>-<agent>.json`: `ts_ms`, `agent`, `message`, and a sorted unique `mentions` list extracted from `@name` tokens. A single object put is atomic, so there is no need for a mutable chat log file or locking. Timestamps are made strictly increasing per writer process.
- `logs/<agent>.jsonl`: one JSON object per line with `ts_ms`, `agent`, `tool`, `duration_ms`, `ok`, `args` and optional `error`. Bridge audit entries omit `kind` (readers treat the pydantic default as `tool`); brain-runner stream entries explicitly use `kind="stream"`.
- `result/summary.json`: `status`, `error`, `app_url`, `tests_passed`, `merged_branches`, `merge_conflicts`, `heal_rounds` (repair rounds, including a QA repair), `sandboxes_used`, `spawn_mode` (`fork` or `create`), `bundle_key`, `ownership_checks`, `test_counts`, `merge_graph`, `commits_by_agent`, `step_timings` (`init_s`, `plan_s`, `spawn_s`, `work_s`, `integrate_s`, `showtime_s`, `report_s`, `total_s`), `duration_seconds`, `keep_alive_minutes`, `elf_results` (per elf: `ok`, `exit_code`, `seconds`, `tool_calls`, `retries`, `error`, `brain`, `brain_kind`, `stalled`, `rate_limited`, `rate_limit_reason`, `attempts`), `plan_attempts`, `team`, `contained_brains`, `contained_dir_checks`, `contained_dir_clean`, `qa_rounds`, `cost_estimate` (`usd`, `keep_alive_usd`, `sandbox_minutes`, the two rates and a note that it is an estimate), `remaining_sandboxes`, plus `report_url` and `report_generated_at` added by `publish_report()`. Santa's repair-brain results are not stored. (`test_output` is kept in the in-memory `RunResult` but is not currently written to this object.) No CLI command prints this object; read it through the Archil disk API.
- `result/report.html`: rendered HTML report. It is derived only from disk state, so it can be regenerated after the processes and most sandboxes are gone.

Nothing in Elves deletes old job objects (there is no `elves rm`), so the workshop disk grows with every run; `elves jobs` intentionally lists legacy jobs even if they predate `meta.json`.

## Git synchronization through the shared disk

After any optional initial clone from `--repo`, there is no central git daemon and no requirement for GitHub. The shared disk itself is the git transport used for synchronization:

1. Santa creates or clones the **bare** repository at `/workshop/repo.git` (corresponding to `jobs/<id>/repo.git` on the disk).
2. Santa also keeps a non-bare working clone at `/work` in Santa's sandbox.
3. Every elf sandbox mounts the same job folder. A forked elf inherits a copy of Santa's `/work` clone (whose `origin` is `/workshop/repo.git`); on the fresh-sandbox fallback, the elf clones from that path into its own `/work`.
4. Each elf works on branch `elf-N` and pushes that branch to `origin`, where `origin` is the shared bare repository.
5. Santa fetches `origin`, merges `origin/elf-N` branches, adds repair commits when necessary, and pushes the integrated main branch back to the bare repository.
6. Because the pushes write into a repository stored on the shared disk, every sandbox sees the same refs and objects without any additional synchronization service.

On the fresh-sandbox fallback, the initial wait for `CONTRACT.md` in each elf is deliberate: it tolerates short propagation delays before the freshly created bare repository becomes visible in other sandboxes. Between waves, a reused slot waits until the merged main commit is visible in `origin` before it resets onto it. Ownership disjointness is planned and validated so parallel branches usually merge cleanly, but the merge/repair phase does not depend on perfect behavior by the agents.

## Measured timings

These are measurements recorded in `docs/ARCHIL_NOTES.md` on 2026-12-10 with `archil 0.27.0`, `mcp 2.3.0` and Claude Code `2.1.341`. They are client-side timings and include the round trip to the sandbox; they are useful order-of-magnitude numbers, not service-level guarantees.

| Operation | Measured time |
|---|---:|
| Sandbox create to ready | 0.84 s - 1.64 s |
| Bridge process start to MCP `initialize` reply | about 1.65 s |
| First smoke-run brain end to end | about 9 s |
| First `bash` call (`echo` + `node --version`) | 1737 ms |
| Warm `bash` call (`node hello.js`) | 572 ms |
| `write_file` | 719 ms |
| `read_file` | 469 ms |
| `edit_file` (download + upload) | 937 ms |
| `list_files` | 490 ms |
| `grep` | 496 ms |
| `chat_say` | 497 ms (247 ms in the smoke run) |
| `chat_read` | 723 ms |
| `board_update` | 492 ms |

The notes also record two real-world flakes that shaped the implementation: a first brain occasionally connected before its MCP tools were ready, and a sandbox `exec` sometimes raised a transient closed-connection error. The current code retries the brain once when it made zero tool calls and retries transient `exec` connection errors with exponential backoff; it does not retry ordinary non-zero command exits.

## Sequence of one job

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CLI as CLI + orchestrator (laptop)
    participant SBrain as Santa brain (laptop)
    participant EBrain as Elf brains (laptop)
    participant BR as MCP bridge processes (laptop)
    participant SS as Santa sandbox (Archil)
    participant ES as Elf sandboxes (Archil)
    participant D as Shared Archil disk

    U->>CLI: elves run "task" [--elves N]
    CLI->>D: write task.md and meta.json
    CLI->>SS: create labelled TTL-limited sandbox, mount /workshop
    CLI->>D: write result/index.html and result/live.html (then every 3 s from a thread)
    CLI->>SS: sandbox.run(http.server on result/), expose_port(8080)
    CLI-->>U: live dashboard URL
    CLI->>SS: initialize or clone bare repo.git; seed and push main

    alt real Claude mode
        CLI->>SBrain: planning prompt, no tools, JSON schema
        SBrain-->>CLI: WorkshopPlan JSON
        CLI->>CLI: validate ownership and integration rules
    else mock mode
        CLI->>CLI: build deterministic mock plan
    end

    CLI->>D: write plan.json, chat announcement, board rows
    CLI->>SS: write CONTRACT.md, commit and push it

    alt fork spawn (preferred)
        CLI->>SS: stop Santa
        par fork each elf
            CLI->>SS: santa.fork(name, labels agent=elf-N)
            SS-->>ES: elf-N starts from a copy of Santa's /work
            CLI->>ES: set_timeout, git identity, checkout -B elf-N
        end
        CLI->>SS: start Santa, restart the dashboard server
    else fallback: fresh sandboxes
        par prepare each elf
            CLI->>ES: create sandbox elf-N
            ES->>D: read the bare repo through the /workshop mount
            ES->>ES: clone it into /work, checkout main, create branch elf-N
        end
    end

    loop each dependency wave
        par run each ready task's brain
            CLI->>EBrain: start Claude or mock brain for elf-N
            EBrain->>BR: MCP tool call
            BR->>ES: exec command or transfer file in elf-N sandbox
            BR->>D: write chat/board entries and audit logs
            ES->>D: write git objects/refs by pushing the task branch
            EBrain-->>CLI: stream-json result
        end
        CLI->>SS: merge prerequisite branches needed by the next wave, push main
    end

    CLI->>SS: git fetch; ownership guard; merge each remaining branch
    CLI->>SS: run install command and test command

    opt merge conflict or failing tests in real mode (max 2 rounds)
        CLI->>SBrain: repair prompt with redacted failure details
        SBrain->>BR: MCP tool call for Santa sandbox
        BR->>SS: inspect, edit, commit, rerun install/tests
    end

    CLI->>SS: push integrated main; git bundle create export/repo.bundle
    CLI->>SS: sandbox.run(start command)
    CLI->>SS: probe local port, then expose_port(port)
    SS-->>CLI: public hostname

    opt real mode QA (unless --no-qa, max 2 rounds)
        CLI->>BR: QA elf brain (laptop) checks the public URL through a bridge on Santa's sandbox
        CLI->>SBrain: one Santa repair if QA found problems, then restart the app
    end
    CLI->>ES: stop and delete elf sandboxes

    alt successful demo with positive keep-alive
        Note over SS: Santa sandbox remains until its Archil timeout, keeping the app and dashboard reachable
    else normal cleanup
        CLI->>SS: stop and delete Santa sandbox
    end
    CLI->>D: write meta.json and result/summary.json with sandbox lifetimes and cost estimate
    CLI->>D: write result/report.html and create 7-day share link
    CLI->>D: rewrite final result/summary.json and meta.json; replace live.html with the final report
    CLI-->>U: summary box: status, app, dashboard, report, time, cost estimate
```
