# 🧝 Elves

> Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench.

**Video:** VIDEO_URL_HERE

![Elves HTML report](docs/img/report.png)

![Elves terminal watch dashboard](docs/img/watch.png)

Built for the Archil Holiday Hackathon (Dec 2026).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [CLI reference](docs/CLI.md) (every command, option, and default)
- [Multi-brain support](docs/BRAINS.md)
- [Security model](docs/SECURITY.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Demo guide](docs/DEMO.md)
- [Video script and recording guide](docs/VIDEO.md)
- [Archil and MCP notes](docs/ARCHIL_NOTES.md)
- [Hardening log, pre-hardening review & fixes](docs/HARDENING_LOG.md) (with current status per finding)
- [Example task files](examples/) (use them with `--task-file`, including [examples/north-pole.md](examples/north-pole.md))

## Why Elves exists

A useful coding agent cannot only propose diffs: it has to create files, run commands, install dependencies, execute tests, commit, merge, and start the application it built. Letting several agents do all of that directly on a laptop is risky and chaotic. Agent-written code would execute beside personal files, and parallel workers would overwrite one another.

Elves separates the part that thinks from the part that executes:

- **Brains on your laptop (`isolated` vs `contained`).**
  - **Claude Code (`isolated`):** Santa and default elves run via `claude -p` with `--tools ""`, `--strict-mcp-config`, and `--allowedTools "mcp__elves__*"`, so built-in local shell and file tools are completely absent (`0` local tool calls verified live by `elves doctor`).
  - **Codex CLI (`contained`, opt-in):** Codex supports multi-brain teams via `--team` (for example `--team claude:3,codex:3`). It runs with 10 local-execution `--disable` feature flags (including `shell_tool`, `unified_exec`, `apps`, `plugins`, and `hooks`), `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory, with scoped approval for `mcp_servers.elves`. Because `codex-cli 0.175.0` still leaves built-in `apply_patch` (`file_change`) visible to the model (blocked locally by `-s read-only` and exec-mode approval refusal), Elves classifies Codex as **`contained`** rather than `isolated`, refuses to run it unless `--allow-contained` is passed explicitly, verifies after every run that the empty working directory remained untouched (`0` host files written), and displays a Contained Mode banner in the HTML and Markdown reports.
  - **Other local CLIs (`not enabled`):** `devin`, `pi`, `agy`, `opencode`, and `hermes` remain disabled by project policy (`contained` only or API-key / metered billing boundaries); see [docs/BRAINS.md](docs/BRAINS.md).
- **Hands in Archil sandboxes.** The only agent-facing tools are nine MCP tools exposed by `elves bridge` (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, `board_update`). Commands, file edits, dependency installs, tests, git work, and the finished app all execute in each agent's ephemeral Archil sandbox.
- **One shared workbench.** One Archil disk carries the bare git remote and all observable job state: `task.md`, `plan.json`, `meta.json`, `board/`, `chat/`, `logs/`, `result/summary.json`, `result/report.html`, and `result/report.md`. Reports include an inline SVG timeline swimlane, `git log --graph` merge graph, parsed `node:test` pass/fail/skip counts, and terminal and report QR codes for the live `app_url`.

Santa plans the contract and repairs integration failures; elves implement disjoint file sets in parallel; the deterministic orchestrator merges, tests, exposes the app, publishes the report, and cleans up.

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
| `Sandbox.set_timeout(...)` | Shortens Santa's remaining lifetime to the requested `--keep-alive` minutes after the app is live (best-effort; prints a warning on failure). |
| `sandbox.stop()` / `sandbox.delete()` | Implements best-effort orchestrator cleanup, fork cleanup, and `elves cleanup`; Archil TTL deletion is the infrastructure backstop. |
| `sandbox.fork()` | Stops Santa once after committing `CONTRACT.md`, forks all elf sandboxes in parallel with pre-warmed `/work` and per-job `/workshop` mount, then restarts Santa and the live dashboard (`spawn_mode="fork"`), falling back cleanly to `create_elf_sandbox` on error. (`elves/best_of.py` also provides an internal fork-scoring helper.) |
| `Disk.put_object(key, body, content_type)` | Writes task, plan, metadata, board entries, individual chat messages, result summaries, `result/report.html`, and `result/live.html` every few seconds; Santa's sandbox serves the same files through `/workshop/result`. |
| `Disk.get_object(key)` | Reads task, plan, metadata, board, chat, logs, and summaries for the watcher, job list, and reports. |
| `Disk.append_object(key, body)` | Appends redacted JSON-lines audit events to `logs/<agent>.jsonl`. |
| `Disk.list_objects(prefix, recursive=...)` | Enumerates job ids, chat files, board files, and log files. |
| `Disk.share(key, expires_in=604800)` | Mints the seven-day share URL for the self-contained HTML report. |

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

- macOS or Linux (Windows is untested), with `bash` for `demo.sh`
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
| `ELVES_STALL_TIMEOUT` | `300` | Seconds without MCP tool activity before a brain is marked stalled and eligible for retry/failover. |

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

On the hackathon environment (`codex-cli 0.175.0`), live `elves doctor` verified `claude` as **`isolated`** (`0` local tool calls, `1` MCP tool call, laptop untouched) and `codex` as **`contained`** (`1` MCP write succeeded, laptop untouched thanks to `-s read-only`, `1` built-in `file_change` attempt blocked at exec-mode approval). Use `--brains` to check a comma-separated subset or `--json` for machine-readable output.

### Run with real Claude or mixed Claude + Codex teams

```bash
uv run elves run "Build a tiny Secret Santa wish-list web app where users can add and list wishes" --elves 2
uv run elves run --task-file examples/secret-santa.md --elves 3
uv run elves run "Build a multi-service workshop dashboard" --team claude:3,codex:3 --allow-contained
```

The command prints a numbered header per phase (`2/6 PLAN · 14s`) with short progress lines (plan, each wave, merge and tests, app URL), and ends with a summary box (values illustrative; interactive terminals also get a QR code of the app):

```text
──────────── Elves run summary: 20261210-0844Z-build-a-tiny-secret-santa-web ────────────
 Status     done, tests passed (12 passed, 0 failed, 0 skipped)
 QA         round 1: 1 finding (@elf-2), repaired by Santa; round 2: passed (6 checks)
 App        https://<app hostname>
 Dashboard  https://<dashboard hostname>/live.html
 Report     https://<seven-day share link>
 Time       6m 20s (380s)
 Phases     init 9s, plan 1m 41s, spawn 12s, work 3m 02s, integrate 38s, showtime 14s, report 4s
 Cost       ~$0.072 Archil compute estimate (22.8 sandbox-min; keep-alive adds up to ~$0.095)
 Stays up   about 30 min (app and dashboard), then Archil deletes it
─────────────────────────────────────────────────────────────────────────────────────────
```

Useful `run` options are `--elves <auto|1-19>` (default `auto`), `--team <spec>` (e.g. `claude:2,codex:2`, refusing disabled brains like `devin`/`pi` or contained brains unless `--allow-contained` is passed), `--santa claude`, `--allow-contained`, `--no-qa`, `--task-file <path>`, `--repo <git-url>`, `--timeout <seconds>` (default `1200`), `--keep-alive <minutes>` (default `30`; controls how long Santa's sandbox, the demo app, and the live dashboard stay up), and `--env-file <path>`.

### Inspect, report, and clean up

```bash
uv run elves jobs                         # list jobs on the workshop disk
uv run elves ps [--job <job-id>]          # list active Archil sandboxes for Elves
uv run elves disk <job-id>                # inspect the job's object layout on the workshop disk
uv run elves pull <job-id> [dir]          # clone the job's git bundle without executing agent code
uv run elves watch <job-id> --once        # print one dashboard frame (includes sandbox IDs)
uv run elves watch <job-id> --until-done  # refresh until the job reaches a terminal state
uv run elves report <job-id>              # publish HTML and print a fresh seven-day link
uv run elves report <job-id> --markdown   # print the Markdown report instead
uv run elves cleanup --job <job-id>       # delete sandboxes for one job
uv run elves cleanup --yes                # delete every Elves sandbox without confirmation
```

All `elves run` options (`--elves`, `--team`, `--santa`, `--allow-contained`, `--no-qa`, `--task-file`, `--repo`, `--mock`, `--keep-alive`, `--timeout`, `--env-file`) and subcommands are listed in the [CLI reference](docs/CLI.md). Ctrl+C cancels a running job cleanly and enters guarded cleanup (`Cleaned up ...`); wait for sandboxes to finish deleting. Plain `uv run elves cleanup` asks for confirmation in interactive terminals (pass `--yes` to skip the prompt) and deletes every sandbox labelled `app=elves` in the configured region, including concurrent Elves jobs and kept-alive demo apps, so prefer `--job <job-id>` when possible.

### If something goes wrong

| Message starts with | Do this |
|---|---|
| `ARCHIL_API_KEY is not set` / `… still has the placeholder value` | Edit `.env` in the repository root (the message names the exact path) or export `ARCHIL_API_KEY` |
| `ARCHIL_REGION='…' is not an Archil region` | Set `ARCHIL_REGION` to one of the listed Archil regions |
| `Workshop disk ELVES_DISK_ID=… was not found` | Match `ARCHIL_REGION` to where the disk was created, or clear `ELVES_DISK_ID=` and run `uv run elves init` |
| ``Claude Code (`claude`) is not installed`` | Install Claude Code (`curl -fsSL https://claude.ai/install.sh \| bash`), or use `--mock` |
| `Claude Code is not logged in with a claude.ai account` | Run `claude`, type `/login` with your `claude.ai` subscription (`ANTHROPIC_*` env keys are ignored) |
| `Could not reach Archil` / `Timed out talking to Archil` | Check network/proxy settings and run `uv run elves cleanup --job <job-id>` |

`elves bridge` is normally started by Claude Code through the generated MCP configuration, not by hand. Its required options are `--job`, `--agent`, and `--sandbox`; optional flags are `--cwd` (default `/work`) and `--env-file`. Every user-facing subcommand accepts `--env-file` when the configuration file is not `./.env`; `watch` additionally has `--interval` (default `1.5`), `--once`, and `--until-done`. `elves --version` prints the package version.

## Verified live run

A real Claude run completed end-to-end on 2026-12-10:

- Job `20261210-0844Z-build-a-tiny-secret-santa-web`
- Santa + 3 elves = 4 Archil sandboxes (`--elves 3`)
- 380s total CLI wall clock (including report publishing and cleanup; the report's Time card is rendered earlier — `plan 287s, parallel work 63s, integrate 5.5s, showtime 3s, report 7.3s`; `init` and `spawn` are not broken out in the note; `plan 287s` was measured before the current `medium` default effort tuning)
- 0 merge conflicts, 0 repair rounds
- `npm test` passed
- the exposed app was verified end-to-end with HTTP checks
- the self-contained HTML report was shared with a 7-day Archil link

The temporary app URL and report URL are intentionally not included here; see [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md) for sandbox and MCP latency measurements.

The opt-in live Archil check `tests/test_live_mock.py` exercises the same end-to-end pipeline with mock elves, real sandboxes, the real disk, HTTP verification, and cleanup. The per-job mount contract it exercises is `SandboxMountSpec(disk=..., path="/workshop", subdirectory=f"jobs/{job_id}")`; the exact mount object is also asserted directly in the offline test suite.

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
- Only `claude` (`isolated`) and `codex` (`contained`, requiring explicit `--allow-contained`) are enabled as brains; other local CLIs (`devin`, `pi`, `agy`, `opencode`, `hermes`) remain disabled due to containment or API-key/credit billing policies.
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

CI runs both (`pytest` with `PYTHONPATH=.`) on Ubuntu. The suite assumes POSIX file modes, symlinks, and path separators, so a few tests fail on Windows.

Live Archil tests are opt-in and not part of the normal offline suite:

```bash
ELVES_LIVE_TESTS=1 uv run pytest tests/test_live_mock.py   # a real mock job on Archil
uv run python scripts/smoke_bridge.py                     # bridge and brain smoke test
bash scripts/verify_quickstart.sh                         # quickstart self-check
```

Additional details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/CLI.md](docs/CLI.md), [docs/BRAINS.md](docs/BRAINS.md), [docs/SECURITY.md](docs/SECURITY.md), [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), [docs/HARDENING_LOG.md](docs/HARDENING_LOG.md), and [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md).

## License

MIT — see [LICENSE](LICENSE).
