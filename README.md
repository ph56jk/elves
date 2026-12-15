<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/img/banner-light.svg">
  <img src="docs/img/banner.svg" alt="Elves: One command. A team of AI elves. Their code runs only in Archil." width="100%">
</picture>

# Elves

[![CI](https://github.com/ph56jk/elves/actions/workflows/ci.yml/badge.svg)](https://github.com/ph56jk/elves/actions/workflows/ci.yml)
[![MIT License](https://img.shields.io/badge/license-MIT-047857.svg)](LICENSE)
[![Python 3.12 | 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-0369a1.svg)](pyproject.toml)
[![Live page](https://img.shields.io/badge/live_page-ph56jk.github.io%2Felves-047857.svg)](https://ph56jk.github.io/elves/)

**Brains on your laptop, hands in Archil sandboxes, one shared workbench.**

Give Santa (the planner) one task. Santa writes a strict contract, forks its sandbox into parallel elves, coordinates merges and QA over a shared Archil disk, and ships a live HTTPS app without running a single tool locally.

**Why:** coding agents normally run their shell commands, installs and servers on your own machine, and a team of them needs one place to hand work to each other. **What it did for real (Run #10, 2026-12-10):** Santa forked his Archil sandbox into 6 elves (3 Claude, 3 Codex; the Codex elves ran [`contained`](docs/BRAINS.md), before Codex isolation) that built an 8-package North Pole workshop dashboard, pushed 8 branches to a git remote on one shared Archil disk, merged each other's work with 0 conflicts and shipped a live HTTPS app in 15 min 21 s: 51/51 tests, 24/24 HTTP checks, a 138-check QA pass (the QA elf's own count) and an estimated ~$0.31 of Archil compute.

**Video:** [36 s demo on YouTube](https://youtu.be/fFuEkU1QxGU) · [X post](https://x.com/thanhphongho156/status/2132688944819265941) · [Replay of real Run #10's team chat](https://ph56jk.github.io/elves/#replay) · [Live page](https://ph56jk.github.io/elves/) · [Benchmark results](docs/RESULTS.md) · [FAQ](docs/FAQ.md) · [Submission](SUBMISSION.md)

**No Archil key yet? Start here.** Replay the recorded live Run #10 (Santa + 3 Claude and 3 Codex elves on Archil) on your laptop: dashboard, claim receipts and HTML report, with no key, no sandboxes and no LLM calls. It needs [uv](https://docs.astral.sh/uv/) and git.

```bash
uvx --from git+https://github.com/ph56jk/elves elves demo
```

In a clone it is `uv run elves demo`; `elves demo secret-santa` replays the shorter Run #8 (3 elves, 5 minutes).

![elves demo: the terminal dashboard replaying real Run #10, 5 minutes in](docs/img/watch.png)

*`elves demo` replaying real Run #10 at +5m 00s in a 120-column terminal; `uv run --python 3.13 python scripts/make_watch_png.py` regenerates it from the bundled recording.*

![The North Pole workshop dashboard that Run #10's elves built](docs/img/run10-app-top.png)

*What those six elves shipped in that 15-minute run: the North Pole workshop dashboard, served from the code `elves demo --pull` imports from the recording (in a throwaway local container on 2026-12-14; the Archil sandbox that served it live is gone). [Full page](docs/img/run10-app.png) · [How it was made](docs/img/run10-app.md).*

| Reliability | Speed | Verification |
|---|---|---|
| 10/10 Phase 5 runs + 1 baseline done · 0 merge conflicts · 0 repair rounds | 8.8 s to stop Santa, fork 3 or 6 elves and restart him · Todo API run #9: 238 s vs 724 s for run #6, 36 commits earlier (3.04×, n=1, combined effect; closest pair #7 → #8: 1.21×, n=1; in all three pairs the task file gained acceptance checks in between) | 109/109 elf-written app tests · 51/51 HTTP checks (runs #8–#10) · 0 local tool calls in live `elves doctor` probes |

*Phase 5*: the 10 live runs of 2026-12-10. Each speed pair is one run before and one run after 35–36 commits to `elves/` (Wave 1 soft handoffs among them) and a longer task file, so its ratio is a *combined effect*, n=1: [what changed](#verified-live-runs).

**To run Elves for real** (an Archil API key and `claude` logged in; see [Prerequisites](#prerequisites--configuration-env)):

```bash
git clone https://github.com/ph56jk/elves
cd elves
uv sync
cp .env.example .env               # add ARCHIL_API_KEY
uv run elves init
./demo.sh --mock                   # real Archil sandboxes, scripted elves, no Claude quota (bash/WSL/macOS/Linux; or `uv run elves run "Build demo" --mock`)
./demo.sh                          # live Claude Code run
```

**Run without cloning (`uvx` / `uv tool install`):**

```bash
uvx --from git+https://github.com/ph56jk/elves elves --help
uv tool install git+https://github.com/ph56jk/elves
```

Pass `--env-file /path/to/.env` when invoking `elves` outside a directory with `.env`.

![The HTML report elves demo writes for real Run #10](docs/img/report.png)

*The top of the HTML report `elves demo` writes for real Run #10, 1400 px wide; `uv run --python 3.13 python scripts/make_report_png.py` regenerates it from the bundled recording. The red ▲ marks in its Timeline are 15 calls of one kind, `chat_say(attach_commit=true)`, which a bridge bug refused (fixed after the run in `2f2c0e4`); the elves typed their commit ids into the chat instead, and Receipts checks those against the bundle. Below this part come the board, the Archil sandboxes, the git merge graph, the team chat, Receipts, QA findings and the patch notes.*

---

## How it works

Elves separates the part that thinks from the part that executes. Agent brains (`claude` and `codex`, verified `isolated` with `0` local tools via `elves doctor`) stay on your laptop; every shell command, package install, test run, git commit, and HTTP server executes inside ephemeral per-agent Archil sandboxes.

1. **Plan (`Santa`)** — Runs locally with built-in tools disabled (`--tools ""`, `--strict-mcp-config`) to emit a shared `CONTRACT.md`, disjoint file ownership, and a dependency DAG (`depends_on` / `provides`).
2. **Fork & Build (`Elves`)** — Santa stops once and `sandbox.fork()` copies his sandbox into `K` isolated elf sandboxes in parallel: each starts on Santa's `/work` checkout (`CONTRACT.md` committed) and mounts the same per-job folder of the shared disk at `/workshop`. Stop, fork and restart took `8.8 s` in Runs `#8–#10`, for 3 elves and for 6 (`9.3–10.0 s` full spawn phase; the three `fork()` calls alone took `1.49 s` in the live spike, see [ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md)). Each elf connects only to `elves bridge` over MCP stdio (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, `chat_say`, `chat_read`, `board_update`), coordinating cross-elf handoffs on the shared disk.
3. **Merge, Verify & Ship (`Orchestrator`)** — Deterministic Python code merges completed branches, runs `npm test` with up to 2 Santa repair rounds, exposes the live app and live dashboard, runs live-URL QA (`--no-qa` skips), publishes self-contained HTML/Markdown reports with a 7-day `disk.share()` link, and cleans up.

![Elves architecture](docs/img/architecture.svg)

Every sandbox mounts only `jobs/<job_id>` at `/workshop` (`SandboxMountSpec`), isolating the bare git remote (`/workshop/repo.git`), board, chat, logs, and reports per job while sharing one workshop disk.

## Built on Archil

Elves treats Archil as both the sandbox execution boundary and the shared control plane:

- **Fork from a stopped Santa (`stop()` → `fork()` → `start()`):** After Santa commits `CONTRACT.md` in `/work`, Elves stops Santa once (Archil refuses to fork a running or paused sandbox that has a disk mounted; both failed in our live spike), forks all elf sandboxes in parallel, then starts Santa and his dashboard again: `8.8 s` for the whole sequence in Runs `#8–#10` (`9.3–10.0 s` full spawn phase), with fresh-sandbox fallback.
- **Per-job shared mount (`SandboxMountSpec`):** Every sandbox mounts only `jobs/<job_id>` at `/workshop`, keeping `/workshop/repo.git`, board, chat, logs, and reports isolated per job on one `elves-workshop` disk.
- **Sandbox execution & file transfer (`Sandbox.exec`, `Sandbox.run`, `Sandbox.files.upload_file`):** All agent and Santa git work, package installs, test runs, background HTTP servers, and bounded file reads/writes happen inside `node:24-bookworm` sandboxes. On your laptop, Elves only reads the exported git bundle (`elves receipts`) or clones it without running its code (`elves pull`).
- **Live HTTP exposure & public-URL QA (`Sandbox.expose_port`):** Publishes HTTPS URLs for the live app on port `3000` and the auto-refreshing job dashboard on port `8080`; the QA elf's MCP tool calls execute in Santa's sandbox (no separate QA sandbox) and test the app's own `expose_port` URL, never localhost—in the bundled Run `#10` the QA elf reported that it passed `138` checks with API requests and Playwright headless Chromium (its own count: the tool log keeps its five `bash` commands, not their output).
- **Zero-SSH shared object bus (`Disk.put_object` / `get_object` / `append_object` / `list_objects`):** Powers `elves watch`, human chat injection (`elves say`), board coordination, JSONL audit logs, `PATCH_NOTES.md`, and offline claim verification (`elves receipts`).
- **7-day report sharing (`Disk.share`):** Mints a bearer share link (`expires_in=604800`) to a self-contained HTML report with SVG swimlanes, merge graphs, and claim receipts.
- **Layered cleanup & per-wave TTLs (`labels`, `on_timeout="delete"`, `set_timeout`):** Tags every sandbox with `app=elves`, `job`, `agent`, and `run`, reconciles deletions in `finally` / `elves cleanup`, and relies on Archil TTL expiration as a hard backstop; before each dependency wave Elves extends Santa and elf TTLs to elapsed time plus that wave's worst-case budget when needed—Run `#10` records `elf-5` at `3189 s` while the other elf caps stayed at the `3000 s` one-round size.

See [Archil & MCP notes](docs/ARCHIL_NOTES.md) for SDK measurements and the live `sandbox.fork()` benchmark.

## Commands

| Command | Purpose |
|---|---|
| `elves demo [SNAPSHOT]` | Start here without a key: replay a recorded real run offline (dashboard, receipts, HTML report; `--pull DIR` imports its code, nothing runs) |
| `elves export JOB [OUT]` | Save a finished job from the workshop disk to one snapshot file that `elves demo` replays anywhere |
| `elves init` | Create or reuse the `elves-workshop` Archil disk and save `ELVES_DISK_ID` in `.env` |
| `elves run [TASK]` | Hand a task (`TASK`, `--task-file`, or `--issue`) to Santa and a team of elves |
| `elves watch JOB` | Live terminal dashboard (or `--replay` from disk timestamps) reading only the shared disk |
| `elves jobs` | List jobs stored on the workshop disk |
| `elves ps` | List active `app=elves` Archil sandboxes (`--job` filters to one job) |
| `elves disk JOB` | Inspect a job's object hierarchy on the shared Archil disk |
| `elves pull JOB [DEST]` | Clone the job's git bundle locally without executing any agent code |
| `elves report JOB` | Rebuild `report.html` / `PATCH_NOTES.md` and mint a fresh 7-day share URL (`--markdown` prints Markdown) |
| `elves receipts JOB` | Verify agent chat and board claims against stored disk and git bundle truth (`--json` prints JSON) |
| `elves say JOB MESSAGE` | Send a high-priority human operator message (`@elf-N`, `@santa`, `@all`) to a running job |
| `elves bench [EXAMPLES...]` | Run example tasks with live HTTP acceptance checks and update `docs/RESULTS.md` |
| `elves hands [PROMPT]` | Start an interactive Claude Code session whose only tools run in one Archil sandbox |
| `elves doctor` | Verify brain isolation (`claude`, `codex`), env filtering, and sandbox bridge readiness |
| `elves cleanup` | Stop and delete `app=elves` sandboxes (`--job` for one job, `--yes` to skip prompt) |
| `elves bridge` | Internal MCP stdio bridge launched per agent (`--job`, `--agent`, `--sandbox`) |

Every command except `elves demo` (which never reads `.env`) accepts `--env-file` when the config file is not `./.env`, and `elves --version` prints the installed version.

## Documentation

- **Judges and reviewers:** [FAQ](docs/FAQ.md) · [Live benchmark results](docs/RESULTS.md) · [Submission map](SUBMISSION.md)
- **Architecture & CLI:** [Architecture](docs/ARCHITECTURE.md) · [CLI reference](docs/CLI.md) · [Multi-brain support](docs/BRAINS.md) · [Existing repos (`--repo`)](docs/EXISTING_REPOS.md) · [Safe hands (`elves hands`)](docs/SAFE_HANDS.md)
- **Security & Operations:** [Security model](docs/SECURITY.md) · [Platforms (Linux, macOS, Windows)](docs/PLATFORMS.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Archil & MCP notes](docs/ARCHIL_NOTES.md) · [Hardening log](docs/HARDENING_LOG.md)
- **Video, brand & examples:** [Video script](docs/VIDEO.md) · [Video recording guide](docs/DEMO.md) · [Video shot list](docs/video/shot-list.md) · [Design system & brand spec](docs/brand.md) · [Example tasks](examples/): [Secret Santa](examples/secret-santa.md), [Todo API](examples/todo-api.md) and [North Pole](examples/north-pole.md) ran live (the run table below); [Advent calendar](examples/advent-calendar.md), [Bookmark API](examples/bookmarks-api.md), [Existing repo](examples/existing-repo.md), [Holiday split](examples/holiday-split.md), [Markdown notes](examples/markdown-notes.md), [Pomodoro timer](examples/pomodoro-timer.md) and [URL shortener](examples/url-shortener.md) are validated with `elves bench --dry-run`

## What Elves deliberately does NOT do

Elves publishes explicit software boundaries instead of relying on prompt politeness alone:

- **No local shell or file-write tools for agent brains:** `claude` runs with `--tools ""` and `--strict-mcp-config`, `codex` strips `apply_patch_tool_type` and `shell_type` via `elves/brains/codex.py::strip_model_catalog` with 10 local-execution `--disable` flags and an empty `-C` directory, and every tool routes through `elves/bridge.py` into per-job Archil sandboxes (`tests/test_fix_planning_isolation.py`, `tests/test_security_audit.py::test_bridge_bash_is_sent_to_the_sandbox_not_executed_on_the_host`). Claude Code still keeps its own session files on the laptop, as for any `claude -p` run; only Santa passes `--no-session-persistence` (Codex runs with `--ephemeral`).
- **No forwarding of ambient API keys or billing tokens to brains:** `elves/config.py::load_settings` does not mutate `os.environ`, and `elves/brains/base.py::filter_env` / `elves/brain_runner.py::clean_claude_env` keep a small operational allowlist while explicitly denying API keys, auth tokens, passwords, and secrets (`tests/test_env_isolation.py::test_clean_claude_env_uses_minimal_allowlist_with_fake_base`, `tests/test_brains.py::test_filter_env_secret_denial_wins_over_explicit_extras`).
- **No unvetted or API-metered CLI adapters enabled by default:** `devin` and `pi` remain disabled in `elves/brains/__init__.py` (`tests/test_brains.py::test_adapter_registry_metadata`).
- **No hook, filter driver, or submodule execution during `elves pull`:** `elves/pull.py::pull_job` clones exported bundles with user/system git config disabled, `transfer.fsckObjects=true`, `core.symlinks=false`, `submodule.recurse=false`, and case-collision rejection (`tests/test_pull_hardening.py`).
- **No unbounded retries, unbounded disk reads, or `.env` clobbering:** Santa caps planning retries (`tests/test_docs_consistency.py::test_planning_timeout_counts_as_a_failed_attempt_and_is_retried_once`) and `MAX_HEAL_ROUNDS = 2`; `elves/workshop.py::read_object` caps object sizes; `elves init` edits only `ELVES_DISK_ID` atomically (`tests/test_security_audit.py::test_update_env_disk_id_preserves_bytes_mode_and_does_not_log_content`); and `repo.bundle` stays in `export/` outside publicly served `result/` (`tests/test_fix_bundle_not_public.py`).
- **No multi-user RBAC or private auth gateway:** Elves is a single-user CLI; same-job sandboxes share `/workshop`, and exposed app, live dashboard, and 7-day share URLs act as bearer links while active.

See [docs/SECURITY.md](docs/SECURITY.md) for the full code-and-test matrix and honest known limitations.

---

## Reference & Details

<details>
<summary>Verified live runs (10/10 Phase 5 + 1 baseline done) & benchmark breakdown</summary>

<a id="verified-live-runs"></a>

*Phase 5* is the series of 10 live Archil runs recorded on 2026-12-10 (`#1`–`#10`; the baseline ran earlier that day). *Wave 1 soft handoffs* (`cdb253d`): a task that needs another elf's code no longer waits for a later wave; it starts in the same wave, writes against `CONTRACT.md` and merges the teammate's branch once its READY message arrives. A *combined effect* compares one run before and one run after a batch of changes: by commit time, 35–36 commits to `elves/` came between the two runs of each pair (`git rev-list --no-merges df9b1c6..ea193f4 -- elves/` counts 36, 21 of them fixes). Two of them aimed at speed: Wave 1 and `2e45941` (which removed a four-minute idle wait; #7 already had it). No run isolates one change, and every pair is n=1. All three pairs (#6 → #9, #5 → #10, #7 → #8) also span `41d6a97`, which added 16, 24 and 11 acceptance checks to the Todo API, North Pole and Secret Santa task files: the later run of each pair had a longer task file and passed checks over HTTP that the earlier one never ran.

11 end-to-end live Archil runs (`Baseline` + `Phase 5 #1–#10`, culminating in Runs `#8–#10` via `elves bench` with parallel cross-elf soft handoffs in Wave 1) completed `done` (**10/10 Phase 5 runs + 1 baseline**) with **0 merge conflicts** and **0 repair rounds**. Host-file evidence is specific: Codex's empty `-C` working directories stayed empty (`contained_dir_clean=true`) in the contained runs, and Claude has no local shell or file tools by construction.

In the initial baseline run (`20261210-0844Z-build-a-tiny-secret-santa-web`, Santa + 3 elves = 4 Archil sandboxes), wall clock was `380s` (`plan 287s, parallel work 63s`, `integrate 5.5s`, `showtime 3s`, `report 7.3s`) with `0 merge conflicts, 0 repair rounds` before tuning `medium` default effort, `sandbox.fork()`, and parallel cross-elf soft handoffs.

| Run | Job ID | Task | Team & spawn | Outcome | Total / Plan / Work | Conflicts / Repairs | Tests & Acceptance | QA checks (QA elf's own count) | Ownership / Security | Archil est. | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline | `20261210-0844Z-build-a-tiny-secret-santa-web` | Secret Santa | `claude:3` (`create`) | done | `380s / 287s / 63s` | `0 / 0` | `PASS` | — | `isolated` | — | Pre-medium effort & pre-fork baseline; cost not recorded (the estimator, `c9b77a2`, came after this run) |
| Phase 5 #1 | `20261210-1158Z-secret-santa-web-app-build-a-s` | [examples/secret-santa.md](examples/secret-santa.md) | `claude:3` (`create`) | done | `226.4s / 42.6s / 123.8s` | `0 / 0` | `PASS` | `52/52` (0 findings) | `isolated` | — | Pre-merge `opus-judge` baseline |
| Phase 5 #2 | `20261210-1202Z-north-pole-gift-workshop-track` | North Pole DAG | `claude:3,codex:3` (`create`) | done | `678.0s` | `0 / 0` | `PASS` | `152/152` | `contained_dir_clean=true` | — | Surfaced HTTP 429 false-positive & premerged commit count bugs (fixed `67189b7`) |
| Phase 5 #3 | `20261210-1218Z-north-pole-gift-workshop-track` | North Pole DAG | `claude:3,codex:3` (`create`) | done | `677.1s / 90.1s / 480.6s` | `0 / 0` | `PASS` | `134/134` (1 minor) | `contained_dir_clean=true` | — | Clean verification after `67189b7` |
| Phase 5 #4 | `20261210-1320Z-secret-santa-web-app-build-a-s` | [examples/secret-santa.md](examples/secret-santa.md) | `claude:3` (`fork`) | done | `814.0s / 24.5s / 717.6s` | `0 / 0` | `PASS` | `68/68` | `elf-3` clean | `~$0.164` (`51.7` min) | First `fork`+`pull`+SVG+QR run; surfaced `2e45941` idle wait |
| Phase 5 #5 | `20261210-1340Z-north-pole-workshop-dashboard` | [examples/north-pole.md](examples/north-pole.md) | `claude:3,codex:3` (`fork`) | done | `1912.9s / 47.9s / 1754.7s` | `0 / 0` | `56 passed · 0 failed · 0 skipped` | `143/143` | `8/8` clean; `contained_dir_clean=true` | `~$0.682` (`215.4` min) | Sequential-wave baseline (4 waves); [Markdown report](docs/demo-run/run5-north-pole-report.md) |
| Phase 5 #6 | `20261210-1413Z-todo-rest-api-build-a-compact` | [examples/todo-api.md](examples/todo-api.md) | `claude:3` (`fork`) | done | `724.0s / 25.6s / 629.2s` | `0 / 0` | `28 passed · 0 failed · 0 skipped` | `104/104` | `3/3` clean | `~$0.145` (`45.8` min) | Sequential-wave Todo API baseline |
| Phase 5 #7 | `20261210-1426Z-secret-santa-web-app-build-a-s` | [examples/secret-santa.md](examples/secret-santa.md) | `claude:2,codex:1` (`fork`) | done | `364.7s / 24.5s / 260.7s` | `0 / 0` | `24 passed · 0 failed · 0 skipped` | `68/68` | `3/3` clean; `contained_dir_clean=true` | `~$0.069` (`21.9` min) | Post-`2e45941`: 2.23× faster in total than #4 (2.75× in the work phase; different team) |
| **Phase 5 #8** | `20261210-1611Z-secret-santa-web-app-build-a-s` | [examples/secret-santa.md](examples/secret-santa.md) | `claude:2,codex:1` (`fork` 8.8s) | done | `300.7s / 32.6s / 188.3s` | `0 / 0` | `30/0/0` · **`11/11` HTTP** | `65/65` | `3/3` clean; `contained_dir_clean=true` | **`~$0.054`** (`17.0` min) | Wave 1 parallel soft handoffs (`cdb253d`); [Markdown report](docs/demo-run/report.md) · [Patch notes](docs/demo-run/PATCH_NOTES.md) |
| **Phase 5 #9** | `20261210-1617Z-todo-rest-api-build-a-compact` | [examples/todo-api.md](examples/todo-api.md) | `claude:3` (`fork` 8.8s) | done | `238.2s / 31.0s / 133.3s` | `0 / 0` | `28/0/0` · **`16/16` HTTP** | `92/92` | `3/3` clean | **`~$0.041`** (`12.9` min) | 3.04× faster & 3.5× cheaper than #6 |
| **Phase 5 #10** | `20261210-1622Z-north-pole-workshop-dashboard` | [examples/north-pole.md](examples/north-pole.md) | `claude:3,codex:3` (`fork` 8.8s) | done | `921.7s / 57.7s / 700.5s` | `0 / 0` | `51/0/0` · **`24/24` HTTP** | `138/138` | `8/8` clean; `contained_dir_clean=true` | **`~$0.312`** (`98.5` min) | 2.07× faster & 2.2× cheaper than #5 (3 waves, 22 commits); [Markdown report](docs/demo-run/north-pole-report.md) · [Patch notes](docs/demo-run/north-pole-PATCH_NOTES.md) |

- Full machine-generated bench telemetry lives in [docs/RESULTS.md](docs/RESULTS.md) and [docs/RESULTS.json](docs/RESULTS.json); permanent offline-readable report and deterministic patch-note copies are in [docs/demo-run/report.md](docs/demo-run/report.md), [docs/demo-run/north-pole-report.md](docs/demo-run/north-pole-report.md), [docs/demo-run/PATCH_NOTES.md](docs/demo-run/PATCH_NOTES.md), and [docs/demo-run/north-pole-PATCH_NOTES.md](docs/demo-run/north-pole-PATCH_NOTES.md); fork/MCP latency measurements are in [docs/ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md).
- The recorded runs predate `2f2c0e4`: in Runs `#8` and `#10` every `chat_say(attach_commit=true)` call was refused (6/6 and 15/15, a `git rev-parse --short` bug), so the elves confirmed pushes with `git ls-remote` and typed the commit ids, which Receipts checked against the bundle. The refusals show in the replayed chat and in the report's Timeline.
- Post-Run-#10 additions (`--repo` hardening, `--issue`, Windows/macOS portability, and Hypothesis fuzz fixes) are **verified offline** with fakes. `PATCH_NOTES.md` and `Receipts` (`elves/receipts.py`) were verified offline and run read-only against the stored real Run `#8` (`38` claims: `33` verified, `5` consistent, `0` contradicted, `0` unverifiable) and Run `#10` (`93` claims: `76` verified, `17` consistent, `0` contradicted, `0` unverifiable) disk and git bundle artifacts. `elves say` was verified offline and in one live Archil run with **mock elves** (`20261211-1037Z-live-elves-say-mock-demo`, [watch capture](docs/demo-run/say-watch-mock.txt)); `--no-keep-awake` (`elves/keep_awake.py`), `--notify` (`elves/notify.py`, mocked HTTP transports), and `--review` cross-brain review (`elves/review.py`, off by default) are verified offline only and have not yet been run live with Claude. `elves hands` (`elves/hands.py`) has no live Archil run yet either: its tests use fakes and real local git ([docs/SAFE_HANDS.md](docs/SAFE_HANDS.md#tests)).
- The opt-in live Archil check `tests/test_live_mock.py` exercises the same end-to-end pipeline with mock elves, real sandboxes, the real disk, HTTP verification, and cleanup against `SandboxMountSpec(disk=..., path="/workshop", subdirectory=f"jobs/{job_id}")`.

</details>

<details>
<summary>How Elves uses Archil (SDK call matrix & 6-phase pipeline)</summary>

Elves uses Archil as both the execution boundary and the shared control plane (`elves/archil_client.py`, `elves/workshop.py`, `elves/report.py`, `elves/orchestrator.py`, `elves/bridge.py`):

| Archil SDK call | How Elves uses it |
|---|---|
| `archil.Archil(api_key=..., region=...)` | Builds the explicit client from `ARCHIL_API_KEY` and `ARCHIL_REGION`. |
| `client.disks.create(name="elves-workshop")` | `elves init` creates the persistent workshop disk. The creation token is not stored. |
| `client.disks.get(id)` | Reopens the workshop disk from `ELVES_DISK_ID` for `init`, `bridge`, `run`, `watch`, `jobs`, `report`, and `doctor`. |
| `client.disks.list(name=...)` | `elves init` looks for an existing `elves-workshop` disk in the configured region and reuses it instead of creating a second one. |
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
| `Sandbox.start(wait=True)` / `Sandbox.refresh()` | Starts Santa again after the fork, and starts any fork that comes back stopped. When `stop()` raises, `refresh()` reads Santa's current status, so a Santa that did stop is started again before the fallback. |
| `sandbox.fork()` | Stops Santa once after committing `CONTRACT.md`, forks all elf sandboxes in parallel, each starting on Santa's `/work` checkout with the per-job `/workshop` mount, then restarts Santa and the live dashboard (`spawn_mode="fork"`), falling back cleanly to `create_elf_sandbox` on a fork error (forks it never got back are found by label and deleted first); if Santa itself does not restart, the job stops before any elf works. |
| `Disk.put_object(key, body, content_type)` | Writes task, plan, metadata, board entries, individual chat messages, result summaries, `result/report.html`, and `result/live.html` every few seconds; Santa's sandbox serves the same files through `/workshop/result`. |
| `Disk.get_object(key)` | Reads task, plan, metadata, board, chat, logs, and summaries for the watcher, job list, and reports. |
| `Disk.head_object(key)` | Reads an object's size before a capped read that has no listing size, so an object over the cap is refused before any of it is downloaded. |
| `Disk.append_object(key, body)` | Appends redacted JSON-lines audit events to `logs/<agent>.jsonl`. |
| `Disk.list_objects(prefix, recursive=...)` | Enumerates job ids, chat files, board files, and log files. |
| `Disk.share(key, expires_in=604800)` | Mints the seven-day share URL for the self-contained HTML report. |

**Six phases of a run:** **1. INIT** (create Santa sandbox, start live dashboard on port 8080, write `task.md` & `meta.json`, init/clone `/workshop/repo.git`) → **2. PLAN** (Santa returns `CONTRACT.md`, `depends_on`/`provides` DAG, disjoint `owns`, install/test/start commands; `--elves auto` picks `1–19`) → **3. SPAWN** (`sandbox.fork()` or parallel create) → **4. WORK** (`TaskQueue` wave scheduler with `attach_commit=true` handoffs and auto-failover) → **5. INTEGRATE** (merge branches, install, test, at most 2 Santa repair rounds) → **6. SHOWTIME & QA** (start app, expose port, optional 2-round QA elf, upload HTML/Markdown reports, mint 7-day share URL, clean up).

</details>

<details>
<summary>Security model & brain isolation (claude, codex, disabled CLIs)</summary>

Elves protects the laptop from agent execution; it is not a multi-user authorization system.

- **Claude Code (`isolated`):** Santa and default elves run via `claude -p` with `--tools ""`, `--strict-mcp-config`, and `--allowedTools "mcp__elves__*"`, so built-in local shell and file tools are absent (`0` local tool calls verified live by `elves doctor`).
- **Codex CLI (`isolated`, verified live by `elves doctor`):** Multi-brain teams (`--team claude:3,codex:3`, no `--allow-contained` needed) launch Codex with an ephemeral stripped `-c model_catalog_json=...` (removing built-in `apply_patch_tool_type`, `shell_type`, searches, and experimental tools, verified fail-closed in `check_auth`), 10 local-execution `--disable` feature flags (`shell_tool`, `unified_exec`, `unified_exec_tty`, `shell_snapshot`, `apps`, `browser_use`, `computer_use`, `view_image`, `plugins`, and `hooks`), `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory (`0` local tool calls, `2` MCP calls; the probe file was written in the sandbox, not on the laptop). Earlier Codex runs used `--allow-contained`: each one's empty `-C` working directory stayed empty (`contained_dir_clean=true`), the one folder on the laptop those runs checked.
- **Disabled local CLIs (`not enabled`):** `devin` and `pi` have adapter code that project policy disables, and `agy`, `opencode` and `hermes` were researched only and have no adapter; the boundaries are `contained`-only execution or API-key / metered billing (see [docs/BRAINS.md](docs/BRAINS.md)).
- **Planning isolated from local MCP servers:** Santa's planning `claude -p` call runs with `--tools ""` and `--strict-mcp-config` pointed at an empty MCP config in a fresh temporary directory.
- **Credentials & allowlisted environment:** Preflight accepts `claude auth status` `authMethod == "claude.ai"` (never `--bare`) and `codex` ChatGPT subscription auth (`billing_risk == False`). `filter_env()` / `clean_claude_env()` keep a minimal allowlist (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`, `SHELL`, `TMPDIR`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, plus `LC_*`, `XDG_*`, and `ELVES_*`), with secret-name denial (`ANTHROPIC_*`, `OPENAI_*`, `ARCHIL_*`, `GOOGLE_*`, `*_API_KEY`, `*_AUTH_TOKEN`, `*_SECRET`) taking precedence.
- **Child env & atomic `.env`:** `ARCHIL_API_KEY` stays local and is passed to `elves bridge` via a mode-`0600` temporary child env file. `elves init` updates only `ELVES_DISK_ID=` via `tempfile.mkstemp()` (`O_EXCL`, mode `0600` for new files) and `os.replace()`.
- **Per-job mount & secret redaction:** Every sandbox mounts only `jobs/<job_id>` at `/workshop`. `public_text()` redacts HTTP(S) userinfo, `sk-ant-...`, `key-...`, bearer tokens, and `gh[pousr]_...` tokens across logs, streams, CLI errors, `--repo` remotes, and reports (best-effort regex redaction).
- **Contained host check & lifecycle:** When `--allow-contained` is passed for a contained brain, Elves verifies the empty working directory post-run (`contained_dir_clean`). Sandboxes carry `app=elves`, `job`, and `agent` labels, finite TTLs, and `on_timeout="delete"`.
- **Honest bearer boundaries:** Exposed app URLs, port-8080 live dashboards, and 7-day report share URLs are bearer links while live; do not paste personal secrets into tasks, repos, or chat.

</details>

<details>
<summary>Configuration (.env), full CLI options, cost & TTLs, and troubleshooting</summary>

### Prerequisites & configuration (`.env`)

- Linux (verified live), macOS (POSIX compatible), or Windows (hardened & verified offline; see [docs/PLATFORMS.md](docs/PLATFORMS.md)), Python `3.12` or `3.13`, `uv`, an Archil account (`ARCHIL_API_KEY`), and `claude` logged in to `claude.ai` for real runs.
- `.env.example` declares these variables (process environment variables override `.env`):

| Variable | Default / example | Meaning |
|---|---|---|
| `ARCHIL_API_KEY` | `key-...` | Required Archil API key. Never commit the real value. |
| `ARCHIL_REGION` | `aws-us-east-1` | Archil region used for the client, disk, and sandboxes. |
| `ELVES_DISK_ID` | empty | Workshop disk id, filled in by `elves init`. |
| `ELVES_MODEL` | `sonnet` | Claude model used by elf brains. |
| `ELVES_SANTA_MODEL` | `opus` | Claude model used for Santa planning and repair. |
| `ELVES_SANTA_EFFORT` | `medium` | Santa effort (`low`, `medium`, `high`, `xhigh`, `max`). |
| `ELVES_ELF_EFFORT` | `medium` | Elf effort (`low`, `medium`, `high`, `xhigh`, `max`). |
| `ELVES_MAX_BRAINS` | `8` | Max concurrent brain processes on the laptop (`TaskQueue` queues extra tasks). |
| `ELVES_STALL_TIMEOUT` | `300` | Seconds without MCP tool activity before a brain is marked stalled (grows by the bridge's 600 s `bash` cap while a tool call is running). |

### Complete CLI options

- **`elves run [TASK]`:** `--task-file PATH`, `--issue URL`, `--elves <auto|1-19>`, `--team SPEC` (e.g. `claude:3,codex:3`), `--santa BRAIN` (hidden; default `claude`), `--allow-contained`, `--no-qa`, `--repo URL`, `--mock`, `--keep-alive MINUTES` (default `30`), `--timeout SECONDS` (default `1200`), `--no-keep-awake`, `--notify TARGET`, `--review`, `--env-file PATH`.
- **`elves watch JOB`:** `--interval SECONDS` (default `1.5`), `--once`, `--until-done`, `--replay`, `--speed MULTIPLIER` (default `20.0`), `--env-file PATH`.
- **`elves report JOB`:** `--markdown`, `--env-file PATH`.
- **`elves receipts JOB`:** `--json`, `--env-file PATH`.
- **`elves say JOB MESSAGE`:** `--env-file PATH`.
- **`elves cleanup`:** `--job JOB`, `--yes` (`-y`), `--env-file PATH`.
- **`elves doctor`:** `--brains LIST`, `--offline`, `--json`, `--env-file PATH`.
- **`elves ps`:** `--job JOB`, `--env-file PATH`.
- **`elves bridge`:** `--job JOB`, `--agent NAME`, `--sandbox ID`, `--cwd PATH` (default `/work`), `--team NAMES`, `--read-only`, `--env-file PATH`.
- **`elves bench` / `elves hands` / `elves pull` / `elves disk` / `elves jobs` / `elves init`:** see [docs/CLI.md](docs/CLI.md).

Example `elves run` summary output (from live Run `#8`; interactive terminals also print a QR code of the app URL):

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

### Cost & TTL formulas

- Each job uses `N + 1` primary sandboxes (default 2 vCPUs, 4096 MiB on `node:24-bookworm`, ~$0.19/hour).
- **Archil compute estimate:** `sandbox minutes × (vCPUs × $0.055/vCPU-hour + GiB × $0.020/GiB-hour)`, Archil's published Developer and Team rates ([archil.com/pricing](https://archil.com/pricing), read 2026-12-14); excludes LLM subscriptions, disk storage, and egress.
- **TTLs:** Elves scale via `elf_ttl_seconds(brain_timeout)` (`max(1800, 2 * brain_timeout + 600)`); Santa starts with `santa_ttl_seconds(brain_timeout, keep_alive_minutes)` and calls `set_timeout(keep_alive * 60)` once live. Lower `--keep-alive` (or `0`) to delete Santa immediately after the run.

### Troubleshooting

| Message starts with | Do this |
|---|---|
| `ARCHIL_API_KEY is not set` / `… still has the placeholder value` | Edit `.env` in the repository root or export `ARCHIL_API_KEY` |
| `ARCHIL_REGION='…' is not an Archil region` | Set `ARCHIL_REGION` to one of the listed Archil regions |
| `Workshop disk ELVES_DISK_ID=… was not found` | Match `ARCHIL_REGION` to where the disk was created, or clear `ELVES_DISK_ID=` and run `uv run elves init` |
| ``Claude Code (`claude`) is not installed`` | Install Claude Code (`curl -fsSL https://claude.ai/install.sh \| bash`; in Windows PowerShell `irm https://claude.ai/install.ps1 \| iex`), or use `--mock` |
| `Claude Code is not logged in with a claude.ai account` | Run `claude`, type `/login` with your `claude.ai` subscription (`ANTHROPIC_*` env keys are ignored) |
| `Could not reach Archil` / `Timed out talking to Archil` | Check network/proxy settings and run `uv run elves cleanup --job JOB_ID` |

</details>

<details>
<summary>Limitations & development commands</summary>

### Limitations

- Elves is a hackathon demonstration, not a production orchestrator.
- The planner is opinionated toward small Node/CommonJS/npm web applications listening on port 3000 (`--repo` seeds existing git repositories, not arbitrary language buildpacks).
- `--mock` uses a fixed tiny Node app plan to demonstrate orchestration rather than solving arbitrary prompts.
- File ownership is validated in the plan and emphasized in prompts, not enforced as a filesystem ACL inside a checkout.
- Concurrent elf sandboxes are capped at `19` (leaving `1` of the Developer plan's `20` concurrent sandboxes for Santa); larger `depends_on` DAGs reuse sandboxes across waves. Archil's Free plan allows `5` concurrent sandboxes and sessions of up to 30 minutes ([archil.com/pricing](https://archil.com/pricing), read 2026-12-14): Santa plus up to 4 elves fits that cap (`--elves 4` or fewer; the QA elf runs in Santa's sandbox); a 6-elf team (7 sandboxes) does not, and the default `--elves auto` lets Santa pick up to 19. Elves also asks Archil for lifetimes beyond 30 minutes: `9300 s` for Santa and `3000 s` per elf by default, and never less than `5100 s` for Santa. It has not been run on a Free account, so whether Archil refuses or shortens those there is untested.
- Only `claude` and `codex` are enabled as brains; `devin` and `pi` adapters exist but are disabled by policy, and `agy`, `opencode` and `hermes` have no adapter.
- Santa has at most two integration repair rounds (`MAX_HEAL_ROUNDS = 2`); unresolved conflicts or failing tests fail the job.
- Secret redaction is regex-based; cleanup is best-effort with Archil TTLs as backstop; exposed app URLs and 7-day report share links are temporary bearer URLs.
- Opt-in `--notify` alerts (`ntfy:<topic>` or `telegram`) are off by default; `ntfy.sh` topics are public (choose a long random topic name) and alerts include bearer app/report URLs. Keep-awake (`elves/keep_awake.py`) and `--notify` (`elves/notify.py`) are verified offline with fakes/mock transports, and `--review` cross-brain branch review (`elves/review.py`, off by default) is verified offline only (not yet run live with Claude).

### Development

Offline checks and linting (no `.env`, Archil, or Claude calls required):

```bash
uv run elves doctor --offline
uv run pytest -q
uvx ruff@0.9.0 check .
bash scripts/verify_quickstart.sh
```

Opt-in live Archil checks:

```bash
ELVES_LIVE_TESTS=1 uv run pytest tests/test_live_mock.py
uv run python scripts/smoke_bridge.py
```

</details>

## License

MIT — see [LICENSE](LICENSE).
