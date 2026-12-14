"""Video v3 scenes for Elves: a 36-second, phone-readable cut built on what the project ships today.

Each scene is a self-contained HTML document exposing a deterministic ``window.__setT(t)`` (local scene
seconds), rendered frame by frame by ``scripts/make_video_v3.py`` through the same headless-Chrome
pipeline as Video 2.0 (``scripts/make_video.py``).

Rules this cut follows (``tests/test_video_v3.py`` checks them):

- One idea per scene, headlines of at most about eight words, big type (>= 7% of the frame height).
- Every number comes from README.md, docs/RESULTS.md or the bundled Run #10 recording that
  ``elves demo`` replays (``elves/demo_data``). Receipt rows are real claims from that recording.
- Dark "minimal tech" brand (docs/brand.md): no emoji, no third-party logos, plain text names only.
- No personal data in any frame: a generic ``$`` prompt, no local paths, no hostnames.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
from typing import Any

WIDTH = 1920
HEIGHT = 1080
PORTRAIT_WIDTH = 1080
PORTRAIT_HEIGHT = 1920
FPS = 30
XFADE_S = 0.3
REPO_ROOT = Path(__file__).resolve().parents[1]
WATCH_PNG = REPO_ROOT / "docs" / "img" / "watch.png"
WATCH_PNG_SIZE = (1482, 880)

# The task and team of live Run #10 (docs/RESULTS.md: examples/north-pole.md, claude x3 + codex x3).
RUN_COMMAND = "uv run elves run --task-file examples/north-pole.md --team claude:3,codex:3"
DEMO_COMMAND = "uvx --from git+https://github.com/ph56jk/elves elves demo"
RUN_COMMAND_PORTRAIT = "uv run elves run \\\n  --task-file examples/north-pole.md \\\n  --team claude:3,codex:3"
DEMO_COMMAND_PORTRAIT = "uvx --from \\\n  git+https://github.com/ph56jk/elves \\\n  elves demo"
# The offline suite (GITHUB_ACTIONS=true pytest) passes 3,076 tests on main 44b9bed; it only grows.
CI_TESTS = "3,000+"
# Printed verbatim by `elves demo` for the bundled Run #10 recording (step 1/3).
LEDGER_LINE = (
    "Archil ledger: 7 sandboxes (1 created, 6 forked) · 94+ recorded execs · 31 uploads · "
    "ports 3000, 8080 · 1 share link"
)
# Run #10's receipts (docs/RESULTS.md, `elves demo`): 93 claims, 76 verified, 17 consistent, 0 contradicted.
RECEIPT_TOTALS = {"claims": 93, "verified": 76, "consistent": 17, "contradicted": 0}
# Real claims from Run #10's chat, with the evidence `elves receipts` found for them.
RECEIPT_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("verified", "elf-1", "commit c9f744a", "present in the git bundle"),
    ("verified", "elf-4", "branch elf-4/stats", "found in the bundle refs"),
    ("verified", "elf-3", "src/routes/gifts.js", "present in the bundle HEAD"),
    ("consistent", "elf-5", "45 pass, 0 fail", "own branch; final integration run passed (51)"),
    ("verified", "santa", "Tests PASSED", "matches the final integration run (51 passed)"),
    ("verified", "qa-elf", "QA round 1 passed (138 checks)", "QA round recorded on the disk"),
)
# README.md "Reliability / Verification" row (Phase 5: 10 live Archil runs, 2026-12-10).
RESULT_TILES: tuple[tuple[str, str, str], ...] = (
    ("10/10", "live runs done", "Phase 5, 2026-12-10"),
    ("0", "merge conflicts", "0 repair rounds"),
    ("51/51", "HTTP checks", "runs #8 to #10"),
    ("109/109", "elf-written app tests", "passed"),
)


@dataclass(frozen=True)
class SceneSpec:
    """Timing of one v3 scene; ``pad_s`` is the extra tail the next scene crossfades over."""

    index: int
    slug: str
    chip: str
    start_s: float
    duration_s: float
    pad_s: float

    @property
    def render_duration_s(self) -> float:
        return round(self.duration_s + self.pad_s, 3)


SCENE_SPECS: tuple[SceneSpec, ...] = (
    SceneSpec(1, "hook", "Archil Holiday Hack", 0.0, 4.0, XFADE_S),
    SceneSpec(2, "fork", "Archil fork · live Run #10", 4.0, 5.0, XFADE_S),
    SceneSpec(3, "team", "elves watch · replay of live Run #10", 9.0, 7.0, XFADE_S),
    SceneSpec(4, "receipts", "elves receipts · live Run #10", 16.0, 6.0, XFADE_S),
    SceneSpec(5, "isolation", "Isolation", 22.0, 5.0, XFADE_S),
    SceneSpec(6, "results", "Phase 5 · 10 live Archil runs", 27.0, 4.0, XFADE_S),
    SceneSpec(7, "try", "Zero-key demo", 31.0, 5.0, 0.0),
)
TOTAL_S = sum(s.duration_s for s in SCENE_SPECS)
SCENE_TRANSITIONS: tuple[str, ...] = ("fade", "smoothleft", "fade", "smoothleft", "fade", "fade")

SUBTITLES: tuple[dict[str, Any], ...] = (
    {"start": 0.3, "end": 3.8, "text": "Elves: a team of Claude and Codex agents on Archil."},
    {"start": 4.2, "end": 8.8, "text": "Santa's sandbox forks into six elf sandboxes on one shared disk."},
    {"start": 9.2, "end": 15.8, "text": "The elves hand off work with @mentions, live on the dashboard."},
    {"start": 16.2, "end": 21.8, "text": "Every claim is checked against the disk and the git bundle."},
    {"start": 22.2, "end": 26.8, "text": "Agent code never runs on your laptop."},
    {"start": 27.2, "end": 30.8, "text": "Recorded live on Archil, December 10, 2026."},
    {"start": 31.2, "end": 33.6, "text": "Replay live Run #10 on your laptop with one command."},
)


def srt_text(cues: tuple[dict[str, Any], ...] = SUBTITLES) -> str:
    def ts(sec: float) -> str:
        ms = round(sec * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    return "\n".join(f"{i}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n" for i, c in enumerate(cues, 1))


def _png_data_uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


_CSS = """
:root {
  --bg: #07090b; --card: rgba(19, 24, 30, 0.92); --line: #26313c; --line-strong: #3a4856;
  --ink: #f5f8fb; --soft: #c4ced8; --muted: #8796a5;
  --mint: #34d399; --mint-strong: #6ee7b7; --mint-bg: rgba(16, 56, 42, 0.9);
  --sky: #7dd3fc; --sky-bg: rgba(16, 44, 64, 0.9); --amber: #fbbf24; --amber-bg: rgba(66, 48, 10, 0.9);
  --sans: "Adwaita Sans", "Inter", "Noto Sans", system-ui, sans-serif;
  --mono: "JetBrainsMono Nerd Font", "JetBrains Mono", "Adwaita Mono", ui-monospace, monospace;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: 100%; height: 100%; background: var(--bg); overflow: hidden; }
body { font-family: var(--sans); color: var(--ink); -webkit-font-smoothing: antialiased;
  font-variant-numeric: tabular-nums; }
.frame { position: relative; width: 100vw; height: 100vh; overflow: hidden; background: var(--bg); }
.glow { position: absolute; border-radius: 50%; filter: blur(80px); pointer-events: none; }
.glow.a { width: 62vw; height: 62vw; background: radial-gradient(circle, rgba(52,211,153,0.20), rgba(52,211,153,0) 65%); }
.glow.b { width: 58vw; height: 58vw; background: radial-gradient(circle, rgba(125,211,252,0.14), rgba(125,211,252,0) 65%); }
.grid { position: absolute; inset: 0; opacity: 0.55;
  background-image: radial-gradient(circle, rgba(255,255,255,0.07) 1.2px, transparent 1.6px);
  background-size: 36px 36px;
  -webkit-mask-image: radial-gradient(ellipse at 50% 45%, #000 30%, transparent 78%); }
.vignette { position: absolute; inset: 0; background: radial-gradient(ellipse at 50% 45%, transparent 55%, rgba(0,0,0,0.55)); }
.top { position: absolute; top: 40px; left: 64px; right: 64px; display: flex; justify-content: space-between;
  align-items: center; font-size: 24px; letter-spacing: 0.02em; z-index: 5; }
.brand { display: flex; align-items: center; gap: 14px; font-weight: 800; letter-spacing: 0.22em; font-size: 24px; }
.brand .dot { width: 14px; height: 14px; border-radius: 50%; background: var(--mint); box-shadow: 0 0 18px var(--mint); }
.chip { color: var(--soft); border: 1px solid var(--line-strong); background: rgba(10,14,18,0.7); padding: 10px 20px;
  border-radius: 999px; font-family: var(--mono); font-size: 21px; }
.progress { position: absolute; left: 0; bottom: 0; height: 6px; background: var(--mint); z-index: 6;
  box-shadow: 0 0 14px rgba(52,211,153,0.8); }
.cap-wrap { position: absolute; left: 0; right: 0; bottom: 46px; display: flex; justify-content: center; z-index: 6; }
.cap { max-width: 1640px; font-size: 36px; font-weight: 600; line-height: 1.25; text-align: center; color: #fff;
  background: rgba(4, 6, 8, 0.78); border: 1px solid var(--line); padding: 14px 30px; border-radius: 16px; }
.center { height: 100%; display: flex; flex-direction: column; justify-content: center; }
.stage { position: absolute; top: 118px; bottom: 150px; left: 96px; right: 96px; z-index: 3; }
.h1 { font-size: 104px; font-weight: 800; line-height: 1.02; letter-spacing: -0.03em; }
.h2 { font-size: 80px; font-weight: 800; line-height: 1.04; letter-spacing: -0.025em; }
.kicker { font-family: var(--mono); font-size: 24px; color: var(--mint); letter-spacing: 0.16em; text-transform: uppercase; }
.mint { color: var(--mint); } .sky { color: var(--sky); } .muted { color: var(--muted); } .soft { color: var(--soft); }
.mono { font-family: var(--mono); }
.rv { opacity: 0; will-change: transform, opacity; }
.term { font-family: var(--mono); background: rgba(8, 11, 14, 0.94); border: 1px solid var(--line-strong);
  border-radius: 18px; padding: 26px 34px; font-size: 34px; color: var(--ink);
  box-shadow: 0 30px 80px rgba(0,0,0,0.45), inset 0 1px 0 rgba(255,255,255,0.04); }
.term .p { color: var(--mint); margin-right: 18px; }
.term span { white-space: pre-wrap; }
.caret { display: inline-block; width: 0.55em; height: 1.05em; background: var(--mint); vertical-align: -0.15em; margin-left: 4px; }
.portrait .stage { top: 132px; bottom: 270px; left: 60px; right: 60px; }
.portrait .top { left: 48px; right: 48px; }
.portrait .chip { font-size: 19px; padding: 8px 16px; }
.portrait .cap-wrap { bottom: 96px; padding: 0 48px; }
.portrait .cap { font-size: 40px; }
.portrait .h1 { font-size: 112px; }
.portrait .h2 { font-size: 88px; }
.portrait .term { font-size: 32px; padding: 24px 28px; }
"""

_JS = """
function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }
function prog(t, s, e) { return e <= s ? (t >= s ? 1 : 0) : clamp01((t - s) / (e - s)); }
function easeOut(x) { const u = clamp01(x); return 1 - Math.pow(1 - u, 3); }
function easeInOut(x) { const u = clamp01(x); return 0.5 - 0.5 * Math.cos(Math.PI * u); }
function back(x) { const u = clamp01(x); const c1 = 1.5, c3 = c1 + 1; return 1 + c3 * Math.pow(u - 1, 3) + c1 * Math.pow(u - 1, 2); }
function lerp(a, b, x) { return a + (b - a) * x; }
function $(id) { return document.getElementById(id); }
function reveal(el, p, dy) {
  if (!el) return;
  const u = easeOut(p);
  el.style.opacity = String(u);
  el.style.transform = `translateY(${((1 - u) * (dy === undefined ? 28 : dy)).toFixed(1)}px)`;
}
function chrome(t) {
  const g = GLOBAL_START + t;
  $('progress').style.width = (clamp01(g / TOTAL) * 100).toFixed(2) + '%';
  const a = document.querySelector('.glow.a'), b = document.querySelector('.glow.b');
  const W = window.innerWidth, H = window.innerHeight;
  a.style.left = (W * (0.05 + 0.10 * Math.sin(g * 0.35)) - W * 0.2) + 'px';
  a.style.top = (H * (0.05 + 0.08 * Math.cos(g * 0.41)) - H * 0.2) + 'px';
  b.style.left = (W * (0.62 - 0.08 * Math.cos(g * 0.31))) + 'px';
  b.style.top = (H * (0.48 + 0.08 * Math.sin(g * 0.37))) + 'px';
  const box = $('cap');
  let text = '';
  for (const c of CUES) { if (g >= c.start && g < c.end) { text = c.text; break; } }
  if (text) {
    box.textContent = text;
    const fin = prog(g, CUE_START(g), CUE_START(g) + 0.25);
    box.parentElement.style.opacity = String(fin);
    box.parentElement.style.display = 'flex';
  } else {
    box.parentElement.style.display = 'none';
  }
}
function CUE_START(g) { for (const c of CUES) { if (g >= c.start && g < c.end) return c.start; } return g; }
function countTo(el, target, p) {
  if (!el) return;
  el.textContent = String(Math.round(target * easeOut(p)));
}
"""


def _doc(spec: SceneSpec, body: str, css: str, js: str, *, portrait: bool) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><title>Elves v3 scene {spec.index}</title>
<style>{_CSS}
{css}</style></head>
<body class="{'portrait' if portrait else 'landscape'}">
<div class="frame">
  <div class="glow a"></div><div class="glow b"></div><div class="grid"></div><div class="vignette"></div>
  <header class="top"><div class="brand"><span class="dot"></span>ELVES</div><div class="chip">{escape(spec.chip)}</div></header>
  <main class="stage">{body}</main>
  <div class="cap-wrap"><div id="cap" class="cap"></div></div>
  <div id="progress" class="progress"></div>
</div>
<script>
const GLOBAL_START = {spec.start_s:.3f};
const TOTAL = {TOTAL_S:.3f};
const PORTRAIT = {'true' if portrait else 'false'};
const CUES = {json.dumps(list(SUBTITLES), ensure_ascii=False)};
{_JS}
{js}
window.__setT = function (t) {{ chrome(t); scene(t); }};
window.__setT(0);
</script></body></html>"""


# --------------------------------------------------------------------------------------------- scenes


def _scene_hook(spec: SceneSpec, portrait: bool) -> str:
    body = """
<div class="wrap">
  <div class="h1 rv" id="l1">One command.</div>
  <div class="h1 rv" id="l2">Six AI elves.</div>
  <div class="h1 rv" id="l3"><span class="mint">Zero agent code</span> on your laptop.</div>
  <div class="note rv" id="note">The task and team of live Run #10 on Archil</div>
  <div class="term rv" id="term"><span class="p">$</span><span id="typed"></span><span class="caret" id="caret"></span></div>
</div>"""
    css = """
.wrap { height: 100%; display: flex; flex-direction: column; justify-content: center; gap: 6px; }
.note { margin-top: 52px; font-size: 26px; color: var(--muted); font-family: var(--mono); }
.term { margin-top: 14px; align-self: flex-start; }
.portrait .wrap { gap: 10px; }
.portrait .term { align-self: stretch; }
.portrait .note { font-size: 24px; }
"""
    js = f"""
const CMD = {json.dumps(RUN_COMMAND_PORTRAIT if portrait else RUN_COMMAND)};
function scene(t) {{
  reveal($('l1'), prog(t, 0.05, 0.5)); reveal($('l2'), prog(t, 0.45, 0.9)); reveal($('l3'), prog(t, 0.85, 1.3));
  reveal($('note'), prog(t, 1.3, 1.7), 12); reveal($('term'), prog(t, 1.35, 1.75), 16);
  const n = Math.floor(CMD.length * prog(t, 1.6, 3.1));
  $('typed').textContent = CMD.slice(0, n);
  $('caret').style.opacity = (n < CMD.length || Math.floor(t * 2.5) % 2 === 0) ? '1' : '0';
}}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _fork_svg() -> str:
    elves = []
    paths = []
    for i in range(6):
        y = 50 + i * 104
        brain, cls = ("claude", "mint") if i < 3 else ("codex", "sky")
        paths.append(
            f'<path id="p{i}" class="link {cls}" d="M 250 352 C 430 352, 470 {y + 40}, 640 {y + 40}" />'
        )
        elves.append(
            f'<g id="e{i}" class="node"><rect x="640" y="{y}" width="330" height="80" rx="16" class="box {cls}"/>'
            f'<text x="666" y="{y + 50}" class="nm">elf-{i + 1}</text>'
            f'<text x="944" y="{y + 50}" class="br {cls}" text-anchor="end">{brain}</text></g>'
        )
    return f"""
<svg viewBox="0 0 1000 704" class="forksvg" xmlns="http://www.w3.org/2000/svg">
  {''.join(paths)}
  <g id="santa" class="node"><rect x="20" y="300" width="230" height="104" rx="18" class="box santa"/>
    <text x="135" y="346" class="nm" text-anchor="middle">Santa</text>
    <text x="135" y="382" class="sub" text-anchor="middle">plans · merges</text></g>
  {''.join(elves)}
</svg>"""


def _scene_fork(spec: SceneSpec, portrait: bool) -> str:
    body = f"""
<div class="cols">
  <div class="left">
    <div class="kicker rv" id="k">sandbox.fork() on Archil</div>
    <div class="h2 rv" id="h">Santa forks into six elves.</div>
    <div class="stat rv" id="stat"><span class="big mint">8.8 s</span>
      <span class="lbl">to stop Santa, fork 6 elves and restart him</span></div>
  </div>
  <div class="right rv" id="diag">{_fork_svg()}</div>
</div>
<div class="ledger mono rv" id="ledger"><span class="mint">$ elves demo</span>&nbsp;&nbsp;{escape(LEDGER_LINE)}</div>"""
    css = """
.cols { display: flex; gap: 40px; height: calc(100% - 120px); align-items: center; }
.left { width: 720px; display: flex; flex-direction: column; gap: 22px; }
.right { flex: 1; display: flex; justify-content: center; }
.forksvg { width: 100%; max-height: 640px; overflow: visible; }
.stat { display: flex; flex-direction: column; gap: 4px; margin-top: 18px; }
.stat .big { font-size: 128px; font-weight: 800; letter-spacing: -0.04em; white-space: nowrap; line-height: 1; }
.stat .lbl { font-size: 30px; line-height: 1.3; color: var(--soft); }
.ledger { position: absolute; left: 0; right: 0; bottom: 0; font-size: 25px; color: var(--soft);
  background: rgba(8,11,14,0.9); border: 1px solid var(--line-strong); border-radius: 14px; padding: 18px 24px; }
.box { fill: rgba(19,24,30,0.95); stroke-width: 2.5; }
.box.mint { stroke: var(--mint); } .box.sky { stroke: var(--sky); } .box.santa { stroke: #f5f8fb; fill: rgba(30,38,46,0.98); }
.nm { fill: var(--ink); font-family: var(--mono); font-size: 34px; font-weight: 700; }
.sub { fill: var(--muted); font-family: var(--sans); font-size: 22px; }
.br { font-family: var(--mono); font-size: 26px; font-weight: 600; }
.br.mint { fill: var(--mint); } .br.sky { fill: var(--sky); }
.link { fill: none; stroke-width: 3.5; stroke-linecap: round; }
.link.mint { stroke: var(--mint); } .link.sky { stroke: var(--sky); }
.portrait .cols { flex-direction: column; height: calc(100% - 200px); justify-content: center; gap: 40px; align-items: stretch; }
.portrait .left { width: 100%; }
.portrait .forksvg { max-height: 700px; }
.portrait .ledger { font-size: 27px; line-height: 1.45; }
.portrait .stat .big { font-size: 124px; }
"""
    js = """
const LENS = [];
for (let i = 0; i < 6; i++) { const p = $('p' + i); const L = p.getTotalLength(); LENS.push(L);
  p.style.strokeDasharray = L; p.style.strokeDashoffset = L; }
function scene(t) {
  reveal($('k'), prog(t, 0.0, 0.4), 14); reveal($('h'), prog(t, 0.1, 0.6));
  reveal($('diag'), prog(t, 0.2, 0.6), 0);
  const s = back(prog(t, 0.3, 0.8));
  $('santa').style.opacity = String(clamp01(s * 1.5));
  for (let i = 0; i < 6; i++) {
    const p = prog(t, 0.9 + i * 0.12, 1.7 + i * 0.12);
    $('p' + i).style.strokeDashoffset = String(LENS[i] * (1 - easeInOut(p)));
    const e = $('e' + i); const q = prog(t, 1.5 + i * 0.12, 1.9 + i * 0.12);
    e.style.opacity = String(easeOut(q));
    e.style.transform = `translateX(${((1 - easeOut(q)) * -40).toFixed(1)}px)`;
  }
  reveal($('stat'), prog(t, 2.2, 2.7)); reveal($('ledger'), prog(t, 2.9, 3.4), 16);
}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _scene_team(spec: SceneSpec, portrait: bool) -> str:
    img = _png_data_uri(WATCH_PNG)
    iw, ih = WATCH_PNG_SIZE
    body = f"""
<div class="head">
  <div class="h2 rv" id="h"><span class="mint">Claude</span> + <span class="sky">Codex</span> elves, one shared chat.</div>
</div>
<div class="view rv" id="view">
  <div class="cam" id="cam" style="width:{iw}px;height:{ih}px">
    <img src="{img}" width="{iw}" height="{ih}" alt=""/>
    <div class="hl" id="hl"></div>
  </div>
  <div class="tag rv" id="tag">READY + verified commit id + @mentions</div>
</div>"""
    css = """
.head { height: 120px; display: flex; align-items: center; }
.view { position: absolute; top: 150px; left: 0; right: 0; bottom: 0; border-radius: 20px; overflow: hidden;
  border: 1px solid var(--line-strong); background: #0b0e11; box-shadow: 0 40px 100px rgba(0,0,0,0.5); }
.cam { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
.cam img { display: block; }
.hl { position: absolute; left: 4px; top: 602px; width: 1474px; height: 27px; border: 3px solid var(--mint);
  border-radius: 6px; box-shadow: 0 0 0 9999px rgba(0,0,0,0.42), 0 0 22px rgba(52,211,153,0.7); opacity: 0; }
.tag { position: absolute; right: 24px; top: 22px; font-family: var(--mono); font-size: 26px; color: #04120c;
  background: var(--mint); padding: 10px 18px; border-radius: 12px; font-weight: 700; }
.portrait .head { height: 220px; }
.portrait .view { top: 250px; bottom: 120px; }
.portrait .tag { font-size: 24px; left: 20px; right: auto; top: 20px; }
"""
    js = f"""
const IW = {iw}, IH = {ih};
function cam(s, fx, fy) {{
  const v = $('view'); const VW = v.clientWidth, VH = v.clientHeight;
  let tx = VW / 2 - fx * s, ty = VH / 2 - fy * s;
  tx = Math.min(0, Math.max(VW - IW * s, tx)); ty = Math.min(0, Math.max(VH - IH * s, ty));
  if (IH * s < VH) ty = (VH - IH * s) / 2;
  $('cam').style.transform = `translate(${{tx.toFixed(2)}}px, ${{ty.toFixed(2)}}px) scale(${{s.toFixed(4)}})`;
}}
function scene(t) {{
  reveal($('h'), prog(t, 0.0, 0.5)); reveal($('view'), prog(t, 0.15, 0.6), 30);
  const v = $('view'); const fit = v.clientWidth / IW;
  const z = easeInOut(prog(t, 2.2, 4.6));
  const s0 = fit * (PORTRAIT ? 1.45 : 1.0), s1 = fit * (PORTRAIT ? 2.5 : 1.55);
  const s = lerp(s0, s1, z);
  const fx = lerp(PORTRAIT ? 0 : IW / 2, 0, z);
  const fy = lerp(PORTRAIT ? 300 : 330 + 120 * prog(t, 0.3, 2.2), 640, z);
  cam(s, fx, fy);
  $('hl').style.opacity = String(easeOut(prog(t, 4.8, 5.2)));
  reveal($('tag'), prog(t, 5.0, 5.4), 10);
}}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _scene_receipts(spec: SceneSpec, portrait: bool) -> str:
    rows = []
    for i, (verdict, agent, claim, evidence) in enumerate(RECEIPT_ROWS):
        rows.append(
            f'<div class="row rv" id="r{i}"><span class="badge {verdict}" id="b{i}">{verdict.upper()}</span>'
            f'<span class="who mono">{escape(agent)}</span><span class="claim mono">{escape(claim)}</span>'
            f'<span class="ev">{escape(evidence)}</span></div>'
        )
    tot = RECEIPT_TOTALS
    body = f"""
<div class="h2 rv" id="h">Don't trust agents. <span class="mint">Check their claims.</span></div>
<div class="rows">{''.join(rows)}</div>
<div class="totals rv" id="tot">
  <div class="t"><b class="mono" id="n0">0</b><span>claims</span></div>
  <div class="t mint"><b class="mono" id="n1">0</b><span>verified</span></div>
  <div class="t amber"><b class="mono" id="n2">0</b><span>consistent</span></div>
  <div class="t"><b class="mono" id="n3">0</b><span>contradicted</span></div>
</div>
<div class="foot rv" id="foot">Checked against the Archil disk and the git bundle. Consistent = indirect evidence.</div>"""
    css = """
.rows { margin-top: 30px; display: flex; flex-direction: column; gap: 12px; }
.row { display: grid; grid-template-columns: 210px 120px 600px 1fr; align-items: center; gap: 22px; font-size: 29px;
  background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 12px 20px; }
.badge { font-family: var(--mono); font-size: 22px; font-weight: 800; letter-spacing: 0.06em; text-align: center;
  padding: 8px 10px; border-radius: 10px; }
.badge.verified { color: #04120c; background: var(--mint); }
.badge.consistent { color: #1d1402; background: var(--amber); }
.who { color: var(--soft); }
.claim { color: var(--ink); font-weight: 600; }
.ev { color: var(--muted); font-size: 26px; }
.totals { margin-top: 30px; display: flex; gap: 20px; }
.t { flex: 1; display: flex; align-items: baseline; gap: 14px; background: rgba(8,11,14,0.9); border: 1px solid var(--line-strong);
  border-radius: 16px; padding: 14px 24px; }
.t b { font-size: 78px; font-weight: 800; letter-spacing: -0.02em; }
.t span { font-size: 28px; color: var(--soft); }
.t.mint b { color: var(--mint); } .t.amber b { color: var(--amber); }
.foot { margin-top: 16px; font-size: 25px; color: var(--muted); }
.portrait .rows { margin-top: 36px; gap: 14px; }
.portrait .row { grid-template-columns: 200px 1fr; grid-template-areas: "b w" "c c" "e e"; gap: 8px 18px; padding: 16px 20px; }
.portrait .badge { grid-area: b; } .portrait .who { grid-area: w; font-size: 28px; }
.portrait .claim { grid-area: c; font-size: 32px; } .portrait .ev { grid-area: e; font-size: 27px; }
.portrait .totals { flex-wrap: wrap; margin-top: 30px; }
.portrait .t { flex: 1 1 40%; }
.portrait .t b { font-size: 84px; }
.portrait .foot { font-size: 28px; line-height: 1.35; }
"""
    js = f"""
const TOT = {json.dumps([tot['claims'], tot['verified'], tot['consistent'], tot['contradicted']])};
function scene(t) {{
  reveal($('h'), prog(t, 0.0, 0.5));
  for (let i = 0; i < {len(RECEIPT_ROWS)}; i++) {{
    const s = 0.55 + i * 0.36;
    reveal($('r' + i), prog(t, s, s + 0.35), 18);
    const b = $('b' + i); const q = prog(t, s + 0.25, s + 0.6);
    b.style.transform = `scale(${{(0.6 + 0.4 * back(q)).toFixed(3)}})`; b.style.opacity = String(clamp01(q * 2));
  }}
  reveal($('tot'), prog(t, 2.9, 3.3), 18);
  for (let i = 0; i < 4; i++) countTo($('n' + i), TOT[i], prog(t, 3.0, 4.3));
  reveal($('foot'), prog(t, 3.8, 4.2), 10);
}}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _scene_isolation(spec: SceneSpec, portrait: bool) -> str:
    body = """
<div class="center"><div class="h2 rv" id="h">Brains on your laptop. <span class="mint">Hands in Archil.</span></div>
<div class="split">
  <div class="panel rv" id="pa"><div class="kicker soft">your laptop</div>
    <div class="big">Claude Code + Codex <span class="muted">think</span></div>
    <ul><li>built-in tools switched off</li><li>0 local tool calls in <span class="mono">elves doctor</span> probes</li></ul></div>
  <div class="arrow rv" id="ar"><svg viewBox="0 0 200 60"><path d="M 6 30 L 176 30" /><path d="M 160 12 L 190 30 L 160 48" /></svg>
    <span class="mono">MCP bridge</span></div>
  <div class="panel cloud rv" id="pb"><div class="kicker">Archil sandboxes</div>
    <div class="big">every command <span class="mint">runs here</span></div>
    <ul><li>bash, npm test, git, servers</li><li>one sandbox per agent, one shared disk</li></ul></div>
</div>
<div class="pills">
  <div class="pill rv" id="q1"><span class="mono mint">elves pull</span> imports the code, never runs it</div>
  <div class="pill rv" id="q2"><span class="mono sky">--review</span> a second brain reviews each branch (opt-in)</div>
</div></div>"""
    css = """
.split { margin-top: 44px; display: flex; align-items: stretch; gap: 26px; }
.panel { flex: 1; background: var(--card); border: 1px solid var(--line-strong); border-radius: 22px; padding: 30px 34px; }
.panel.cloud { border-color: rgba(52,211,153,0.6); box-shadow: 0 0 60px rgba(52,211,153,0.12); }
.panel .big { font-size: 46px; font-weight: 800; margin: 14px 0 18px; line-height: 1.1; }
.panel ul { list-style: none; display: flex; flex-direction: column; gap: 10px; }
.panel li { font-size: 30px; color: var(--soft); padding-left: 30px; position: relative; }
.panel li::before { content: ""; position: absolute; left: 0; top: 14px; width: 14px; height: 14px; border-radius: 4px; background: var(--mint); }
.arrow { width: 210px; display: flex; flex-direction: column; justify-content: center; align-items: center; gap: 10px; }
.arrow svg { width: 190px; } .arrow path { fill: none; stroke: var(--mint); stroke-width: 5; stroke-linecap: round; stroke-linejoin: round; }
.arrow span { font-size: 24px; color: var(--mint); }
.pills { margin-top: 30px; display: flex; gap: 20px; }
.pill { flex: 1; font-size: 30px; background: rgba(8,11,14,0.92); border: 1px solid var(--line-strong); border-radius: 16px; padding: 18px 24px; }
.portrait .split { flex-direction: column; gap: 10px; }
.portrait .arrow { width: 100%; flex-direction: row; height: 110px; }
.portrait .arrow svg { width: 70px; transform: rotate(90deg); }
.portrait .panel .big { font-size: 52px; }
.portrait .pills { flex-direction: column; gap: 16px; }
.portrait .pill { font-size: 32px; line-height: 1.3; }
"""
    js = """
function scene(t) {
  reveal($('h'), prog(t, 0.0, 0.5));
  reveal($('pa'), prog(t, 0.4, 0.9)); reveal($('ar'), prog(t, 0.9, 1.3), 0); reveal($('pb'), prog(t, 1.2, 1.7));
  reveal($('q1'), prog(t, 2.2, 2.6), 16); reveal($('q2'), prog(t, 2.6, 3.0), 16);
}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _scene_results(spec: SceneSpec, portrait: bool) -> str:
    tiles = "".join(
        f'<div class="tile rv" id="t{i}"><b class="mono">{escape(n)}</b><span class="l">{escape(label)}</span>'
        f'<span class="s">{escape(sub)}</span></div>'
        for i, (n, label, sub) in enumerate(RESULT_TILES)
    )
    body = f"""
<div class="center"><div class="h2 rv" id="h">Recorded live on <span class="mint">Archil</span>.</div>
<div class="tiles">{tiles}</div>
<div class="foot rv" id="foot">Plus <b class="mint">{CI_TESTS}</b> offline tests in CI. Every live run: <span class="mono">docs/RESULTS.md</span></div></div>"""
    css = """
.tiles { margin-top: 50px; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 22px; }
.tile { background: var(--card); border: 1px solid var(--line-strong); border-radius: 22px; padding: 44px 34px;
  display: flex; flex-direction: column; gap: 10px; }
.tile b { font-size: 96px; font-weight: 800; color: var(--mint); letter-spacing: -0.03em; line-height: 1; }
.tile .l { font-size: 34px; font-weight: 700; }
.tile .s { font-size: 26px; color: var(--muted); }
.foot { margin-top: 40px; font-size: 32px; color: var(--soft); }
.portrait .tiles { grid-template-columns: 1fr 1fr; margin-top: 60px; }
.portrait .tile b { font-size: 96px; }
.portrait .foot { font-size: 30px; line-height: 1.4; }
"""
    js = """
function scene(t) {
  reveal($('h'), prog(t, 0.0, 0.5));
  for (let i = 0; i < 4; i++) { const s = 0.35 + i * 0.18; const el = $('t' + i); const q = prog(t, s, s + 0.45);
    el.style.opacity = String(easeOut(q)); el.style.transform = `scale(${(0.9 + 0.1 * back(q)).toFixed(3)})`; }
  reveal($('foot'), prog(t, 1.4, 1.8), 12);
}"""
    return _doc(spec, body, css, js, portrait=portrait)


def _scene_try(spec: SceneSpec, portrait: bool) -> str:
    body = """
<div class="a" id="a">
  <div class="h2 rv" id="h">Try it now. <span class="mint">No key needed.</span></div>
  <div class="term rv" id="term"><span class="p">$</span><span id="typed"></span><span class="caret" id="caret"></span></div>
  <div class="what rv" id="what">Replays live Run #10 on your laptop: dashboard, receipts, HTML report.</div>
  <div class="nos rv" id="nos"><span>no API key</span><span>no sandboxes</span><span>no LLM calls</span></div>
</div>
<div class="end" id="end">
  <div class="word">ELVES</div>
  <div class="tagline">Brains on your laptop. <span class="mint">Hands in Archil sandboxes.</span></div>
  <div class="links mono"><span>github.com/ph56jk/elves</span><span>ph56jk.github.io/elves</span></div>
  <div class="tags mono">@archildata · #ArchilHolidayHack · MIT</div>
</div>"""
    css = """
.a { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: center; gap: 28px; }
.a .term { align-self: flex-start; font-size: 38px; }
.what { font-size: 34px; color: var(--soft); }
.nos { display: flex; gap: 16px; }
.nos span { font-size: 28px; font-family: var(--mono); color: var(--mint); border: 1px solid rgba(52,211,153,0.6);
  background: var(--mint-bg); padding: 10px 20px; border-radius: 999px; }
.end { position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: center; align-items: center;
  gap: 26px; opacity: 0; text-align: center; }
.word { font-size: 210px; font-weight: 900; letter-spacing: 0.06em; line-height: 1;
  background: linear-gradient(180deg, #ffffff, #b9f5dc); -webkit-background-clip: text; color: transparent; }
.tagline { font-size: 46px; font-weight: 700; }
.links { display: flex; gap: 22px; font-size: 32px; }
.links span { border: 1px solid var(--line-strong); background: rgba(8,11,14,0.9); padding: 12px 24px; border-radius: 14px; }
.tags { font-size: 28px; color: var(--soft); }
.portrait .a .term { align-self: stretch; font-size: 31px; }
.portrait .nos { flex-wrap: wrap; }
.portrait .word { font-size: 190px; }
.portrait .tagline { font-size: 50px; line-height: 1.2; }
.portrait .links { flex-direction: column; font-size: 34px; }
"""
    js = f"""
const CMD = {json.dumps(DEMO_COMMAND_PORTRAIT if portrait else DEMO_COMMAND)};
function scene(t) {{
  reveal($('h'), prog(t, 0.0, 0.45)); reveal($('term'), prog(t, 0.2, 0.55), 16);
  const n = Math.floor(CMD.length * prog(t, 0.35, 1.3));
  $('typed').textContent = CMD.slice(0, n);
  $('caret').style.opacity = (n < CMD.length || Math.floor(t * 2.5) % 2 === 0) ? '1' : '0';
  reveal($('what'), prog(t, 1.2, 1.6), 14); reveal($('nos'), prog(t, 1.5, 1.9), 14);
  const x = easeInOut(prog(t, 2.6, 3.1));
  $('a').style.opacity = String(1 - x); $('a').style.transform = `scale(${{(1 - 0.06 * x).toFixed(3)}})`;
  const e = easeOut(prog(t, 2.9, 3.5));
  $('end').style.opacity = String(e); $('end').style.transform = `scale(${{(0.94 + 0.06 * e).toFixed(3)}})`;
}}"""
    return _doc(spec, body, css, js, portrait=portrait)


_BUILDERS = {1: _scene_hook, 2: _scene_fork, 3: _scene_team, 4: _scene_receipts, 5: _scene_isolation, 6: _scene_results, 7: _scene_try}


def build_scene_html(index: int, *, portrait: bool = False) -> str:
    spec = SCENE_SPECS[index - 1]
    return _BUILDERS[index](spec, portrait)


def build_thumbnail_html() -> str:
    img = _png_data_uri(WATCH_PNG)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/><title>Elves thumbnail</title>
<style>{_CSS}
.frame {{ background: radial-gradient(ellipse at 20% 20%, rgba(52,211,153,0.22), transparent 60%), var(--bg); }}
.shot {{ position: absolute; right: -300px; top: 150px; width: 820px; border-radius: 16px; border: 2px solid var(--line-strong);
  transform: perspective(1400px) rotateY(-14deg); box-shadow: 0 30px 90px rgba(0,0,0,0.6); opacity: 0.9; }}
.txt {{ position: absolute; left: 60px; top: 70px; width: 720px; z-index: 2; text-shadow: 0 4px 24px rgba(0,0,0,0.85); }}
.txt .h {{ font-size: 82px; font-weight: 900; line-height: 1.02; letter-spacing: -0.03em; }}
.txt .s {{ margin-top: 26px; font-size: 32px; color: var(--soft); }}
.brandx {{ position: absolute; left: 60px; bottom: 50px; font-size: 30px; font-weight: 800; letter-spacing: 0.22em; display: flex; gap: 14px; align-items: center; }}
.brandx .dot {{ width: 16px; height: 16px; border-radius: 50%; background: var(--mint); box-shadow: 0 0 16px var(--mint); }}
</style></head><body><div class="frame">
<img class="shot" src="{img}" alt=""/>
<div class="txt"><div class="h">One command.<br/>Six AI elves.<br/><span class="mint">Zero agent code</span><br/>on your laptop.</div>
<div class="s">Claude + Codex coding together on Archil</div></div>
<div class="brandx"><span class="dot"></span>ELVES</div>
</div><script>window.__setT = function () {{}};</script></body></html>"""
