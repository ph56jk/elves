# Archil Holiday Hackathon Submission Map — Elves

**Tagline:** *Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench.*

**Try it in one command, no key:** `uvx --from git+https://github.com/ph56jk/elves elves demo` replays the recorded live Run #10 offline (no sandboxes, no LLM calls). In a clone: `uv run elves demo`.

> **Submitted:** demo video https://youtu.be/fFuEkU1QxGU · X post https://x.com/thanhphongho156/status/2132688944819265941

## Hackathon Requirements Checklist

| Requirement | Status / Location in Repo | Notes |
|---|---|---|
| **Built Dec 3–14, 2026 (original project)** | Git history in this repository (`main`) | Built from scratch for the Archil Holiday Hackathon (`LICENSE`: MIT). |
| **Public GitHub repository + clear README** | [github.com/ph56jk/elves](https://github.com/ph56jk/elves) · [README.md](README.md) · [docs/FAQ.md](docs/FAQ.md) | Explains problem, architecture SVG diagram ([architecture.svg](docs/img/architecture.svg)), exact Archil SDK table, security model, quickstart, honest limits, and verified results. |
| **Uses Archil platform meaningfully** | `elves/archil_client.py`, `elves/workshop.py`, `elves/orchestrator.py`, `elves/bridge.py`, `elves/hands.py`, `elves/report.py` | Live fork spike ([ARCHIL_NOTES.md](docs/ARCHIL_NOTES.md#measured-live-fork-spike-2026-12-10)): a running or paused sandbox with the disk mounted could not be forked, so Elves stops Santa, forks every elf in parallel and restarts him. Recorded Run #10 (`elves demo` replays it): 7 sandboxes (1 created, 6 forked; stop, fork and restart in 8.8 s), 8 elf branches pushed to `/workshop/repo.git` and merged, through per-job mounts (`SandboxMountSpec(subdirectory=f"jobs/{job_id}")`), ports 3000 and 8080 exposed, 1 `disk.share` link. Calls: `disks.create`/`get`/`put_object`/`get_object`/`append_object`/`list_objects`/`share` + `sandboxes.create`/`fork`/`set_timeout`/`exec`/`run`/`expose_port`/`files.upload_file`/`delete`. |
| **Public or unlisted YouTube demo video** | [https://youtu.be/fFuEkU1QxGU](https://youtu.be/fFuEkU1QxGU) · Kit in [docs/video/shot-list.md](docs/video/shot-list.md) | Reproducible 0:30 (30 s) commercial launch video built via `scripts/make_video.py` (4K master `3840x2160` + 1080p + 9:16 vertical + [demo.gif](docs/img/demo.gif)) using real Run `#8` (`claude:2,codex:1`, 300.7 s, `30/0/0` tests, `11/11` HTTP, `65/65` QA, `~$0.054`) and Run `#10` (`claude:3,codex:3`, 24/24 HTTP, 22 commits); includes [CREDITS.md](docs/video/CREDITS.md), [subtitles.srt](docs/video/subtitles.srt), and [thumbnail.svg](docs/video/thumbnail.svg). |
| **X post tagging `@archildata` with `#ArchilHolidayHack`** | [https://x.com/thanhphongho156/status/2132688944819265941](https://x.com/thanhphongho156/status/2132688944819265941) · Drafts in [docs/video/x-posts.md](docs/video/x-posts.md) | 3 tested variants (all <= 280 weighted chars including `REPO_URL` and `VIDEO_URL`). |

## Evidence Highlights for Judges

- **10/10 Phase 5 live Archil runs + 1 baseline `done` (`Baseline` + `Phase 5 #1–#10`):** Full metrics and `acceptance` HTTP check counts in [docs/RESULTS.md](docs/RESULTS.md) & [docs/RESULTS.json](docs/RESULTS.json); permanent offline-readable report copies in [docs/demo-run/report.md](docs/demo-run/report.md) (Run `#8`, Secret Santa) and [docs/demo-run/north-pole-report.md](docs/demo-run/north-pole-report.md) (Run `#10`, 6-elf North Pole).
- **Hard parts under test (offline, every CI run):** [tests/test_scheduler_properties.py](tests/test_scheduler_properties.py) runs `252` scheduler property cases. `160` are seeded simulations of random DAGs and flat plans, with failure rates from 0 to 100 % and 2 or 4 attempts per task, against a small model of git's ref rules, checking after every step: no deadlock, no starvation, no lost task, a fresh valid branch per attempt, and no retry on the brain kind that just failed while another is enabled (these drive the hard-wave scheduler, `soft_cross_elf=False`; the same-wave soft handoffs that live runs use have example tests only); `80` random graphs must report exactly the tasks on a dependency cycle; `12` are targeted cases. [tests/test_e2e_faults.py](tests/test_e2e_faults.py) runs `39` end-to-end failure injections (crashed, stalled and rate-limited elves, an upstream elf that dies after its READY handoff, a retry that resumes its own failed attempt, a failed fork, failed repairs, a Ctrl+C at `18` points across all `6` phases, from init to showtime and its QA); every run must end with zero leaked sandboxes, or report the one sandbox the test makes undeletable.
- **Empirically verified isolation (`0` local tool calls):**
  - `claude`: `--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"` (`0` local tool calls).
  - `codex`: stripped ephemeral `-c model_catalog_json=...` + 10 `--disable` flags + `-s read-only` + empty `-C` dir, verified live by `uv run elves doctor --brains codex --json` (`ok=true`, `isolation="isolated"`, `local_tool_calls=0`, `mcp_tool_calls=2`).
- **Offline & mock-mode verification scope (post-Run-#10 additions):**
  - `PATCH_NOTES.md` and `Receipts` ([elves/receipts.py](elves/receipts.py)) are verified offline and checked read-only against archived Run `#8` (`38` claims: 33 verified, 5 consistent, 0 contradicted) and Run `#10` (`93` claims: 76 verified, 17 consistent, 0 contradicted) disk and git bundle artifacts ([docs/RESULTS.md](docs/RESULTS.md)).
  - `elves say` ([elves/say.py](elves/say.py)) is verified offline plus one live Archil run using **mock elves** (`20261211-1037Z-live-elves-say-mock-demo`, [watch capture](docs/demo-run/say-watch-mock.txt), zero Claude calls).
  - Keep-awake ([elves/keep_awake.py](elves/keep_awake.py)), `--notify` ([elves/notify.py](elves/notify.py), mocked HTTP transports), and `--review` cross-brain branch review ([elves/review.py](elves/review.py), off by default) are verified **offline only** (not yet run live with Claude).
  - `--repo` shallow clone/inspection/500 MB cap ([docs/EXISTING_REPOS.md](docs/EXISTING_REPOS.md)), `elves run --issue` ([elves/issue_loader.py](elves/issue_loader.py)), `elves watch --replay` ([elves/watch.py](elves/watch.py)), `scripts/make_video.py`, Windows/macOS portability ([docs/PLATFORMS.md](docs/PLATFORMS.md)), and Hypothesis fuzz tests (`tests/test_fuzz_*.py`) are verified **offline** with fakes plus `ruff` and `scripts/verify_quickstart.sh`.

## Pre-Submission Checklist

- [x] Verify `.env` is untracked (`git status --ignored`) and no API key appears in tracked files
- [x] Push clean `main` branch to public GitHub repo ([github.com/ph56jk/elves](https://github.com/ph56jk/elves))
- [x] Upload the 0:36 (36 s) v3 demo built by `scripts/make_video_v3.py` (captions in [docs/video/subtitles-v3.srt](docs/video/subtitles-v3.srt)) to YouTube: https://youtu.be/fFuEkU1QxGU
- [x] Publish the X post tagging `@archildata` with `#ArchilHolidayHack`: https://x.com/thanhphongho156/status/2132688944819265941
