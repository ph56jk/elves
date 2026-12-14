# Elves CLI reference

Every command is run as `uv run elves <command> ...` from the repository root. Every command that reads configuration accepts `--env-file PATH`; the offline `demo` command does not need or accept it. The default for `--env-file` is `.env`, relative to the current directory; for `bridge` it is `./.env` when the option is not given.

## Configuration (`.env`)

| Variable | Default | Used for |
|---|---|---|
| `ARCHIL_API_KEY` | (required) | Every Archil call. |
| `ARCHIL_REGION` | `aws-us-east-1` | The Archil region for the disk and all sandboxes. |
| `ELVES_DISK_ID` | (set by `elves init`) | The shared workshop disk. |
| `ELVES_MODEL` | `sonnet` | The elf brains. |
| `ELVES_SANTA_MODEL` | `opus` | Santa's planning and repair brains. |

In the CLI process, exported environment variables override `.env`. Brain processes (`claude`, `codex`) start with a minimal allowlisted environment that excludes `ARCHIL_*` variables; during `elves run`, the orchestrator writes the resolved Archil settings (`ARCHIL_API_KEY`, `ARCHIL_REGION`, `ELVES_DISK_ID`) into a temporary mode-`0600` file via `write_child_env_file()` and passes only its `--env-file` path to bridge and mock-elf subprocesses (removing it in `finally`). Other configuration variables in `.env` include `ELVES_SANTA_EFFORT` (default `medium`), `ELVES_ELF_EFFORT` (default `medium`), `ELVES_MAX_BRAINS` (default `8`), and `ELVES_STALL_TIMEOUT` (default `300`).

## `elves --version`

Prints `elves <version>` and exits.

## `elves demo [SNAPSHOT]`

Start here when you have no Archil key yet: replays a recorded real run on your laptop with no sandbox and no LLM call. `SNAPSHOT` is a file written by `elves export` (default: the recorded live run bundled with Elves in `elves/demo_data/`, when this copy ships one). The demo serves the snapshot through a read-only, in-memory stand-in for the Archil disk and runs the same read paths as a finished job: the shared-disk layout (`elves disk`), the chronological dashboard replay (`elves watch --replay`), claim receipts (`elves receipts`), the HTML report (`elves report`, written locally instead of uploaded) and, with `--pull`, the hardened git-bundle import (`elves pull`). Nothing is executed and every number shown is read from the recorded objects. The header says how the run used Archil (one shared disk, how many sandboxes and whether the elves were forked from Santa's, which ports were exposed); the last dashboard frame is printed in full, whatever the terminal height; the receipts count is followed by the contradicted claims, or by two verified ones and one consistent one, with a line saying what those verdicts mean. The app and dashboard links in a recording pointed at the run's own sandboxes, and its share link stops working seven days after the run. A pipe or a file gets that last frame at once instead of the timed replay, and in a legacy code page (Windows `> out.txt` or `| more`) the output is plain ASCII.

| Option | Default | Meaning |
|---|---|---|
| `SNAPSHOT` | bundled recording | A job snapshot file from `elves export` (gzip-compressed JSON, validated and size-capped before use), or a folder: its newest `*.snapshot.json.gz` by name. |
| `--speed MULTIPLIER` | none | Replay speed multiplier; when omitted, the whole recorded run plays in about 30 seconds. |
| `--no-replay` | off | Skip the animated replay; print the final dashboard frame. |
| `--report PATH` | `elves-demo-report.html` | Where to write the HTML report; a folder gets `elves-demo-report.html` inside it. Checked before the replay starts. |
| `--no-open` | off | Do not open the report in a browser (it is never opened when stdin is not a terminal). |
| `--pull DIR` | none | Also import the code the elves wrote from the recorded git bundle into `DIR` (nothing runs): `main` plus every elf branch as `origin/<branch>` (for example `origin/elf-1/store`). `DIR` must be new or empty and git must be on PATH; both are checked before the replay starts. |

## `elves init`

Creates the shared `elves-workshop` disk and writes its id to the `ELVES_DISK_ID=` line of the `.env` file. If `ELVES_DISK_ID` is already set, it only verifies that the disk can be opened. A successful init prints the three commands to try next; when the Archil key is missing or invalid, the error is followed by the three-step setup guide.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file to read and update. |

## Installing & running with `uvx`

Run Elves without a manual editable install, either from GitHub or a local checkout:

```bash
uvx --from git+https://github.com/ph56jk/elves elves --help
uv tool install git+https://github.com/ph56jk/elves
uvx --from . elves --help
```

When running outside a directory containing `.env`, pass `--env-file /path/to/.env`.

## `elves run [TASK]`

Hands a task to Santa and a team of elves. Pass exactly one task source: inline `TASK`, `--task-file`, or `--issue`. The command exits with status 1 unless the job ends with status `done`.

| Option | Default | Meaning |
|---|---|---|
| `TASK` | none | The coding task as inline text. |
| `--task-file PATH` | none | Read the task from a UTF-8 file of at most 20,000 characters, for example `examples/secret-santa.md`. |
| `--issue URL` | none | Fetch a public GitHub issue URL (`https://github.com/owner/repo/issues/N`, no token), strip escape/control characters, cap length, and turn it into the task. |
| `--elves VALUE` | `auto` | Number of elves (`1-19`) or `auto` for Santa to decide based on task complexity and Archil sandbox capacity. |
| `--team SPEC` | none | Comma-separated brain team spec, e.g. `claude:2,codex:2`. |
| `--santa BRAIN` | `claude` | Planner brain to use for Santa (hidden in `--help`; only `claude` is accepted today; any other value is rejected before a sandbox is created). |
| `--allow-contained` | off | Allow brains classified as `contained` instead of `isolated` (used if a contained adapter is enabled; `codex` is now `isolated` via `model_catalog_json`). |
| `--no-qa` | off | Skip the post-showtime QA elf. Without this flag, real (non-mock) runs check the live app with a QA elf for up to 2 rounds, with one Santa repair between them; mock runs never run it. QA findings never fail a finished job. |
| `--repo URL` | a fresh repository | Git URL to start from. It is cloned inside Santa's sandbox, so local SSH keys and credential helpers are not available. Credentials embedded in an HTTPS URL are scrubbed from the stored remote after the clone. |
| `--mock` | off | Use scripted mock elves: no Claude calls and no Claude quota. Real Archil sandboxes are still used, and the task text is ignored in favour of a fixed tiny Node app. |
| `--keep-alive MINUTES` | `30` | How long Santa's sandbox, the app, and the live dashboard stay up after a successful run. `0` deletes Santa immediately, so the printed URLs stop working. |
| `--timeout SECONDS` | `1200` | Per-attempt timeout for each elf brain (elf sandbox TTL scales via `elf_ttl_seconds(timeout)`). Planning and repair calls have their own fixed 600-second timeouts. |
| `--no-keep-awake` | off | Do not inhibit laptop sleep while waiting on the run (default is to inhibit idle sleep on Linux, macOS, and Windows best-effort, until the summary is printed and any `--notify` alert is sent). |
| `--notify TARGET` | none | Send an opt-in completion alert after the summary via `ntfy:<topic>` (POSTs to `https://ntfy.sh/<topic>`) or `telegram` (reads `ELVES_TELEGRAM_BOT_TOKEN` and `ELVES_TELEGRAM_CHAT_ID` from `.env` or environment; never pass tokens on CLI). Warn: `ntfy.sh` topics are public — use a long random topic name — and alerts include bearer app/report links when available. Delivery is best effort: a failed alert, or one skipped with Ctrl+C, prints a warning and does not change the exit status. Verified offline with mock HTTP transports. |
| `--review` | off | Run a cross-brain read-only review on each elf branch before merge (Claude reviews Codex, Codex reviews Claude; single-brain teams use another slot). Triggers at most one author revision round on `request_changes`, and skips safely on reviewer failure/timeout. Ignored with `--mock` (one warning; no reviewer runs). Verified offline only; not yet run live. |
| `--env-file PATH` | `.env` | The `.env` file to read for configuration. |

At the start of the run, the CLI prints the job id and `>> Live dashboard: https://...`. Each of the six phases gets a numbered header (`4/6 WORK · 2m 05s`) followed by short detail lines: the plan, each scheduler wave, the merge and test result, and the app URL. While Santa plans, a spinner (or, in logs, a line every 30 seconds) shows the elapsed time. At the end, `elves run` prints the "Elves run summary" box (`Status`, `QA`, `App`, `Dashboard`, `Report`, `Time`, `Phases`, `Cost`, `Stays up`, and a QR code of the app on interactive terminals).

## `elves bench [EXAMPLES]...`

Runs example tasks one after another through the same pipeline as `elves run`. After each job it reads the job's `result/summary.json`, runs the example's `acceptance` checks against the live app URL (plain HTTP requests from the laptop), and rewrites [RESULTS.md](RESULTS.md) and `docs/RESULTS.json`, so an interrupted bench keeps the jobs it finished. The command exits with status 1 unless every job ends `done` with passing tests and acceptance checks. The check format is described in `elves/acceptance.py` and at the end of every example task.

| Option | Default | Meaning |
|---|---|---|
| `EXAMPLES` | every `examples/*.md`, smallest first | Example task files to run, in order. |
| `--mock` | off | Scripted mock elves: no Claude calls. Every job builds the fixed demo app, so the mock app's own acceptance checks run instead of the example's. |
| `--elves VALUE` | `auto` | Number of elves (`1-19`) or `auto`, for every task. |
| `--team SPEC` | none | Brain team spec for every task, e.g. `claude:2,codex:2`. |
| `--allow-contained` | off | Allow brains classified as `contained`. |
| `--no-qa` | off | Skip the QA elf after each job. |
| `--keep-alive MINUTES` | `5` | How long each app stays up after its job. The acceptance checks need at least `1`; `0` skips them. |
| `--timeout SECONDS` | `1200` | Per-attempt timeout for each elf brain. |
| `--out PATH` | `docs/RESULTS.md` | Markdown results file. |
| `--json PATH` | `docs/RESULTS.json` | JSON results file (one object per job plus totals). |
| `--check-url URL` | none | Run no job: run one example's acceptance checks (with `--mock`, the mock app's) against an app that is already running, and print a `curl` command for every failure. |
| `--dry-run` | off | Run no job: validate every example's acceptance block and list its checks. Exits with status 1 when an example has none. |
| `--fail-fast` | off | Stop after the first job that does not end `done`. |
| `--env-file PATH` | `.env` | The `.env` file to read for configuration. |

## `elves hands [PROMPT]`

Safe-hands mode ([guide](SAFE_HANDS.md)): creates one labelled, TTL-limited Archil sandbox and starts Claude Code interactively with no local tools (`--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`), so the Elves MCP bridge in that sandbox is its only pair of hands. When Claude Code exits, `/work` is saved as branch `hands-snapshot` in `jobs/<job>/export/repo.bundle` (import it with `elves pull`) and the sandbox is deleted. Needs a terminal and a `claude.ai` login. The exit status is Claude Code's, `130` after Ctrl+C or SIGTERM, and `1` if the sandbox could not be deleted.

| Option | Default | Meaning |
|---|---|---|
| `PROMPT` | none | Optional first message for the Claude Code session. |
| `--print-config` | off | Print the bridge as a standard `mcpServers` JSON block on stdout (no secrets; the bridge reads `--env-file`) for another MCP client, then hold the sandbox until Enter or Ctrl+C. |
| `--repo URL` | a fresh repository | Git URL cloned into `/work` inside the sandbox (local SSH keys and credential helpers are not available there). Credentials in an HTTPS URL are scrubbed from the stored remote. |
| `--port PORT` | none | Expose this sandbox port as a public HTTPS URL and tell the model to serve on it. |
| `--ttl MINUTES` | `120` | Archil deletes the sandbox after this many minutes even if Elves cannot (`1`-`1440`). |
| `--model MODEL` | Claude Code's default | Claude model for the session (not with `--print-config`). |
| `--keep` | off | Leave the sandbox running at exit until its TTL (`elves cleanup --job JOB` deletes it sooner). With `--print-config`, return at once instead of holding the sandbox. |
| `--no-snapshot` | off | Do not save `/work` as a git bundle at exit. |
| `--no-keep-awake` | off | Do not inhibit laptop sleep while this session stays open. |
| `--env-file PATH` | `.env` | The `.env` file. With `--print-config` it must hold the same `ARCHIL_API_KEY`, `ARCHIL_REGION` and `ELVES_DISK_ID` the command used, because the other client's bridge reads only that file. |

## `elves watch JOB`

Shows a live view of one job, read only from the shared disk: a header (task, status, phase strip, wave and task-DAG progress, QA status, cost, URLs), one row per agent (brain badge, sandbox id, status, what it is doing now and its latest tool call, with calls still running marked), and the latest chat messages. At 140 columns or more the board adds task, summary and call-count columns; at 80 columns it stays compact. When the agents do not all fit the terminal's height, it keeps the busiest rows (failed, blocked, then working; Santa first until he is done) and folds the rest into one line that names them by status. A replay frame capped to the terminal also leaves out the recorded dashboard link and shortens the contained-mode line; the final frame prints both. Colours keep 3:1 contrast on light and dark terminals, and the status glyphs fall back to ASCII on legacy encodings.

| Option | Default | Meaning |
|---|---|---|
| `--once` | off | Print one frame and exit. |
| `--until-done` | off | Exit when the job status becomes `done`, `failed` or `cancelled`. Without it, press Ctrl+C to exit. |
| `--replay` | off | Replay a finished job chronologically from its recorded shared-disk timestamps (`board`, `chat`, `logs`, `meta`). |
| `--speed MULTIPLIER` | `20.0` | Playback speed multiplier when using `--replay` (for example `20` replays at 20x real time). |
| `--interval SECONDS` | `1.5` | Refresh interval (`--replay` defaults to a smoother 0.25 s step unless overridden). |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves jobs`

Lists the jobs stored on the workshop disk, newest first, with status, mode, task, app URL and whether a report exists.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves ps`

Lists active Elves sandboxes labelled `app=elves` in Archil (`name`, sandbox ID, job, agent, status, and TTL).

| Option | Default | Meaning |
|---|---|---|
| `--job JOB` | all jobs | Only list sandboxes of this job. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves disk JOB`

Displays the shared-disk object hierarchy for one job (`task.md`, `plan.json`, `meta.json`, `board/`, `chat/`, `logs/`, `result/`, and summarized `repo.git/` objects). The first line is an Archil ledger header with the recorded sandbox count (created/forked when known), minimum bridge exec/upload counts, disk object count/bytes, exposed ports, and share links.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves pull JOB [DEST]`

Imports the finished repository from the shared disk git bundle (`jobs/<job>/export/repo.bundle`, kept out of the publicly served `result/` folder, capped at 1 GiB, re-exported after QA repairs, and also exported best-effort on failure once commits exist; jobs from older versions are read from `result/repo.bundle`) into `DEST` (or `./<job>`) via `disk.get_object` and `git clone` without executing any agent code locally. The elves' branches, which the bundle holds as Santa's `refs/remotes/origin/*`, are fetched as well, so `git log origin/elf-1/store` works on the branches the report and the receipts name. Git runs with your user and system git config switched off (no filter drivers such as git-lfs, no hooks, no fsmonitor), objects are fsck-checked, trees with case-colliding paths or `.git` look-alikes are refused, symlinks are checked out as plain files (listed as warnings, flagged when they point outside the repository) and submodules are never fetched. On any failure the destination is left as it was. The pulled files are agent-written code: inspect them before running commands from the folder on your laptop.

| Option | Default | Meaning |
|---|---|---|
| `DEST` | `./<job>` | Local destination directory (must not already contain files). If `result/PATCH_NOTES.md` exists on the disk and is not already in the repo, `elves pull` writes it to `DEST/PATCH_NOTES.md` and prints its path. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves export JOB [OUT]`

Saves a finished job from the shared workshop disk to one gzip-compressed JSON snapshot that `elves demo` can replay anywhere without a key. It only reads the disk (`disk.list_objects` and `disk.get_object`): every object under `jobs/<job>/` is copied except the bare `repo.git/` internals (`export/repo.bundle` keeps the same history). Text objects pass through the same secret redaction as logs and reports; binaries such as the git bundle are copied verbatim. Each object is capped at 64 MiB and the file is written atomically; a snapshot over the 64 MiB that `elves demo` loads is refused before anything is written.

| Option | Default | Meaning |
|---|---|---|
| `OUT` | `./<job>.snapshot.json.gz` | Snapshot file to write, or a folder to put `<job>.snapshot.json.gz` in: an existing folder, or a path ending in `/` (created). |
| `--note TEXT` | empty | A short note stored in the snapshot and shown by `elves demo`. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves doctor`

Verifies brain isolation, auth safety, and sandbox bridge readiness (`claude`, `codex`, disabled CLIs). The table is followed by one line per thing to fix. Exits with status 1 when a real run could not start: Claude fails (Santa always plans with it), or another brain that is logged in fails. A brain that is only not installed, logged out or on billing-risk auth (Codex is optional) is reported with a next step but does not change the exit status. With `--brains`, every listed brain must pass. `--json` prints the raw checks; its `ok` is true only when every checked brain passed.

| Option | Default | Meaning |
|---|---|---|
| `--brains LIST` | none | Comma-separated list of brains to check (default: enabled brains). |
| `--offline` | off | Check CLI install, env filtering, and auth only without Archil probes. |
| `--json` | off | Print the doctor report as JSON. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves report JOB`

Rebuilds `jobs/<job>/result/report.html` (and `jobs/<job>/result/PATCH_NOTES.md`) from the disk, uploads them and prints a fresh seven-day share link. Older links stay valid until they expire.

| Option | Default | Meaning |
|---|---|---|
| `--markdown` | off | Print the report as Markdown to the terminal instead of publishing HTML. Nothing is uploaded or shared. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves receipts JOB`

Extracts testable claims from the job's `chat/` and `board/` records (commit SHAs, branches, test counts, file delivery, QA checks, live app URL, and board `done` status) and checks each claim against `export/repo.bundle`, `tool_logs`, `ownership_checks`, `qa_rounds`, and `summary.json`, labeling each `verified` (hard evidence: the exact claim matches recorded truth), `consistent` (only indirect evidence agrees, for example an elf's own-branch test count next to the final integration suite), `contradicted` (recorded truth disagrees), or `unverifiable` (nothing recorded to check it against). The `--json` counts include all four.

| Option | Default | Meaning |
|---|---|---|
| `--json` | off | Print the structured claim-verification report as JSON. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves say JOB MESSAGE`

Posts a high-priority message from the human operator (`you`) into an active job's shared chat on disk. Supports `@elf-N`, `@santa`, and `@all` in any case (an `@` that names no agent, such as `express@4.19` or `ops@example.com`, addresses nobody, so that message reaches every elf), caps length at 1,000 characters, strips terminal control sequences, and redacts matched secrets. Refuses non-running jobs (`done`, `failed`, `cancelled`) and missing jobs. Bridge `chat_read` surfaces human messages first with `[from the human operator]`, Santa receives them during planning/repair (the newest whole messages that fit in 2,000 characters, after a line saying how many earlier ones were left out), and `watch`, `replay`, the live dashboard, and `report` highlight them prominently. Exercised offline and on Archil with mock elves (`20261211-1037Z-live-elves-say-mock-demo`: the capture shows the operator message in the shared chat 33 s in and ends before any reply); not yet verified live with Claude Code.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves cleanup`

Stops and deletes sandboxes labelled `app=elves` in the configured region.

| Option | Default | Meaning |
|---|---|---|
| `--job JOB` | all jobs | Only delete the sandboxes of this job (see `elves jobs`). |
| `--yes`, `-y` | off | Do not ask for interactive confirmation before deleting the sandboxes of every job. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves bridge` (internal)

The MCP stdio server that Claude Code starts for one agent. Do not run it by hand except as `elves bridge --help`. Note that Claude Code starts the `elves` executable next to the Python interpreter (for example `.venv/bin/elves`), not `uv run elves`.

| Option | Default | Meaning |
|---|---|---|
| `--job JOB` | required | Job id. |
| `--agent NAME` | required | Agent name, for example `elf-1`. |
| `--sandbox ID` | required | Sandbox id this agent controls. |
| `--cwd PATH` | `/work` | Working directory inside the sandbox. |
| `--env-file PATH` | `./.env` | The `.env` file. |
| `--team NAMES` | empty | Comma-separated agent names that `@mentions` in `chat_say` may target. |
| `--read-only` | off | Expose only read-only review tools (`read_file`, `list_files`, `grep`, `chat_say`, `chat_read`); omit `bash`, `write_file`, `edit_file`, and `board_update` (a reviewer runs under another slot's name, so it would overwrite that slot's board row). |
