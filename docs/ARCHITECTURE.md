# Elves architecture

Elves is a Python 3.12 command line program that turns one coding task into a small parallel team:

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
|   sandbox "santa"      sandbox "elf-1"      sandbox "elf-N"  |
|        \                    /                    /           |
|         \                  /                    /            |
|          +------- shared disk mounted at /workshop --------+ |
|          jobs/<id>/... and jobs/<id>/repo.git              |
+--------------------------------------------------------------+
```

## Components

| Module | Role |
|---|---|
| `elves/cli.py` | Typer entry point. Provides `elves init`, `run`, `watch`, `jobs`, `report`, `cleanup`, and the internal `elves bridge` command. Loads `.env`, checks configuration, and ends `elves run` with the summary box from `elves/run_summary.py` (status, app, dashboard, report, time, cost estimate). |
| `elves/orchestrator.py` | The job state machine. Creates and tracks sandboxes, seeds the repository, starts planning and worker brains, integrates branches, starts and verifies the app, publishes the report, and performs cleanup in a `finally` block. |
| `elves/santa.py` | Santa's planning and repair logic. Defines the plan JSON schema, renders prompts, extracts Claude's structured output, validates ownership rules, retries one invalid plan, and runs Santa's repair brain. |
| `elves/brain_runner.py` | Runs brain processes concurrently on the laptop. Builds exact Claude Code command lines, writes per-agent MCP configs, strips Anthropic token environment variables, checks the Claude login method, enforces timeouts/cancellation, retries the zero-tool startup flake once, and redacts stream logs. |
| `elves/bridge.py` | The MCP stdio server that is the agents' only tool interface. It exposes nine tools (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, `board_update`), implements them against the agent's sandbox or the shared disk, truncates large outputs, and writes per-tool audit events. stdout is reserved for MCP; operational logs go to stderr. |
| `elves/mock_elf.py` | Deterministic Claude stand-in. It uses the real `BridgeCore` and real sandboxes, writes a fixed dependency-free Node application, runs tests, chats, commits and pushes. Mock mode exercises the whole infrastructure without LLM calls or Claude quota. |
| `elves/workshop.py` | The shared-disk data layer. Owns job ids, object keys, JSON encoding/decoding, atomic one-file-per-chat-message writes, board state, append-only JSONL logs, results, and job listing. |
| `elves/watch.py` | A Rich terminal dashboard for one job. It reads only the shared disk (metadata, board, chat and latest tool logs), so it can watch a run without attaching to any sandbox or brain process. |
| `elves/report.py` | Builds `result/report.html`, a single self-contained escaped HTML page with inline CSS and no external assets, uploads it to the disk and creates a seven-day share link. |
| `elves/live.py` | The live web dashboard. A background thread re-renders the report as `result/live.html` (plus a LIVE banner and a 3-second meta refresh) every few seconds; Santa's sandbox serves the `result/` folder on port 8080. At the end the page becomes the final report. |
| `elves/cost.py` | The Archil cost estimate: recorded sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour). Used by the report, `elves watch`, the dashboard and the summary box. Always labelled as an estimate. |
| `elves/archil_client.py` | Thin Archil SDK helpers: create/open the workshop disk, create labelled TTL-limited sandboxes, retry transient `exec` connection errors, redact secrets, expose ports as full URLs, stop/delete sandboxes, and clean up by label. |
| `elves/config.py`, `elves/models.py` | Supporting configuration and pydantic schemas. `config.py` loads `.env` and updates only the `ELVES_DISK_ID=` line; `models.py` defines the plan, chat, board, log, metadata and result shapes. |

## Job lifecycle

The orchestrator implements the phases below. Metadata statuses visible through `elves watch` are more granular (`starting`, `planning`, `spawning`, `working`, `integrating`, `showtime`, then `done`, `failed` or `cancelled`).

### 1. INIT

1. In real Claude mode, before any sandbox is created, `claude_login_method()` runs `claude auth status` with Anthropic token variables removed. The job is rejected unless Claude reports a `claude.ai` subscription login.
2. The CLI settings are validated, an Archil client and the workshop disk are opened, and a unique job id is generated. Job ids look like `20261210-0830Z-build-a-tiny-node-app`; if the minute/slug already exists, `-2`, `-3`, ... is appended.
3. `task.md` and initial `meta.json` are written to the disk.
4. Santa's sandbox is created with labels `app=elves`, `job=<job_id>`, `agent=santa`, a mounted `/workshop` disk, `on_timeout=delete`, and an initial TTL of `max(1800, (keep_alive_minutes + 20) * 60)` seconds.
5. Inside Santa's sandbox git is configured with a local `santa@elves.local` identity and `/workshop/jobs/<job_id>/result` is created.
6. The live dashboard starts (best effort; a failure only prints a warning). `index.html` and a first `live.html` are written to `jobs/<job_id>/result/`, a background thread keeps rewriting `live.html` every 3 seconds, `sandbox.run("python3 -m http.server 8080 --bind 0.0.0.0 --directory /workshop/jobs/<job_id>/result")` serves the folder from Santa's sandbox, and `expose_port(8080)` gives its public URL. The CLI prints `https://<hostname>/live.html` before planning starts and stores it as `dashboard_url` in `meta.json`.
7. If `--repo` was supplied, it is cloned as a bare repository; otherwise a new bare repository is created at `/workshop/jobs/<job_id>/repo.git`, `/work` is initialized, seeded with `README.md` and `.gitignore`, committed, and pushed to `main`.

Every sandbox's request and deletion time is recorded (`SandboxUsage`) and kept in `meta.json` as `sandboxes`, which is what the cost estimate is computed from.

### 2. PLAN

- In `--mock` mode the plan is deterministic: a tiny Node HTTP API plus UI and optional independent extra modules.
- In real mode `plan_with_santa()` invokes Claude Code with `--tools ""`, `--output-format json`, `--json-schema`, `--strict-mcp-config` with an empty MCP config, `--disable-slash-commands`, `--no-session-persistence`, `--effort` from `ELVES_SANTA_EFFORT` (default `medium`) and the configured Santa model (`opus` by default). The prompt includes the task and the starting repository tree and asks for a terse contract and a dependency chain between the elves.
- The answer is parsed through several possible Claude JSON envelopes, validated as a `WorkshopPlan`, and checked for exact elf assignments, unique task ids, non-overlapping ownership, valid relative paths, a sufficiently specific contract, valid port and non-empty start/test commands, and acyclic task-ID `depends_on` entries (real runs also require connected handoffs and non-empty `provides`). Santa gets one corrective retry; a second invalid answer fails the job. Every attempt's duration, output tokens and turns are kept in `plan_attempts`.
- `plan.json` is written. Santa writes `CONTRACT.md` into `/work`, commits it and pushes it to the bare repository.
- The plan is announced in chat, Santa's board entry is updated, and every elf receives a `queued` board entry.

### 3. SPAWN

All elf sandboxes are created and prepared in parallel. Each sandbox:

- is named according to Archil's lowercase DNS-like rules;
- uses `node:24-bookworm`, 2 vCPUs and 4096 MiB RAM by default;
- is labelled `app=elves`, `job=<job_id>`, `agent=<elf-N>`;
- mounts the same disk at `/workshop` and has `max_ttl_seconds=1800`, `on_timeout=delete`;
- configures git identity and `safe.directory`;
- waits until `CONTRACT.md` is visible in the bare repository (the shared disk can need a moment to propagate);
- clones `/workshop/jobs/<job_id>/repo.git` into `/work`, checks out the main branch, then creates branch `elf-N`.

### 4. WORK

One brain process per elf is started concurrently on the laptop.

Real mode uses a Claude Code command equivalent to:

```text
claude -p <prompt> --tools "" --mcp-config <mcp-elf-N.json> --strict-mcp-config \
  --allowedTools "mcp__elves__*" --model sonnet --output-format stream-json --verbose
```

The prompt tells the elf which files it owns, includes the full contract, requires chat/board updates, tests on its own branch, and a final `git push origin elf-N`. Built-in Claude tools are disabled; the only available tools are the nine MCP bridge tools. The MCP config starts `elves bridge --job ... --agent ... --sandbox ...`, so every tool call is bound to that elf's own sandbox.

Mock mode starts `python -m elves.mock_elf` instead. A mock elf deliberately uses the same bridge operations: read `CONTRACT.md`, write its files, run its tests, chat, commit and push.

The brain runner captures stream-json, counts tool calls, redacts output, appends stream events to `logs/<agent>.jsonl`, enforces the per-brain timeout, supports cancellation, and retries once if Claude finished without calling any tool (a known first-run MCP startup flake). Any failed elf fails the job.

### 5. INTEGRATE

Integration happens in Santa's sandbox, in `/work`:

1. `git fetch origin`.
2. Santa records the commits on each `origin/elf-N` branch.
3. Each elf branch is merged into the main branch with `git merge --no-ff`.
4. If a merge conflicts in real mode, the orchestrator starts a Santa repair round. The repair brain is a Claude process whose MCP bridge is pointed at Santa's sandbox. It inspects the conflict, edits files, commits the resolution and reports in chat. The orchestrator verifies that no unmerged files remain.
5. After all branches are merged, it runs the plan's `install` command and then its `test` command.
6. Install/test failures also trigger Santa repair rounds in real mode. There are at most **two** repair rounds total (`MAX_HEAL_ROUNDS = 2`) across merge conflicts and test failures. Mock mode does not repair; it fails fast because its output is deterministic.
7. When tests pass, Santa's integration commits are recorded and `main` is pushed back to the bare repository.

### 6. SHOWTIME

1. The plan's `start` command is launched inside Santa's sandbox with `sandbox.run(...)` as a background process.
2. The orchestrator probes `http://127.0.0.1:<port>/` from inside the sandbox in a loop of up to 25 attempts, sleeping one second between attempts. Any HTTP status below 500 counts as listening, because an API-only app may legitimately return 404 for `/`.
3. For a positive `keep_alive` value (the CLI default is 30 minutes), the orchestrator attempts to shorten Santa's sandbox timeout to the requested demo lifetime and disconnects the process handle best-effort so the app keeps running after the CLI exits.
4. `sandbox.expose_port(port)` returns a bare hostname; `expose_port_url()` normalizes it to `https://<hostname>`.
5. Unless disabled by tests, the laptop performs an HTTP GET against the public URL with retries.
6. The URL is stored in `meta.json`/the result, announced in chat and on the board, and the job status becomes `done`.

### 7. CLEANUP

Cleanup is in the orchestrator's `finally` path and runs before the report, so sandboxes stop costing money as early as possible and the report sees their real lifetimes. It is deliberate and layered:

- a cancel event is set so running brain processes terminate instead of waiting for their full timeout, and the dashboard thread stops refreshing;
- elf sandboxes are stopped and deleted in parallel;
- Santa's sandbox is also stopped and deleted, except after a successful run with positive `--keep-alive`, when it intentionally remains (serving the app and the dashboard) until Archil's timeout deletes it;
- leftover sandboxes labelled for the job are reconciled; every sandbox that is gone gets its end time recorded, and a kept Santa is recorded with its keep-alive so the estimate can show it separately;
- the temporary local MCP-config directory is removed;
- SIGINT and SIGTERM both lead through the same `finally` cleanup path in the main thread;
- every sandbox still has `on_timeout=delete` as the infrastructure-level safety net, and `elves cleanup` can delete anything left behind by selecting labels `app=elves` and optionally `job=<id>`.

### 8. REPORT, FINAL DASHBOARD AND SUMMARY

Success, failure and cancellation all attempt to leave a report:

1. The cost estimate is computed and `summary.json` (with a `cost_estimate` block) and final metadata are written.
2. `publish_report()` reads task, metadata, plan, summary, board, chat and tool logs back from the disk.
3. It renders a self-contained HTML report, writes it to `jobs/<id>/result/report.html`, creates a `disk.share(..., expires_in=604800)` URL (seven days), and stores that URL in both `meta.json` and `summary.json`.
4. Report failure is non-fatal.
5. Final `summary.json` and `meta.json` are written, then `live.html` is replaced by the final report without the refresh tag. It stays reachable while Santa's sandbox is alive (only after a successful run with `--keep-alive` above 0).
6. `elves run` prints the summary box: status, app URL, dashboard URL, report link, time and the cost estimate. URLs to a deleted Santa are marked offline.

`elves report <job>` can later rebuild the HTML from the disk and mint a fresh seven-day link.

## Exact shared-disk layout

The control-plane state uses Archil disk object keys under `jobs/<id>/`. In canonical form the layout is `jobs/<id>/task.md`, `jobs/<id>/plan.json`, `jobs/<id>/meta.json`, `jobs/<id>/board/`, `jobs/<id>/chat/<ms>-<agent>.json`, `jobs/<id>/logs/<agent>.jsonl`, `jobs/<id>/result/summary.json` and `jobs/<id>/result/report.html`. The git repository is a real bare-repository directory tree created through the `/workshop` mount; inside every sandbox its exact path is `/workshop/jobs/<id>/repo.git`, corresponding to the same job prefix on the shared disk.

```text
jobs/<id>/
├── task.md                         # Markdown: "# Task" plus the original user task
├── plan.json                       # validated WorkshopPlan JSON
├── meta.json                       # JobMetadata JSON, rewritten as status changes
├── repo.git/                       # bare git repository, visible as /workshop/jobs/<id>/repo.git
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
└── result/                         # served on port 8080 by Santa's sandbox while it is alive
    ├── summary.json                # machine-readable final outcome
    ├── report.html                 # self-contained human-readable report
    ├── live.html                   # live dashboard page; the final report once the job ends
    └── index.html                  # redirects the bare dashboard URL to live.html
```

### Object contents

- `task.md`: the original task text written once at INIT.
- `plan.json`: `summary`, `contract`, `tasks`, `integration`. Each task has `id`, `agent`, `title`, `instructions`, `owns`, `depends_on` (task ids that must finish first) and `provides` (what it hands to downstream tasks); integration has `install`, `test`, `start` and `port` (3000; 8080 is reserved for the live dashboard).
- `meta.json`: `job_id`, `task`, `created_at`, `mode` (`mock` or `claude`), `elves_count`, `team`, `contained_brains`, `status`, optional `app_url`, `santa_sandbox_id`, `duration_seconds`, `tests_passed`, `report_url`, `dashboard_url`, and `sandboxes`: one `SandboxUsage` per sandbox (`agent`, `sandbox_id`, `vcpu`, `mem_mib`, `started_ms`, `ended_ms` or null while running, `max_ttl_seconds`, `keep_alive_seconds`).
- `board/<agent>.json`: `agent`, `status`, `summary`, `updated_ms`, and optionally `task_id`, `title`, and `brain` when written by the orchestrator.
- `chat/<ms>-<agent>.json`: `ts_ms`, `agent`, `message`, and a sorted unique `mentions` list extracted from `@name` tokens. A single object put is atomic, so there is no need for a mutable chat log file or locking. Timestamps are made strictly increasing per writer process.
- `logs/<agent>.jsonl`: one JSON object per line with `ts_ms`, `agent`, `tool`, `duration_ms`, `ok`, `args` and optional `error`. Bridge audit entries omit `kind` (readers treat the pydantic default as `tool`); brain-runner stream entries explicitly use `kind="stream"`.
- `result/summary.json`: final status/error, app/report URLs, test result, merged branches, conflicts, repair rounds, sandboxes used, commits by agent (each elf's own non-merge commits), per-step timings, planning attempts (`plan_attempts`), team, contained brain checks, QA rounds (`qa_rounds`), elf brain results, duration, keep-alive setting and `cost_estimate` (`usd`, `keep_alive_usd`, `sandbox_minutes`, the two rates and a note that it is an estimate). (`test_output` is kept in the in-memory `RunResult` but is not currently written to this object.)
- `result/report.html`: rendered HTML report. It is derived only from disk state, so it can be regenerated after the processes and most sandboxes are gone.

Nothing in `workshop.py` deletes old job objects; `elves jobs` intentionally lists legacy jobs even if they predate `meta.json`.

## Git synchronization through the shared disk

After any optional initial clone from `--repo`, there is no central git daemon and no requirement for GitHub. The shared disk itself is the git transport used for synchronization:

1. Santa creates or clones the **bare** repository at `/workshop/jobs/<id>/repo.git`.
2. Santa also keeps a non-bare working clone at `/work` in Santa's sandbox.
3. Every elf sandbox mounts the same disk and clones from the same local path into its own `/work`.
4. Each elf works on branch `elf-N` and pushes that branch to `origin`, where `origin` is the shared bare repository.
5. Santa fetches `origin`, merges `origin/elf-N` branches, adds repair commits when necessary, and pushes the integrated main branch back to the bare repository.
6. Because the pushes write into a repository stored on the shared disk, every sandbox sees the same refs and objects without any additional synchronization service.

The initial wait for `CONTRACT.md` in each elf is deliberate: it tolerates short propagation delays before the freshly created bare repository becomes visible in other sandboxes. Ownership disjointness is planned and validated so parallel branches usually merge cleanly, but the merge/repair phase does not depend on perfect behavior by the agents.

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

    par prepare each elf
        CLI->>ES: create sandbox elf-N
        ES->>D: read the bare repo through the /workshop mount
        ES->>ES: clone it into /work, checkout main, create branch elf-N
    end

    par run each brain
        CLI->>EBrain: start Claude or mock brain for elf-N
        EBrain->>BR: MCP tool call
        BR->>ES: exec command or transfer file in elf-N sandbox
        BR->>D: write chat/board entries and audit logs
        ES->>D: write git objects/refs by pushing branch elf-N
        EBrain-->>CLI: stream-json result
    end

    CLI->>SS: git fetch; merge each origin/elf-N
    CLI->>SS: run install command and test command

    opt merge conflict or failing tests in real mode (max 2 rounds)
        CLI->>SBrain: repair prompt with redacted failure details
        SBrain->>BR: MCP tool call for Santa sandbox
        BR->>SS: inspect, edit, commit, rerun install/tests
    end

    CLI->>SS: push integrated main
    CLI->>SS: sandbox.run(start command)
    CLI->>SS: probe local port, then expose_port(port)
    SS-->>CLI: public hostname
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
