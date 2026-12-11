# Elves Demo Video Shot List (2:48 · Burned-in Subtitles)

Companions: [subtitles.srt](subtitles.srt) · [thumbnail.svg](thumbnail.svg) · [x-posts.md](x-posts.md) · [demo.tape](demo.tape) · General recording notes: [../VIDEO.md](../VIDEO.md) · Generator script: [../../scripts/make_video.py](../../scripts/make_video.py).

## Real & Live Inputs Anchoring Every Scene

- **Replay scene (Run `#8`, Secret Santa):** `20261210-1611Z-secret-santa-web-app-build-a-s` · `--task-file examples/secret-santa.md --team claude:2,codex:1` · `fork` **8.8 s** · Wave 1 parallel soft handoffs (`3/3` elves) · **300.7 s total** (`plan 32.6 s`, `work 188.3 s`) · **30/0/0 `node:test` passed** · **11/11 HTTP acceptance checks** · **65/65 QA checks** (`0` findings) · **0 conflicts, 0 repair rounds** · `~$0.054` Archil compute (`17.0` sandbox-min). Labelled explicitly on screen: `Replay of real run #8 (20x speed)`.
- **Scale report scroll (Run `#10`, North Pole Dashboard):** `20261210-1622Z-north-pole-workshop-dashboard` · `--task-file examples/north-pole.md --team claude:3,codex:3` · **921.7 s total** (`fork 8.8 s`, `plan 57.7 s`, `work 700.5 s`) · **3 waves, 22 pulled commits** · **51/0/0 `node:test` passed** · **24/24 HTTP acceptance checks** · **138/138 QA checks** · **0 conflicts, 0 repair rounds** · `~$0.312` Archil compute (`98.5` sandbox-min).
- **Live Archil `--mock` showcase (no LLM):** `20261211-0418Z-build-a-tiny-secret-santa-wish` (`fork` **6.9 s**, `~$0.009` Archil compute) capturing active `elves ps` sandboxes, live `https://3000-...archil.app` browser UI + `POST /api/items`, scannable QR, safe `elves pull`, and cleanup to 0 sandboxes. Labelled explicitly on screen: `Live Archil run · mock elves (no LLM)`.

## Exact Scene Breakdown (168 s = 2:48)

| # | Time | Duration | Source Type | Visual Composition |
|---|---|---|---|---|
| 1 | `0:00-0:06` | 6 s | Studio card + mock preview | Title hook: *"One command. A team of Claude + Codex elves. Every line runs in Archil sandboxes."* + verified metrics strip + live Secret Santa app card (`mock-app-desktop.png`, labelled mock run). |
| 2 | `0:06-0:18` | 12 s | Rendered Rich terminal | `uv run elves doctor --offline` (`claude`: isolated, `codex`: isolated) -> historical Run `#8` launch (`uv run elves run --task-file examples/secret-santa.md --team claude:2,codex:1 --allow-contained --keep-alive 10`, captured before Codex moved from contained to isolated). |
| 3 | `0:18-0:58` | 40 s | **Replay of real Run `#8` (`20x`)** | `elves watch <job-id> --replay --speed 20` sampled from recorded Archil disk timestamps: plan -> `fork 8.8s` -> parallel tool calls across `elf-1 [claude]`, `elf-2 [claude]`, `elf-3 [codex]` -> `@mention` handoff commits -> `tests=pass` (`30/0/0`) & `QA 65/65`. |
| 4 | `0:58-1:24` | 26 s | **Real Run `#8` HTML report** | Chrome headless capture of `report.html`: 4.5s summary cards (`done`, `~$0.054`, QR) + 21.5s smooth 30fps vertical pan across `Multi-model team`, `Timeline` swimlane, `Board`, `Archil sandboxes`, `Ownership guard` (`3/3`), `Git merge graph`, and `QA`. |
| 5 | `1:24-1:42` | 18 s | **Real Run `#10` HTML report** | Chrome headless capture of 6-elf North Pole `report.html`: summary cards (`51/0/0`, `24/24` HTTP, `~$0.312`) + smooth pan through 8-lane `Timeline`, `8/8` Ownership guard, and 22-commit `Git merge graph`. |
| 6 | `1:42-2:10` | 28 s | **Live Archil `--mock` run (no LLM)** | Real phase log + `elves ps` (`santa` + `elf-1..3` running) -> `Elves run summary` box with vector QR -> live `https://3000-...archil.app` Chrome screenshot + `POST /api/items` -> `elves pull` (hooks disabled) & `elves ps` (`0` sandboxes). |
| 7 | `2:10-2:36` | 26 s | Architecture SVG + 10/10 Results | Updated `architecture.svg` (`Claude · isolated`, `Codex · isolated`, 9 MCP tools, per-job `/workshop` mount) + complete 10-run live benchmark table matching `README.md` / `docs/RESULTS.md`. |
| 8 | `2:36-2:48` | 12 s | End card | `Elves` · `github.com/ph56jk/elves` · `@archildata  #ArchilHolidayHack` · MIT · 3-command quickstart. |
