# Elves FAQ

Answers for hackathon judges and reviewers, verified directly against the codebase and recorded runs.

## Why Elves instead of existing multi-agent frameworks or IDE agents?

- **Local execution isolation without giving up your CLI agent tools:** Existing IDE agents and agent frameworks normally run shell commands and tests directly on your laptop unless you containerize your whole editor or manage cloud VM images by hand. Elves keeps agent **brains** (`claude`, `codex`) on your laptop with local execution switched off (`--tools ""` for Claude; stripped `model_catalog_json` + 10 `--disable` flags + `-s read-only` + empty `-C` for Codex) while moving all **hands** (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, git, `npm install`, `npm test`, live HTTP server) inside per-agent Archil sandboxes.
- **Deterministic orchestration, LLM planning/coding:** An LLM plans the `CONTRACT.md`, owned paths, and dependency DAG (`depends_on` / `provides`), and elves code in parallel inside isolated sandboxes. The Python orchestrator (`elves/orchestrator.py`) — not an LLM — manages sandbox lifecycles, ownership diffs, `git merge --no-ff`, installs/tests, public port exposure, QA rounds, cost calculation, reports, and cleanup.
- **Cross-elf parallel soft handoffs + git integrity:** In Wave 1 (`cdb253d`), downstream elves start immediately in parallel and coordinate pushed commits in the shared chat (`chat_say(..., attach_commit=true)` makes the bridge check the commit is on `origin` and attach its id) while ownership guards flag any file edited outside an elf's declared `owns`. In the recorded Runs `#8` and `#10` every `attach_commit` call was refused (6/6 and 15/15) by a `git rev-parse --short` bug that `2f2c0e4` fixed after the runs; the elves confirmed each push with `git ls-remote` and typed the commit id instead, and Receipts checked those ids against the git bundle. Santa also never merges a branch that holds commits of a teammate's attempt that failed: a dependent that merged it after its READY runs again on top of the retry. No attempt failed in Runs `#8` and `#10` (3/3 and 8/8 succeeded), so that path is tested offline only (`tests/test_e2e_faults.py`, `tests/test_branches_holding.py` with real git).

## Why Archil?

Elves uses Archil as both the execution sandbox boundary and the shared control plane:

1. **`sandbox.fork()`:** After Santa commits `CONTRACT.md`, Santa's sandbox stops once (Archil forks a sandbox with a mounted disk only once it is stopped; forks of a running or paused Santa failed in our live spike), forks into K elf sandboxes in parallel and starts again. That stop, fork and restart took `8.8 s` in Runs `#8–#10`, for 3 forks and for 6, within a `9.3–10.0 s` total spawn phase; the three `fork()` calls alone took `1.49 s` in the live spike. Each fork starts on Santa's `/work` checkout and inherits the per-job `/workshop` mount.
2. **Per-job mount isolation (`SandboxMountSpec`):** Every sandbox mounts only `jobs/<job_id>` at `/workshop` (`subdirectory=f"jobs/{job_id}"`), holding the bare remote (`/workshop/repo.git`), board, chat, logs, and reports — never exposing other jobs on the shared disk.
3. **Dual disk access:** `elves watch` and `elves report` read only Archil's object API (`list_objects`, `get_object`) without entering any sandbox, while sandboxes use the mounted filesystem directly.
4. **Live preview + 7-day sharing:** `Sandbox.expose_port()` publishes both the finished app (`port 3000`) and live dashboard (`port 8080`, `result/live.html`); `Disk.share()` publishes a 7-day bearer HTML report link (`SHARE_SECONDS = 604800`).
5. **Infrastructure TTL safety net:** Every sandbox carries `app=elves`, `job`, `agent`, and `run` labels with `on_timeout="delete"` and finite TTLs, backed up by `finally` cleanup, label reconciliation, and `elves cleanup`.

## Why subscription logins (`claude.ai` / ChatGPT) instead of API keys?

Honest answer: hackathon and individual developers typically already pay for Claude Pro/Max or ChatGPT Plus/Pro subscriptions and want predictable subscription quota without pasting long-lived `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` secrets into agent sandboxes or risking unexpected metered API spend during multi-agent loops.

- Elves enforces subscription auth at preflight (`claude auth status` requiring `"authMethod": "claude.ai"`, never passing `--bare`; `codex login status` rejecting API-key auth with `billing_risk=True`).
- `clean_claude_env()` and `filter_env()` build a minimal allowlist and **block** secret variables (`ANTHROPIC_*`, `OPENAI_*`, `ARCHIL_*`, `*_API_KEY`, `*_SECRET`, etc.) even if set inside allowed prefixes.
- Users still bring their own valid `claude.ai` subscription (required, because Santa always plans with Claude) and `ARCHIL_API_KEY` (only read locally by the Python CLI/bridge via a `0600` `child.env` file, never injected into sandboxes). A ChatGPT/Codex CLI login is optional and only needed for teams that include `codex`.

## What does a run cost on Archil?

Measured Archil compute estimates (`sandbox minutes * (vCPUs * $0.055/vCPU-h + GiB * $0.020/GiB-h)`, Archil's published Developer and Team rates from [archil.com/pricing](https://archil.com/pricing), read 2026-12-14; ~$0.19/h per default `2 vCPU / 4 GiB` sandbox; recorded in [docs/RESULTS.md](RESULTS.md) and [README](../README.md#verified-live-runs)):

| Live Run | Task | Team & spawn | Total / Plan / Work | Est. Archil compute | Tests & HTTP Acceptance |
|---|---|---|---|---|---|
| Phase 5 #9 | `examples/todo-api.md` | `claude:3` (`fork` 8.8s) | `238.2s / 31.0s / 133.3s` | **`~$0.041`** (`12.9` sandbox-min) | `28/0/0` · `16/16` HTTP |
| Phase 5 #8 | `examples/secret-santa.md` | `claude:2,codex:1` (`fork` 8.8s) | `300.7s / 32.6s / 188.3s` | **`~$0.054`** (`17.0` sandbox-min) | `30/0/0` · `11/11` HTTP |
| Phase 5 #10 | `examples/north-pole.md` | `claude:3,codex:3` (`fork` 8.8s) | `921.7s / 57.7s / 700.5s` | **`~$0.312`** (`98.5` sandbox-min) | `51/0/0` · `24/24` HTTP |

*Estimates exclude LLM subscription usage, Archil disk storage, and egress; Santa `--keep-alive` adds up to ~$0.003/min while serving the temporary demo URL.*

## How does the security model work (`isolated` vs `contained`)?

1. **Tool boundary (`isolated`):** Both `claude` and `codex` are empirically verified live via `elves doctor` (`0` local tool calls). The host-file evidence is specific: in historical contained runs Codex's empty `-C` working directories stayed empty (`contained_dir_clean=true`), while Claude's local shell/file tools are absent by construction:
   - **Claude Code (`isolated`):** `--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`.
   - **Codex CLI (`isolated`):** ephemeral stripped `-c model_catalog_json=...` (removing `apply_patch_tool_type`, `shell_type`, search, experimental tools, verified fail-closed in `check_auth`), 10 `--disable` flags, `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory.
   - **Contained fallback:** Disabled adapters (`devin`, `pi`, `agy`, `opencode`, `hermes`) stay blocked. Any future `contained` adapter requires `--allow-contained` and runs an automatic post-run empty-directory host check recorded in `summary.json` and reports.
2. **Untrusted input sanitization:** Terminal printers (`elves/term.py`) strip ANSI/C0/C1 control sequences; HTML reports escape all text, redact credentials/tokens, and emit clickable links only for validated `http(s)://` `app_url` and canonical `https://github.com/owner/repo/issues/N` URLs; `elves pull` disables git hooks/filters/smudge, inspects trees for NTFS/APFS collisions and path traversals, and writes symlinks as plain text files without executing repo code.
3. **Honest boundaries & deliberate non-goals:** Regex secret redaction is best-effort; 7-day report share links and exposed app/dashboard URLs are bearer links while live; Elves protects the laptop from sandbox code execution and is not a multi-tenant authorization system. See ["What Elves deliberately does NOT do" in `docs/SECURITY.md`](SECURITY.md#what-elves-deliberately-does-not-do) for every enforced non-goal (including same-job `/workshop/chat/` spoofing limits for `elves say`) paired with its test proof.

## How does Elves prevent hallucinated agent claims ("Receipts")?

`elves receipts JOB [--json]` ([elves/receipts.py](../elves/receipts.py)) extracts testable claims from agent `chat/` and `board/` records—commit SHAs, branch names, file deliveries, passing test counts, QA checks, live app URLs, and board `done` statuses—and checks every claim offline against `export/repo.bundle`, tool logs, ownership checks, QA rounds, and `summary.json`.

- Every HTML (`report.html`) and Markdown report surfaces per-message badges (`verified`, `contradicted`, `unverifiable`) alongside a full `Receipts` table, deterministic `PATCH_NOTES.md`, and operator `elves say` highlights.
- Checked read-only offline against archived real run artifacts ([docs/RESULTS.md](RESULTS.md)): Run `#8` (`Secret Santa`: **38 claims, 0 contradicted** (33 verified, 5 consistent)) and Run `#10` (`North Pole`: **93 claims, 0 contradicted** (76 verified, 17 consistent)).

## What was verified live vs offline?

- **Verified live on Archil (`Dec 10, 2026`):** All **10/10 Phase 5 runs + 1 baseline** completed `done` (`Phase 5 #1–#10`, including parallel cross-elf soft handoffs in `#8–#10`, plus the earlier baseline), live `sandbox.fork()` spike ([ARCHIL_NOTES.md](ARCHIL_NOTES.md)), and live `elves doctor --brains codex --json` (`isolated`, `0` local tool calls, ChatGPT auth without calling Claude).

- **Verified read-only against archived live disk & git bundles (`Dec 11, 2026`):** `PATCH_NOTES.md` generation ([demo-run/PATCH_NOTES.md](demo-run/PATCH_NOTES.md), [demo-run/north-pole-PATCH_NOTES.md](demo-run/north-pole-PATCH_NOTES.md)) and `Receipts` claim verification (Run `#8`: 38 claims, 0 contradicted; Run `#10`: 93 claims, 0 contradicted).
- **Verified live on Archil with mock elves (`Dec 11, 2026`, `$0` Claude):** `elves say` human-in-the-loop chat in job `20261211-1037Z-live-elves-say-mock-demo` ([say-watch-mock.txt](demo-run/say-watch-mock.txt): 33 s into the job the operator's `@all` message is in the shared chat and highlighted by `elves watch`; the capture ends before the elves replied and while its 3 sandboxes were still running).
- **Not yet needed live:** Santa's repair rounds (merge conflict, failing tests, QA bugs). All 11 live runs finished with `0` conflicts and `0` repair rounds, so that path is covered only offline (`tests/test_e2e_run.py`, `tests/test_e2e_faults.py`).
- **Verified offline (in-memory & sandbox fakes, zero live LLM calls):** `--no-keep-awake` ([elves/keep_awake.py](../elves/keep_awake.py)), `--notify` ([elves/notify.py](../elves/notify.py), mocked HTTP transports), `--review` cross-brain read-only branch review ([elves/review.py](../elves/review.py), off by default), `--repo` validation/shallow-clone/size-cap/stack inspection ([EXISTING_REPOS.md](EXISTING_REPOS.md)), `elves run --issue` ([elves/issue_loader.py](../elves/issue_loader.py)), `elves watch --replay` ([elves/watch.py](../elves/watch.py)), `scripts/make_video.py`, Windows/macOS portability hardening ([PLATFORMS.md](PLATFORMS.md)), and extended Hypothesis property/fuzz testing (`tests/test_fuzz_*.py`: up to `150` derandomized examples per property in CI, and an opt-in `HYPOTHESIS_PROFILE=fuzz` profile with `max_examples=5000`).

## How can a judge reproduce Elves quickly?

```bash
# Option A: no clone, no .env, no keys: replay the recorded live Run #10 offline (no sandboxes, no LLM calls)
uvx --from git+https://github.com/ph56jk/elves elves demo
uvx --from git+https://github.com/ph56jk/elves elves --help

# Option B: clone for offline tests and live Archil runs
git clone https://github.com/ph56jk/elves
cd elves
uv sync
uv run elves demo                                      # the same offline replay, from the clone
uv run pytest -q                                       # 100% offline suite + fuzz tests (no keys needed)
uv run elves doctor --offline                          # offline CLI install, env filtering, and auth check
cp .env.example .env                                   # add ARCHIL_API_KEY
uv run elves init                                      # creates/reuses shared Archil disk
./demo.sh --mock                                       # real Archil sandboxes, scripted elves, $0 Claude
./demo.sh                                              # live Claude Code run (requires claude.ai login)
```
