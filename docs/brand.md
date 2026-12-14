# Elves Design System — Minimal Tech

Shared visual specification for **Elves** across the Video 2.0 renderer (`scripts/make_video.py`, `scripts/video_v2_scenes.py`), landing page (`docs/index.html`), architecture diagram (`docs/img/architecture.svg`), GitHub banners (`docs/img/banner*.svg`), thumbnails and Open Graph cards (`docs/video/thumbnail.svg`, `docs/img/og.png`), `README.md`, and the self-contained HTML job report (`elves/report_styles.py`).

---

## Visual Direction

- **Theme:** Minimal Tech — obsidian / carbon surfaces, single electric **Mint** accent, razor-thin `1px` structural hairlines, generous whitespace, strict grid discipline, no decorative confetti or gradients, **zero emoji in headings**.
- **Motion:** Purposeful, restrained easing (`cubic-bezier(0.22, 1, 0.36, 1)`), 300–500 ms scene transitions, `font-variant-numeric: tabular-nums` on every live counter, timer, and cost readout, and full support for `prefers-reduced-motion: reduce`.
- **Brand Honesty & Trademarks:** Use plain text names only (`Archil`, `Claude`, `Codex`, `Anthropic`, `OpenAI`) — **never** embed third-party logos or trademarked brand marks. Distinguish agent brains strictly through subtle, consistent typographic badges and tint shades.

---

## CSS Variables Block

```css
:root {
  color-scheme: dark;

  /* Surfaces (Dark / Carbon — default for Video 2.0 & Launch Site) */
  --bg: #090b0d;
  --bg-elevated: #0f1317;
  --card: #13181e;
  --card-soft: #161d24;
  --surface: #13181e;
  --surface-2: #192028;
  --row-alt: #10151a;

  /* Hairlines & Borders */
  --border: #232c35;
  --border-strong: #323f4d;
  --line: #232c35;

  /* Ink & Hierarchy */
  --ink: #f0f4f8;
  --text: #f0f4f8;
  --muted: #94a3b2;
  --dim: #687786;

  /* Single Brand Accent: Mint */
  --accent: #34d399;
  --accent-strong: #6ee7b7;
  --accent-soft: #0c261d;
  --accent-contrast: #06130e;
  --focus: #6ee7b7;

  /* Semantic Status (WCAG AA >= 4.5:1) */
  --ok: #34d399;
  --ok-bg: #0c261d;
  --bad: #f87171;
  --bad-bg: #2e1214;
  --warn: #fbbf24;
  --warn-bg: #2a200c;
  --info: #7dd3fc;
  --info-bg: #0f2433;

  /* Code Surfaces */
  --code-bg: #0d1117;
  --code-ink: #dbe4ee;

  /* Consistent Brain Discrimination Shades */
  --brain-claude-ink: #34d399;
  --brain-claude-bg: #0c261d;
  --brain-claude-border: #1f4f3c;

  --brain-codex-ink: #7dd3fc;
  --brain-codex-bg: #0f2433;
  --brain-codex-border: #234761;

  --brain-santa-ink: #f0f4f8;
  --brain-santa-bg: #141a21;
  --brain-santa-border: #34d399;

  /* Typography */
  --font-sans: "Inter", "Adwaita Sans", "Noto Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --font-mono: "JetBrains Mono", "JetBrainsMono Nerd Font", "Adwaita Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;

  /* Geometry & Motion */
  --radius: 12px;
  --radius-small: 6px;
  --ease-out: cubic-bezier(0.22, 1, 0.36, 1);
  --shadow: 0 18px 44px rgb(0 0 0 / 0.45), 0 1px 0 rgb(255 255 255 / 0.04) inset;
  --shadow-soft: 0 8px 24px rgb(0 0 0 / 0.28);
}

@media (prefers-color-scheme: light) {
  :root.adaptive-theme {
    color-scheme: light;

    --bg: #fafafa;
    --bg-elevated: #f3f5f7;
    --card: #ffffff;
    --card-soft: #f5f7f9;
    --surface: #ffffff;
    --surface-2: #f1f4f7;
    --row-alt: #f7f9fb;

    --border: #dfe5ec;
    --border-strong: #c5cfd9;
    --line: #dfe5ec;

    --ink: #11161c;
    --text: #11161c;
    --muted: #4b5766;
    --dim: #667384;

    --accent: #047857;
    --accent-strong: #065f46;
    --accent-soft: #e6f7f0;
    --accent-contrast: #ffffff;
    --focus: #047857;

    --ok: #047857;
    --ok-bg: #e6f7f0;
    --bad: #b91c1c;
    --bad-bg: #feecec;
    --warn: #92400e;
    --warn-bg: #fef3c7;
    --info: #0369a1;
    --info-bg: #e0f2fe;

    --code-bg: #f1f4f7;
    --code-ink: #1e293b;

    --brain-claude-ink: #047857;
    --brain-claude-bg: #e6f7f0;
    --brain-claude-border: #a7f3d0;

    --brain-codex-ink: #0369a1;
    --brain-codex-bg: #e0f2fe;
    --brain-codex-border: #bae6fd;

    --brain-santa-ink: #11161c;
    --brain-santa-bg: #f1f5f9;
    --brain-santa-border: #047857;
  }
}
```

---

## Color Reference Table

| Token | Dark (Primary) | Light | Usage |
|---|---|---|---|
| `--bg` | `#090b0d` | `#fafafa` | Canvas / viewport backdrop |
| `--card` / `--surface` | `#13181e` | `#ffffff` | Primary cards, terminals, diagrams |
| `--surface-2` | `#192028` | `#f1f4f7` | Hover states, table headers, subtle pills |
| `--border` / `--line` | `#232c35` | `#dfe5ec` | 1px structural borders & dividers |
| `--ink` / `--text` | `#f0f4f8` | `#11161c` | Headings, body text, numerals |
| `--muted` | `#94a3b2` | `#4b5766` | Captions, timestamps, metadata |
| `--accent` (Mint) | `#34d399` | `#047857` | Single primary accent, fork highlights, CTAs |
| `--accent-strong` | `#6ee7b7` | `#065f46` | Emphasis, hover, focus rings |
| `--ok` / `--ok-bg` | `#34d399` / `#0c261d` | `#047857` / `#e6f7f0` | Passing checks, isolated badge, `claude` |
| `--info` / `--info-bg` | `#7dd3fc` / `#0f2433` | `#0369a1` / `#e0f2fe` | Secondary stream, `codex` brain badge |
| `--warn` / `--warn-bg` | `#fbbf24` / `#2a200c` | `#92400e` / `#fef3c7` | Mock-run / contained notices |
| `--bad` / `--bad-bg` | `#f87171` / `#2e1214` | `#b91c1c` / `#feecec` | Errors, violations, failed tests |
| `--code-bg` / `--code-ink` | `#0d1117` / `#dbe4ee` | `#f1f4f7` / `#1e293b` | Inline code & CLI blocks |

---

## Verified Benchmark & Claim Guardrails

All public artifacts must cite **exact** persisted metrics from [`docs/RESULTS.md`](RESULTS.md) and [`README.md`](../README.md):

- **Run Reliability:** `10/10 Phase 5 runs + 1 baseline done`, `0` merge conflicts, `0` repair rounds.
- **Fork Speed:** stopping Santa, forking 3–6 elf sandboxes in parallel and restarting Santa took **8.8 s** (Runs #8–#10, the same for 3 elves and for 6). Never call it the `fork()` call alone (the three `fork()` calls took `1.49 s` in the live spike) or set it beside the `0.73 s` empty create, and say Santa is stopped, not paused: Archil refuses to fork a running or paused sandbox that has a disk mounted.
- **Speedup context:** headline **3.04×** (Todo API **#9** `238.2 s` vs **#6** `724.0 s`) and **2.07×** (North Pole **#10** `921.7 s` vs **#5** `1912.9 s`) compare Wave 1 with the `#5`/`#6` runs before soft handoffs; those baselines also predate `2e45941` (the removal of a four-minute idle wait), so they are combined-effect comparisons. Always pair them with the closest same-example/team comparison **#7 → #8 = 1.21× (n=1)**, which is not like-for-like either: `41d6a97` added 11 acceptance checks to the task file between those runs. The same commit added 16 and 24 checks to the Todo API and North Pole task files, so the 3.04× and 2.07× pairs span it as well. Each pair is one run per side (n=1), and by commit time 35–36 commits to `elves/` came between its two runs (`git rev-list --no-merges df9b1c6..ea193f4 -- elves/` counts 36): no pair isolates one change.
- **Tests & HTTP Acceptance (Bench runs #8–#10):** `109/109` `node:test` passed (`30/0/0` + `28/0/0` + `51/0/0`), `51/51` HTTP acceptance checks (`11/11` + `16/16` + `24/24`).
- **Archil Compute Estimates:** `~$0.054` (Run #8 Secret Santa, `300.7 s`), `~$0.041` (Run #9 Todo API), `~$0.312` (Run #10 6-elf North Pole).
- **Replay & Mock Labels:** Historical replays show `"Replay of real run #N"`; live mock captures show `"Live Archil run · mock elves (no LLM)"`. Isolation claims must say what was measured: Claude has no local shell/file tools by construction (`--tools ""`), while Codex's empty `-C` working directories stayed empty (`contained_dir_clean=true`) in historical contained runs and current Codex/Claude adapters verify `0` local tool calls via `elves doctor`.
