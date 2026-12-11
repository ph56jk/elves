# 🧝 Elves: one command, a team of AI elves, every line of their code runs in Archil

> Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench.

**Video:** `VIDEO_URL_HERE` ([recording script](docs/VIDEO.md) · [video kit](docs/video/shot-list.md)) · [Benchmark results (51/51 checks)](docs/RESULTS.md) · [FAQ](docs/FAQ.md) · [Submission checklist](SUBMISSION.md) · [Project page](docs/index.html) · [MIT](LICENSE)

> **Verified live on Archil (10/10 runs `done`, Dec 10 2026):** `sandbox.fork()` clones Santa into 3–6 parallel elf sandboxes in **8.8 s** · cross-elf soft handoffs execute distinct elves in **1 parallel wave** · **109/109 `node:test` passed** and **51/51 live HTTP acceptance checks** (`11/11` Secret Santa in `301s`, `16/16` Todo API in `238s`, `24/24` 8-package North Pole in `922s`) · **0 merge conflicts**, **0 repair rounds**, **0 host files written** across `claude` + `codex` runs (historical Runs `#2–#10` recorded `contained_dir_clean=true` before `codex` achieved live-verified `isolated` via `model_catalog_json` in `elves doctor --brains codex`; post-Run-`#10` additions—`--repo` hardening, `--issue`, Windows/macOS portability, and Hypothesis fuzz fixes—are **verified offline**).

```bash
uv sync && cp .env.example .env   # add ARCHIL_API_KEY
uv run elves init
./demo.sh --mock                  # real Archil sandboxes, scripted elves, no Claude quota
./demo.sh                         # the real thing
```

![Elves demo preview](docs/img/demo.gif)

![Elves Secret Santa HTML report](docs/img/report.png)

![Elves terminal watch dashboard](docs/img/watch.png)

Built for the Archil Holiday Hackathon (Dec 2026).

## Documentation

- [FAQ for judges and reviewers](docs/FAQ.md)
- [Hackathon submission checklist](SUBMISSION.md)
- [Architecture](docs/ARCHITECTURE.md)
- [CLI reference](docs/CLI.md) (every command, option, and default)
- [Multi-brain support](docs/BRAINS.md)
- [Security model](docs/SECURITY.md)
- [Working with existing repositories (`--repo`)](docs/EXISTING_REPOS.md) (verified offline)
- [Platforms: Linux, macOS, and Windows](docs/PLATFORMS.md) (Linux verified live; Windows/macOS verified offline)
- [Safe hands mode](docs/SAFE_HANDS.md) (`elves hands`: interactive Claude Code whose only tools run in one Archil sandbox)
- [Live benchmark results](docs/RESULTS.md) (`elves bench`: recorded timings, tests, QA, and acceptance checks)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Demo guide](docs/DEMO.md)
- [Video script](docs/VIDEO.md) & [production kit](docs/video/shot-list.md) (VHS tape, SRT, SVG thumbnail, X posts)
- [Archil and MCP notes](docs/ARCHIL_NOTES.md)
- [Hardening log, pre-hardening review & fixes](docs/HARDENING_LOG.md) (with current status per finding)
- [Example task files](examples/) (use them with `--task-file`, including [examples/secret-santa.md](examples/secret-santa.md), [examples/todo-api.md](examples/todo-api.md), [examples/north-pole.md](examples/north-pole.md), and [examples/existing-repo.md](examples/existing-repo.md))

## Why Elves exists

A useful coding agent cannot only propose diffs: it has to create files, run commands, install dependencies, execute tests, commit, merge, and start the application it built. Letting several agents do all of that directly on a laptop is risky and chaotic. Agent-written code would execute beside personal files, and parallel workers would overwrite one another.

Elves separates the part that thinks from the part that executes:

- **Brains on your laptop (`isolated` vs `contained`).**
  - **Claude Code (`isolated`):** Santa and default elves run via `claude -p` with `--tools ""`, `--strict-mcp-config`, and `--allowedTools "mcp__elves__*"`, so built-in local shell and file tools are completely absent (`0` local tool calls verified live by `elves doctor`).
  - **Codex CLI (`isolated`, verified live by `elves doctor`):** Codex supports multi-brain teams via `--team` (for example `--team claude:3,codex:3`, no `--allow-contained` needed). It starts with an ephemeral stripped `-c model_catalog_json=...` (removing built-in `apply_patch_tool_type`, `shell_type`, searches, and experimental tools, verified fail-closed in `check_auth`), 10 local-execution `--disable` feature flags (`shell_tool`, `unified_exec`, `unified_exec_tty`, `shell_snapshot`, `apps`, `browser_use`, `computer_use`, `view_image`, `plugins`, and `hooks`), `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory (`0` local tool calls, `2` MCP calls, laptop untouched in live `elves doctor --brains codex`). Historical live Runs `#2–#10` ran earlier when Codex required `--allow-contained` (`contained_dir_clean=true`, `0` host files written); Elves keeps `--allow-contained` and the post-run empty-directory check for any future contained adapter.
  - **Other local CLIs (`not enabled`):** `devin`, `pi`, `agy`, `opencode`, and `hermes` remain disabled by project policy (`contained` only or API-key / metered billing boundaries); see [docs/BRAINS.md](docs/BRAINS.md).
- **Hands in Archil sandboxes.** The only agent-facing tools are nine MCP tools exposed by `elves bridge` (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, `board_update`). Commands, file edits, dependency installs, tests, git work, and the finished app all execute in each agent's ephemeral Archil sandbox.
- **One shared workbench.** One Archil disk carries the bare git remote and all observable job state: `task.md`, `plan.json`, `meta.json`, `board/`, `chat/`, `logs/`, `result/summary.json`, `result/report.html`, and `result/report.md`. Reports include an inline SVG timeline swimlane, `git log --graph` merge graph, parsed `node:test` pass/fail/skip counts, and terminal and report QR codes for the live `app_url`.

Santa plans the contract and repairs integration failures; elves implement disjoint file sets in parallel; the deterministic orchestrator merges, tests, exposes the app, publishes the report, and cleans up.

Why parallel elves in sandboxes instead of one local session? Keeping the brain on your laptop while moving every shell command, package install, test run, and HTTP server into per-agent Archil sandboxes eliminates local execution risk, and `sandbox.fork()` turns Santa's warm `/work` directory into K parallel elf sandboxes in seconds. On small 1-file tasks planning dominates wall time, whereas on real multi-package dependency graphs like [examples/north-pole.md](examples/north-pole.md) (8 packages across 4 waves), planning took `47.9s` (`2.5%` of total time) against `1754.7s` of parallel implementation, and removing idle inter-wave chat waits in `elf_work.md` (`2e45941`) cut the 3-wave Secret Santa run from `814.0s` (`~$0.164`) to `364.7s` (`~$0.069`).

## Architecture

```mermaid
flowchart LR
  subgraph LAPTOP["Your laptop"]
    CLI["elves CLI + deterministic orchestrator"]
    SANTA_BRAIN["Santa Claude brain<br/>planning + repair"]
    ELF_BRAIN["elf Claude brains<br/>one process per elf"]
    BRIDGES["MCP stdio bridges<br/>elves bridge, one per active agent"]
    WATCH["elves watch / jobs / report"]
  end

  subgraph ARCHIL["Archil"]
    SANTA_BOX["Santa sandbox<br/>integration, tests, app, live server"]
    ELF_BOX["Elf sandboxes<br/>one ephemeral sandbox per elf"]
    DISK[("Shared Archil disk<br/>object API + mounted job directory")]
    APP["Temporary HTTPS app URL"]
    LIVEURL["Live dashboard URL<br/>port 8080, result/live.html"]
    SHARE["7-day report share URL"]
  end

  CLI -->|writes config and starts brains| SANTA_BRAIN
  CLI -->|writes config and starts brains| ELF_BRAIN
  SANTA_BRAIN <-->|MCP stdio during repair| BRIDGES
  ELF_BRAIN <-->|MCP stdio| BRIDGES

  BRIDGES -->|exec, run, file upload/download| SANTA_BOX
  BRIDGES -->|exec and file upload/download| ELF_BOX
  CLI -->|create, integrate, expose, reconcile, cleanup| SANTA_BOX
  CLI -->|create and configure| ELF_BOX

  SANTA_BOX -->|mounts only jobs/job-id at /workshop| DISK
  ELF_BOX -->|mounts only jobs/job-id at /workshop| DISK
  WATCH -->|Disk list_objects/get_object| DISK
  CLI -->|Disk put_object/append_object/share| DISK
  SANTA_BOX -->|expose_port| APP
  SANTA_BOX -->|http.server + expose_port 8080| LIVEURL
  DISK -->|disk.share result/report.html| SHARE
```

The mount detail is important: the object-store prefix is `jobs/<job_id>`, but inside a sandbox that prefix is the whole visible `/workshop` mount. Thus the bare remote stored under the object key `jobs/<job_id>/repo.git` is simply `/workshop/repo.git` to git commands in the sandbox. Agents do not see other jobs' directories through their mounts.

Santa has two roles. Planning is a local structured-output Claude call with tools disabled. Repair is a Claude brain attached to the same MCP bridge as the elves. The deterministic orchestrator — not the model — decides when sandboxes are created, branches are merged, tests run, the port is exposed, and cleanup happens.

A run has six phases:

1. **INIT** — create Santa's sandbox, start the live web dashboard (its URL is printed right away), write `task.md` and `meta.json`, and create or clone the bare git repository at `/workshop/repo.git` inside the job-isolated mount.
2. **PLAN** — Santa returns validated JSON: a concise `CONTRACT.md`, dependency-aware tasks (`depends_on`/`provides`), disjoint owned paths, and install/test/start commands. With `--elves auto`, Santa picks the team size (`1–19` elves, bounded by Archil's 20-sandbox account limit minus 1 for Santa and `ELVES_MAX_BRAINS=8` concurrent laptop processes). Every planning attempt's timing and token telemetry is recorded in `plan_attempts`. `--mock` uses a deterministic plan instead.
3. **SPAWN** — create one labelled, TTL-limited sandbox per elf slot (`elf-1..elf-K`), cloning `/workshop/repo.git` into `/work`.
4. **WORK** — the DAG scheduler (`TaskQueue`) dispatches dependency waves across available elf sandboxes (reusing sandboxes cleanly between waves and merging prerequisite wave branches before downstream `depends_on` tasks start), with stall/rate-limit/crash auto-failover across enabled brains when configured. Through MCP elves use `bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, and `board_update` (with verified commit IDs via `attach_commit=true` and `chat_read(wait_seconds=..., mentions_only=true)`).
5. **INTEGRATE** — Santa's sandbox merges completed branches, installs dependencies, and runs tests. Real mode allows at most two Santa repair rounds for conflicts or test failures.
6. **SHOWTIME & QA** — start the app with `Sandbox.run`, expose its port, verify the HTTPS URL, optionally run an automated QA elf against the live public URL (up to 2 rounds with attributed `@elf-N` findings and Santa repair unless `--no-qa` is passed), clean up elf sandboxes in `finally`, upload self-contained HTML and Markdown reports (with multi-model table, QA findings, cost estimate, and any Contained Mode notice), switch the live dashboard to the final report, mint a 7-day `disk.share()` link, and print the summary box (app, dashboard, report, time, and Archil cost estimate).

## How Elves uses Archil

Elves uses Archil as both the execution boundary and the shared control plane. These are the real SDK calls used by the current code in `elves/archil_client.py`, `elves/workshop.py`, `elves/report.py`, `elves/best_of.py`, `elves/orchestrator.py`, and `elves/bridge.py`:

| Archil SDK call | How Elves uses it |
|---|---|
| `archil.Archil(api_key=..., region=...)` | Builds the explicit client from `ARCHIL_API_KEY` and `ARCHIL_REGION`. |
| `client.disks.create(name="elves-workshop")` | `elves init` creates the persistent workshop disk. The creation token is not stored. |
| `client.disks.get(id)` | Reopens the workshop disk from `ELVES_DISK_ID` for `init`, `bridge`, `run`, `watch`, `jobs`, `report`, and `doctor`. |
| `client.sandboxes.create(...)` | Creates Santa and elf sandboxes with `node:24-bookworm`, 2 vCPUs, 4096 MiB, labels, TTLs, `on_timeout="delete"`, and mounts. |
| `archil.SandboxMountSpec(disk=..., path="/workshop", subdirectory=f"jobs/{job_id}")` | Mounts only the current job directory into each sandbox, giving per-job filesystem isolation while keeping one shared disk. |
| `client.sandboxes.get(id)` | Reconnects an `elves bridge` process to the single sandbox assigned to its agent. |
| `client.sandboxes.list(labels=...)` | Finds `app=elves` sandboxes for cleanup, optionally narrowed by `job`. The orchestrator also uses job labels to reconcile leftovers. |
| `Sandbox.exec(command, cwd=..., env=..., timeout_seconds=...)` | Runs shell commands in sandboxes: git, install, tests, `bash` (timeout capped at `600s` with streaming head/tail bounds), `list_files`, `grep`, and small sandbox-local helper scripts. Transient connection errors are retried; ordinary non-zero exits are not treated as network flakes. |
| `Sandbox.run(command, cwd=...)` | Starts the finished app as a background process in Santa's sandbox, and at the start of every run starts `python3 -m http.server 8080` serving `/workshop/result` for the live dashboard. |
| `Sandbox.files` (`upload_file(...)`) | Implements the writes of the bridge's `write_file` and `edit_file` tools without executing file contents on the laptop. Reads run a bounded `Sandbox.exec` helper capped at `5 MB` on regular files (`O_NONBLOCK` + `fstat`). |
| `Sandbox.expose_port(port)` | Returns the public hostnames for the finished app (Elves adds `https://` and verifies that the URL responds) and for the live dashboard on port 8080. |
| `Sandbox.set_timeout(...)` | Shortens Santa's remaining lifetime to the requested `--keep-alive` minutes after the app is live (best-effort; prints a warning on failure). Each forked elf gets `set_timeout(elf TTL)` too, and a fork whose `set_timeout` fails or whose `on_timeout` is not `delete` is rejected (Elves falls back to fresh sandboxes). |
| `sandbox.stop()` / `sandbox.delete()` | Implements best-effort orchestrator cleanup, fork cleanup, and `elves cleanup`; Archil TTL deletion is the infrastructure backstop. |
| `sandbox.fork()` | Stops Santa once after committing `CONTRACT.md`, forks all elf sandboxes in parallel with pre-warmed `/work` and per-job `/workshop` mount, then restarts Santa and the live dashboard (`spawn_mode="fork"`), falling back cleanly to `create_elf_sandbox` on a fork error (forks it never got back are found by label and deleted first); if Santa itself does not restart, the job stops before any elf works. (`elves/best_of.py` also provides an internal fork-scoring helper.) |
| `Disk.put_object(key, body, content_type)` | Writes task, plan, metadata, board entries, individual chat messages, result summaries, `result/report.html`, and `result/live.html` every few seconds; Santa's sandbox serves the same files through `/workshop/result`. |
| `Disk.get_object(key)` | Reads task, plan, metadata, board, chat, logs, and summaries for the watcher, job list, and reports. |
| `Disk.append_object(key, body)` | Appends redacted JSON-lines audit events to `logs/<agent>.jsonl`. |
| `Disk.list_objects(prefix, recursive=...)` | Enumerates job ids, chat files, board files, and log files. |
| `Disk.share(key, expires_in=604800)` | Mints the seven-day share URL for the self-contained HTML report. |

## Verified live runs

10 end-to-end live Archil runs (1 pre-hardening baseline plus 9 Phase 5 runs, culminating in Runs `#8–#10` via `elves bench` after enabling parallel cross-elf soft handoffs in Wave 1) completed with **10/10 `done`**, **0 merge conflicts**, **0 repair rounds**, and **`contained_dir_clean=true`** across every Codex run. Honest telemetry fixes discovered along the way are noted directly alongside each run:

| Run | Job ID | Task | Team & spawn | Outcome | Total / Plan / Work | Conflicts / Repairs | Tests & Acceptance | QA checks | Ownership / Security | Archil est. | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | `20261210-0844Z-build-a-tiny-secret-santa-web` | Secret Santa | `claude:3` (`create`) | done | `380s / 287s / 63s` | `0 / 0` | `PASS` | — | `isolated` | ~$0.072 | Pre-medium effort & pre-fork baseline |
| Phase 5 #1 | `20261210-1158Z-secret-santa-web-app-build-a-s` | `examples/secret-santa.md` | `claude:3` (`create`) | done | `226.4s / 42.6s / 123.8s` | `0 / 0` | `PASS` | `52/52` (0 findings) | `isolated` | — | Pre-merge `opus-judge` baseline |
| Phase 5 #2 | `20261210-1202Z-north-pole-gift-workshop-track` | North Pole DAG | `claude:3,codex:3` (`create`) | done | `678.0s` | `0 / 0` | `PASS` | `152/152` | `contained_dir_clean=true` | — | Surfaced HTTP 429 false-positive & premerged commit count bugs (fixed `67189b7`) |
| Phase 5 #3 | `20261210-1218Z-north-pole-gift-workshop-track` | North Pole DAG | `claude:3,codex:3` (`create`) | done | `677.1s / 90.1s / 480.6s` | `0 / 0` | `PASS` | `134/134` (1 minor) | `contained_dir_clean=true` | — | Clean verification after `67189b7` |
| Phase 5 #4 | `20261210-1320Z-secret-santa-web-app-build-a-s` | `examples/secret-santa.md` | `claude:3` (`fork`) | done | `814.0s / 24.5s / 717.6s` | `0 / 0` | `PASS` | `68/68` | `elf-3` clean | `~$0.164` (`51.7` min) | First `fork`+`pull`+SVG+QR run; surfaced `2e45941` idle wait |
| Phase 5 #5 | `20261210-1340Z-north-pole-workshop-dashboard` | `examples/north-pole.md` | `claude:3,codex:3` (`fork`) | done | `1912.9s / 47.9s / 1754.7s` | `0 / 0` | `56 passed · 0 failed · 0 skipped` | `143/143` | `8/8` clean; `contained_dir_clean=true` | `~$0.682` (`215.4` min) | Sequential-wave baseline (4 waves) |
| Phase 5 #6 | `20261210-1413Z-todo-rest-api-build-a-compact` | `examples/todo-api.md` | `claude:3` (`fork`) | done | `724.0s / 25.6s / 629.2s` | `0 / 0` | `28 passed · 0 failed · 0 skipped` | `104/104` | `3/3` clean | `~$0.145` (`45.8` min) | Sequential-wave Todo API baseline |
| Phase 5 #7 | `20261210-1426Z-secret-santa-web-app-build-a-s` | `examples/secret-santa.md` | `claude:2,codex:1` (`fork`) | done | `364.7s / 24.5s / 260.7s` | `0 / 0` | `24 passed · 0 failed · 0 skipped` | `68/68` | `3/3` clean; `contained_dir_clean=true` | `~$0.069` (`21.9` min) | Post-`2e45941` speedup (2.75x vs #4) |
| **Phase 5 #8** | `20261210-1611Z-secret-santa-web-app-build-a-s` | `examples/secret-santa.md` | `claude:2,codex:1` (`fork` 8.8s) | done | `300.7s / 32.6s / 188.3s` | `0 / 0` | `30/0/0` · **`11/11` HTTP** | `65/65` | `3/3` clean; `contained_dir_clean=true` | **`~$0.054`** (`17.0` min) | Wave 1 parallel soft handoffs (`cdb253d`); [Markdown report](docs/demo-run/report.md) |
| **Phase 5 #9** | `20261210-1617Z-todo-rest-api-build-a-compact` | `examples/todo-api.md` | `claude:3` (`fork` 8.8s) | done | `238.2s / 31.0s / 133.3s` | `0 / 0` | `28/0/0` · **`16/16` HTTP** | `92/92` | `3/3` clean | **`~$0.041`** (`12.9` min) | 3.04x faster & 3.5x cheaper than #6 |
| **Phase 5 #10** | `20261210-1622Z-north-pole-workshop-dashboard` | `examples/north-pole.md` | `claude:3,codex:3` (`fork` 8.8s) | done | `921.7s / 57.7s / 700.5s` | `0 / 0` | `51/0/0` · **`24/24` HTTP** | `138/138` | `8/8` clean; `contained_dir_clean=true` | **`~$0.312`** (`98.5` min) | 2.07x faster & 2.2x cheaper than #5 (3 waves, 22 commits); [Markdown report](docs/demo-run/north-pole-report.md) |

See [docs/RESULTS.md](docs/RESULTS.md) and [docs/RESULTS.json](docs/RESULTS.json) for full machine-generated bench telemetry across Runs `#8–#10`. Every job's exposed HTTP app, live dashboard (`/live.html`), `elves pull` bundle, `elves disk` tree, and 7-day Archil share link were verified on real Archil sandboxes, followed by `elves cleanup` leaving zero leftover sandboxes. In the initial baseline run (`20261210-0844Z-build-a-tiny-secret-santa-web`, Santa + 3 elves = 4 Archil sandboxes), wall clock was 380s (`plan 287s, parallel work 63s, integrate 5.5s, showtime 3s, report 7.3s`) with 0 merge conflicts, 0 repair rounds before `medium` default effort tuning, `sandbox.fork()`, and parallel cross-elf soft handoffs. Temporary URLs are omitted from `README.md` because sandboxes expire after `--keep-alive`; see [docs/demo-run/report.md](docs/demo-run/report.md) and [docs/demo-run/north-pole-report.md](docs/demo-run/north-pole-report.md) for permanent offline-readable reports and [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md) for live fork spike and MCP latency measurements.

The opt-in live Archil check `tests/test_live_mock.py` exercises the same end-to-end pipeline with mock elves, real sandboxes, the real disk, HTTP verification, and cleanup. The per-job mount contract it exercises is `SandboxMountSpec(disk=..., path="/workshop", subdirectory=f"jobs/{job_id}")`; the exact mount object is also asserted directly in the offline test suite.

## Security model

Elves is honest about its boundary: it protects the laptop from agent execution; it is not a multi-user authorization system.

- **Planning is isolated from local MCP servers.** Santa's planning `claude -p` call runs with `--tools ""` and `--strict-mcp-config` pointed at an empty MCP config in a fresh temporary directory, so user/project `.mcp.json` servers or connectors never see untrusted task or `--repo` file trees.

- **Brains on the laptop, hands in Archil.** Agent-written commands and code never execute on the laptop. The local brain and bridge processes are trusted orchestration code, but the operations they request run in Archil sandboxes or use the Archil disk API.
- **Claude credentials stay on the laptop.** Before a non-mock run creates any sandbox, preflight runs `claude auth status` and accepts only `authMethod == "claude.ai"`. Claude is never run with `--bare`, because that mode does not read the normal OAuth/keychain login.
- **No API keys are forwarded to brains.** `filter_env()` / `clean_claude_env()` give child brain processes a minimal allowlist (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`, `SHELL`, `TMPDIR`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, plus `LC_*`, `XDG_*`, and `ELVES_*` prefixes) with secret-name denial taking precedence over every allow rule (`ANTHROPIC_*`, `OPENAI_*`, `ARCHIL_*`, `GOOGLE_*`, `*_API_KEY`, `*_AUTH_TOKEN`, `*_SECRET`, etc.). Preflight checks `claude` for `authMethod == "claude.ai"` (`--bare` is never used) and `codex` for ChatGPT subscription auth (`billing_risk == False`), and refuses brains not enabled or lacking `--allow-contained` when contained.
- **Contained brains have post-run host verification.** When `--allow-contained` opts a contained brain (such as `codex`) into a run, Elves inspects its empty working directory immediately after completion and before cleanup, recording `contained_dir_clean` and any unexpected host entries into `summary.json`, workshop chat, and the HTML/Markdown reports.
- **The Archil API key remains local.** It is read from `.env` or the process environment, is redacted in `Settings` string output, and is not passed as a sandbox environment variable. The bridge command reads the resolved local settings via a mode-`0600` temporary child env file when started by the agent brain on the laptop.
- **`.env` updates are narrow and atomic.** `elves init` changes only the `ELVES_DISK_ID=` line, preserves unrelated bytes and line endings, writes with `tempfile.mkstemp()` (which uses `O_EXCL`), applies the existing file mode or `0o600` for a new file, and atomically replaces the original with `os.replace()`.
- **Per-job filesystem isolation is enforced by the mount.** Every sandbox uses `SandboxMountSpec(disk=..., path="/workshop", subdirectory=f"jobs/{job_id}")`, the fix for the former whole-disk-mount issue (P0-1). A sandbox sees its own job prefix as `/workshop`, not the root of the shared disk.
- **Secrets are redacted at the boundaries.** Redaction covers log writes, brain stream output, tool audit arguments and errors, CLI errors, install/test output copied into repair prompts, URL userinfo in `--repo` remotes, and report free text through `public_text()`. The patterns cover HTTP(S) userinfo, `sk-ant-...`, `key-...`, bearer tokens, and GitHub `gh[pousr]_...` tokens. This is best-effort regex redaction, not a complete secret scanner.
- **Lifecycle is bounded and reconciled.** Sandboxes carry `app=elves`, `job`, and `agent` labels, finite TTLs, and `on_timeout="delete"`. The orchestrator deletes elf sandboxes in `finally`, conditionally keeps Santa only for `--keep-alive`, then reconciles job-labelled sandboxes again. `elves cleanup` is the manual recovery path.

Do not paste personal secrets into tasks, repositories, chat, or code. Reports can contain task, plan, board, chat, commit, and tool-call previews, and their share URLs are bearer links for seven days. An exposed app port is also a public URL while Santa's sandbox remains alive. The same is true of the live dashboard on port 8080: anyone with its URL can read the job's `result/` folder (the report pages and `summary.json`, including the task text, chat, and redacted tool calls) until Santa's sandbox is deleted.

## Quickstart

### Prerequisites

- Linux (verified live), macOS (POSIX compatible), or Windows (hardened & verified offline; see [docs/PLATFORMS.md](docs/PLATFORMS.md)), with `bash` for `demo.sh` (or direct `uv run elves` commands in PowerShell)
- Python 3.12 or 3.13 (the package declares `>=3.12,<3.14`)
- `uv`
- an Archil account and `ARCHIL_API_KEY`
- the Claude Code CLI (`claude` on `PATH`), logged in to a `claude.ai` subscription for real Claude runs (`claude auth status` reports `"authMethod": "claude.ai"`)

Mock mode uses real Archil infrastructure but no Claude calls, so it is the cheapest first end-to-end check.

### Set up

```bash
uv sync
cp .env.example .env
# Edit .env and set ARCHIL_API_KEY=key-...
uv run elves init
```

`elves init` creates (or reuses) the shared `elves-workshop` disk and updates only the `ELVES_DISK_ID=` line in `.env` (safe to re-run). `ANTHROPIC_API_KEY` and other Anthropic token variables are ignored on purpose: Elves uses your local `claude.ai` login and names any ignored variables at startup. Optional settings include `ARCHIL_REGION`, `ELVES_MODEL`, `ELVES_SANTA_MODEL`, `ELVES_SANTA_EFFORT` / `ELVES_ELF_EFFORT` (default `medium`; one of `low`, `medium`, `high`, `xhigh`, `max`, passed to `claude --effort`), `ELVES_MAX_BRAINS`, and `ELVES_STALL_TIMEOUT`.

### Configuration

`.env.example` contains exactly these variables. Process environment variables win over file values.

| Variable | Default / example | Meaning |
|---|---|---|
| `ARCHIL_API_KEY` | `key-...` | Required Archil API key. Never commit the real value. |
| `ARCHIL_REGION` | `aws-us-east-1` | Archil region used for the client, disk, and sandboxes. |
| `ELVES_DISK_ID` | empty | Workshop disk id, normally filled in by `elves init`. |
| `ELVES_MODEL` | `sonnet` | Claude model used by elf brains. |
| `ELVES_SANTA_MODEL` | `opus` | Claude model used for Santa planning and repair. |
| `ELVES_SANTA_EFFORT` | `medium` | Claude effort for Santa; valid values are `low`, `medium`, `high`, `xhigh`, or `max`. |
| `ELVES_ELF_EFFORT` | `medium` | Reasoning effort for elf brains; same valid values as Santa effort. |
| `ELVES_MAX_BRAINS` | `8` | Maximum concurrent brain processes running on the laptop (`TaskQueue` queues extra tasks cleanly). |
| `ELVES_STALL_TIMEOUT` | `300` | Seconds without MCP tool activity before a brain is marked stalled and eligible for retry/failover. While a tool call is still running (e.g. a long `npm install`), the window grows by the bridge's 600 s `bash` cap. |

### Run the deterministic mock demo

```bash
uv run elves run "Build a tiny Secret Santa wish-list web app where users can add and list wishes" --mock --elves 2
```

The fixed mock plan builds a small dependency-free Node wish-list app with an API, a festive UI, and `node:test` tests (`--elves 2` builds API + UI; `--elves 1` builds only the API; extra elves add `src/extra_N.js` placeholders; task text is ignored aside from the plan summary). Mock mode still creates real Archil sandboxes and disk objects, but uses scripted Python elves rather than Claude. Right after Santa's sandbox starts, the run prints a **live dashboard** URL (`>> Live dashboard: https://<hostname>/live.html`). Open it in a browser: it is the report page, served from Santa's sandbox and rewritten on the shared disk every 3 seconds, so you can follow the board, chat, tool calls, timings, and the running Archil cost estimate. When the job ends, the page turns into the final report and stops refreshing.

You can also open a second terminal and watch the shared disk update live:

```bash
uv run elves watch <job-id> --until-done
```

### Verify brain isolation with `elves doctor`

```bash
uv run elves doctor --offline --json           # check CLI install, env filtering, and auth offline
uv run elves doctor --brains claude,codex      # run live Archil + host probe verification
```

On the hackathon environment (`codex-cli 0.175.0`), live `elves doctor` verified both `claude` (`isolated`: `0` local tool calls, `1` MCP call, laptop untouched) and `codex` (`isolated`: `0` local tool calls, `2` MCP calls, laptop untouched after stripping `apply_patch` via `model_catalog_json`). Use `--brains` to check a comma-separated subset or `--json` for machine-readable output.

### Run with real Claude or mixed Claude + Codex teams

```bash
uv run elves run "Build a tiny Secret Santa wish-list web app where users can add and list wishes" --elves 2
uv run elves run --task-file examples/secret-santa.md --elves 3
uv run elves run "Build a multi-service workshop dashboard" --team claude:3,codex:3
```

The command prints a numbered header per phase (`2/6 PLAN · 10s`) with short progress lines (plan, fork timing, each wave, merge and tests, app URL), and ends with a summary box (example from live Run `#8`; interactive terminals also print a black-on-white QR code of the live app):

```text
─────── Elves run summary: 20261210-1611Z-secret-santa-web-app-build-a-s ───────
 Status     done, tests passed (30 passed, 0 failed, 0 skipped)
 QA         round 1: passed (65 checks)
 App        https://<app hostname>
 Dashboard  https://<dashboard hostname>/live.html
 Report     https://<seven-day share link>
 Time       5m 00s (301s)
 Phases     init 10s, plan 32s, spawn 9s, work 3m 08s, integrate 8s, showtime 32s, report 9s
 Cost       ~$0.054 Archil compute estimate (17.0 sandbox-min; keep-alive adds up to ~$0.006)
 Stays up   about 2 min (app and dashboard), then Archil deletes it
 Pull       uv run elves pull 20261210-1611Z-secret-santa-web-app-build-a-s
────────────────────────────────────────────────────────────────────────────────
```

Useful `run` options are `--elves <auto|1-19>` (default `auto`), `--team <spec>` (e.g. `claude:2,codex:2`, refusing disabled brains like `devin`/`pi` or contained brains unless `--allow-contained` is passed), `--santa claude`, `--allow-contained`, `--no-qa`, `--task-file <path>`, `--issue <github-issue-url>`, `--repo <git-url>`, `--timeout <seconds>` (default `1200`), `--keep-alive <minutes>` (default `30`; controls how long Santa's sandbox, the demo app, and the live dashboard stay up), and `--env-file <path>`.

### Inspect, benchmark, safe hands, report, and clean up

```bash
uv run elves jobs                         # list jobs on the workshop disk
uv run elves ps [--job <job-id>]          # list active Archil sandboxes for Elves
uv run elves disk <job-id>                # inspect the job's object layout on the workshop disk
uv run elves pull <job-id> [dir]          # clone the job's git bundle without executing agent code
uv run elves watch <job-id> --once        # print one dashboard frame (includes sandbox IDs)
uv run elves watch <job-id> --until-done  # refresh until the job reaches a terminal state
uv run elves watch <job-id> --replay --speed 20  # replay a finished job from disk timestamps
uv run elves report <job-id>              # publish HTML and print a fresh seven-day link
uv run elves report <job-id> --markdown   # print the Markdown report instead
uv run elves bench [examples...]          # run example tasks with live HTTP acceptance checks -> docs/RESULTS.md
uv run elves hands [prompt]               # interactive Claude Code with 1 Archil sandbox as its only hands
uv run elves cleanup --job <job-id>       # delete sandboxes for one job
uv run elves cleanup --yes                # delete every Elves sandbox without confirmation
```

All `elves run` options (`--elves`, `--team`, `--santa`, `--allow-contained`, `--no-qa`, `--task-file`, `--issue`, `--repo`, `--mock`, `--keep-alive`, `--timeout`, `--env-file`) and subcommands are listed in the [CLI reference](docs/CLI.md). Ctrl+C cancels a running job cleanly and enters guarded cleanup (`Cleaned up ...`); wait for sandboxes to finish deleting. Plain `uv run elves cleanup` asks for confirmation in interactive terminals (pass `--yes` to skip the prompt) and deletes every sandbox labelled `app=elves` in the configured region, including concurrent Elves jobs and kept-alive demo apps, so prefer `--job <job-id>` when possible.

### If something goes wrong

| Message starts with | Do this |
|---|---|
| `ARCHIL_API_KEY is not set` / `… still has the placeholder value` | Edit `.env` in the repository root (the message names the exact path) or export `ARCHIL_API_KEY` |
| `ARCHIL_REGION='…' is not an Archil region` | Set `ARCHIL_REGION` to one of the listed Archil regions |
| `Workshop disk ELVES_DISK_ID=… was not found` | Match `ARCHIL_REGION` to where the disk was created, or clear `ELVES_DISK_ID=` and run `uv run elves init` |
| ``Claude Code (`claude`) is not installed`` | Install Claude Code (`curl -fsSL https://claude.ai/install.sh \| bash`), or use `--mock` |
| `Claude Code is not logged in with a claude.ai account` | Run `claude`, type `/login` with your `claude.ai` subscription (`ANTHROPIC_*` env keys are ignored) |
| `Could not reach Archil` / `Timed out talking to Archil` | Check network/proxy settings and run `uv run elves cleanup --job <job-id>` |

`elves bridge` is normally started by Claude Code through the generated MCP configuration, not by hand. Its required options are `--job`, `--agent`, and `--sandbox`; optional flags are `--cwd` (default `/work`) and `--env-file`. Every user-facing subcommand accepts `--env-file` when the configuration file is not `./.env`; `watch` additionally has `--interval` (default `1.5`), `--once`, `--until-done`, `--replay`, and `--speed` (default `20.0`). `elves --version` prints the package version.

## Cost and timing notes

- A run with `N` elves uses `N + 1` primary sandboxes. Each defaults to 2 vCPUs and 4096 MiB on `node:24-bookworm`.
- **Archil cost estimate.** Elves records when each sandbox was requested and deleted. It shows `sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour)` in the report, the live dashboard, `elves watch`, and the final summary box. A default sandbox therefore costs about $0.19 per hour. Santa's keep-alive is shown separately as "keep-alive adds up to", because the sandbox may be deleted sooner. Storage, network, and Claude usage are not included, so this is an estimate, not a bill.
- Elf sandboxes scale via `elf_ttl_seconds(brain_timeout)` (`max(1800, 2 * brain_timeout + 600)`). Santa starts with `santa_ttl_seconds(brain_timeout, keep_alive_minutes)` covering the pipeline plus keep-alive, then Elves calls `set_timeout(keep_alive * 60)` best-effort once the app answers.
- Real Claude mode takes minutes, not seconds: planning (600s timeout per call) can retry once, elf brains make many MCP turns, and up to two repair rounds (600s each) can run. Each Claude call carries full context (task, repo tree, contract, ownership, peer handoffs, or failure output), so quota grows with team size and repair rounds. `--mock` uses no Claude quota at all.
- `--mock` still creates real Archil sandboxes and disk objects; it is cheap in Claude terms, not zero-infrastructure. In [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md) smoke checks, sandbox creation took 0.84-1.64s and warm bridge calls took roughly 0.5-1s.
- Lower `--keep-alive` to reduce sandbox lifetime. `--keep-alive 0` deletes Santa when the run ends, so the exposed app URL and live dashboard stop responding (marked "offline now" in the summary box), even though the seven-day report share link remains on the disk. Run `uv run elves report <job-id>` to publish a fresh link later.

## Limitations

Elves is a hackathon demonstration, not a production orchestrator.

- The planner is opinionated toward small Node/CommonJS/npm web applications listening on port 3000. `--repo` can seed an existing git repository, but does not make the planner language- or framework-agnostic.
- `--mock` always uses the fixed tiny Node app plan; it demonstrates orchestration rather than solving arbitrary tasks.
- File ownership is validated in the plan and emphasized in prompts, but it is not a per-file access-control mechanism inside a checkout.
- An elf team is capped at `19` concurrent sandboxes (leaving `1` of Archil's default `20` account sandboxes for Santa); larger `depends_on` task DAGs reuse those sandboxes across waves.
- Each planning call is recorded in `result/summary.json` (`plan_attempts`: seconds, output tokens, turns, rejections) and in the report's Planning entry, so a slow or repeated plan is visible.
- Only `claude` (`isolated`) and `codex` (`isolated` via `model_catalog_json` stripping `apply_patch`, 10 `--disable` flags, and `-s read-only`) are enabled as brains; other local CLIs (`devin`, `pi`, `agy`, `opencode`, `hermes`) remain disabled due to containment or API-key/credit billing policies.
- Santa has at most two repair rounds; difficult conflicts or failing tests still fail the job.
- Secret redaction is regex-based and incomplete for unknown, split, or encoded secret formats.
- Cleanup is best-effort at the application layer. Labels, TTL deletion, reconciliation, and `elves cleanup` are safety nets, but a hard crash or power loss can leave cleanup to Archil TTLs.
- The exposed app is temporary demo hosting, not durable production hosting.
- Report share links are bearer URLs for seven days and should not be created for sensitive jobs.

## Development

The normal test suite is offline and uses in-memory fakes; it does not call Archil or Claude:

```bash
uv run pytest -q
uvx ruff@0.9.0 check .
```

CI runs both (`pytest` with `PYTHONPATH=.`) on Ubuntu. POSIX-only file permission and symlink tests are skipped automatically on Windows via `skipif`.

Live Archil tests are opt-in and not part of the normal offline suite:

```bash
ELVES_LIVE_TESTS=1 uv run pytest tests/test_live_mock.py   # a real mock job on Archil
uv run python scripts/smoke_bridge.py                     # bridge and brain smoke test
bash scripts/verify_quickstart.sh                         # quickstart self-check
```

Additional details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/CLI.md](docs/CLI.md), [docs/BRAINS.md](docs/BRAINS.md), [docs/SECURITY.md](docs/SECURITY.md), [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), [docs/HARDENING_LOG.md](docs/HARDENING_LOG.md), and [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md).

## License

MIT — see [LICENSE](LICENSE).
