"""Enhanced presentation assets for the self-contained HTML report.

``report.py`` is intentionally not wired to these objects yet; the maintainer can drop ``ENHANCED_CSS`` in as a
replacement for its current stylesheet and use ``header_html`` for the page heading.
"""

from __future__ import annotations

ENHANCED_CSS: str = """
:root {
  color-scheme: light dark;
  --bg: #f7f3ea;
  --bg-accent: #eee4d1;
  --card: #fffdf8;
  --card-soft: #faf5eb;
  --row-alt: #faf7f0;
  --ink: #202937;
  --muted: #596576;
  --line: #ddd4c4;
  --accent: #a3262c;
  --accent-strong: #7f1d24;
  --accent-contrast: #fffaf2;
  --focus: #4f5fc4;
  --ok: #176f46;
  --ok-bg: #e3f4e9;
  --bad: #a62626;
  --bad-bg: #fbe9e7;
  --warn: #83570a;
  --warn-bg: #f8eed7;
  --info: #255f96;
  --info-bg: #e7f0f8;
  --code-bg: #eeeae0;
  --code-ink: #293344;
  --festive-red: #b4232a;
  --festive-green: #17724b;
  --festive-gold: #c9932c;
  --radius: 0.9rem;
  --radius-small: 0.55rem;
  --shadow: 0 1rem 2.5rem rgb(79 55 27 / 0.11), 0 0.15rem 0.6rem rgb(79 55 27 / 0.07);
  --shadow-soft: 0 0.35rem 1.1rem rgb(79 55 27 / 0.08);
}

@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --bg: #101711;
    --bg-accent: #152017;
    --card: #18241c;
    --card-soft: #1a281f;
    --row-alt: #152019;
    --ink: #edf5ee;
    --muted: #a9bcae;
    --line: #2d4033;
    --accent: #ff9188;
    --accent-strong: #ffc0ba;
    --accent-contrast: #2b1110;
    --focus: #aeb7ff;
    --ok: #6edb9f;
    --ok-bg: #173620;
    --bad: #ffa098;
    --bad-bg: #48211e;
    --warn: #f2c76e;
    --warn-bg: #3b2c13;
    --info: #94c7f4;
    --info-bg: #173144;
    --code-bg: #0d1510;
    --code-ink: #dce8df;
    --festive-red: #ff7771;
    --festive-green: #62d896;
    --festive-gold: #e7bd5d;
    --shadow: 0 1rem 2.5rem rgb(0 0 0 / 0.35), 0 0.15rem 0.6rem rgb(0 0 0 / 0.25);
    --shadow-soft: 0 0.35rem 1.1rem rgb(0 0 0 / 0.24);
  }
}

*, *::before, *::after { box-sizing: border-box; }

html { scroll-behavior: smooth; }

body {
  margin: 0;
  min-width: 20rem;
  background: linear-gradient(180deg, var(--bg-accent) 0, var(--bg) 18rem);
  background-attachment: fixed;
  color: var(--ink);
  font: 400 15.5px/1.58 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
}

body::before {
  content: "";
  position: fixed;
  inset: 0 0 auto;
  z-index: 10;
  height: 0.22rem;
  pointer-events: none;
  background: linear-gradient(90deg,
    var(--festive-red) 0 34%,
    var(--festive-gold) 34% 42%,
    var(--festive-green) 42% 100%);
  opacity: 0.82;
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
  background: linear-gradient(90deg, var(--line), transparent);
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
  height: 3px;
  background: linear-gradient(90deg, var(--festive-red), var(--festive-gold), var(--festive-green));
  opacity: 0.45;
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
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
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
  background: var(--festive-gold);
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

.swimlane {
  margin: 0.7rem 0 1.4rem;
  padding: 0.85rem 0.95rem;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: var(--radius-small);
  overflow-x: auto;
}
.swimlane-svg { width: 100%; height: auto; display: block; min-width: 540px; }
.card .v .sub { font-size: 0.78rem; font-weight: 500; color: var(--muted); margin-top: 0.25rem; }
.app-qr { margin-top: 0.45rem; line-height: 0; }
.app-qr svg { border-radius: 6px; border: 1px solid var(--line); }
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
