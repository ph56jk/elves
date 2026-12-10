# Elves

> Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench.

**Demo:** see the [recording guide](docs/DEMO.md) and the [example tasks](examples/).

Built for the Archil Holiday Hackathon (Dec 2026).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Security model](docs/SECURITY.md)
- [Demo guide](docs/DEMO.md)
- [Archil and MCP notes](docs/ARCHIL_NOTES.md)
- [Example task files](examples/)

## Why Elves exists

A useful coding agent has to run commands, edit files, install dependencies, and test what it built. Letting several agents do that directly on a laptop is both risky and chaotic: agent-written code executes next to your personal files, and parallel workers overwrite one another.

Elves separates the part that thinks from the part that executes. Claude Code processes stay on your laptop, but they are started without built-in tools. Their only "hands" are the MCP tools exposed by `elves bridge`: command and file tools act inside that agent's own Archil sandbox, while chat and board tools use the shared disk. The agents share one Archil disk: it carries the bare git repository, the task board, chat, logs, plan, and final report.

The result is a small, observable multi-agent workshop:

- **Santa** plans the work and repairs failures; the deterministic orchestrator uses Santa's integration sandbox to merge branches, run tests, expose the app, and publish the report.
- **The elves** work in parallel on files assigned to them alone and on separate git branches.
- **Archil** provides fast, disposable execution sandboxes, the shared persistent workbench, public port exposure, and expiring report links.

## Architecture

```mermaid
flowchart LR
  subgraph LAPTOP["Your laptop"]
    ORCH["elves run orchestrator<br/>phases, cleanup, report"]
    SANTA_BRAIN["Santa brain<br/>Claude Code: plan + repairs"]
    ELF1_BRAIN["elf-1 brain<br/>Claude Code"]
    ELF2_BRAIN["elf-2 brain<br/>Claude Code"]
    WATCH["elves watch / jobs"]
  end

  subgraph BRIDGES["MCP stdio bridges (one per active agent)"]
    SANTA_BRIDGE["elves bridge<br/>agent=santa"]
    ELF1_BRIDGE["elves bridge<br/>agent=elf-1"]
    ELF2_BRIDGE["elves bridge<br/>agent=elf-2"]
  end

  subgraph ARCHIL["Archil"]
    SANTA_BOX["Santa sandbox<br/>merge + install/test + run app"]
    ELF1_BOX["elf-1 sandbox<br/>branch elf-1"]
    ELF2_BOX["elf-2 sandbox<br/>branch elf-2"]
    DISK[(One shared Archil disk<br/>repo.git + board/ + chat/ + logs/ + result/)]
    APPURL["temporary https app URL"]
    LIVEURL["live dashboard URL<br/>port 8080, result/live.html"]
  end

  SANTA_BRAIN -->|MCP stdio for repairs| SANTA_BRIDGE
  ELF1_BRAIN -->|MCP stdio| ELF1_BRIDGE
  ELF2_BRAIN -->|MCP stdio| ELF2_BRIDGE

  SANTA_BRIDGE -->|exec + run + files| SANTA_BOX
  ELF1_BRIDGE -->|exec + files| ELF1_BOX
  ELF2_BRIDGE -->|exec + files| ELF2_BOX

  ORCH -->|create, integrate, expose, cleanup| SANTA_BOX
  ORCH -->|create + configure| ELF1_BOX
  ORCH -->|create + configure| ELF2_BOX

  SANTA_BOX -->|mounts /workshop| DISK
  ELF1_BOX -->|mounts /workshop| DISK
  ELF2_BOX -->|mounts /workshop| DISK

  WATCH -->|list_objects + get_object| DISK
  ORCH -->|put_object(report.html) + disk.share(...)| DISK
  SANTA_BOX -->|expose_port(port)| APPURL
  SANTA_BOX -->|http.server + expose_port 8080| LIVEURL
```

Santa is two things in this diagram: a local Claude brain used for planning and repair, and an Archil sandbox used as the integration workspace. Planning is a separate no-tools Claude JSON call; the MCP bridge is attached when Santa's repair brain needs sandbox access. The deterministic orchestrator — not the model — performs the final merge, test, port exposure, cleanup, and report publishing calls.

A run goes through these phases:

1. **INIT** — create Santa's sandbox, start the live web dashboard (its URL is printed right away), create or clone a bare git repository at `jobs/<job>/repo.git` on the shared disk, and prepare a working tree (seeded with initial files when starting fresh).
2. **PLAN** — Santa produces a validated JSON plan: a concrete `CONTRACT.md`, exactly one task per elf, disjoint file ownership, and install/test/start commands. Mock mode uses a fixed deterministic plan instead.
3. **SPAWN** — create one Archil sandbox per elf in parallel; each mounts the same disk at `/workshop`, clones the shared repository into `/work`, and checks out its own branch.
4. **WORK** — run the elf brains in parallel on the laptop. Through the bridge they can use exactly nine MCP tools: `bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, and `board_update`.
5. **INTEGRATE** — merge every elf branch in Santa's sandbox, install dependencies, and run tests. In real Claude mode Santa gets at most two repair rounds for merge conflicts or failing tests.
6. **SHOWTIME** — start the app as a background sandbox process, expose its port, verify the public URL, clean up, then publish a self-contained HTML report and switch the dashboard to it. Elf sandboxes are deleted in a `finally` block; Santa's sandbox remains only for the configured demo keep-alive time. `elves run` ends with a summary box: app, dashboard, report, time and an Archil cost estimate.

## How Elves uses Archil

Elves is not a generic sandbox wrapper with a few shell calls sprinkled in; the Archil disk is the control plane and the shared file system, while Archil sandboxes are the only execution environment for agent-written code. These are the concrete SDK calls used in this repository (verified against `archil` 0.27.0; see [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md)):

| Archil SDK call | How Elves uses it |
|---|---|
| `archil.Archil(api_key=..., region=...)` | Creates the explicit client for all disk and sandbox operations. |
| `client.disks.create(name="elves-workshop")` and `client.disks.get(id)` | `elves init` creates the one persistent workshop disk and stores only its id in `.env`; later commands reopen it by id. The disk creation token is not stored. |
| `client.sandboxes.create(...)` | Creates Santa and every elf with `base_image="node:24-bookworm"`, `vcpu_count=2`, `mem_size_mib=4096`, `labels={"app": "elves", "job": job_id, "agent": agent}`, `max_ttl_seconds=...`, `on_timeout="delete"`, and `mounts=[...]`. |
| `archil.SandboxMountSpec(disk=disk, path="/workshop")` | Gives every sandbox read/write access to the same workshop disk, which is where the bare git repository lives. |
| `client.sandboxes.get(id)` | Reconnects a local bridge process to the one sandbox assigned to its agent. |
| `client.sandboxes.list(labels=...)` | Implements `elves cleanup` by finding sandboxes labelled `app=elves`, optionally narrowed to one job. |
| `Sandbox.exec` (`sandbox.exec(command, cwd=..., env=..., timeout_seconds=...)`) | Runs every shell command: git setup, clone, merge, install, tests, file searches, and the bridge's `bash` tool. Elves retries transient connection errors but never retries an ordinary non-zero exit as if it were a network error. |
| `Sandbox.run` (`sandbox.run(command, cwd=...)`) | Starts the finished app as a background process in Santa's sandbox so its port can be exposed, and, at the start of every run, `python3 -m http.server 8080` on the job's `result/` folder for the live dashboard. |
| `Sandbox.files` (`sandbox.files.upload_file(...)` and `sandbox.files.download_file(...)`) | Implement the bridge's `read_file`, `write_file`, and `edit_file` tools without running file contents on the laptop. |
| `Sandbox.expose_port` (`sandbox.expose_port(port)`) | Returns the public hostnames for the finished app (Elves adds `https://` and verifies that the URL answers) and for the live dashboard on port 8080. |
| `Sandbox.set_timeout` (`sandbox.set_timeout(timeout)`) | Shortens Santa's remaining lifetime after the app is live to the requested `--keep-alive` period. |
| `sandbox.stop()` and `sandbox.delete()` | Used by the orchestrator's `finally` cleanup path and by `elves cleanup`; Archil TTL deletion is the second safety net. |
| `Disk.put_object` (`disk.put_object(key, body, content_type)`) | Writes task, plan, metadata, board entries, individual chat messages, summaries, `result/report.html`, and `result/live.html` every few seconds; Santa's sandbox sees the same files through its `/workshop` mount and serves them. |
| `Disk.get_object` (`disk.get_object(key)`) | Reads task, plan, metadata, board, chat, logs, and summaries for the watcher and report. |
| `Disk.append_object` (`disk.append_object(key, body)`) | Appends redacted JSON-lines audit events to `jobs/<job>/logs/<agent>.jsonl`. |
| `Disk.list_objects` (`disk.list_objects(prefix, recursive=...)`) | Lists jobs, chat messages, board entries, and log objects. |
| `Disk.share` (`disk.share(key, expires_in=604800)`) | Creates the seven-day share URL for the self-contained HTML report. |

`sandbox.fork` is **not** used in the current implementation. It is a natural stretch goal: fork a warmed, dependency-installed workspace when spawning elves, or fork the integration sandbox to test alternative repairs in parallel.

## Security model

- **Claude credentials are not copied into sandboxes or the shared disk.** Real mode first checks that Claude Code is logged in with a `claude.ai` account and refuses API-key or token authentication. Claude uses the local subscription login.
- **No user-supplied API keys or tokens are used for Claude.** Elves does not place Anthropic credentials in `.env`, pass them in brain environments, or send them to sandboxes. `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, and `ANTHROPIC_AUTH_TOKEN` are explicitly stripped from brain environments.
- **No built-in agent tools.** Elf and Santa repair brains run with `--tools ""`, `--strict-mcp-config`, and `--allowedTools "mcp__elves__*"`; Santa's planning call also uses `--tools ""` with structured JSON output. The model cannot use Claude Code's local file or shell tools; active agents can only call the nine MCP bridge tools.
- **Agent commands execute only in that agent's sandbox.** `bash`, file writes, edits, tests, and git commands all go through Archil to the assigned sandbox. The laptop runs the orchestrator and Claude CLI, but never executes agent-written code.
- **Secrets are redacted from logs.** Token-shaped strings in brain output, tool arguments, and errors are replaced with `[REDACTED]` before they are written to the shared logs; integration test output is redacted before it is reused in repair prompts. This is best-effort pattern matching, not a guarantee that every possible secret format is caught.
- **Sandboxes are labelled and TTL-limited.** Every sandbox has `app=elves`, job, and agent labels plus `max_ttl_seconds` and `on_timeout="delete"`. The orchestrator also deletes elf sandboxes in a `finally` block, including after failures and cancellation.
- **The Archil API key is the one application secret.** It is read from `.env` or the environment and is hidden by the settings object's string representation. Keep `.env` local and do not commit it.

The boundary is important but narrow: Archil isolates agent execution **from your laptop**, not agents **from one another**. All sandboxes intentionally share the writable workshop disk, and file ownership is a validated planning rule plus prompt discipline, not an access-control mechanism. Do not put personal secrets in task text or source repositories, and remember that an exposed demo port is a public URL while its sandbox is alive. The same is true of the live dashboard on port 8080: anyone with its URL can read the job's `result/` folder (the report pages and `summary.json`, including the task text, chat and redacted tool calls) until Santa's sandbox is deleted.

## Quickstart

### Prerequisites

- `uv`
- Python 3.12 or 3.13
- the Claude Code CLI, logged in with a `claude.ai` account (`claude auth status` should report `authMethod` as `claude.ai`)
- an Archil account and API key

### Set up

```bash
uv sync
cp .env.example .env
# Edit .env and set ARCHIL_API_KEY=key-...
uv run elves init
```

`elves init` creates (or verifies) the shared `elves-workshop` disk and updates only the `ELVES_DISK_ID=` line in `.env`. Optional settings are `ARCHIL_REGION` (default `aws-us-east-1`), `ELVES_MODEL` (default `sonnet`), and `ELVES_SANTA_MODEL` (default `opus`).

### Demo task, first in mock mode

Mock mode uses deterministic Python stand-ins for the Claude brains. It still uses real Archil sandboxes and the real shared disk, but it makes no Claude calls and uses no Claude quota:

```bash
uv run elves run "Build a tiny Secret Santa wish-list web app where users can add and list wishes" --mock --elves 2
```

The fixed mock plan builds a small dependency-free Node wish-list app with an API, a festive UI, and `node:test` tests. It is meant to prove the whole pipeline cheaply; it is not a general implementation of whatever text you pass.

Right after Santa's sandbox starts, the run prints a **live dashboard** URL (`>> Live dashboard: https://<hostname>/live.html`). Open it in a browser. It is the report page, served from Santa's sandbox and rewritten on the shared disk every 3 seconds, so you can follow the board, chat, tool calls, timings and the running Archil cost estimate. When the job ends, the page turns into the final report and stops refreshing.

You can also open a second terminal and watch the shared disk update live:

```bash
uv run elves watch <job-id> --until-done
```

### Real Claude run

When the mock run works, use real Claude brains:

```bash
uv run elves run "Build a tiny Secret Santa wish-list web app where users can add and list wishes" --elves 2
```

The command prints the job id and the live dashboard URL at the start, and ends with a summary box (values illustrative):

```text
──────────── Elves run summary: 20261210-0844Z-build-a-tiny-secret-santa-web ────────────
 Status     done, tests passed
 App        https://<app hostname>
 Dashboard  https://<dashboard hostname>/live.html
 Report     https://<seven-day share link>
 Time       6m 20s (380s)
 Cost       ~$0.072 Archil compute estimate (22.8 sandbox-min; keep-alive adds up to ~$0.095)
 Stays up   about 30 min (app and dashboard), then Archil deletes it
─────────────────────────────────────────────────────────────────────────────────────────
```

Useful options:

- `--repo <git-url>` starts from an existing repository instead of a fresh one.
- `--timeout <seconds>` caps each elf brain attempt (default: 1200; a brain that called no tools can be retried once).
- `--keep-alive <minutes>` controls how long Santa's sandbox, the demo app and the live dashboard stay up (default: 30).

### Inspect and clean up

```bash
uv run elves jobs                    # list jobs stored on the workshop disk
uv run elves watch <job-id> --once   # one snapshot of board, chat, and latest tool calls
uv run elves report <job-id>         # rebuild report.html and print a fresh seven-day link
uv run elves cleanup --job <job-id>  # delete sandboxes for one job
```

Plain `uv run elves cleanup` deletes **every** sandbox labelled `app=elves` in the configured Archil region, including sandboxes for other concurrent Elves jobs. Prefer `--job <job-id>` when you only want to clean up one run.

## Verified live run

A real Claude run completed end-to-end on 2026-12-10:

- Job `20261210-0844Z-build-a-tiny-secret-santa-web`
- Santa + 3 elves = 4 Archil sandboxes
- 380s total (plan 287s, parallel work 63s, integrate 5.5s, showtime 3s, report 7.3s)
- 0 merge conflicts, 0 repair rounds
- `npm test` passed
- The live exposed app was verified end-to-end with `curl`
- 49.4 KB self-contained `report.html` shared via a 7-day Archil share link

The temporary app URL and share URL are intentionally not included here.

## Cost and timing notes

- A run with `N` elves uses `N + 1` sandboxes: one per elf plus Santa's integration sandbox. By default each is a 2 vCPU / 4096 MiB `node:24-bookworm` sandbox.
- **Archil cost estimate.** Elves records when each sandbox was requested and deleted. It shows `sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour)` in the report, the live dashboard, `elves watch` and the final summary box. A default sandbox therefore costs about $0.19 per hour. Santa's keep-alive is shown separately as "keep-alive adds up to", because the sandbox may be deleted sooner. Storage, network and Claude usage are not included, so this is an estimate, not a bill.
- Elf sandboxes have a 30-minute maximum TTL. Santa is created with a TTL of `max(30 minutes, keep-alive + 20 minutes)`, and Elves shortens it with `set_timeout` once the demo is live.
- Brains run in parallel, but real Claude mode is measured in minutes rather than seconds. Santa planning can require a retry, each elf brain can make many tool-use turns, and up to two integration repair rounds may be needed.
- Each Claude call carries a large context: the overall task, repository tree, contract, concrete ownership list, peer instructions, or failing merge/test output. Cost and quota use therefore grow with the number of elves, the amount of output they inspect, and repair rounds. `--mock` uses no Claude quota at all.
- Mock mode still creates real Archil sandboxes and objects; it is cheap in Claude terms, not zero-infrastructure.
- In the project smoke measurements, sandbox startup was about 0.84-1.64 seconds and most bridge tool round trips were about 0.5-1 second after a slower first call. Those measurements are in [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md) and are not a promise for a full multi-elf job.
- Lower `--keep-alive` to reduce sandbox lifetime. `--keep-alive 0` tears Santa down immediately after the run, which also means the exposed app URL and the live dashboard stop working; the summary box marks them "offline now". The same happens after a failed run. The seven-day report share link keeps working either way.
- The report file remains on the workshop disk, but each share link expires after seven days. Run `uv run elves report <job-id>` to publish a fresh link.

## Limitations

Elves is a hackathon demonstration, not a production orchestrator.

- The planner prompt is opinionated toward small Node/CommonJS/npm web applications listening on port 3000. `--repo` can seed an existing git repository, but it does not make the planning language- or framework-agnostic.
- `--mock` always uses the fixed tiny Node app plan and files. It demonstrates orchestration, not arbitrary task solving.
- File ownership is validated in the plan and requested in prompts, but it is not technically enforced. An elf with `bash` can still edit files outside its ownership in its checkout or write directly to shared-disk paths.
- All elves start in parallel. Although the data model has `depends_on`, the current orchestrator does not use it for sequencing.
- Merge conflicts and integration test failures can still occur. Santa gets at most two repair rounds; if that is not enough, the job fails and the orchestrator attempts to publish a failure report.
- Shared-disk visibility can take a moment. The orchestrator waits and retries where it knows this matters, but the system is not a strongly consistent real-time database.
- Secret redaction is regex-based and best-effort.
- Cleanup is best-effort even though it is in `finally`; labels, TTLs, and `elves cleanup` are the safety net.
- The exposed app is a temporary demo, not durable hosting. It disappears when Santa's sandbox times out or is deleted.
- Reports contain task, plan, chat, board, commit, and tool-call information. Their share links are suitable for demos, not for private or sensitive data.

## Development

The offline unit tests use in-memory fakes and do not call Archil or Claude:

```bash
uv run pytest -q
```

Live smoke tests are opt-in and are not part of the normal offline test run.

## License

MIT — see [LICENSE](LICENSE).

---

Built for the Archil Holiday Hackathon (Dec 2026).
