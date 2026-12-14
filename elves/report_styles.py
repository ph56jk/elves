"""Enhanced presentation assets for the self-contained HTML report.

``report.py`` is intentionally not wired to these objects yet; the maintainer can drop ``ENHANCED_CSS`` in as a
replacement for its current stylesheet and use ``header_html`` for the page heading.
"""

from __future__ import annotations

ENHANCED_CSS: str = """
:root {
  color-scheme: light dark;
  --bg: #fafafa;
  --bg-elevated: #f3f5f7;
  --card: #ffffff;
  --card-soft: #f5f7f9;
  --row-alt: #f7f9fb;
  --ink: #11161c;
  --muted: #4b5766;
  --line: #dfe5ec;
  --accent: #047857;
  --accent-strong: #065f46;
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
  --festive-red: #b91c1c;
  --radius: 12px;
  --radius-small: 6px;
  --shadow: 0 18px 44px rgb(17 22 28 / 0.07), 0 1px 0 rgb(17 22 28 / 0.03) inset;
  --shadow-soft: 0 4px 14px rgb(17 22 28 / 0.05);
}

@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --bg: #090b0d;
    --bg-elevated: #0f1317;
    --card: #13181e;
    --card-soft: #161d24;
    --row-alt: #10151a;
    --ink: #f0f4f8;
    --muted: #94a3b2;
    --line: #232c35;
    --accent: #34d399;
    --accent-strong: #6ee7b7;
    --accent-contrast: #06130e;
    --focus: #6ee7b7;
    --ok: #34d399;
    --ok-bg: #0c261d;
    --bad: #f87171;
    --bad-bg: #2e1214;
    --warn: #fbbf24;
    --warn-bg: #2a200c;
    --info: #7dd3fc;
    --info-bg: #0f2433;
    --code-bg: #0d1117;
    --code-ink: #dbe4ee;
    --festive-red: #f87171;
    --shadow: 0 18px 44px rgb(0 0 0 / 0.45), 0 1px 0 rgb(255 255 255 / 0.04) inset;
    --shadow-soft: 0 8px 24px rgb(0 0 0 / 0.28);
  }
}

*, *::before, *::after { box-sizing: border-box; }

html { scroll-behavior: smooth; }

@media (prefers-reduced-motion: reduce) {
  html { scroll-behavior: auto; }
  summary::before { transition: none; }
}

body {
  margin: 0;
  min-width: 20rem;
  background: var(--bg);
  color: var(--ink);
  font: 400 15.5px/1.58 "Inter", "Adwaita Sans", "Noto Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
}

body::before {
  content: "";
  position: fixed;
  inset: 0 0 auto;
  z-index: 10;
  height: 2px;
  pointer-events: none;
  background: var(--accent);
}

::selection { background: var(--accent); color: var(--accent-contrast); }

.wrap {
  width: min(68rem, calc(100% - 2rem));
  margin-inline: auto;
  padding: 2.6rem 0 4.25rem;
}

.wrap > :first-child { margin-top: 0; }

h1 {
  margin: 0.15rem 0 0.45rem;
  font-size: clamp(1.7rem, 1.25rem + 2vw, 2.45rem);
  line-height: 1.1;
  letter-spacing: -0.025em;
  text-wrap: balance;
}

h2 {
  display: flex;
  align-items: center;
  gap: 0.7rem;
  margin: 2.35rem 0 0.85rem;
  font-size: 1.18rem;
  line-height: 1.25;
  letter-spacing: -0.01em;
}

h2::after {
  content: "";
  flex: 1;
  height: 1px;
  background: var(--line);
}

p { margin: 0.55rem 0 0.9rem; }

.sub {
  max-width: 75ch;
  margin: 0.3rem 0 1.2rem;
  color: var(--muted);
}

.muted { color: var(--muted); }

a {
  color: var(--accent);
  font-weight: 650;
  text-decoration-thickness: 0.08em;
  text-underline-offset: 0.18em;
}

a:hover { color: var(--accent-strong); }

a:focus-visible, summary:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 3px;
  border-radius: var(--radius-small);
}

.report-header {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: 1rem;
  margin-bottom: 1rem;
}

.report-header h1 { margin: 0; }

.title-block { min-width: 0; }

.eyebrow {
  margin: 0 0 0.25rem;
  color: var(--accent);
  font-size: 0.74rem;
  font-weight: 780;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.tagline {
  max-width: 72ch;
  margin: 0.2rem 0 0;
  color: var(--muted);
  font-size: 0.9rem;
  line-height: 1.45;
}

.full-task {
  padding: 0.85rem 1rem;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  /* A 12 KB task file pushed the timeline, board and receipts ~4,500 px down: show its start, scroll the rest. */
  max-height: 22rem;
  overflow: auto;
}

.workshop-mark {
  display: grid;
  place-items: center;
  width: 3.5rem;
  height: 3.5rem;
  color: var(--accent);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 1rem;
  box-shadow: var(--shadow-soft);
}

.workshop-svg {
  display: block;
  width: 2.55rem;
  height: 2.55rem;
}

.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(9.5rem, 1fr));
  gap: 0.8rem;
  margin: 1.15rem 0 1.45rem;
}

.card {
  position: relative;
  overflow: hidden;
  padding: 0.9rem 1rem 0.85rem;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
}

.card::before {
  content: "";
  position: absolute;
  inset: 0 0 auto;
  height: 2px;
  background: var(--accent);
  opacity: 0.55;
}

.card .k {
  color: var(--muted);
  font-size: 0.72rem;
  font-weight: 700;
  letter-spacing: 0.07em;
  text-transform: uppercase;
}

.card .v {
  margin-top: 0.28rem;
  font-size: clamp(1.12rem, 0.95rem + 0.6vw, 1.42rem);
  font-weight: 720;
  line-height: 1.16;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.pass { color: var(--ok); font-weight: 750; }
.fail { color: var(--bad); font-weight: 750; }

.brain-tag {
  display: inline-block;
  margin-left: 0.32rem;
  padding: 0.12rem 0.42rem;
  color: var(--muted);
  background: var(--card-soft);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 0.68rem;
  font-weight: 720;
  line-height: 1.25;
  vertical-align: 0.08em;
}

.notice-contained {
  margin: 0.85rem 0 1rem;
  padding: 0.72rem 0.9rem;
  color: var(--warn);
  background: var(--warn-bg);
  border: 1px solid color-mix(in srgb, var(--warn) 28%, var(--line));
  border-left: 4px solid var(--warn);
  border-radius: var(--radius-small);
  font-size: 0.86rem;
  line-height: 1.45;
}

.qa-section {
  margin: 0.65rem 0 1.25rem;
  padding: 0.55rem;
  background: var(--card-soft);
  border: 1px solid var(--line);
  border-radius: var(--radius);
}

.qa-section table { margin-bottom: 0.25rem; }
.qa-section ul { margin: 0; padding-left: 1.15rem; }
.qa-section li + li { margin-top: 0.28rem; }

.app-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.38rem;
  width: fit-content;
  margin: 0.18rem 0 0.48rem;
  padding: 0.55rem 0.86rem;
  color: var(--accent-contrast);
  background: var(--accent-strong);
  border: 1px solid var(--accent-strong);
  border-radius: 999px;
  font-size: 0.88rem;
  font-weight: 780;
  line-height: 1.15;
  text-decoration: none;
  box-shadow: var(--shadow-soft);
}

.app-btn:hover {
  color: var(--accent-contrast);
  background: var(--accent);
  border-color: var(--accent);
  text-decoration: none;
}

.app-btn:focus-visible {
  outline: 3px solid var(--focus);
  outline-offset: 2px;
}

.app-url {
  display: block;
  color: var(--muted);
  font-size: 0.76rem;
  font-weight: 550;
  line-height: 1.3;
  overflow-wrap: anywhere;
}

table {
  width: 100%;
  margin: 0.7rem 0 1rem;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  border-collapse: separate;
  border-spacing: 0;
  box-shadow: var(--shadow-soft);
}

th, td {
  padding: 0.62rem 0.75rem;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
  font-size: 0.91rem;
}

th {
  background: var(--card-soft);
  color: var(--muted);
  font-size: 0.72rem;
  font-weight: 750;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

tbody tr:nth-child(even) td { background: var(--row-alt); }
tbody tr:hover td { background: var(--card-soft); }
tr:last-child td { border-bottom: 0; }
td code { white-space: normal; overflow-wrap: anywhere; }

.badge {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 0.16rem 0.58rem;
  color: hsl(var(--h, 205) 67% 27%);
  background: hsl(var(--h, 205) 76% 92%);
  border: 1px solid hsl(var(--h, 205) 54% 69%);
  border-radius: 999px;
  font-size: 0.8rem;
  font-weight: 720;
  line-height: 1.25;
  white-space: nowrap;
}

@media (prefers-color-scheme: dark) {
  .badge {
    color: hsl(var(--h, 205) 84% 83%);
    background: hsl(var(--h, 205) 42% 20%);
    border-color: hsl(var(--h, 205) 38% 38%);
  }
}

.chip {
  display: inline-block;
  margin: 0 0.03rem;
  padding: 0.02rem 0.32rem;
  color: hsl(var(--h, 205) 70% 27%);
  background: hsl(var(--h, 205) 88% 88%);
  border-radius: 0.42rem;
  font-weight: 750;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}

@media (prefers-color-scheme: dark) {
  .chip {
    color: hsl(var(--h, 205) 86% 85%);
    background: hsl(var(--h, 205) 45% 24%);
  }
}

.pill {
  display: inline-flex;
  align-items: center;
  padding: 0.14rem 0.52rem;
  color: var(--code-ink);
  background: var(--code-bg);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 0.76rem;
  font-weight: 750;
  line-height: 1.2;
  white-space: nowrap;
}

.pill.done { color: var(--ok); background: var(--ok-bg); }
.pill.failed, .pill.blocked { color: var(--bad); background: var(--bad-bg); }
.pill.working, .pill.queued { color: var(--warn); background: var(--warn-bg); }
.pill.planning { color: var(--info); background: var(--info-bg); }

.chat {
  padding: 0.25rem 0.95rem;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
}

.msg {
  display: grid;
  grid-template-columns: 4.8rem 7rem minmax(0, 1fr);
  gap: 0.65rem;
  align-items: start;
  padding: 0.58rem 0;
  border-bottom: 1px solid var(--line);
}

.msg:last-child { border-bottom: 0; }

.msg .t {
  padding-top: 0.12rem;
  color: var(--muted);
  font-size: 0.8rem;
  font-variant-numeric: tabular-nums;
}

.msg > :last-child { min-width: 0; overflow-wrap: anywhere; }

details {
  margin: 0.7rem 0;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
}

summary {
  position: relative;
  padding: 0.78rem 0.95rem;
  cursor: pointer;
  font-weight: 700;
  list-style: none;
  user-select: none;
}

summary::-webkit-details-marker { display: none; }

summary::before {
  content: "";
  display: inline-block;
  width: 0.48rem;
  height: 0.48rem;
  margin-right: 0.55rem;
  border-right: 2px solid var(--muted);
  border-bottom: 2px solid var(--muted);
  transform: rotate(-45deg) translateY(-1px);
  transition: transform 140ms ease;
}

details[open] summary {
  background: var(--card-soft);
  border-bottom: 1px solid var(--line);
}

details[open] summary::before { transform: rotate(45deg) translate(-1px, -1px); }

details > p { margin: 0.75rem 1rem 0.3rem; }
details > ul { margin: 0.2rem 1rem 0.8rem; padding-left: 1.4rem; }
details > table { width: calc(100% - 2rem); margin: 0.55rem 1rem 1rem; box-shadow: none; }
details > pre { margin: 0.8rem 1rem 1rem; }

code, pre {
  color: var(--code-ink);
  font-family: "JetBrains Mono", "JetBrainsMono Nerd Font", "Adwaita Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.84rem;
  line-height: 1.55;
}

code {
  padding: 0.08rem 0.32rem;
  background: var(--code-bg);
  border: 1px solid var(--line);
  border-radius: 0.38rem;
  overflow-wrap: anywhere;
}

pre {
  padding: 0.85rem 1rem;
  overflow: auto;
  background: var(--code-bg);
  border: 1px solid var(--line);
  border-radius: var(--radius-small);
  white-space: pre-wrap;
  word-break: break-word;
  tab-size: 2;
}

pre code { padding: 0; background: transparent; border: 0; }

.patch-notes-box {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
  padding: 0.75rem 0.95rem;
}

pre.patch-notes {
  margin: 0;
  font-size: 0.86rem;
  line-height: 1.5;
}

.receipt-badge {
  margin-left: 0.45rem;
  font-size: 0.72rem;
  vertical-align: middle;
}

.msg[data-human="1"] {
  background: var(--info-bg);
  padding-inline: 0.55rem;
  border-radius: var(--radius-small);
}

.human-badge {
  font-size: 0.76rem;
}

footer {
  margin-top: 3rem;
  padding-top: 1rem;
  color: var(--muted);
  border-top: 1px solid var(--line);
  font-size: 0.84rem;
}

footer::before {
  content: "";
  display: inline-block;
  width: 0.45rem;
  height: 0.45rem;
  margin-right: 0.48rem;
  background: var(--accent);
  transform: rotate(45deg);
}

@media (max-width: 640px) {
  body { font-size: 14.5px; }

  .wrap {
    width: min(68rem, calc(100% - 1rem));
    padding-top: 1.4rem;
  }

  .report-header {
    grid-template-columns: 1fr;
    gap: 0.65rem;
  }

  .workshop-mark {
    width: 2.85rem;
    height: 2.85rem;
    border-radius: 0.8rem;
  }

  .workshop-svg { width: 2.1rem; height: 2.1rem; }

  .cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.5rem;
    margin-block: 0.85rem 1.1rem;
  }

  .card {
    padding: 0.68rem 0.7rem;
    border-radius: 0.75rem;
  }

  .card .k { font-size: 0.64rem; }
  .card .v { font-size: 1.04rem; }

  .app-btn {
    width: 100%;
    padding-inline: 0.65rem;
  }

  .tagline { font-size: 0.84rem; }
  .full-task { padding: 0.68rem 0.7rem; }

  table { display: block; overflow-x: auto; }
  th, td { padding: 0.5rem 0.55rem; font-size: 0.82rem; }

  .chat { padding: 0.2rem 0.65rem; }

  .msg {
    display: flex;
    flex-direction: column;
    gap: 0.22rem;
    padding: 0.55rem 0;
  }

  .msg .t { padding-top: 0; font-size: 0.75rem; }

  details { margin: 0.55rem 0; }
  summary { padding: 0.65rem 0.7rem; }
  details > p { margin-inline: 0.7rem; }
  details > ul { margin-inline: 0.7rem; }
  details > table { width: calc(100% - 1.4rem); margin-inline: 0.7rem; }
  details > pre { margin-inline: 0.7rem; }
  pre { padding: 0.65rem 0.7rem; font-size: 0.78rem; }
}

@media print {
  :root {
    color-scheme: light;
    --bg: #ffffff;
    --card: #ffffff;
    --card-soft: #f4f4f4;
    --row-alt: #fafafa;
    --ink: #111111;
    --muted: #444444;
    --line: #b8b8b8;
    --code-bg: #f4f4f4;
    --code-ink: #111111;
  }

  *, *::before, *::after {
    box-shadow: none !important;
    text-shadow: none !important;
    background-image: none !important;
  }

  html, body { background: #ffffff !important; }
  body::before { display: none; }

  .wrap {
    width: auto;
    max-width: none;
    padding: 0;
  }

  a { color: #111111; text-decoration: underline; }

  .app-btn {
    color: #111111;
    background: #ffffff;
    border: 1px solid #111111;
    box-shadow: none;
    text-decoration: none;
  }

  .app-url { color: #333333; }

  .brain-tag, .notice-contained, .qa-section {
    color: #111111;
    background: #ffffff;
    border-color: #777777;
    box-shadow: none;
  }

  .cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.5rem;
  }

  .card {
    border-color: #999999;
    break-inside: avoid;
    page-break-inside: avoid;
  }

  .card::before { display: none; }

  .card, .chat, details, table { background: #ffffff; }

  h1, h2, summary { break-after: avoid; page-break-after: avoid; }
  tr, .msg { break-inside: avoid; page-break-inside: avoid; }

  details { overflow: visible; }
  details:not([open]) > :not(summary) { display: block !important; }
  details:not([open]) > table { display: table !important; }
  /* Closed details hide their shadow content, beyond the reach of the child display rules above. */
  details::details-content {
    content-visibility: visible;
    height: auto !important;
  }
  details[open] summary { border-bottom-color: #b8b8b8; }

  pre {
    overflow: visible;
    white-space: pre-wrap;
  }

  .badge, .chip, .pill {
    print-color-adjust: exact;
    -webkit-print-color-adjust: exact;
  }

  footer { margin-top: 1.5rem; }
}

/* ---- report visuals: swimlane, merge graph, test bar, app card, sandboxes, chat details ---- */

main { display: block; }

.swimlane {
  margin: 0.7rem 0 1.4rem;
  padding: 0.85rem 0.95rem 0.7rem;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
  overflow-x: auto;
}
.swimlane-svg { width: 100%; height: auto; display: block; min-width: 560px; color: var(--ink); }
.swimlane figcaption { margin-top: 0.45rem; color: var(--muted); font-size: 0.8rem; line-height: 1.4; }
.tl-label { fill: hsl(var(--h, 205) 62% 30%); }
.tl-bash { fill: #92400e; }
.tl-write { fill: #047857; }
.tl-read { fill: #0369a1; }
.tl-chat { fill: #a21caf; }
.tl-board { fill: #6d28d9; }
.tl-other { fill: #4b5766; }
.tl-bar { opacity: 0.92; }
.tl-bar:hover { opacity: 1; stroke: var(--ink); stroke-width: 1.5; }
.tl-fail { stroke: var(--bad); stroke-width: 2; }
.tl-fail-mark { fill: var(--bad); }

.card .v .sub { font-size: 0.78rem; font-weight: 500; color: var(--muted); margin: 0.25rem 0 0; }
.pill.status { font-size: 0.95rem; padding: 0.2rem 0.7rem; }

.testbar {
  display: flex;
  height: 0.42rem;
  margin-top: 0.42rem;
  overflow: hidden;
  background: var(--code-bg);
  border-radius: 999px;
}
.testbar span { display: block; height: 100%; }
.testbar .tb-passed { background: var(--ok); }
.testbar .tb-failed { background: var(--bad); }
.testbar .tb-skipped { background: var(--warn); }

/* Six columns (four on tablets, two on phones); Tests and App take two, so a run with an app fills whole rows. */
.cards { grid-template-columns: repeat(6, minmax(0, 1fr)); grid-auto-flow: row dense; }
.card.wide { grid-column: span 2; }
@media (min-width: 641px) and (max-width: 1000px) {
  .cards { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
.app-card .v {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
}
.app-main { display: flex; flex: 1 1 11rem; flex-direction: column; min-width: 0; }
.app-note {
  display: block;
  margin-top: 0.3rem;
  color: var(--muted);
  font-size: 0.74rem;
  font-weight: 500;
  line-height: 1.35;
}
.app-note.offline { color: var(--bad); font-weight: 650; }
.app-qr { flex: none; line-height: 0; }
.app-qr svg { display: block; width: 6.2rem; height: 6.2rem; border: 1px solid var(--line); border-radius: 4px; }

.notice-contained { position: relative; padding-left: 2.6rem; }
.notice-contained::before {
  content: "!";
  position: absolute;
  left: 0.85rem;
  top: 0.72rem;
  display: grid;
  place-items: center;
  width: 1.15rem;
  height: 1.15rem;
  color: var(--warn-bg);
  background: var(--warn);
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 800;
  line-height: 1;
}
.notice-check { display: block; margin-top: 0.4rem; font-weight: 650; }
.notice-check.ok { color: var(--ok); }
.notice-check.ok::before { content: "\\2713  "; }
.notice-check.bad { color: var(--bad); }
.notice-sample {
  margin: 0 0 1.4rem;
  padding: 0.7rem 0.9rem;
  color: var(--info);
  background: var(--info-bg);
  border: 1px solid color-mix(in srgb, var(--info) 28%, var(--line));
  border-left: 4px solid var(--info);
  border-radius: var(--radius-small);
  font-size: 0.86rem;
  line-height: 1.45;
}

.brain-tag.contained {
  color: var(--warn);
  background: var(--warn-bg);
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
  border-style: dashed;
}

td { overflow-wrap: anywhere; }
.nowrap { white-space: nowrap; overflow-wrap: normal; }
td.nowrap code { white-space: nowrap; overflow-wrap: normal; } /* 'chat#10', not 'chat#1' + '0' */
td.num, th.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; overflow-wrap: normal; }
tr.total td { background: var(--card-soft); border-top: 1px solid var(--line); }

pre.merge-graph {
  padding: 0.85rem 1rem;
  overflow-x: auto;
  white-space: pre;
  word-break: normal;
  line-height: 1.5;
  box-shadow: var(--shadow-soft);
}
.merge-graph .gh { color: var(--muted); }
.merge-graph .gn { font-weight: 800; }
.merge-graph .gref {
  padding: 0 0.12rem;
  color: var(--info);
  background: var(--info-bg);
  border-radius: 0.3rem;
  font-weight: 650;
}
.merge-graph .gref.head { color: var(--ok); background: var(--ok-bg); }
.merge-graph .gref.tag { color: var(--warn); background: var(--warn-bg); }
.merge-graph .chip { padding: 0 0.25rem; }
.gl0 { color: #b91c1c; }
.gl1 { color: #047857; }
.gl2 { color: #92400e; }
.gl3 { color: #0369a1; }
.gl4 { color: #6d28d9; }
.gl5 { color: #0f766e; }

.msg { grid-template-columns: 4.2rem 9.5rem minmax(0, 1fr); }
.msg .who { display: flex; flex-wrap: wrap; align-items: center; gap: 0.2rem; min-width: 0; }
.msg .who .badge { overflow: hidden; text-overflow: ellipsis; }
.msg .who .brain-tag { margin-left: 0; }
.msg .body { min-width: 0; overflow-wrap: anywhere; }
.msg-text { white-space: pre-wrap; }
details.msg-more {
  margin: 0.35rem 0 0;
  overflow: visible;
  background: transparent;
  border: 0;
  border-radius: 0;
  box-shadow: none;
}
details.msg-more > summary {
  display: inline-block;
  padding: 0;
  color: var(--accent);
  background: transparent;
  border: 0;
  font-size: 0.8rem;
}
details.msg-more[open] > summary { margin-bottom: 0.35rem; background: transparent; border: 0; }
.sub.small { margin-top: 0.4rem; font-size: 0.78rem; }

@media (prefers-color-scheme: dark) {
  .tl-label { fill: hsl(var(--h, 205) 80% 78%); }
  .tl-bash { fill: #fbbf24; }
  .tl-write { fill: #34d399; }
  .tl-read { fill: #7dd3fc; }
  .tl-chat { fill: #e879f9; }
  .tl-board { fill: #a78bfa; }
  .tl-other { fill: #94a3b2; }
  .gl0 { color: #f87171; }
  .gl1 { color: #34d399; }
  .gl2 { color: #fbbf24; }
  .gl3 { color: #7dd3fc; }
  .gl4 { color: #c4b5fd; }
  .gl5 { color: #5eead4; }
}

@media (max-width: 640px) {
  .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .card.wide { grid-column: 1 / -1; }
  .app-qr svg { width: 5.4rem; height: 5.4rem; }
  .swimlane { padding: 0.6rem; }
  .notice-contained { padding-left: 2.3rem; }
  .notice-contained::before { left: 0.7rem; }
}

@media print {
  .cards { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .full-task { max-height: none; overflow: visible; }
  .swimlane, pre.merge-graph { overflow: visible; box-shadow: none; }
  .swimlane { break-inside: avoid; page-break-inside: avoid; }
  .swimlane-svg { min-width: 0; }
  pre.merge-graph { white-space: pre-wrap; }
  .testbar, .testbar span, .swimlane-svg, .merge-graph span, .brain-tag.contained {
    print-color-adjust: exact;
    -webkit-print-color-adjust: exact;
  }
  .notice-sample { color: #111111; background: #ffffff; border-color: #777777; }
  details.msg-more > summary { display: none; }
  .body:has(> details.msg-more) > .msg-text:first-child { display: none; }
}
"""

WORKSHOP_SVG: str = """
<svg class="workshop-svg" viewBox="0 0 48 48" width="48" height="48" role="img" aria-labelledby="workshop-svg-title">
  <title id="workshop-svg-title">A gift from Santa's workshop</title>
  <rect x="8" y="18" width="32" height="25" rx="4" fill="currentColor" opacity="0.13"/>
  <rect x="8" y="17" width="32" height="8" rx="2.5" fill="#b4232a"/>
  <rect x="11" y="25" width="26" height="17" rx="3" fill="#17724b"/>
  <rect x="22" y="17" width="4" height="25" fill="#e3b74f"/>
  <path d="M24 17c-6.8 0-10.2-2.8-8.5-6.8 1.2-2.9 4.8-2.1 6.5 1.1 1 1.8 1.7 3.8 2 5.7Zm0 0c6.8 0 10.2-2.8 8.5-6.8-1.2-2.9-4.8-2.1-6.5 1.1-1 1.8-1.7 3.8-2 5.7Z" fill="#e3b74f"/>
  <circle cx="24" cy="17" r="2.2" fill="#fff3cf"/>
</svg>
""".strip()


def header_html(title_escaped: str) -> str:
    """Return the report heading block. ``title_escaped`` must already be escaped for HTML."""
    return (
        '<header class="report-header">'
        f'<div class="workshop-mark">{WORKSHOP_SVG}</div>'
        '<div class="title-block">'
        '<p class="eyebrow">🧝 Elves</p>'
        f"<h1>{title_escaped}</h1>"
        '<p class="tagline">Santa\'s workshop for coding agents: brains on your laptop, hands in Archil sandboxes, '
        "one shared workbench.</p>"
        "</div>"
        "</header>"
    )
