# Elves CLI reference

Every command is run as `uv run elves <command> ...` from the repository root. Apart from the global `--version` flag, every command accepts `--env-file PATH`. The default for `--env-file` is `.env`, relative to the current directory; for `bridge` it is `./.env` when the option is not given.

## Configuration (`.env`)

| Variable | Default | Used for |
|---|---|---|
| `ARCHIL_API_KEY` | (required) | Every Archil call. |
| `ARCHIL_REGION` | `aws-us-east-1` | The Archil region for the disk and all sandboxes. |
| `ELVES_DISK_ID` | (set by `elves init`) | The shared workshop disk. |
| `ELVES_MODEL` | `sonnet` | The elf brains. |
| `ELVES_SANTA_MODEL` | `opus` | Santa's planning and repair brains. |

In the CLI process, exported environment variables override the file. The bridge and mock-elf subprocesses started by `elves run` do not inherit any `ARCHIL_*` variable. They read `ARCHIL_API_KEY` and `ARCHIL_REGION` only from the `.env` file that `elves run` passes to them, so keep these two values **in the file**.

## `elves --version`

Prints `elves <version>` and exits.

## `elves init`

Creates the shared `elves-workshop` disk and writes its id to the `ELVES_DISK_ID=` line of the `.env` file. If `ELVES_DISK_ID` is already set, it only verifies that the disk can be opened.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file to read and update. |

## `elves run [TASK]`

Hands a task to Santa and a team of elves. Pass the task either inline or with `--task-file`, not both. The command exits with status 1 unless the job ends with status `done`.

| Option | Default | Meaning |
|---|---|---|
| `TASK` | none | The coding task as inline text. |
| `--task-file PATH` | none | Read the task from a UTF-8 file of at most 20,000 characters, for example `examples/secret-santa.md`. |
| `--elves N` | `3` | Number of elves, 1-10. |
| `--repo URL` | a fresh repository | Git URL to start from. It is cloned inside Santa's sandbox, so local SSH keys and credential helpers are not available. Credentials embedded in an HTTPS URL are scrubbed from the stored remote after the clone. |
| `--mock` | off | Use scripted mock elves: no Claude calls and no Claude quota. Real Archil sandboxes are still used, and the task text is ignored in favour of a fixed tiny Node app. |
| `--keep-alive MINUTES` | `30` | How long Santa's sandbox and the app stay up after a successful run. `0` deletes Santa immediately, so the printed app URL stops working. |
| `--timeout SECONDS` | `1200` | Per-attempt timeout for each elf brain. Keep it well below 1800 seconds: elf sandboxes have a fixed 30-minute TTL. Planning and repair calls have their own fixed 600-second timeouts. |
| `--best-of N` | `1` | Reserved. Any value above 1 currently exits with an error, because best-of-N is not wired into the orchestrator. |
| `--env-file PATH` | `.env` | The `.env` file. Its absolute path is passed to every bridge and mock elf. |

At the end, the command prints `Job <id>: <status> in <N>s | app <url> | report <url>`. After a successful run, the orchestrator also prints `App:` and `Report:` lines.

## `elves watch JOB`

Shows a live view of one job: the header, the board with each agent's latest tool call, and the last 12 chat messages. It reads only the shared disk.

| Option | Default | Meaning |
|---|---|---|
| `--once` | off | Print one frame and exit. |
| `--until-done` | off | Exit when the job status becomes `done`, `failed` or `cancelled`. Without it, press Ctrl+C to exit. |
| `--interval SECONDS` | `1.5` | Refresh interval. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves jobs`

Lists the jobs stored on the workshop disk, newest first, with status, mode, task, app URL and whether a report exists.

| Option | Default | Meaning |
|---|---|---|
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves report JOB`

Rebuilds `jobs/<job>/result/report.html` from the disk, uploads it and prints a fresh seven-day share link. Older links stay valid until they expire.

| Option | Default | Meaning |
|---|---|---|
| `--markdown` | off | Print the report as Markdown to the terminal instead of publishing HTML. Nothing is uploaded or shared. |
| `--env-file PATH` | `.env` | The `.env` file. |

## `elves cleanup`

Stops and deletes sandboxes labelled `app=elves` in the configured region.

| Option | Default | Meaning |
|---|---|---|
| `--job JOB` | all jobs | Only delete the sandboxes of this job. Without `--job`, the command also deletes other running jobs and kept-alive demo apps. |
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
