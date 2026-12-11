# Elves FAQ

Answers for hackathon judges and reviewers, verified directly against the codebase and recorded runs.

## Why Elves instead of existing multi-agent frameworks or IDE agents?

- **Local execution isolation without giving up your CLI agent tools:** Existing IDE agents and agent frameworks normally run shell commands and tests directly on your laptop unless you containerize your whole editor or manage cloud VM images by hand. Elves keeps agent **brains** (`claude`, `codex`) on your laptop with local execution switched off (`--tools ""` for Claude; stripped `model_catalog_json` + 10 `--disable` flags + `-s read-only` + empty `-C` for Codex) while moving all **hands** (`bash`, `read_file`, `write_file`, `edit_file`, `list_files`, `grep`, git, `npm install`, `npm test`, live HTTP server) inside per-agent Archil sandboxes.
- **Deterministic orchestration, LLM planning/coding:** An LLM plans the `CONTRACT.md`, owned paths, and dependency DAG (`depends_on` / `provides`), and elves code in parallel inside isolated sandboxes. The Python orchestrator (`elves/orchestrator.py`) — not an LLM — manages sandbox lifecycles, ownership diffs, `git merge --no-ff`, installs/tests, public port exposure, QA rounds, cost calculation, reports, and cleanup.
- **Cross-elf parallel soft handoffs + git integrity:** In Wave 1 (`cdb253d`), downstream elves start immediately in parallel and coordinate pushed commits (`chat_say(..., attach_commit=true)` verified on `origin`) while ownership guards flag any file edited outside an elf's declared `owns`.

## Why Archil?

Elves uses Archil as both the execution sandbox boundary and the shared control plane:

1. **`sandbox.fork()`:** After Santa commits `CONTRACT.md`, Santa's sandbox stops once and forks into K elf sandboxes in parallel (`8.8 s` across Runs `#8–#10` for 3–6 forks), pre-warming `/work` and inheriting per-job `/workshop` mounts.
2. **Per-job mount isolation (`SandboxMountSpec`):** Every sandbox mounts only `jobs/<job_id>` at `/workshop` (`subdirectory=f"jobs/{job_id}"`), holding the bare remote (`/workshop/repo.git`), board, chat, logs, and reports — never exposing other jobs on the shared disk.
3. **Dual disk access:** `elves watch` and `elves report` read only Archil's object API (`list_objects`, `get_object`) without entering any sandbox, while sandboxes use the mounted filesystem directly.
4. **Live preview + 7-day sharing:** `Sandbox.expose_port()` publishes both the finished app (`port 3000`) and live dashboard (`port 8080`, `result/live.html`); `Disk.share()` publishes a 7-day bearer HTML report link (`SHARE_SECONDS = 604800`).
5. **Infrastructure TTL safety net:** Every sandbox carries `app=elves`, `job`, `agent`, and `run` labels with `on_timeout="delete"` and finite TTLs, backed up by `finally` cleanup, label reconciliation, and `elves cleanup`.

## Why subscription logins (`claude.ai` / ChatGPT) instead of API keys?

Honest answer: hackathon and individual developers typically already pay for Claude Pro/Max or ChatGPT Plus/Pro subscriptions and want predictable subscription quota without pasting long-lived `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` secrets into agent sandboxes or risking unexpected metered API spend during multi-agent loops.

- Elves enforces subscription auth at preflight (`claude auth status` requiring `"authMethod": "claude.ai"`, never passing `--bare`; `codex login status` rejecting API-key auth with `billing_risk=True`).
- `clean_claude_env()` and `filter_env()` build a minimal allowlist and **block** secret variables (`ANTHROPIC_*`, `OPENAI_*`, `ARCHIL_*`, `*_API_KEY`, `*_SECRET`, etc.) even if set inside allowed prefixes.
- Users still bring their own valid `claude.ai` / ChatGPT subscription and `ARCHIL_API_KEY` (only read locally by the Python CLI/bridge via a `0600` `child.env` file, never injected into sandboxes).

## What does a run cost on Archil?

Measured Archil compute estimates (`sandbox minutes * (vCPUs * $0.055/vCPU-h + GiB * $0.020/GiB-h)`, ~$0.19/h per default `2 vCPU / 4 GiB` sandbox; recorded in [docs/RESULTS.md](RESULTS.md) and [README](../README.md#verified-live-runs)):

| Live Run | Task | Team & spawn | Total / Plan / Work | Est. Archil compute | Tests & HTTP Acceptance |
|---|---|---|---|---|---|
| Phase 5 #9 | `examples/todo-api.md` | `claude:3` (`fork` 8.8s) | `238.2s / 31.0s / 133.3s` | **`~$0.041`** (`12.9` sandbox-min) | `28/0/0` · `16/16` HTTP |
| Phase 5 #8 | `examples/secret-santa.md` | `claude:2,codex:1` (`fork` 8.8s) | `300.7s / 32.6s / 188.3s` | **`~$0.054`** (`17.0` sandbox-min) | `30/0/0` · `11/11` HTTP |
| Phase 5 #10 | `examples/north-pole.md` | `claude:3,codex:3` (`fork` 8.8s) | `921.7s / 57.7s / 700.5s` | **`~$0.312`** (`98.5` sandbox-min) | `51/0/0` · `24/24` HTTP |

*Estimates exclude LLM subscription usage, Archil disk storage, and egress; Santa `--keep-alive` adds up to ~$0.003/min while serving the temporary demo URL.*

## How does the security model work (`isolated` vs `contained`)?

1. **Tool boundary (`isolated`):** Both `claude` and `codex` are empirically verified live via `elves doctor` (`0` local tool calls; `0` host files written):
   - **Claude Code (`isolated`):** `--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`.
   - **Codex CLI (`isolated`):** ephemeral stripped `-c model_catalog_json=...` (removing `apply_patch_tool_type`, `shell_type`, search, experimental tools, verified fail-closed in `check_auth`), 10 `--disable` flags, `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory.
   - **Contained fallback:** Disabled adapters (`devin`, `pi`, `agy`, `opencode`, `hermes`) stay blocked. Any future `contained` adapter requires `--allow-contained` and runs an automatic post-run empty-directory host check recorded in `summary.json` and reports.
2. **Untrusted input sanitization:** Terminal printers (`elves/term.py`) strip ANSI/C0/C1 control sequences; HTML reports escape all text, redact credentials/tokens, and emit clickable links only for validated `http(s)://` `app_url` and canonical `https://github.com/owner/repo/issues/N` URLs; `elves pull` disables git hooks/filters/smudge, inspects trees for NTFS/APFS collisions and path traversals, and writes symlinks as plain text files without executing repo code.
3. **Honest boundaries:** Regex secret redaction is best-effort; 7-day report share links and exposed app/dashboard URLs are bearer links while live; Elves protects the laptop from sandbox code execution and is not a multi-tenant authorization system.

## What was verified live vs offline?

- **Verified live on Archil (`Dec 10, 2026`):** All **10/10** full runs (`Baseline` + `Phase 5 #1–#10`, including parallel cross-elf soft handoffs in `#8–#10`), live `sandbox.fork()` spike (`docs/ARCHIL_NOTES.md`), and live `elves doctor --brains codex --json` (`isolated`, `0` local tool calls, ChatGPT auth without calling Claude).
- **Verified offline (in-memory & sandbox fakes, no live Claude calls after `#10`):** Hypothesis property/fuzz tests (`tests/test_fuzz_*.py`) and fixes for malformed summary/timestamps, `--repo` validation/shallow-clone/size-cap/stack inspection ([docs/EXISTING_REPOS.md](EXISTING_REPOS.md)), `elves run --issue` ([elves/issue_loader.py](../elves/issue_loader.py)), `elves watch --replay` ([elves/watch.py](../elves/watch.py)), `scripts/make_video.py`, and Windows/macOS portability hardening ([docs/PLATFORMS.md](PLATFORMS.md)).

## How can a judge reproduce Elves quickly?

```bash
git clone https://github.com/ph56jk/elves && cd elves
uv sync
uv run pytest -q                                       # 100% offline suite + fuzz tests (no keys needed)
uv run elves doctor --offline --json                   # offline CLI + env filtering check
cp .env.example .env                                   # add ARCHIL_API_KEY
uv run elves init                                      # creates/reuses shared Archil disk
./demo.sh --mock                                       # real Archil sandboxes, scripted elves, $0 Claude
./demo.sh                                              # live Claude Code run (requires claude.ai login)
```
