"""Minimal Tech Video 2.0 30-second commercial HTML5/Canvas/SVG scene generators for Elves.

Each scene builds a self-contained HTML5 document exposing a deterministic
``window.__setT(t)`` function (in local scene seconds) so headless Chrome CDP
can step frame-by-frame at 30 fps without CSS transition drift.

Visual specification strictly follows ``docs/brand.md``:
- Dark obsidian palette (``#090b0d`` canvas, ``#13181e`` cards, ``#232c35`` hairlines)
- Electric Mint accent (``#34d399``), Claude Mint vs Codex Sky (``#7dd3fc``)
- Kinetic HTML5 Canvas backdrop (volumetric glow, receding perspective grid, bokeh motes)
- Conic-gradient orbiting border light beams, 3D perspective splits, neon SVG flows, laser scans
- Zero emoji anywhere in rendered video frames; zero third-party logos (plain text names only)
- Crisp lower-third subtitles parsed dynamically from ``docs/video/subtitles.srt``
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
import base64
import io
import json
from pathlib import Path
import re
from typing import Any

import segno

WIDTH = 1920
HEIGHT = 1080
PORTRAIT_WIDTH = 1080
PORTRAIT_HEIGHT = 1920
FPS = 30
XFADE_S = 0.25
TEASER_XFADE_S = 0.25

# Directional commercial xfade transitions between the 7 scenes
SCENE_TRANSITIONS: tuple[str, ...] = (
    "zoomin",
    "smoothleft",
    "smoothup",
    "hblur",
    "smoothleft",
    "fadefast",
)

# Exact emoji/pictograph stripper so zero emoji ever leak from logs/chats into frames.
_EMOJI_RE = re.compile(
    "["
    "\U0001F1E0-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002300-\U000023FF"
    "\U00002139"
    "\ufe0f"
    "\u200d"
    "]+",
    flags=re.UNICODE,
)

# Verified metrics persisted in docs/RESULTS.md and README.md.
VERIFIED_BENCHMARKS: tuple[dict[str, Any], ...] = (
    {
        "label": "Todo REST API",
        "team": "claude:3",
        "baseline_label": "#6 before soft handoffs",
        "baseline_s": 724.0,
        "parallel_label": "#9 Wave 1",
        "parallel_s": 238.2,
        "speedup": "3.04× faster",
        "cost": "$0.041",
        "checks": "16/16 HTTP · 28/0/0 tests",
    },
    {
        "label": "North Pole (8 pkgs)",
        "team": "claude:3, codex:3",
        "baseline_label": "#5 before soft handoffs",
        "baseline_s": 1912.9,
        "parallel_label": "#10 Wave 1",
        "parallel_s": 921.7,
        "speedup": "2.07× faster",
        "cost": "$0.312",
        "checks": "24/24 HTTP · 51/0/0 tests",
    },
)

FALLBACK_SUBTITLES: tuple[dict[str, Any], ...] = (
    {"start": 0.2, "end": 3.8, "text": "One command forks Santa into parallel AI elves in 8.8s."},
    {"start": 4.2, "end": 7.8, "text": "Nine MCP tools. Zero local tools. Your laptop stays untouched."},
    {"start": 8.2, "end": 13.8, "text": "Replay #8: Claude + Codex code in parallel with live @mentions."},
    {"start": 14.2, "end": 17.8, "text": "Zero merge conflicts. Full swimlane report. Scales to 6 elves."},
    {"start": 18.2, "end": 21.8, "text": "Live Archil HTTPS app, instant QR preview, 201 OK, safe git pull."},
    {"start": 22.2, "end": 25.8, "text": "10/10 runs done. 51/51 HTTP checks (runs #8–#10). Up to 3.04× faster."},
    {"start": 26.2, "end": 29.6, "text": "Elves — brains on your laptop, hands in Archil sandboxes."},
)

TEASER_SUBTITLES: tuple[dict[str, Any], ...] = FALLBACK_SUBTITLES


@dataclass(frozen=True)
class SceneSpec:
    """Timing and canvas geometry for one Video 2.0 commercial scene."""

    index: int
    slug: str
    title: str
    badge: str
    start_s: float
    duration_s: float
    pad_s: float
    logical_w: int = WIDTH
    logical_h: int = HEIGHT
    scale: int = 2

    @property
    def render_duration_s(self) -> float:
        return round(self.duration_s + self.pad_s, 3)

    @property
    def frame_count(self) -> int:
        return round(self.render_duration_s * FPS)


SCENE_SPECS: tuple[SceneSpec, ...] = (
    SceneSpec(1, "hook_fork", "Instant Fork", "10/10 real runs · 8.8s fork", 0.0, 4.0, XFADE_S),
    SceneSpec(2, "mcp_matrix", "9 MCP Tools · Isolation", "0 local tools · elves doctor verified", 4.0, 4.0, XFADE_S),
    SceneSpec(
        3,
        "parallel_elves",
        "Parallel Elves · Run #8",
        "Replay of real run #8 · claude:2, codex:1",
        8.0,
        6.0,
        XFADE_S,
    ),
    SceneSpec(
        4,
        "merge_scale",
        "Swimlane & 6-Elf Scale",
        "Replay of real run #8 & #10 · 0 conflicts",
        14.0,
        4.0,
        XFADE_S,
    ),
    SceneSpec(
        5,
        "live_phone",
        "Live Archil & Safe Pull",
        "Live Archil run · mock elves (no LLM) · 6.9s fork",
        18.0,
        4.0,
        XFADE_S,
    ),
    SceneSpec(
        6,
        "results_race",
        "Verified Benchmarks",
        "docs/RESULTS.md · 10/10 runs · 3.04× peak",
        22.0,
        4.0,
        XFADE_S,
    ),
    SceneSpec(7, "end_card", "Get Started", "@archildata · #ArchilHolidayHack · MIT", 26.0, 4.0, 0.0),
)

TEASER_CUTS: tuple[SceneSpec, ...] = tuple(
    SceneSpec(
        index=s.index,
        slug=f"social_{s.slug}",
        title=s.title,
        badge=s.badge,
        start_s=s.start_s,
        duration_s=s.duration_s,
        pad_s=TEASER_XFADE_S if s.index < len(SCENE_SPECS) else 0.0,
        logical_w=WIDTH,
        logical_h=HEIGHT,
        scale=1,
    )
    for s in SCENE_SPECS
)


def strip_emoji(text: str) -> str:
    """Remove emoji/dingbat symbols and tidy whitespace for clean typography."""
    cleaned = _EMOJI_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def _parse_srt_ts(ts: str) -> float:
    hh, mm, ss_ms = ts.strip().split(":")
    ss, ms = ss_ms.split(",")
    return int(hh) * 3600.0 + int(mm) * 60.0 + int(ss) + int(ms) / 1000.0


def parse_srt(srt_path: Path | None) -> list[dict[str, Any]]:
    """Parse an SRT subtitle file into ``[{start, end, text}]`` dicts."""
    if srt_path is None or not srt_path.is_file():
        return [dict(item) for item in FALLBACK_SUBTITLES]
    raw = srt_path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return [dict(item) for item in FALLBACK_SUBTITLES]

    cues: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\s*\r?\n", raw):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
        if ts_idx < 0:
            continue
        start_s, end_s = (_parse_srt_ts(part) for part in lines[ts_idx].split("-->", 1))
        text = "\n".join(strip_emoji(ln) for ln in lines[ts_idx + 1 :] if strip_emoji(ln))
        if text:
            cues.append({"start": round(start_s, 3), "end": round(end_s, 3), "text": text})
    return cues or [dict(item) for item in FALLBACK_SUBTITLES]


def _cues_for_window(
    cues: list[dict[str, Any]],
    start_s: float,
    duration_s: float,
) -> list[dict[str, Any]]:
    end_s = start_s + duration_s
    return [c for c in cues if c["end"] >= start_s - 0.05 and c["start"] <= end_s + 0.05]


def _normalize_box_chars(line: str) -> str:
    """Replace wide Unicode box-drawing glyphs with strict uniform monospace ASCII."""
    trans = str.maketrans("┏┳┓┡╇┩┗┻┘└┴┃│━─", "+--++-+--++||--")
    return line.translate(trans)


def _qr_svg(url: str) -> str:
    if not url:
        url = "https://github.com/ph56jk/elves"
    qr = segno.make(url)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#090b0d", light="#f0f4f8", xmldecl=False)
    return buf.getvalue().decode("utf-8")


def _png_data_uri(path: Path) -> str:
    if not path.is_file():
        return "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def extract_run8_telemetry(raw_dir: Path) -> dict[str, Any]:
    """Load real Run #8 timestamps, logs, chat messages, and merge graph."""
    replay_path = raw_dir / "run8" / "replay.json"
    raw = json.loads(replay_path.read_text(encoding="utf-8")) if replay_path.is_file() else {}
    meta = raw.get("meta") or {}
    result = raw.get("result") or {}
    sandboxes = meta.get("sandboxes") or []
    t0_ms = int(sandboxes[0]["started_ms"]) if sandboxes and "started_ms" in sandboxes[0] else 0

    def rel_s(ts_ms: Any) -> float:
        if not t0_ms or not isinstance(ts_ms, (int, float)):
            return 0.0
        return round(max(0.0, (float(ts_ms) - t0_ms) / 1000.0), 2)

    logs_raw = raw.get("logs") or {}
    agent_logs: dict[str, list[dict[str, Any]]] = {}
    swimlane_events: list[dict[str, Any]] = []
    for agent in ("santa", "elf-1", "elf-2", "elf-3", "qa-elf"):
        ev_list: list[dict[str, Any]] = []
        for ev in logs_raw.get(agent) or []:
            t_s = rel_s(ev.get("ts_ms"))
            dur_s = round(max(0.4, float(ev.get("duration_ms") or 500) / 1000.0), 2)
            tool = str(ev.get("tool") or "tool")
            args = ev.get("args") or {}
            if tool == "write_file":
                summary = f"write_file {args.get('path', '')} ({args.get('bytes', 0)}B)"
            elif tool == "bash":
                cmd = str(args.get("command") or "").splitlines()[0]
                summary = f"bash: {cmd[:60]}"
            elif tool == "chat_say":
                summary = f"chat_say: {strip_emoji(str(args.get('message') or ''))[:58]}"
            elif tool == "chat_read":
                summary = "chat_read (mentions_only)"
            elif tool == "board_update":
                summary = f"board [{args.get('status', '')}]: {strip_emoji(str(args.get('summary') or ''))[:48]}"
            else:
                summary = tool
            item = {
                "t": t_s,
                "dur": dur_s,
                "tool": tool,
                "ok": bool(ev.get("ok", True)),
                "summary": strip_emoji(summary),
            }
            ev_list.append(item)
            swimlane_events.append({"agent": agent, **item})
        agent_logs[agent] = ev_list

    if not any(agent_logs.values()):
        agent_logs = {
            "santa": [
                {"t": 8.1, "dur": 0.6, "tool": "write_file", "ok": True, "summary": "write_file README.md"},
                {"t": 39.7, "dur": 1.6, "tool": "write_file", "ok": True, "summary": "write_file CONTRACT.md"},
            ],
            "elf-1": [
                {"t": 59.4, "dur": 1.6, "tool": "write_file", "ok": True, "summary": "write_file /work/package.json"},
                {"t": 61.5, "dur": 0.5, "tool": "write_file", "ok": True, "summary": "write_file /work/lib/draw.js"},
                {"t": 69.9, "dur": 0.7, "tool": "bash", "ok": True, "summary": "bash: node --test tests/draw.test.js (9 pass)"},
                {"t": 72.8, "dur": 0.6, "tool": "bash", "ok": True, "summary": "bash: git push origin elf-1/draw (1f4fcf8)"},
            ],
            "elf-2": [
                {"t": 67.2, "dur": 1.7, "tool": "write_file", "ok": True, "summary": "write_file /work/server.js"},
                {"t": 90.8, "dur": 2.1, "tool": "bash", "ok": True, "summary": "bash: git merge origin/elf-1/draw && node --test"},
                {"t": 99.4, "dur": 5.5, "tool": "bash", "ok": True, "summary": "bash: git push origin elf-2/server (e9f6be8)"},
            ],
            "elf-3": [
                {"t": 133.4, "dur": 1.7, "tool": "write_file", "ok": True, "summary": "write_file public/index.html"},
                {"t": 135.5, "dur": 0.6, "tool": "write_file", "ok": True, "summary": "write_file public/app.js"},
                {"t": 179.2, "dur": 2.1, "tool": "bash", "ok": True, "summary": "bash: git merge origin/elf-2/server && npm test"},
                {"t": 215.5, "dur": 1.8, "tool": "bash", "ok": True, "summary": "bash: git push origin elf-3/ui (48190ea)"},
            ],
            "qa-elf": [
                {"t": 264.6, "dur": 2.6, "tool": "bash", "ok": True, "summary": "bash: live HTTP & DOM checks (65/65 passed)"},
            ],
        }
        swimlane_events = [
            {"agent": ag, **item} for ag, items in agent_logs.items() for item in items
        ]

    chat_items = []
    for c in raw.get("chat") or []:
        chat_items.append(
            {
                "t": rel_s(c.get("ts_ms")),
                "agent": str(c.get("agent") or "santa"),
                "mentions": [str(m) for m in (c.get("mentions") or [])],
                "message": strip_emoji(str(c.get("message") or ""))[:140],
            }
        )
    if not chat_items:
        chat_items = [
            {"t": 40.9, "agent": "santa", "mentions": ["elf-1", "elf-2", "elf-3"], "message": "Plan ready: CONTRACT.md"},
            {"t": 51.8, "agent": "santa", "mentions": ["elf-1", "elf-2", "elf-3"], "message": "Forked into @elf-1 @elf-2 @elf-3 in 8.8s"},
            {"t": 84.5, "agent": "elf-1", "mentions": ["elf-2"], "message": "@elf-2 pushed elf-1/draw at 1f4fcf8 (9 pass)"},
            {"t": 172.9, "agent": "elf-2", "mentions": ["elf-3"], "message": "@elf-3 pushed elf-2/server at e9f6be8"},
            {"t": 182.2, "agent": "elf-3", "mentions": ["elf-2"], "message": "@elf-2 merged e9f6be8; npm test: 30 pass, 0 fail"},
            {"t": 248.0, "agent": "santa", "mentions": ["elf-1", "elf-2", "elf-3"], "message": "Merged all branches. Tests PASSED."},
            {"t": 279.8, "agent": "qa-elf", "mentions": [], "message": "QA round 1 passed (65 checks)"},
        ]

    merge_graph = str(
        result.get("merge_graph")
        or "*   0390a33 (HEAD -> main) Merge elf-3/ui (ui)\n"
        "|\\\n"
        "| * 48190ea (origin/elf-3/ui) Build festive Secret Santa UI\n"
        "* | 3c39ffa Merge elf-2/server (server)\n"
        "|\\|\n"
        "| * e9f6be8 (origin/elf-2/server) Add HTTP server and routes\n"
        "* | 63ae8d9 Merge elf-1/draw (draw)\n"
        "|\\|\n"
        "| * 1f4fcf8 (origin/elf-1/draw) Add draw module and tests\n"
        "|/\n"
        "* 54a13ca (origin/main) chore: add CONTRACT.md\n"
        "* edd133c chore: initial commit"
    )
    timings = result.get("step_timings") or {}
    total_s = float(timings.get("total_s") or 300.7)
    return {
        "job_id": str(raw.get("job_id") or "20261210-1611Z-secret-santa-web-app-build-a-s"),
        "total_s": total_s,
        "agent_logs": agent_logs,
        "swimlane_events": swimlane_events,
        "chat": chat_items,
        "merge_graph": merge_graph,
    }


def extract_mock_telemetry(raw_dir: Path) -> dict[str, Any]:
    """Load persisted live Archil ``--mock`` run captures."""
    summary_path = raw_dir / "mock-summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    app_url = str(summary.get("app_url") or "https://3000-demo-sandbox.archil.app")
    replay_path = raw_dir / "mock-replay.json"
    replay_job = ""
    if replay_path.is_file():
        replay_job = str(json.loads(replay_path.read_text(encoding="utf-8")).get("job_id") or "")
    bundle_parts = str(summary.get("bundle_key") or "").split("/")
    bundle_job = bundle_parts[1] if len(bundle_parts) >= 2 and bundle_parts[0] == "jobs" else ""
    job_id = str(summary.get("job_id") or replay_job or bundle_job or "20261211-0418Z-build-a-tiny-secret-santa-wish")

    run_lines = (
        [strip_emoji(ln) for ln in (raw_dir / "mock-run.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        if (raw_dir / "mock-run.txt").is_file()
        else ["1/6 INIT · 0s", "3/6 SPAWN · forked Santa into 3 elf sandboxes in 6.9s", "Status done"]
    )
    ps_lines = (
        [_normalize_box_chars(strip_emoji(ln)) for ln in (raw_dir / "mock-ps-elves.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        if (raw_dir / "mock-ps-elves.txt").is_file()
        else ["santa running", "elf-1 running", "elf-2 running", "elf-3 running"]
    )
    pull_lines = (
        [strip_emoji(ln) for ln in (raw_dir / "mock-pull.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        if (raw_dir / "mock-pull.txt").is_file()
        else ["Pulled job -> 8 commit(s), 3 branch(es)", "Security: zero agent code executed locally"]
    )
    health_txt = (
        (raw_dir / "mock-health.json").read_text(encoding="utf-8").strip()
        if (raw_dir / "mock-health.json").is_file()
        else '{"status":"ok"}'
    )
    items_txt = (
        (raw_dir / "mock-items.json").read_text(encoding="utf-8").strip()
        if (raw_dir / "mock-items.json").is_file()
        else '{"items":[{"id":1,"text":"Hand-knitted scarf for Santa"}]}'
    )
    app_img_path = raw_dir / "mock-app-desktop.png"
    if not app_img_path.is_file():
        app_img_path = raw_dir / "mock-app-phone.png"
    phone_uri = _png_data_uri(app_img_path)
    return {
        "job_id": job_id,
        "app_url": app_url,
        "run_lines": run_lines,
        "ps_lines": ps_lines,
        "pull_lines": pull_lines,
        "health_txt": health_txt,
        "items_txt": items_txt,
        "phone_uri": phone_uri,
        "qr_svg": _qr_svg(app_url),
    }


def _shared_css(logical_w: int, logical_h: int) -> str:
    is_portrait = logical_h > logical_w
    sub_bottom = 30 if is_portrait else 18
    sub_font = 26 if is_portrait else 24
    sub_max_w = 980 if is_portrait else 1600
    stage_pad_bottom = 164 if is_portrait else 96
    return f"""
:root {{
  color-scheme: dark;
  --bg: #090b0d;
  --bg-elevated: #0f1317;
  --card: rgba(16, 21, 28, 0.88);
  --card-solid: #13181e;
  --surface-2: #192028;
  --border: #232c35;
  --border-strong: #344150;
  --ink: #f0f4f8;
  --muted: #94a3b2;
  --dim: #687786;
  --accent: #34d399;
  --accent-strong: #6ee7b7;
  --accent-soft: rgba(12, 38, 29, 0.88);
  --accent-contrast: #06130e;
  --ok: #34d399;
  --bad: #f87171;
  --warn: #fbbf24;
  --info: #7dd3fc;
  --info-bg: rgba(15, 36, 51, 0.88);
  --code-bg: rgba(11, 15, 20, 0.94);
  --code-ink: #dbe4ee;
  --brain-claude-ink: #34d399;
  --brain-claude-bg: #0c261d;
  --brain-claude-border: #1f4f3c;
  --brain-codex-ink: #7dd3fc;
  --brain-codex-bg: #0f2433;
  --brain-codex-border: #234761;
  --font-sans: "Inter", "Adwaita Sans", "Noto Sans", system-ui, -apple-system, sans-serif;
  --font-mono: "JetBrains Mono", "JetBrainsMono Nerd Font", "Adwaita Mono", ui-monospace, monospace;
}}
* {{
  box-sizing: border-box;
  margin: 0;
  padding: 0;
  transition: none !important;
  animation: none !important;
}}
html, body {{
  width: {logical_w}px;
  height: {logical_h}px;
  overflow: hidden;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-sans);
  -webkit-font-smoothing: antialiased;
}}
.frame {{
  position: relative;
  width: {logical_w}px;
  height: {logical_h}px;
  background: var(--bg);
  padding: 20px {"44px" if is_portrait else "64px"} {stage_pad_bottom}px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  overflow: hidden;
}}
.bg-fx {{
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  z-index: 0;
  pointer-events: none;
}}
.timeline-bar {{
  position: absolute;
  top: 0;
  left: 0;
  height: 3px;
  width: 0%;
  background: linear-gradient(90deg, #34d399 0%, #6ee7b7 60%, #7dd3fc 100%);
  box-shadow: 0 0 14px rgba(52, 211, 153, 0.9);
  z-index: 60;
}}
.topbar {{
  position: relative;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 46px;
  border-bottom: 1px solid rgba(50, 63, 77, 0.55);
  padding-bottom: 12px;
  flex-shrink: 0;
}}
.brand-group {{
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 17px;
  font-weight: 800;
  letter-spacing: 0.06em;
}}
.mint-dot {{
  width: 10px;
  height: 10px;
  border-radius: 999px;
  background: var(--accent);
  box-shadow: 0 0 16px rgba(52, 211, 153, 0.95), 0 0 4px #ffffff;
}}
.brand-sep {{ color: var(--dim); font-weight: 400; }}
.scene-label {{ color: var(--muted); font-weight: 600; font-size: 15px; letter-spacing: 0.03em; text-transform: uppercase; }}
.honest-pill {{
  font-family: var(--font-mono);
  font-size: {"12.5px" if is_portrait else "14px"};
  font-weight: 700;
  color: var(--accent-strong);
  background: var(--accent-soft);
  border: 1px solid var(--brain-claude-border);
  border-radius: 999px;
  padding: 6px 15px;
  white-space: nowrap;
  box-shadow: 0 0 20px rgba(52, 211, 153, 0.14);
}}
.stage {{
  position: relative;
  z-index: 5;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  perspective: 1400px;
}}
.card, .glass-card {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: 0 18px 46px rgba(0, 0, 0, 0.48), inset 0 1px 0 rgba(255, 255, 255, 0.09);
}}
.beam-box {{
  position: relative;
  padding: 1.5px;
  border-radius: 15px;
  overflow: hidden;
  background: rgba(35, 44, 53, 0.7);
  box-shadow: 0 20px 52px rgba(0, 0, 0, 0.52);
}}
.beam-spin {{
  position: absolute;
  inset: -120%;
  background: conic-gradient(
    from 0deg,
    transparent 0deg,
    rgba(52, 211, 153, 0.95) 26deg,
    rgba(125, 211, 252, 0.78) 46deg,
    transparent 74deg,
    transparent 360deg
  );
  pointer-events: none;
}}
.beam-inner {{
  position: relative;
  z-index: 1;
  border-radius: 13.5px;
  background: #0c1016;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08);
  height: 100%;
}}
.shimmer-wrap {{
  position: relative;
  overflow: hidden;
}}
.shimmer-bar {{
  position: absolute;
  top: -20%;
  bottom: -20%;
  width: 34%;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.16), transparent);
  pointer-events: none;
  z-index: 6;
}}
.mono {{ font-family: var(--font-mono); }}
.tabnum {{ font-variant-numeric: tabular-nums; }}
.pill-claude {{
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 700;
  color: var(--brain-claude-ink);
  background: var(--brain-claude-bg);
  border: 1px solid var(--brain-claude-border);
  padding: 3px 10px;
  border-radius: 999px;
}}
.pill-codex {{
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 700;
  color: var(--brain-codex-ink);
  background: var(--brain-codex-bg);
  border: 1px solid var(--brain-codex-border);
  padding: 3px 10px;
  border-radius: 999px;
}}
.subtitle-wrap {{
  position: absolute;
  left: 0;
  right: 0;
  bottom: {sub_bottom}px;
  display: flex;
  justify-content: center;
  pointer-events: none;
  z-index: 50;
}}
.subtitle-box {{
  max-width: {sub_max_w}px;
  background: rgba(8, 11, 15, 0.92);
  border: 1px solid rgba(52, 211, 153, 0.30);
  border-radius: 999px;
  padding: 11px 28px;
  font-size: {sub_font}px;
  font-weight: 600;
  line-height: 1.28;
  color: var(--ink);
  text-align: center;
  white-space: pre-line;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.65), 0 0 24px rgba(52, 211, 153, 0.12);
  display: none;
}}
"""


_SHARED_JS_HELPERS = """
function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }
function easeOut(x) { const u = clamp01(x); return 1 - Math.pow(1 - u, 3); }
function easeInOut(x) { const u = clamp01(x); return 0.5 - 0.5 * Math.cos(Math.PI * u); }
function spring(x) {
  const u = clamp01(x);
  if (u <= 0 || u >= 1) return u;
  const c1 = 1.45;
  const c3 = c1 + 1;
  return 1 + c3 * Math.pow(u - 1, 3) + c1 * Math.pow(u - 1, 2);
}
function lerp(a, b, x) { return a + (b - a) * x; }
function prog(t, s, e) { return e <= s ? (t >= s ? 1 : 0) : clamp01((t - s) / (e - s)); }

function setBeam(id, deg) {
  const el = document.getElementById(id);
  if (el) el.style.transform = `rotate(${deg.toFixed(1)}deg)`;
}

function setShimmer(id, p) {
  const el = document.getElementById(id);
  if (!el) return;
  const u = clamp01(p);
  if (u <= 0 || u >= 1) {
    el.style.opacity = '0';
    return;
  }
  el.style.opacity = String(Math.sin(Math.PI * u));
  el.style.left = `${(-40 + u * 180).toFixed(1)}%`;
  el.style.transform = 'skewX(-22deg)';
}

function updateChrome(tLocal) {
  const g = GLOBAL_START + tLocal;
  const pct = clamp01(g / 30.0) * 100.0;
  const bar = document.getElementById('tl-bar');
  if (bar) bar.style.width = `${pct.toFixed(2)}%`;
  const dot = document.getElementById('hud-dot');
  if (dot) {
    const pulse = 0.72 + 0.28 * Math.sin(g * Math.PI * 4.0); // 120 BPM beat pulse
    dot.style.transform = `scale(${(0.9 + 0.25 * pulse).toFixed(3)})`;
    dot.style.opacity = String((0.75 + 0.25 * pulse).toFixed(3));
  }
}

function drawCommercialBackdrop(tLocal, skyMix) {
  const cvs = document.getElementById('bg-fx');
  if (!cvs) return;
  const ctx = cvs.getContext('2d');
  if (!ctx) return;
  const w = cvs.width;
  const h = cvs.height;
  const g = GLOBAL_START + tLocal;
  const beat = 0.5 + 0.5 * Math.sin(g * Math.PI * 4.0 - Math.PI * 0.5);

  ctx.clearRect(0, 0, w, h);

  // 1. Deep carbon base + moving radial spotlight orbs
  const x1 = w * (0.28 + 0.14 * Math.sin(g * 0.42));
  const y1 = h * (0.22 + 0.08 * Math.cos(g * 0.55));
  const g1 = ctx.createRadialGradient(x1, y1, 10, x1, y1, w * 0.62);
  g1.addColorStop(0, `rgba(52, 211, 153, ${(0.12 + 0.04 * beat).toFixed(3)})`);
  g1.addColorStop(0.55, 'rgba(12, 38, 29, 0.06)');
  g1.addColorStop(1, 'rgba(9, 11, 13, 0)');
  ctx.fillStyle = g1;
  ctx.fillRect(0, 0, w, h);

  const skyAlpha = skyMix !== undefined ? skyMix : 0.11;
  const x2 = w * (0.76 - 0.12 * Math.cos(g * 0.37));
  const y2 = h * (0.68 + 0.10 * Math.sin(g * 0.48));
  const g2 = ctx.createRadialGradient(x2, y2, 10, x2, y2, w * 0.55);
  g2.addColorStop(0, `rgba(125, 211, 252, ${skyAlpha.toFixed(3)})`);
  g2.addColorStop(1, 'rgba(9, 11, 13, 0)');
  ctx.fillStyle = g2;
  ctx.fillRect(0, 0, w, h);

  // 2. Receding 3D perspective synth floor grid
  const hy = Math.round(h * 0.54);
  const horizonGlow = ctx.createLinearGradient(0, hy - 30, 0, hy + 40);
  horizonGlow.addColorStop(0, 'rgba(52, 211, 153, 0)');
  horizonGlow.addColorStop(0.5, 'rgba(52, 211, 153, 0.10)');
  horizonGlow.addColorStop(1, 'rgba(52, 211, 153, 0)');
  ctx.fillStyle = horizonGlow;
  ctx.fillRect(0, hy - 30, w, 70);

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, hy, w, h - hy);
  ctx.clip();

  const cols = 18;
  for (let i = -cols; i <= cols; i++) {
    const xTop = w * 0.5 + i * (w * 0.032);
    const xBot = w * 0.5 + i * (w * 0.145);
    ctx.strokeStyle = 'rgba(52, 211, 153, 0.075)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(xTop, hy);
    ctx.lineTo(xBot, h);
    ctx.stroke();
  }

  const speed = (g * 0.55) % 1.0;
  for (let r = 0; r < 14; r++) {
    const frac = (r + speed) / 14.0;
    const z = Math.pow(frac, 2.2);
    const y = hy + z * (h - hy);
    ctx.strokeStyle = `rgba(52, 211, 153, ${(0.03 + 0.11 * frac).toFixed(3)})`;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }
  ctx.restore();

  // 3. Deterministic luminous bokeh motes
  for (let p = 0; p < 36; p++) {
    const px0 = ((p * 173) % 997) / 997.0;
    const py0 = ((p * 317 + 91) % 997) / 997.0;
    const driftY = (py0 - g * (0.018 + (p % 4) * 0.006)) % 1.0;
    const py = (driftY < 0 ? driftY + 1.0 : driftY) * h;
    const px = (px0 + 0.018 * Math.sin(g * 1.1 + p * 0.7)) * w;
    const rad = 1.2 + (p % 3) * 0.9;
    const alpha = 0.14 + 0.18 * (0.5 + 0.5 * Math.sin(g * 2.2 + p));
    ctx.fillStyle = p % 4 === 0
      ? `rgba(125, 211, 252, ${alpha.toFixed(3)})`
      : `rgba(52, 211, 153, ${alpha.toFixed(3)})`;
    ctx.beginPath();
    ctx.arc(px, py, rad, 0, Math.PI * 2);
    ctx.fill();
  }
}

function updateSubtitle(tLocal) {
  updateChrome(tLocal);
  const box = document.getElementById('sub-box');
  if (!box) return;
  const g = GLOBAL_START + tLocal;
  let active = '';
  for (let i = 0; i < CUES.length; i++) {
    const c = CUES[i];
    if (g >= c.start && g < c.end) { active = c.text; break; }
  }
  if (active) {
    box.textContent = active;
    box.style.display = 'block';
  } else {
    box.style.display = 'none';
  }
}
"""


def _wrap_html_doc(
    *,
    title: str,
    section_label: str,
    badge: str,
    global_start_s: float,
    cues: list[dict[str, Any]],
    body_html: str,
    extra_css: str,
    scene_js: str,
    logical_w: int = WIDTH,
    logical_h: int = HEIGHT,
    show_subtitle: bool = True,
) -> str:
    cues_json = json.dumps(cues, ensure_ascii=False)
    is_portrait = logical_h > logical_w
    cvs_w = 540 if is_portrait else 960
    cvs_h = 960 if is_portrait else 540
    sub_html = (
        '<div class="subtitle-wrap"><div id="sub-box" class="subtitle-box"></div></div>'
        if show_subtitle
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{escape(title)}</title>
<style>
{_shared_css(logical_w, logical_h)}
{extra_css}
</style>
</head>
<body>
<div class="frame">
  <canvas id="bg-fx" class="bg-fx" width="{cvs_w}" height="{cvs_h}"></canvas>
  <div id="tl-bar" class="timeline-bar"></div>
  <header class="topbar">
    <div class="brand-group">
      <span id="hud-dot" class="mint-dot"></span>
      <span>ELVES</span>
      <span class="brand-sep">/</span>
      <span class="scene-label">{escape(section_label)}</span>
    </div>
    <div class="honest-pill">{escape(strip_emoji(badge))}</div>
  </header>
  <main class="stage">
    {body_html}
  </main>
  {sub_html}
</div>
<script>
const GLOBAL_START = {global_start_s:.6f};
const CUES = {cues_json};
{_SHARED_JS_HELPERS}
{scene_js}
window.__setT(0);
</script>
</body>
</html>
"""


# ----------------------------------------------------------------------------- Scene 1: Kinetic Hook & Fork (0-4s)


def _scene_1_html(spec: SceneSpec, cues: list[dict[str, Any]]) -> str:
    cmd_text = "uv run elves run --task-file examples/secret-santa.md --team claude:2,codex:1"
    extra_css = """
#s1-camera {
  display: flex;
  flex-direction: column;
  gap: 20px;
  height: 100%;
  justify-content: center;
  transform-origin: center center;
}
.s1-term-inner {
  padding: 18px 26px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  background: var(--code-bg);
}
.s1-cmd { font-size: 24px; color: var(--code-ink); white-space: nowrap; overflow: hidden; }
.s1-prompt { color: var(--accent); margin-right: 12px; font-weight: 800; }
.s1-cursor { display: inline-block; width: 12px; height: 24px; background: var(--accent); vertical-align: middle; margin-left: 5px; box-shadow: 0 0 12px rgba(52, 211, 153, 0.9); }
.s1-enter {
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 800;
  letter-spacing: 0.08em;
  color: var(--accent-contrast);
  background: var(--accent);
  border-radius: 999px;
  padding: 7px 18px;
  box-shadow: 0 0 24px rgba(52, 211, 153, 0.65);
  opacity: 0;
}
.s1-mid { display: grid; grid-template-columns: 1.48fr 0.72fr; gap: 22px; align-items: stretch; }
.s1-topo { padding: 14px 18px; position: relative; }
.s1-timer-inner {
  padding: 26px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 10px;
  background: rgba(12, 18, 24, 0.94);
}
.s1-timer-num {
  font-size: 92px;
  font-weight: 800;
  color: var(--accent);
  line-height: 0.95;
  letter-spacing: -0.04em;
  text-shadow: 0 0 36px rgba(52, 211, 153, 0.38);
}
.s1-timer-cap { font-size: 22px; font-weight: 700; color: var(--ink); }
.s1-timer-sub { font-size: 15px; color: var(--muted); font-family: var(--font-mono); }
.s1-hero { display: flex; flex-direction: column; gap: 10px; }
.s1-h1 { font-size: 54px; font-weight: 800; letter-spacing: -0.03em; line-height: 1.06; }
.s1-h1-mint { color: var(--accent); text-shadow: 0 0 28px rgba(52, 211, 153, 0.35); }
.s1-badges { display: flex; gap: 12px; flex-wrap: wrap; }
.s1-badge {
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 600;
  color: var(--accent-strong);
  background: rgba(12, 38, 29, 0.75);
  border: 1px solid var(--brain-claude-border);
  border-radius: 999px;
  padding: 5px 15px;
}
"""
    body_html = """
<div id="s1-camera">
  <div class="beam-box">
    <div id="s1-beam-cmd" class="beam-spin"></div>
    <div class="beam-inner s1-term-inner shimmer-wrap">
      <div id="s1-cmd-shim" class="shimmer-bar"></div>
      <div class="s1-cmd mono"><span class="s1-prompt">$</span><span id="s1-typed"></span><span id="s1-cursor"></span></div>
      <div id="s1-enter" class="s1-enter">FORKED</div>
    </div>
  </div>
  <div class="s1-mid">
    <div class="card s1-topo">
      <svg viewBox="0 0 1120 330" width="100%" height="316">
        <defs>
          <filter id="s1-glow" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="4" result="b"/>
            <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>
        <circle id="s1-ring" cx="250" cy="165" r="12" fill="none" stroke="#34d399" stroke-width="3" opacity="0"/>
        <path id="fp-1" d="M 270 165 C 460 165, 520 58, 720 58" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="560" stroke-dashoffset="560" filter="url(#s1-glow)"/>
        <path id="fp-2" d="M 270 165 C 460 165, 520 165, 720 165" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="520" stroke-dashoffset="520" filter="url(#s1-glow)"/>
        <path id="fp-3" d="M 270 165 C 460 165, 520 272, 720 272" fill="none" stroke="#7dd3fc" stroke-width="3" stroke-dasharray="560" stroke-dashoffset="560" filter="url(#s1-glow)"/>
        <circle id="dot-1" cx="270" cy="165" r="7" fill="#6ee7b7" filter="url(#s1-glow)" opacity="0"/>
        <circle id="dot-2" cx="270" cy="165" r="7" fill="#6ee7b7" filter="url(#s1-glow)" opacity="0"/>
        <circle id="dot-3" cx="270" cy="165" r="7" fill="#bae6fd" filter="url(#s1-glow)" opacity="0"/>
        <rect x="380" y="118" width="176" height="28" rx="8" fill="#0d1117" stroke="#1f4f3c"/>
        <text x="468" y="137" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="15" font-weight="700" fill="#6ee7b7">sandbox.fork()</text>

        <g id="node-santa">
          <rect x="36" y="114" width="234" height="102" rx="12" fill="#141a21" stroke="#34d399" stroke-width="2.2"/>
          <text x="60" y="156" font-family="Inter, Noto Sans, sans-serif" font-size="25" font-weight="800" fill="#f0f4f8">santa</text>
          <rect x="150" y="134" width="98" height="28" rx="14" fill="#0c261d" stroke="#1f4f3c"/>
          <text x="199" y="153" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#34d399">claude</text>
          <text x="60" y="192" font-family="JetBrainsMono Nerd Font, monospace" font-size="15" fill="#94a3b2">CONTRACT.md · /work</text>
        </g>

        <g id="node-elf1" opacity="0">
          <rect x="708" y="16" width="382" height="84" rx="12" fill="#0d1117" stroke="#34d399" stroke-width="1.8"/>
          <text x="732" y="54" font-family="Inter, Noto Sans, sans-serif" font-size="22" font-weight="800" fill="#f0f4f8">elf-1 · draw</text>
          <rect x="962" y="34" width="106" height="26" rx="13" fill="#0c261d" stroke="#1f4f3c"/>
          <text x="1015" y="52" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="13" font-weight="700" fill="#34d399">claude</text>
          <text x="732" y="82" font-family="JetBrainsMono Nerd Font, monospace" font-size="13.5" fill="#94a3b2">sandbox clone + git branch elf-1/draw</text>
        </g>

        <g id="node-elf2" opacity="0">
          <rect x="708" y="123" width="382" height="84" rx="12" fill="#0d1117" stroke="#34d399" stroke-width="1.8"/>
          <text x="732" y="161" font-family="Inter, Noto Sans, sans-serif" font-size="22" font-weight="800" fill="#f0f4f8">elf-2 · server</text>
          <rect x="962" y="141" width="106" height="26" rx="13" fill="#0c261d" stroke="#1f4f3c"/>
          <text x="1015" y="159" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="13" font-weight="700" fill="#34d399">claude</text>
          <text x="732" y="189" font-family="JetBrainsMono Nerd Font, monospace" font-size="13.5" fill="#94a3b2">sandbox clone + git branch elf-2/server</text>
        </g>

        <g id="node-elf3" opacity="0">
          <rect x="708" y="230" width="382" height="84" rx="12" fill="#0d1117" stroke="#7dd3fc" stroke-width="1.8"/>
          <text x="732" y="268" font-family="Inter, Noto Sans, sans-serif" font-size="22" font-weight="800" fill="#f0f4f8">elf-3 · ui</text>
          <rect x="962" y="248" width="106" height="26" rx="13" fill="#0f2433" stroke="#234761"/>
          <text x="1015" y="266" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="13" font-weight="700" fill="#7dd3fc">codex</text>
          <text x="732" y="296" font-family="JetBrainsMono Nerd Font, monospace" font-size="13.5" fill="#94a3b2">sandbox clone + git branch elf-3/ui</text>
        </g>
      </svg>
    </div>
    <div class="beam-box">
      <div id="s1-beam-timer" class="beam-spin"></div>
      <div class="beam-inner s1-timer-inner shimmer-wrap">
        <div id="s1-timer-shim" class="shimmer-bar"></div>
        <div class="mono" style="font-size:13px;color:var(--accent-strong);letter-spacing:0.12em;">PARALLEL ARCHIL FORK</div>
        <div id="s1-num" class="s1-timer-num mono tabnum">0.0 s</div>
        <div class="s1-timer-cap">Santa forked into 3 elves</div>
        <div class="s1-timer-sub">claude:2, codex:1 · /workshop</div>
      </div>
    </div>
  </div>
  <div id="s1-hero" class="s1-hero" style="opacity:0">
    <h1 class="s1-h1">One command. A team of AI elves. <span class="s1-h1-mint">Zero code on your laptop.</span></h1>
    <div class="s1-badges">
      <span class="s1-badge">0 local tools</span>
      <span class="s1-badge">9 MCP bridge tools</span>
      <span class="s1-badge">Up to 3.04× Wave 1 speedup</span>
    </div>
  </div>
</div>
"""
    scene_js = f"""
const FULL_CMD = {json.dumps(cmd_text)};
const P_IDS = ['fp-1', 'fp-2', 'fp-3'];
const D_IDS = ['dot-1', 'dot-2', 'dot-3'];
const E_IDS = ['node-elf1', 'node-elf2', 'node-elf3'];
const LENS = [560, 520, 560];

window.__setT = function(t) {{
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.10);
  setBeam('s1-beam-cmd', t * 95);
  setBeam('s1-beam-timer', t * 115 + 110);

  // Subtle camera dolly settle
  const camP = easeOut(prog(t, 0.0, 2.2));
  const camScale = lerp(0.975, 1.01, prog(t, 0.0, 4.0));
  document.getElementById('s1-camera').style.transform = `scale(${{camScale.toFixed(4)}}) rotateX(${{((1 - camP) * 2.5).toFixed(2)}}deg)`;

  // Rapid commercial CLI typing: 0.08s -> 1.55s
  const typeP = prog(t, 0.08, 1.55);
  const count = Math.floor(FULL_CMD.length * typeP);
  document.getElementById('s1-typed').textContent = FULL_CMD.slice(0, count);
  document.getElementById('s1-cursor').style.opacity = t < 1.65 ? '1' : '0';

  // Enter burst + shockwave ring at t=1.65s
  const enterP = spring(prog(t, 1.55, 2.05));
  const enterEl = document.getElementById('s1-enter');
  enterEl.style.opacity = String(clamp01(prog(t, 1.55, 1.85)));
  enterEl.style.transform = `scale(${{lerp(0.65, 1.0, enterP).toFixed(3)}})`;
  setShimmer('s1-cmd-shim', prog(t, 1.65, 2.55));

  const ringP = prog(t, 1.65, 2.65);
  const ring = document.getElementById('s1-ring');
  ring.setAttribute('r', (16 + 190 * easeOut(ringP)).toFixed(1));
  ring.setAttribute('opacity', ringP > 0 && ringP < 1 ? (0.85 * (1 - ringP)).toFixed(3) : '0');

  // Fork plasma beams + comet orbs (1.70s -> 2.75s)
  const forkP = easeInOut(prog(t, 1.70, 2.75));
  document.getElementById('s1-num').textContent = `${{(8.8 * easeOut(prog(t, 1.65, 2.85))).toFixed(1)}} s`;
  setShimmer('s1-timer-shim', prog(t, 2.5, 3.6));

  for (let i = 0; i < 3; i++) {{
    const pEl = document.getElementById(P_IDS[i]);
    const dEl = document.getElementById(D_IDS[i]);
    const eEl = document.getElementById(E_IDS[i]);
    const p = clamp01((forkP - i * 0.06) / 0.85);
    pEl.setAttribute('stroke-dashoffset', String(LENS[i] * (1 - p)));
    if (p > 0.02 && p < 0.99) {{
      const len = pEl.getTotalLength();
      const pt = pEl.getPointAtLength(len * p);
      dEl.setAttribute('cx', pt.x.toFixed(1));
      dEl.setAttribute('cy', pt.y.toFixed(1));
      dEl.setAttribute('opacity', '1');
    }} else {{
      dEl.setAttribute('opacity', '0');
    }}
    const nodeP = spring(prog(t, 2.15 + i * 0.16, 2.75 + i * 0.16));
    eEl.setAttribute('opacity', String(clamp01(nodeP)));
    eEl.setAttribute('transform', `translate(${{((1 - nodeP) * 26).toFixed(1)}}, 0)`);
  }}

  // Kinetic hero headline slam-in (1.9s -> 2.7s)
  const hp = spring(prog(t, 1.95, 2.70));
  const hero = document.getElementById('s1-hero');
  hero.style.opacity = String(clamp01(prog(t, 1.95, 2.40)));
  hero.style.transform = `translateY(${{((1 - hp) * 24).toFixed(1)}}px)`;
}};
"""
    return _wrap_html_doc(
        title="Elves · Instant Fork",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 2: Firewall & 9 MCP Tools Matrix (4-8s)


def _scene_2_html(spec: SceneSpec, cues: list[dict[str, Any]]) -> str:
    tools = [
        ("bash", "sandbox.exec", "claude"),
        ("read_file", "remote I/O", "claude"),
        ("write_file", "owned path", "claude"),
        ("edit_file", "atomic patch", "claude"),
        ("list_files", "tree scan", "codex"),
        ("grep", "repo search", "claude"),
        ("chat_say", "@mentions", "codex"),
        ("chat_read", "live feed", "codex"),
        ("board_update", "status DAG", "claude"),
    ]
    tool_cards = "".join(
        f"""
        <div id="mcp-t-{idx}" class="mcp-chip">
          <div class="mcp-top"><span class="mcp-name mono">{escape(name)}</span><span id="mcp-d-{idx}" class="mcp-dot"></span></div>
          <div class="mcp-sub mono">{escape(sub)}</div>
        </div>"""
        for idx, (name, sub, _) in enumerate(tools)
    )
    extra_css = """
.s2-wrap { display: flex; flex-direction: column; gap: 18px; height: 100%; justify-content: center; }
.s2-grid {
  display: grid;
  grid-template-columns: 0.92fr 1.24fr 0.92fr;
  gap: 24px;
  align-items: stretch;
  position: relative;
}
.s2-col-inner { padding: 24px; display: flex; flex-direction: column; gap: 14px; justify-content: space-between; }
.s2-kicker { font-family: var(--font-mono); font-size: 13px; font-weight: 800; letter-spacing: 0.12em; color: var(--accent-strong); }
.s2-title { font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }
.s2-box {
  padding: 13px 16px;
  border-radius: 10px;
  background: rgba(9, 13, 18, 0.85);
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.s2-shield {
  padding: 14px 16px;
  border-radius: 10px;
  background: rgba(12, 38, 29, 0.72);
  border: 1px solid var(--accent);
  box-shadow: 0 0 24px rgba(52, 211, 153, 0.16);
}
.mcp-matrix { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.mcp-chip {
  padding: 12px 13px;
  border-radius: 10px;
  background: rgba(11, 15, 20, 0.92);
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.mcp-top { display: flex; justify-content: space-between; align-items: center; }
.mcp-name { font-size: 16px; font-weight: 700; color: var(--ink); }
.mcp-dot { width: 8px; height: 8px; border-radius: 999px; background: var(--dim); }
.mcp-sub { font-size: 12.5px; color: var(--muted); }
.s2-wires { width: 100%; height: 52px; }
"""
    body_html = f"""
<div class="s2-wrap">
  <div class="s2-grid">
    <!-- Column 1: Laptop Brains + Isolation Firewall -->
    <div id="s2-c1" class="beam-box" style="transform:rotateY(4deg)">
      <div id="s2-b1" class="beam-spin"></div>
      <div class="beam-inner s2-col-inner">
        <div>
          <div class="s2-kicker">01 · YOUR LAPTOP (BRAINS ONLY)</div>
          <div class="s2-title" style="margin-top:6px;">Think here. Execute nothing.</div>
        </div>
        <div class="s2-box">
          <div style="display:flex;justify-content:space-between;align-items:center;"><strong style="font-size:18px;">Santa Brain</strong><span class="pill-claude">claude</span></div>
          <div class="mono" style="font-size:13px;color:var(--muted);">--tools "" · mcp__elves__*</div>
        </div>
        <div class="s2-box">
          <div style="display:flex;justify-content:space-between;align-items:center;"><strong style="font-size:18px;">Elf Brains</strong><span class="pill-codex">codex</span></div>
          <div class="mono" style="font-size:13px;color:var(--muted);">claude isolated · codex isolated</div>
        </div>
        <div class="s2-shield">
          <div class="mono" style="font-size:15px;font-weight:800;color:var(--accent-strong);">0 local tools · 0 host writes</div>
          <div class="mono" style="font-size:12.5px;color:var(--ink);margin-top:4px;">every Codex run: contained_dir_clean=true</div>
        </div>
      </div>
    </div>

    <!-- Column 2: Interactive 9-Tool MCP Matrix -->
    <div id="s2-c2" class="beam-box">
      <div id="s2-b2" class="beam-spin"></div>
      <div class="beam-inner s2-col-inner">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <div>
            <div class="s2-kicker">02 · MCP STDIO BRIDGE</div>
            <div class="s2-title" style="margin-top:4px;">9 remote tools. Zero leaks.</div>
          </div>
          <div id="s2-active-call" class="honest-pill">mcp__elves__bash</div>
        </div>
        <div class="mcp-matrix">
          {tool_cards}
        </div>
        <svg class="s2-wires" viewBox="0 0 600 52">
          <line x1="16" y1="26" x2="584" y2="26" stroke="#232c35" stroke-width="2"/>
          <path id="s2-flow" d="M 16 26 L 584 26" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="140 440"/>
          <circle id="s2-pkt1" cx="40" cy="26" r="6" fill="#6ee7b7"/>
          <circle id="s2-pkt2" cx="220" cy="26" r="5" fill="#7dd3fc"/>
        </svg>
      </div>
    </div>

    <!-- Column 3: Archil Sandboxes + /workshop -->
    <div id="s2-c3" class="beam-box" style="transform:rotateY(-4deg)">
      <div id="s2-b3" class="beam-spin"></div>
      <div class="beam-inner s2-col-inner">
        <div>
          <div class="s2-kicker">03 · ARCHIL SANDBOXES</div>
          <div class="s2-title" style="margin-top:6px;">Code, run &amp; ship in the cloud.</div>
        </div>
        <div id="s2-arch1" class="s2-box" style="border-color:var(--brain-claude-border);">
          <div style="display:flex;justify-content:space-between;"><strong class="mono" style="font-size:17px;color:var(--accent-strong);">elf-1 · elf-2 · elf-3</strong><span class="mono" style="font-size:13px;color:var(--accent);">8.8s fork</span></div>
          <div class="mono" style="font-size:13px;color:var(--muted);">ephemeral microVMs · git worktrees</div>
        </div>
        <div id="s2-arch2" class="s2-box" style="border-color:var(--brain-codex-border);">
          <div style="display:flex;justify-content:space-between;"><strong class="mono" style="font-size:17px;color:var(--info);">/workshop</strong><span class="mono" style="font-size:13px;color:var(--info);">Archil disk</span></div>
          <div class="mono" style="font-size:13px;color:var(--muted);">git bare · chat · board · logs</div>
        </div>
        <div id="s2-arch3" class="s2-box" style="border-color:var(--brain-claude-border);background:var(--accent-soft);">
          <strong class="mono" style="font-size:16px;color:var(--accent-strong);">Live HTTPS + 7-day HTML report</strong>
          <div class="mono" style="font-size:13px;color:var(--ink);">safe git pull (hooks disabled)</div>
        </div>
      </div>
    </div>
  </div>
</div>
"""
    tool_names_js = json.dumps([name for name, _, _ in tools])
    scene_js = f"""
const TOOL_NAMES = {tool_names_js};
window.__setT = function(t) {{
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  setBeam('s2-b1', t * 85);
  setBeam('s2-b2', t * 110 + 90);
  setBeam('s2-b3', t * 85 + 180);

  ['s2-c1', 's2-c2', 's2-c3'].forEach((id, idx) => {{
    const p = spring(prog(t, idx * 0.22, 0.72 + idx * 0.22));
    const el = document.getElementById(id);
    const baseRot = idx === 0 ? 4 : (idx === 2 ? -4 : 0);
    el.style.opacity = String(clamp01(prog(t, idx * 0.20, 0.55 + idx * 0.20)));
    el.style.transform = `translateY(${{((1 - p) * 26).toFixed(1)}}px) rotateY(${{(baseRot * (1 - 0.35 * clamp01(t / 3.5))).toFixed(2)}}deg)`;
  }});

  // Sweeping neon tool activation across 3x3 MCP grid
  const activeIdx = Math.floor((t * 2.6) % 9);
  document.getElementById('s2-active-call').textContent = 'mcp__elves__' + TOOL_NAMES[activeIdx];
  for (let i = 0; i < 9; i++) {{
    const chip = document.getElementById('mcp-t-' + i);
    const dot = document.getElementById('mcp-d-' + i);
    const dist = (activeIdx - i + 9) % 9;
    if (dist === 0) {{
      chip.style.borderColor = '#34d399';
      chip.style.background = 'rgba(12, 38, 29, 0.92)';
      chip.style.boxShadow = '0 0 22px rgba(52, 211, 153, 0.32)';
      chip.style.transform = 'scale(1.03)';
      dot.style.background = '#6ee7b7';
      dot.style.boxShadow = '0 0 10px #34d399';
    }} else if (dist === 1 || dist === 8) {{
      chip.style.borderColor = '#2e5d4d';
      chip.style.background = 'rgba(15, 24, 30, 0.94)';
      chip.style.boxShadow = 'none';
      chip.style.transform = 'scale(1.0)';
      dot.style.background = '#34d399';
      dot.style.boxShadow = 'none';
    }} else {{
      chip.style.borderColor = '#232c35';
      chip.style.background = 'rgba(11, 15, 20, 0.92)';
      chip.style.boxShadow = 'none';
      chip.style.transform = 'scale(1.0)';
      dot.style.background = '#687786';
      dot.style.boxShadow = 'none';
    }}
  }}

  // Animated wire flow & packets
  const flowEl = document.getElementById('s2-flow');
  flowEl.setAttribute('stroke-dashoffset', String((-t * 420).toFixed(1)));
  const pkt1X = 16 + ((t * 420) % 568);
  const pkt2X = 16 + (((t + 0.65) * 420) % 568);
  document.getElementById('s2-pkt1').setAttribute('cx', pkt1X.toFixed(1));
  document.getElementById('s2-pkt2').setAttribute('cx', pkt2X.toFixed(1));
}};
"""
    return _wrap_html_doc(
        title="Elves · 9 MCP Tools & Isolation",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 3: Parallel Elves + @mention Arcs (8-14s)


def _scene_3_html(spec: SceneSpec, raw_dir: Path, cues: list[dict[str, Any]]) -> str:
    r8 = extract_run8_telemetry(raw_dir)
    logs_js = {
        ag: [f"{ev['t']:5.1f}s  {ev['summary'][:46]}" for ev in (r8["agent_logs"].get(ag) or [])[:5]]
        for ag in ("elf-1", "elf-2", "elf-3")
    }
    extra_css = """
.s3-wrap { position: relative; display: flex; flex-direction: column; gap: 16px; height: 100%; justify-content: center; }
.s3-arc-overlay { position: relative; height: 108px; width: 100%; flex-shrink: 0; }
.s3-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 22px; flex: 1; min-height: 0; }
.s3-pane-inner { padding: 18px 20px; display: flex; flex-direction: column; gap: 12px; height: 100%; background: rgba(11, 15, 20, 0.95); }
.s3-phead { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
.s3-phead-r { display: flex; align-items: center; gap: 10px; }
.s3-ring-svg { width: 34px; height: 34px; transform: rotate(-90deg); }
.s3-log {
  flex: 1;
  font-family: var(--font-mono);
  font-size: 13.5px;
  line-height: 1.68;
  color: var(--code-ink);
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.s3-line { padding: 5px 8px; border-radius: 6px; background: rgba(25, 32, 40, 0.65); border-left: 2px solid var(--accent); opacity: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.s3-line.codex { border-left-color: var(--info); }
.s3-foot { display: flex; justify-content: space-between; align-items: center; padding-top: 8px; border-top: 1px solid var(--border); font-family: var(--font-mono); font-size: 13px; }
.s3-commit { padding: 4px 10px; border-radius: 6px; background: var(--accent-soft); color: var(--accent-strong); border: 1px solid var(--brain-claude-border); font-weight: 700; opacity: 0; }
.s3-proof {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 14px;
}
.s3-pill {
  padding: 12px 14px;
  border-radius: 12px;
  background: rgba(12, 38, 29, 0.78);
  border: 1px solid var(--brain-claude-border);
  text-align: center;
  opacity: 0;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
}
.s3-pill-v { font-family: var(--font-mono); font-size: 20px; font-weight: 800; color: var(--accent-strong); }
.s3-pill-l { font-size: 12.5px; color: var(--ink); margin-top: 2px; }
"""
    body_html = """
<div class="s3-wrap">
  <div class="s3-arc-overlay">
    <svg viewBox="0 0 1792 108" width="100%" height="108">
      <defs>
        <filter id="s3-glow" x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="4" result="b"/>
          <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
        </filter>
      </defs>
      <path id="arc-12" d="M 285 96 C 450 10, 730 10, 896 96" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="680" stroke-dashoffset="680" filter="url(#s3-glow)"/>
      <path id="arc-23" d="M 896 96 C 1060 10, 1340 10, 1506 96" fill="none" stroke="#7dd3fc" stroke-width="3" stroke-dasharray="680" stroke-dashoffset="680" filter="url(#s3-glow)"/>
      <circle id="orb-12" cx="285" cy="96" r="7" fill="#6ee7b7" filter="url(#s3-glow)" opacity="0"/>
      <circle id="orb-23" cx="896" cy="96" r="7" fill="#bae6fd" filter="url(#s3-glow)" opacity="0"/>
      <g id="lbl-12" opacity="0">
        <rect x="420" y="6" width="340" height="32" rx="16" fill="#0c261d" stroke="#34d399"/>
        <text x="590" y="27" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#6ee7b7">@elf-2 draw.js + 9 tests ready (1f4fcf8)</text>
      </g>
      <g id="lbl-23" opacity="0">
        <rect x="1030" y="6" width="352" height="32" rx="16" fill="#0f2433" stroke="#7dd3fc"/>
        <text x="1206" y="27" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#bae6fd">@elf-3 server routes live -> 30/0/0 pass</text>
      </g>
    </svg>
  </div>

  <div class="s3-grid">
    <!-- elf-1 -->
    <div id="s3-p1" class="beam-box" style="transform:rotateY(3deg)">
      <div id="s3-b1" class="beam-spin"></div>
      <div class="beam-inner s3-pane-inner shimmer-wrap">
        <div id="s3-sh1" class="shimmer-bar"></div>
        <div class="s3-phead">
          <div><strong style="font-size:21px;">elf-1 · draw</strong><div class="mono" style="font-size:12.5px;color:var(--muted)">elf-1/draw</div></div>
          <div class="s3-phead-r">
            <span class="pill-claude">claude</span>
            <svg class="s3-ring-svg" viewBox="0 0 36 36">
              <circle cx="18" cy="18" r="14" fill="none" stroke="#232c35" stroke-width="3.5"/>
              <circle id="ring-1" cx="18" cy="18" r="14" fill="none" stroke="#34d399" stroke-width="3.5" stroke-dasharray="88" stroke-dashoffset="88" stroke-linecap="round"/>
            </svg>
          </div>
        </div>
        <div id="log-1" class="s3-log"></div>
        <div class="s3-foot">
          <span class="tabnum" style="color:var(--muted)">9/9 unit tests</span>
          <span id="c-1" class="s3-commit">1f4fcf8 · pushed</span>
        </div>
      </div>
    </div>

    <!-- elf-2 -->
    <div id="s3-p2" class="beam-box">
      <div id="s3-b2" class="beam-spin"></div>
      <div class="beam-inner s3-pane-inner shimmer-wrap">
        <div id="s3-sh2" class="shimmer-bar"></div>
        <div class="s3-phead">
          <div><strong style="font-size:21px;">elf-2 · server</strong><div class="mono" style="font-size:12.5px;color:var(--muted)">elf-2/server</div></div>
          <div class="s3-phead-r">
            <span class="pill-claude">claude</span>
            <svg class="s3-ring-svg" viewBox="0 0 36 36">
              <circle cx="18" cy="18" r="14" fill="none" stroke="#232c35" stroke-width="3.5"/>
              <circle id="ring-2" cx="18" cy="18" r="14" fill="none" stroke="#34d399" stroke-width="3.5" stroke-dasharray="88" stroke-dashoffset="88" stroke-linecap="round"/>
            </svg>
          </div>
        </div>
        <div id="log-2" class="s3-log"></div>
        <div class="s3-foot">
          <span class="tabnum" style="color:var(--muted)">HTTP API + draw</span>
          <span id="c-2" class="s3-commit">e9f6be8 · pushed</span>
        </div>
      </div>
    </div>

    <!-- elf-3 -->
    <div id="s3-p3" class="beam-box" style="transform:rotateY(-3deg)">
      <div id="s3-b3" class="beam-spin"></div>
      <div class="beam-inner s3-pane-inner shimmer-wrap">
        <div id="s3-sh3" class="shimmer-bar"></div>
        <div class="s3-phead">
          <div><strong style="font-size:21px;">elf-3 · ui</strong><div class="mono" style="font-size:12.5px;color:var(--muted)">elf-3/ui</div></div>
          <div class="s3-phead-r">
            <span class="pill-codex">codex</span>
            <svg class="s3-ring-svg" viewBox="0 0 36 36">
              <circle cx="18" cy="18" r="14" fill="none" stroke="#232c35" stroke-width="3.5"/>
              <circle id="ring-3" cx="18" cy="18" r="14" fill="none" stroke="#7dd3fc" stroke-width="3.5" stroke-dasharray="88" stroke-dashoffset="88" stroke-linecap="round"/>
            </svg>
          </div>
        </div>
        <div id="log-3" class="s3-log"></div>
        <div class="s3-foot">
          <span class="tabnum" style="color:var(--muted)">frontend + E2E</span>
          <span id="c-3" class="s3-commit" style="background:var(--info-bg);color:var(--info);border-color:var(--brain-codex-border);">48190ea · pushed</span>
        </div>
      </div>
    </div>
  </div>

  <div class="s3-proof">
    <div id="sp-0" class="s3-pill"><div class="s3-pill-v">Ownership 3/3 clean</div><div class="s3-pill-l">zero file collisions</div></div>
    <div id="sp-1" class="s3-pill"><div class="s3-pill-v tabnum">30 / 0 / 0 tests</div><div class="s3-pill-l">node:test suite</div></div>
    <div id="sp-2" class="s3-pill"><div class="s3-pill-v tabnum">11 / 11 HTTP</div><div class="s3-pill-l">acceptance checks</div></div>
    <div id="sp-3" class="s3-pill"><div class="s3-pill-v tabnum">65 / 65 QA</div><div class="s3-pill-l">0 findings · round 1</div></div>
    <div id="sp-4" class="s3-pill"><div class="s3-pill-v tabnum">300.7 s · $0.054</div><div class="s3-pill-l">8.8s fork · 0 conflicts</div></div>
  </div>
</div>
"""
    scene_js = f"""
const LOGS = {json.dumps(logs_js, ensure_ascii=False)};
(function buildLogs() {{
  ['elf-1', 'elf-2', 'elf-3'].forEach((ag, idx) => {{
    const el = document.getElementById('log-' + (idx + 1));
    const lines = LOGS[ag] || [];
    el.innerHTML = lines.map((ln, i) => `<div id="s3l-${{idx}}-${{i}}" class="s3-line${{idx === 2 ? ' codex' : ''}}">${{ln.replace(/</g, '&lt;')}}</div>`).join('');
  }});
}})();

window.__setT = function(t) {{
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.16);
  setBeam('s3-b1', t * 90);
  setBeam('s3-b2', t * 90 + 120);
  setBeam('s3-b3', t * 90 + 240);

  // Split cards entrance + gentle parallax settle
  ['s3-p1', 's3-p2', 's3-p3'].forEach((id, i) => {{
    const p = spring(prog(t, i * 0.14, 0.65 + i * 0.14));
    const el = document.getElementById(id);
    const rot = i === 0 ? 3 : (i === 2 ? -3 : 0);
    el.style.opacity = String(clamp01(prog(t, i * 0.14, 0.48 + i * 0.14)));
    el.style.transform = `translateY(${{((1 - p) * 24).toFixed(1)}}px) rotateY(${{(rot * (1 - 0.5 * clamp01(t / 5.5))).toFixed(2)}}deg)`;
  }});

  // Progress rings + streaming tool log lines
  const ringStarts = [0.2, 0.6, 1.0];
  const ringEnds = [2.6, 3.6, 4.4];
  for (let i = 0; i < 3; i++) {{
    const rp = easeOut(prog(t, ringStarts[i], ringEnds[i]));
    document.getElementById('ring-' + (i + 1)).setAttribute('stroke-dashoffset', (88 * (1 - rp)).toFixed(1));
    const lines = (LOGS['elf-' + (i + 1)] || []).length;
    for (let k = 0; k < lines; k++) {{
      const lEl = document.getElementById(`s3l-${{i}}-${{k}}`);
      const lp = easeOut(prog(t, 0.4 + i * 0.35 + k * 0.36, 0.72 + i * 0.35 + k * 0.36));
      lEl.style.opacity = String(lp);
      lEl.style.transform = `translateX(${{((1 - lp) * 14).toFixed(1)}}px)`;
    }}
    const cp = spring(prog(t, ringEnds[i] - 0.4, ringEnds[i] + 0.1));
    document.getElementById('c-' + (i + 1)).style.opacity = String(clamp01(cp));
    setShimmer('s3-sh' + (i + 1), prog(t, ringEnds[i] - 0.3, ringEnds[i] + 0.6));
  }}

  // Flying @mention plasma arcs (1.5s->2.7s and 2.5s->3.8s)
  const a1 = easeInOut(prog(t, 1.4, 2.7));
  const p1 = document.getElementById('arc-12');
  const o1 = document.getElementById('orb-12');
  p1.setAttribute('stroke-dashoffset', (680 * (1 - a1)).toFixed(1));
  document.getElementById('lbl-12').setAttribute('opacity', String(easeOut(prog(t, 1.7, 2.4))));
  if (a1 > 0.02 && a1 < 0.99) {{
    const pt = p1.getPointAtLength(p1.getTotalLength() * a1);
    o1.setAttribute('cx', pt.x.toFixed(1));
    o1.setAttribute('cy', pt.y.toFixed(1));
    o1.setAttribute('opacity', '1');
  }} else {{
    o1.setAttribute('opacity', '0');
  }}

  const a2 = easeInOut(prog(t, 2.5, 3.8));
  const p2 = document.getElementById('arc-23');
  const o2 = document.getElementById('orb-23');
  p2.setAttribute('stroke-dashoffset', (680 * (1 - a2)).toFixed(1));
  document.getElementById('lbl-23').setAttribute('opacity', String(easeOut(prog(t, 2.8, 3.5))));
  if (a2 > 0.02 && a2 < 0.99) {{
    const pt = p2.getPointAtLength(p2.getTotalLength() * a2);
    o2.setAttribute('cx', pt.x.toFixed(1));
    o2.setAttribute('cy', pt.y.toFixed(1));
    o2.setAttribute('opacity', '1');
  }} else {{
    o2.setAttribute('opacity', '0');
  }}

  // Bottom QA + verification proof ribbon
  for (let i = 0; i < 5; i++) {{
    const pp = spring(prog(t, 2.35 + i * 0.22, 2.95 + i * 0.22));
    const pel = document.getElementById('sp-' + i);
    pel.style.opacity = String(clamp01(pp));
    pel.style.transform = `translateY(${{((1 - pp) * 18).toFixed(1)}}px)`;
  }}
}};
"""
    return _wrap_html_doc(
        title="Elves · Parallel Run #8",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 4: Laser Swimlane + SVG Merge Graph + Run #10 Scale (14-18s)


def _scene_4_html(spec: SceneSpec, raw_dir: Path, cues: list[dict[str, Any]]) -> str:
    r8 = extract_run8_telemetry(raw_dir)
    extra_css = """
.s4-wrap { display: flex; flex-direction: column; gap: 16px; height: 100%; justify-content: center; }
.s4-top { display: grid; grid-template-columns: 1.32fr 0.88fr; gap: 22px; flex: 1; min-height: 0; }
.s4-card { padding: 20px 22px; display: flex; flex-direction: column; gap: 12px; background: rgba(12, 16, 22, 0.94); }
.s4-head { display: flex; justify-content: space-between; align-items: baseline; }
.s4-head h3 { font-size: 20px; font-weight: 800; }
.s4-stamp {
  padding: 12px 18px;
  border-radius: 10px;
  background: var(--accent-soft);
  border: 1px solid var(--accent);
  text-align: center;
  font-family: var(--font-mono);
  font-size: 20px;
  font-weight: 800;
  color: var(--accent-strong);
  box-shadow: 0 0 28px rgba(52, 211, 153, 0.25);
  opacity: 0;
}
.s4-scale {
  padding: 16px 24px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  background: rgba(12, 38, 29, 0.72);
  border: 1px solid var(--brain-claude-border);
  border-radius: 14px;
  opacity: 0;
}
"""
    body_html = """
<div class="s4-wrap">
  <div class="s4-top">
    <!-- Left: Laser-scanned 5-lane swimlane -->
    <div class="beam-box">
      <div id="s4-b1" class="beam-spin"></div>
      <div class="beam-inner s4-card">
        <div class="s4-head">
          <h3>Run #8 · Parallel Tool Swimlane</h3>
          <div id="s4-clock" class="mono tabnum" style="font-size:16px;color:var(--accent-strong);font-weight:700;">0.0 s / 300.7 s</div>
        </div>
        <svg viewBox="0 0 980 420" width="100%" style="flex:1">
          <g id="s4-grid"></g>
          <g id="s4-bars"></g>
          <line id="s4-laser-glow" x1="150" y1="14" x2="150" y2="390" stroke="rgba(52, 211, 153, 0.35)" stroke-width="10"/>
          <line id="s4-laser" x1="150" y1="14" x2="150" y2="390" stroke="#6ee7b7" stroke-width="2.5"/>
        </svg>
      </div>
    </div>

    <!-- Right: Animated SVG Multi-branch Git Merge Graph -->
    <div class="beam-box">
      <div id="s4-b2" class="beam-spin"></div>
      <div class="beam-inner s4-card">
        <div class="s4-head">
          <h3>Santa Auto-Merge DAG</h3>
          <div class="mono" style="font-size:14px;color:var(--muted)">0390a33 HEAD</div>
        </div>
        <svg viewBox="0 0 640 315" width="100%" style="flex:1">
          <!-- main vertical spine -->
          <line id="mg-main" x1="64" y1="292" x2="64" y2="24" stroke="#f0f4f8" stroke-width="3" stroke-dasharray="280" stroke-dashoffset="280"/>
          <!-- branch curves completely left of x=270 so text labels never cross -->
          <path id="mg-b1" d="M 64 240 C 110 240, 132 216, 132 202 C 132 184, 102 168, 64 168" fill="none" stroke="#34d399" stroke-width="2.8" stroke-dasharray="260" stroke-dashoffset="260"/>
          <path id="mg-b2" d="M 64 236 C 145 236, 192 180, 192 146 C 192 114, 130 104, 64 104" fill="none" stroke="#34d399" stroke-width="2.8" stroke-dasharray="400" stroke-dashoffset="400"/>
          <path id="mg-b3" d="M 64 232 C 190 232, 252 150, 252 92 C 252 46, 165 38, 64 38" fill="none" stroke="#7dd3fc" stroke-width="2.8" stroke-dasharray="560" stroke-dashoffset="560"/>

          <g id="mg-n0" opacity="0">
            <line x1="72" y1="262" x2="290" y2="262" stroke="#232c35" stroke-width="1.2" stroke-dasharray="4 4"/>
            <circle cx="64" cy="262" r="7" fill="#f0f4f8"/>
            <text x="300" y="267" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#94a3b2">54a13ca CONTRACT.md</text>
          </g>
          <g id="mg-n1" opacity="0">
            <line x1="140" y1="202" x2="290" y2="202" stroke="#1f4f3c" stroke-width="1.2" stroke-dasharray="4 4"/>
            <circle cx="132" cy="202" r="7" fill="#34d399"/>
            <text x="300" y="207" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#34d399">1f4fcf8 elf-1/draw</text>
          </g>
          <g id="mg-n2" opacity="0">
            <line x1="200" y1="146" x2="290" y2="146" stroke="#1f4f3c" stroke-width="1.2" stroke-dasharray="4 4"/>
            <circle cx="192" cy="146" r="7" fill="#34d399"/>
            <text x="300" y="151" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#34d399">e9f6be8 elf-2/server</text>
          </g>
          <g id="mg-n3" opacity="0">
            <line x1="260" y1="92" x2="290" y2="92" stroke="#234761" stroke-width="1.2" stroke-dasharray="4 4"/>
            <circle cx="252" cy="92" r="7" fill="#7dd3fc"/>
            <text x="300" y="97" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" font-weight="700" fill="#7dd3fc">48190ea elf-3/ui</text>
          </g>
          <g id="mg-head" opacity="0">
            <line x1="74" y1="38" x2="290" y2="38" stroke="#1f4f3c" stroke-width="1.2" stroke-dasharray="4 4"/>
            <circle cx="64" cy="38" r="9" fill="#6ee7b7" stroke="#090b0d" stroke-width="2"/>
            <text x="300" y="43" font-family="JetBrainsMono Nerd Font, monospace" font-size="15" font-weight="800" fill="#6ee7b7">0390a33 Merge all · PASSED</text>
          </g>
        </svg>
        <div id="s4-stamp" class="s4-stamp shimmer-wrap">
          <div id="s4-stamp-shim" class="shimmer-bar"></div>
          0 MERGE CONFLICTS · 0 REPAIR ROUNDS
        </div>
      </div>
    </div>
  </div>

  <!-- Bottom: Run #10 6-Elf Scale Banner -->
  <div id="s4-scale" class="s4-scale shimmer-wrap">
    <div id="s4-sc-shim" class="shimmer-bar"></div>
    <div>
      <div class="mono" style="font-size:13px;color:var(--accent-strong);font-weight:800;">SCALES CLEANLY · RUN #10 NORTH POLE</div>
      <div style="font-size:24px;font-weight:800;margin-top:3px;">6 parallel elves (claude:3, codex:3) · 3 waves</div>
    </div>
    <div class="mono tabnum" style="font-size:21px;font-weight:800;color:var(--accent-strong);">22 commits · 51/0/0 tests · 24/24 HTTP · 921.7 s · $0.312</div>
  </div>
</div>
"""
    scene_js = f"""
const R8 = {json.dumps(r8, ensure_ascii=False)};
const TOTAL_S = R8.total_s || 300.7;
const LANES = [
  {{id:'santa', label:'santa', color:'#f0f4f8'}},
  {{id:'elf-1', label:'elf-1', color:'#34d399'}},
  {{id:'elf-2', label:'elf-2', color:'#34d399'}},
  {{id:'elf-3', label:'elf-3', color:'#7dd3fc'}},
  {{id:'qa-elf', label:'qa-elf', color:'#94a3b2'}},
];

(function initSwim() {{
  const leftX = 150, rightX = 955, spanW = rightX - leftX;
  let gHtml = '';
  for (let sec = 0; sec <= 300; sec += 60) {{
    const x = leftX + (sec / TOTAL_S) * spanW;
    gHtml += `<line x1="${{x.toFixed(1)}}" y1="16" x2="${{x.toFixed(1)}}" y2="386" stroke="#232c35" stroke-width="1"/>`;
    gHtml += `<text x="${{x.toFixed(1)}}" y="408" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="13" fill="#687786">${{sec}}s</text>`;
  }}
  LANES.forEach((ln, idx) => {{
    const y = 26 + idx * 72;
    gHtml += `<rect x="10" y="${{y}}" width="956" height="58" rx="8" fill="#0d1117" stroke="#232c35"/>`;
    gHtml += `<text x="26" y="${{y + 35}}" font-family="Inter, Noto Sans, sans-serif" font-size="18" font-weight="700" fill="${{ln.color}}">${{ln.label}}</text>`;
  }});
  document.getElementById('s4-grid').innerHTML = gHtml;

  let bHtml = '';
  LANES.forEach((ln, idx) => {{
    const y = 38 + idx * 72;
    const evs = R8.swimlane_events.filter(e => e.agent === ln.id);
    evs.forEach((ev) => {{
      const x = leftX + (ev.t / TOTAL_S) * spanW;
      const w = Math.max(9, (Math.min(ev.dur, 26) / TOTAL_S) * spanW);
      const fill = ev.tool === 'write_file' ? '#34d399' : (ev.tool === 'bash' ? '#7dd3fc' : '#fbbf24');
      bHtml += `<rect class="s4-bar" data-t="${{ev.t}}" x="${{x.toFixed(1)}}" y="${{y}}" width="${{w.toFixed(1)}}" height="34" rx="5" fill="${{fill}}" opacity="0"/>`;
    }});
  }});
  document.getElementById('s4-bars').innerHTML = bHtml;
}})();

window.__setT = function(t) {{
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.13);
  setBeam('s4-b1', t * 95);
  setBeam('s4-b2', t * 95 + 160);

  // Swimlane laser sweep (0.2s -> 3.0s)
  const swP = easeInOut(prog(t, 0.15, 2.95));
  const sweepT = TOTAL_S * swP;
  const hx = lerp(150, 955, swP);
  document.getElementById('s4-laser').setAttribute('x1', hx.toFixed(1));
  document.getElementById('s4-laser').setAttribute('x2', hx.toFixed(1));
  document.getElementById('s4-laser-glow').setAttribute('x1', hx.toFixed(1));
  document.getElementById('s4-laser-glow').setAttribute('x2', hx.toFixed(1));
  document.getElementById('s4-clock').textContent = `${{sweepT.toFixed(1)}} s / ${{TOTAL_S.toFixed(1)}} s`;

  document.querySelectorAll('.s4-bar').forEach(el => {{
    const bt = parseFloat(el.getAttribute('data-t') || '0');
    el.setAttribute('opacity', bt <= sweepT ? '0.94' : '0');
  }});

  // Animated Git Merge DAG strokes (0.4s -> 2.5s)
  document.getElementById('mg-main').setAttribute('stroke-dashoffset', (280 * (1 - easeOut(prog(t, 0.25, 1.35)))).toFixed(1));
  document.getElementById('mg-b1').setAttribute('stroke-dashoffset', (260 * (1 - easeOut(prog(t, 0.55, 1.45)))).toFixed(1));
  document.getElementById('mg-b2').setAttribute('stroke-dashoffset', (400 * (1 - easeOut(prog(t, 0.90, 1.85)))).toFixed(1));
  document.getElementById('mg-b3').setAttribute('stroke-dashoffset', (560 * (1 - easeOut(prog(t, 1.25, 2.25)))).toFixed(1));

  document.getElementById('mg-n0').setAttribute('opacity', String(easeOut(prog(t, 0.3, 0.7))));
  document.getElementById('mg-n1').setAttribute('opacity', String(easeOut(prog(t, 0.85, 1.25))));
  document.getElementById('mg-n2').setAttribute('opacity', String(easeOut(prog(t, 1.25, 1.65))));
  document.getElementById('mg-n3').setAttribute('opacity', String(easeOut(prog(t, 1.65, 2.05))));
  document.getElementById('mg-head').setAttribute('opacity', String(spring(prog(t, 2.05, 2.55))));

  const stP = spring(prog(t, 2.15, 2.70));
  const stamp = document.getElementById('s4-stamp');
  stamp.style.opacity = String(clamp01(stP));
  stamp.style.transform = `scale(${{lerp(0.86, 1.0, stP).toFixed(3)}})`;
  setShimmer('s4-stamp-shim', prog(t, 2.55, 3.55));

  const scP = spring(prog(t, 2.35, 3.00));
  const scaleEl = document.getElementById('s4-scale');
  scaleEl.style.opacity = String(clamp01(scP));
  scaleEl.style.transform = `translateY(${{((1 - scP) * 20).toFixed(1)}}px)`;
  setShimmer('s4-sc-shim', prog(t, 2.9, 3.8));
}};
"""
    return _wrap_html_doc(
        title="Elves · Swimlane & Scale",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 5: 3D Phone + Laser QR + 201 OK (18-22s)


def _scene_5_html(spec: SceneSpec, raw_dir: Path, cues: list[dict[str, Any]]) -> str:
    mock = extract_mock_telemetry(raw_dir)
    extra_css = """
.s5-grid { display: grid; grid-template-columns: 0.78fr 1.22fr; gap: 30px; height: 100%; align-items: center; }
.s5-left { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px; perspective: 1200px; }
.s5-phone-box {
  width: 318px;
  height: 604px;
  border-radius: 38px;
  background: #0d1117;
  border: 2px solid var(--accent);
  padding: 15px 12px;
  box-shadow: 0 28px 68px rgba(0, 0, 0, 0.65), 0 0 38px rgba(52, 211, 153, 0.22);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.s5-notch { width: 68px; height: 6px; border-radius: 999px; background: var(--border-strong); }
.s5-screen {
  width: 100%;
  flex: 1;
  border-radius: 24px;
  overflow: hidden;
  border: 1px solid var(--border);
  background: #122c1b;
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
}
.s5-bar {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 28px;
  background: rgba(9, 11, 13, 0.78);
  border-bottom: 1px solid rgba(255, 255, 255, 0.1);
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--accent-strong);
  z-index: 4;
}
.s5-screen img { width: 185%; height: auto; display: block; }
.s5-right { display: flex; flex-direction: column; gap: 18px; justify-content: center; }
.s5-mod-inner { padding: 20px 24px; display: flex; align-items: center; gap: 22px; background: rgba(12, 16, 22, 0.94); }
.s5-qr-wrap {
  position: relative;
  width: 120px;
  height: 120px;
  padding: 6px;
  background: #f0f4f8;
  border-radius: 10px;
  overflow: hidden;
  flex-shrink: 0;
}
.s5-qr-wrap svg { width: 100%; height: 100%; }
.s5-qr-laser {
  position: absolute;
  left: 0;
  right: 0;
  height: 3px;
  background: #34d399;
  box-shadow: 0 0 12px #34d399, 0 0 4px #ffffff;
}
.s5-http-card {
  padding: 20px 24px;
  background: rgba(12, 16, 22, 0.94);
  border: 1px solid var(--border);
  border-radius: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.s5-http-flow { display: flex; align-items: center; gap: 16px; }
.s5-201 {
  padding: 7px 16px;
  border-radius: 999px;
  background: var(--accent);
  color: var(--accent-contrast);
  font-family: var(--font-mono);
  font-size: 15px;
  font-weight: 800;
  box-shadow: 0 0 22px rgba(52, 211, 153, 0.55);
  opacity: 0;
}
.s5-pull-card {
  padding: 18px 24px;
  background: var(--code-bg);
  border: 1px solid var(--brain-claude-border);
  border-radius: 14px;
  font-family: var(--font-mono);
  font-size: 15px;
  line-height: 1.55;
  color: var(--code-ink);
  opacity: 0;
}
"""
    body_html = f"""
<div class="s5-grid">
  <!-- Left: 3D Floating Smartphone -->
  <div class="s5-left">
    <div id="s5-phone" class="s5-phone-box">
      <div class="s5-notch"></div>
      <div class="s5-screen shimmer-wrap">
        <div class="s5-bar">https://3000-...archil.app</div>
        <img src="{mock['phone_uri']}" alt="Live mock app UI"/>
        <div id="s5-phone-shim" class="shimmer-bar"></div>
      </div>
    </div>
    <div class="honest-pill">Live Archil URL · mock elves (no LLM) · fork 6.9s</div>
  </div>

  <!-- Right: QR Laser + Animated HTTP 201 OK + Safe Pull -->
  <div class="s5-right">
    <div id="s5-m1" class="beam-box">
      <div id="s5-b1" class="beam-spin"></div>
      <div class="beam-inner s5-mod-inner">
        <div class="s5-qr-wrap">
          {mock['qr_svg']}
          <div id="s5-qr-laser" class="s5-qr-laser" style="top:8px;"></div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;min-width:0;">
          <div class="mono" style="font-size:13px;color:var(--accent-strong);font-weight:800;">01 · INSTANT PUBLIC SANDBOX PREVIEW</div>
          <div style="font-size:23px;font-weight:800;">Scan QR or tap the live Archil endpoint</div>
          <div class="mono" style="font-size:14px;color:var(--info);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{escape(mock['app_url'])}</div>
        </div>
      </div>
    </div>

    <div id="s5-m2" class="s5-http-card">
      <div class="mono" style="font-size:13px;color:var(--accent-strong);font-weight:800;">02 · LIVE ENDPOINT ROUND-TRIP</div>
      <div class="s5-http-flow">
        <div class="mono" style="font-size:16px;font-weight:700;color:var(--ink);">POST /api/items -&gt; 201 OK</div>
        <svg viewBox="0 0 210 24" width="180" height="24">
          <line x1="8" y1="12" x2="202" y2="12" stroke="#232c35" stroke-width="2.5"/>
          <line id="s5-wire" x1="8" y1="12" x2="202" y2="12" stroke="#34d399" stroke-width="3" stroke-dasharray="200" stroke-dashoffset="200"/>
          <circle id="s5-pkt" cx="8" cy="12" r="5" fill="#6ee7b7"/>
        </svg>
        <div id="s5-201" class="s5-201">201 OK</div>
      </div>
      <div class="mono" style="font-size:13.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{escape(mock['items_txt'][:82])}</div>
    </div>

    <div id="s5-m3" class="s5-pull-card">
      <div><span style="color:var(--accent)">$</span> uv run elves pull {escape(mock['job_id'])}</div>
      <div style="color:var(--accent-strong);font-weight:700;margin-top:4px;">Pulled bundle safely · git hooks disabled · 0 local code run · ~$0.009</div>
      <div style="color:var(--muted);margin-top:2px;">$ uv run elves clean -&gt; 0 active Archil sandboxes</div>
    </div>
  </div>
</div>
"""
    scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  setBeam('s5-b1', t * 110);

  // 3D floating smartphone settles smoothly from angled hero entry
  const phP = spring(prog(t, 0.08, 0.88));
  const phEl = document.getElementById('s5-phone');
  const rotY = lerp(18, 5, easeOut(prog(t, 0.0, 2.2)));
  const rotX = lerp(6, 0, easeOut(prog(t, 0.0, 2.2)));
  const floatY = Math.sin(t * 2.2) * 5;
  phEl.style.opacity = String(clamp01(prog(t, 0.05, 0.50)));
  phEl.style.transform = `translateY(${((1 - phP) * 32 + floatY).toFixed(1)}px) rotateY(${rotY.toFixed(2)}deg) rotateX(${rotX.toFixed(2)}deg)`;
  setShimmer('s5-phone-shim', prog(t, 0.9, 2.2));

  // QR laser scan oscillation
  const qrPos = 0.5 - 0.5 * Math.cos(t * Math.PI * 1.4);
  document.getElementById('s5-qr-laser').style.top = `${(8 + qrPos * 102).toFixed(1)}px`;

  // Module cards entrance
  const m1P = spring(prog(t, 0.25, 0.85));
  document.getElementById('s5-m1').style.opacity = String(clamp01(m1P));
  document.getElementById('s5-m1').style.transform = `translateX(${((1 - m1P) * 28).toFixed(1)}px)`;

  const m2P = spring(prog(t, 0.70, 1.30));
  document.getElementById('s5-m2').style.opacity = String(clamp01(m2P));
  document.getElementById('s5-m2').style.transform = `translateX(${((1 - m2P) * 28).toFixed(1)}px)`;

  // HTTP beam & 201 OK pulse
  const wireP = easeInOut(prog(t, 1.25, 2.15));
  document.getElementById('s5-wire').setAttribute('stroke-dashoffset', (200 * (1 - wireP)).toFixed(1));
  document.getElementById('s5-pkt').setAttribute('cx', lerp(8, 202, wireP).toFixed(1));
  const okP = spring(prog(t, 2.05, 2.55));
  const okEl = document.getElementById('s5-201');
  okEl.style.opacity = String(clamp01(okP));
  okEl.style.transform = `scale(${lerp(0.65, 1.0, okP).toFixed(3)})`;

  const m3P = spring(prog(t, 2.35, 3.00));
  const m3 = document.getElementById('s5-m3');
  m3.style.opacity = String(clamp01(m3P));
  m3.style.transform = `translateY(${((1 - m3P) * 18).toFixed(1)}px)`;
};
"""
    return _wrap_html_doc(
        title="Elves · Live Archil Preview",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 6: Verified Results Race & Isolation (22-26s)


def _scene_6_html(spec: SceneSpec, cues: list[dict[str, Any]]) -> str:
    extra_css = """
.s6-wrap { display: flex; flex-direction: column; gap: 16px; height: 100%; justify-content: center; }
.s6-kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 18px; }
.s6-kpi-inner { padding: 18px 22px; display: flex; flex-direction: column; gap: 4px; background: rgba(12, 16, 22, 0.94); }
.s6-kpi-v { font-size: 46px; font-weight: 800; color: var(--accent); line-height: 1.04; text-shadow: 0 0 24px rgba(52, 211, 153, 0.25); }
.s6-kpi-l { font-size: 14.5px; color: var(--muted); font-family: var(--font-mono); }
.s6-iso {
  padding: 12px 22px;
  border-radius: 10px;
  background: rgba(12, 38, 29, 0.72);
  border: 1px solid var(--brain-claude-border);
  font-family: var(--font-mono);
  font-size: 14.5px;
  color: var(--accent-strong);
  font-weight: 700;
  display: flex;
  justify-content: space-between;
}
.s6-bars { padding: 24px 28px; display: flex; flex-direction: column; gap: 22px; background: rgba(12, 16, 22, 0.94); }
.s6-group { display: flex; flex-direction: column; gap: 9px; }
.s6-ghead { display: flex; justify-content: space-between; align-items: baseline; }
.s6-gtitle { font-size: 21px; font-weight: 800; }
.s6-gmeta { font-family: var(--font-mono); font-size: 14.5px; color: var(--accent-strong); font-weight: 700; }
.s6-row { display: grid; grid-template-columns: 248px 1fr 130px; align-items: center; gap: 16px; }
.s6-rlbl { font-family: var(--font-mono); font-size: 14px; color: var(--muted); white-space: nowrap; }
.s6-track { height: 24px; background: var(--surface-2); border-radius: 6px; overflow: hidden; position: relative; }
.s6-fill { height: 100%; border-radius: 6px; width: 0%; position: relative; }
.s6-fill-mint { background: linear-gradient(90deg, #10b981 0%, #34d399 70%, #6ee7b7 100%); box-shadow: 0 0 18px rgba(52, 211, 153, 0.45); }
.s6-val { font-family: var(--font-mono); font-size: 16px; font-weight: 800; text-align: right; }
"""
    max_s = 1912.9
    groups_html = []
    for idx, bm in enumerate(VERIFIED_BENCHMARKS):
        base_pct = round(bm["baseline_s"] / max_s * 100, 2)
        par_pct = round(bm["parallel_s"] / max_s * 100, 2)
        groups_html.append(
            f"""
<div class="s6-group">
  <div class="s6-ghead">
    <div class="s6-gtitle">{escape(bm["label"])} <span class="mono" style="font-size:14px;color:var(--muted);font-weight:500">({escape(bm["team"])})</span></div>
    <div class="s6-gmeta">{escape(bm["speedup"])} · {escape(bm["cost"])} · {escape(bm["checks"])}</div>
  </div>
  <div class="s6-row">
    <div class="s6-rlbl">{escape(bm["baseline_label"])}</div>
    <div class="s6-track"><div id="b-seq-{idx}" data-pct="{base_pct}" class="s6-fill" style="background:#475569"></div></div>
    <div id="v-seq-{idx}" data-sec="{bm["baseline_s"]}" class="s6-val tabnum" style="color:var(--muted)">0.0 s</div>
  </div>
  <div class="s6-row">
    <div class="s6-rlbl" style="color:var(--ink)">{escape(bm["parallel_label"])}</div>
    <div class="s6-track"><div id="b-par-{idx}" data-pct="{par_pct}" class="s6-fill s6-fill-mint"></div></div>
    <div id="v-par-{idx}" data-sec="{bm["parallel_s"]}" class="s6-val tabnum" style="color:var(--accent-strong)">0.0 s</div>
  </div>
</div>"""
        )
    body_html = f"""
<div class="s6-wrap">
  <div class="s6-kpis">
    <div id="k6-0" class="beam-box"><div id="kb-0" class="beam-spin"></div><div class="beam-inner s6-kpi-inner"><div id="kv-0" class="s6-kpi-v tabnum">10 / 10</div><div class="s6-kpi-l">runs done</div></div></div>
    <div id="k6-1" class="beam-box"><div id="kb-1" class="beam-spin"></div><div class="beam-inner s6-kpi-inner"><div class="s6-kpi-v tabnum">0</div><div class="s6-kpi-l">merge conflicts</div></div></div>
    <div id="k6-2" class="beam-box"><div id="kb-2" class="beam-spin"></div><div class="beam-inner s6-kpi-inner"><div id="kv-2" class="s6-kpi-v tabnum">51 / 51</div><div class="s6-kpi-l">HTTP · 109 tests (runs #8–#10)</div></div></div>
    <div id="k6-3" class="beam-box"><div id="kb-3" class="beam-spin"></div><div class="beam-inner s6-kpi-inner"><div id="kv-3" class="s6-kpi-v tabnum">3.04×</div><div class="s6-kpi-l">peak Wave 1 speedup</div></div></div>
  </div>
  <div id="s6-iso" class="s6-iso">
    <span>elves doctor verified · claude isolated · codex isolated · 0 local tools</span>
    <span>every Codex run: contained_dir_clean=true</span>
  </div>
  <div class="card s6-bars">
    {"".join(groups_html)}
    <div class="mono" style="border-top:1px solid var(--border);padding-top:12px;font-size:14.5px;color:var(--muted);display:flex;justify-content:space-between;"><span>Secret Santa #8 (claude:2, codex:1) · Wave 1 measured</span><span style="color:var(--accent-strong);font-weight:700;">300.7 s · $0.054 · 11/11 HTTP · 30/0/0 tests · 65/65 QA</span></div>
  </div>
</div>
"""
    scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  for (let i = 0; i < 4; i++) {
    setBeam('kb-' + i, t * 115 + i * 75);
    const kp = spring(prog(t, i * 0.15, 0.70 + i * 0.15));
    const el = document.getElementById('k6-' + i);
    el.style.opacity = String(clamp01(kp));
    el.style.transform = `translateY(${((1 - kp) * 20).toFixed(1)}px)`;
  }

  const countP = easeOut(prog(t, 0.2, 1.5));
  document.getElementById('kv-0').textContent = `${Math.round(10 * countP)} / 10`;
  document.getElementById('kv-2').textContent = `${Math.round(51 * countP)} / 51`;
  document.getElementById('kv-3').textContent = `${(3.04 * countP).toFixed(2)}×`;

  document.getElementById('s6-iso').style.opacity = String(easeOut(prog(t, 0.35, 1.0)));

  for (let i = 0; i < 2; i++) {
    const p = easeOut(prog(t, 0.55 + i * 0.25, 1.85 + i * 0.25));
    const bSeq = document.getElementById('b-seq-' + i);
    const bPar = document.getElementById('b-par-' + i);
    const vSeq = document.getElementById('v-seq-' + i);
    const vPar = document.getElementById('v-par-' + i);
    const pctSeq = parseFloat(bSeq.getAttribute('data-pct'));
    const pctPar = parseFloat(bPar.getAttribute('data-pct'));
    const secSeq = parseFloat(vSeq.getAttribute('data-sec'));
    const secPar = parseFloat(vPar.getAttribute('data-sec'));
    bSeq.style.width = `${(pctSeq * p).toFixed(2)}%`;
    bPar.style.width = `${(pctPar * p).toFixed(2)}%`;
    vSeq.textContent = `${(secSeq * p).toFixed(1)} s`;
    vPar.textContent = `${(secPar * p).toFixed(1)} s`;
  }
};
"""
    return _wrap_html_doc(
        title="Elves · Verified Benchmarks",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


# ----------------------------------------------------------------------------- Scene 7: Cinema End Card (26-30s)


def _scene_7_html(spec: SceneSpec, cues: list[dict[str, Any]]) -> str:
    extra_css = """
.s7-wrap { position: relative; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 22px; height: 100%; text-align: center; }
.s7-radar { position: absolute; inset: 0; pointer-events: none; z-index: 0; }
.s7-fg { position: relative; z-index: 2; display: flex; flex-direction: column; align-items: center; gap: 20px; }
.s7-brand { font-size: 112px; font-weight: 800; letter-spacing: -0.04em; line-height: 0.95; text-shadow: 0 0 42px rgba(52, 211, 153, 0.28); }
.s7-line { height: 4px; width: 0px; background: linear-gradient(90deg, #34d399, #7dd3fc); border-radius: 999px; margin: 10px auto 0; box-shadow: 0 0 18px rgba(52, 211, 153, 0.75); }
.s7-tag { font-size: 36px; font-weight: 700; color: var(--muted); }
.s7-tag span { color: var(--accent); }
.s7-urls { display: flex; gap: 18px; }
.s7-url-inner {
  padding: 13px 26px;
  font-family: var(--font-mono);
  font-size: 21px;
  font-weight: 700;
  color: var(--ink);
  background: rgba(12, 16, 22, 0.96);
}
.s7-qs {
  padding: 18px 30px;
  text-align: left;
  font-family: var(--font-mono);
  font-size: 18px;
  line-height: 1.65;
  color: var(--code-ink);
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
}
.s7-foot { font-family: var(--font-mono); font-size: 18px; color: var(--muted); letter-spacing: 0.05em; }
"""
    body_html = """
<div class="s7-wrap">
  <svg class="s7-radar" viewBox="0 0 1792 840" width="100%" height="100%">
    <circle id="s7-r1" cx="896" cy="410" r="140" fill="none" stroke="rgba(52, 211, 153, 0.16)" stroke-width="1.5"/>
    <circle id="s7-r2" cx="896" cy="410" r="260" fill="none" stroke="rgba(125, 211, 252, 0.12)" stroke-width="1.2" stroke-dasharray="10 10"/>
    <circle id="s7-r3" cx="896" cy="410" r="390" fill="none" stroke="rgba(52, 211, 153, 0.09)" stroke-width="1"/>
  </svg>
  <div class="s7-fg">
    <div id="s7-lockup">
      <div class="s7-brand">ELVES</div>
      <div id="s7-line" class="s7-line"></div>
    </div>
    <div id="s7-tag" class="s7-tag">Brains on your laptop. <span>Hands in Archil sandboxes.</span></div>
    <div id="s7-urls" class="s7-urls">
      <div class="beam-box"><div id="s7-b1" class="beam-spin"></div><div class="beam-inner s7-url-inner">github.com/ph56jk/elves</div></div>
      <div class="beam-box"><div id="s7-b2" class="beam-spin"></div><div class="beam-inner s7-url-inner">ph56jk.github.io/elves</div></div>
    </div>
    <div id="s7-qs" class="s7-qs shimmer-wrap">
      <div id="s7-qs-shim" class="shimmer-bar"></div>
      <div><span style="color:var(--accent)">$</span> uv sync &amp;&amp; uv run elves init</div>
      <div><span style="color:var(--accent)">$</span> ./demo.sh --mock   <span style="color:var(--dim)"># real Archil sandboxes, no LLM quota</span></div>
    </div>
    <div id="s7-foot" class="s7-foot">@archildata  ·  #ArchilHolidayHack  ·  MIT</div>
  </div>
</div>
"""
    scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.12);
  setBeam('s7-b1', t * 90);
  setBeam('s7-b2', t * 90 + 180);

  // Expanding HUD radar aura rings
  const rs = 1.0 + 0.14 * easeOut(prog(t, 0.0, 4.0));
  document.getElementById('s7-r1').setAttribute('r', (140 * rs).toFixed(1));
  document.getElementById('s7-r2').setAttribute('r', (260 * (1 + 0.10 * t * 0.25)).toFixed(1));
  document.getElementById('s7-r3').setAttribute('r', (390 * (1 + 0.08 * t * 0.25)).toFixed(1));

  const p1 = spring(prog(t, 0.08, 0.72));
  const lockup = document.getElementById('s7-lockup');
  lockup.style.opacity = String(clamp01(p1));
  lockup.style.transform = `scale(${lerp(0.88, 1.0, p1).toFixed(3)})`;
  document.getElementById('s7-line').style.width = `${(220 * easeOut(prog(t, 0.30, 1.05))).toFixed(1)}px`;

  const p2 = spring(prog(t, 0.55, 1.25));
  const tag = document.getElementById('s7-tag');
  tag.style.opacity = String(clamp01(p2));
  tag.style.transform = `translateY(${((1 - p2) * 18).toFixed(1)}px)`;

  const p3 = spring(prog(t, 1.00, 1.70));
  document.getElementById('s7-urls').style.opacity = String(clamp01(p3));
  document.getElementById('s7-urls').style.transform = `translateY(${((1 - p3) * 16).toFixed(1)}px)`;

  document.getElementById('s7-qs').style.opacity = String(easeOut(prog(t, 1.45, 2.20)));
  setShimmer('s7-qs-shim', prog(t, 2.0, 3.2));
  document.getElementById('s7-foot').style.opacity = String(easeOut(prog(t, 1.85, 2.60)));
};
"""
    return _wrap_html_doc(
        title="Elves · End Card",
        section_label=spec.title,
        badge=spec.badge,
        global_start_s=spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
    )


def build_scene_html(
    scene_index: int,
    raw_dir: Path,
    *,
    srt_cues: list[dict[str, Any]] | None = None,
) -> str:
    """Build deterministic HTML5 document for 1-based ``scene_index`` (1..7)."""
    if scene_index < 1 or scene_index > len(SCENE_SPECS):
        raise ValueError(f"scene_index must be 1..{len(SCENE_SPECS)}, got {scene_index}")
    spec = SCENE_SPECS[scene_index - 1]
    all_cues = srt_cues if srt_cues is not None else [dict(c) for c in FALLBACK_SUBTITLES]
    window_cues = _cues_for_window(all_cues, spec.start_s, spec.render_duration_s)

    if scene_index == 1:
        return _scene_1_html(spec, window_cues)
    if scene_index == 2:
        return _scene_2_html(spec, window_cues)
    if scene_index == 3:
        return _scene_3_html(spec, raw_dir, window_cues)
    if scene_index == 4:
        return _scene_4_html(spec, raw_dir, window_cues)
    if scene_index == 5:
        return _scene_5_html(spec, raw_dir, window_cues)
    if scene_index == 6:
        return _scene_6_html(spec, window_cues)
    return _scene_7_html(spec, window_cues)


def build_all_scene_htmls(
    raw_dir: Path,
    srt_path: Path | None = None,
) -> list[tuple[SceneSpec, str]]:
    """Return ``[(SceneSpec, html)]`` for all 7 Video 2.0 commercial scenes."""
    cues = parse_srt(srt_path)
    return [(spec, build_scene_html(spec.index, raw_dir, srt_cues=cues)) for spec in SCENE_SPECS]


# ----------------------------------------------------------------------------- 30s Social & 9:16 Portrait Cuts


def build_teaser_cut_html(
    cut_index: int,
    raw_dir: Path,
    *,
    portrait: bool = False,
    srt_cues: list[dict[str, Any]] | None = None,
) -> str:
    """Build deterministic HTML5 document for one cut (1..7) of the 30s social/vertical cut."""
    if cut_index < 1 or cut_index > len(TEASER_CUTS):
        raise ValueError(f"cut_index must be 1..{len(TEASER_CUTS)}, got {cut_index}")
    base_spec = TEASER_CUTS[cut_index - 1]
    lw = PORTRAIT_WIDTH if portrait else WIDTH
    lh = PORTRAIT_HEIGHT if portrait else HEIGHT
    all_cues = srt_cues if srt_cues is not None else [dict(c) for c in TEASER_SUBTITLES]
    cues = _cues_for_window(all_cues, base_spec.start_s, base_spec.render_duration_s)

    if not portrait:
        mapped_spec = SceneSpec(
            index=base_spec.index,
            slug=base_spec.slug,
            title=base_spec.title,
            badge=base_spec.badge,
            start_s=base_spec.start_s,
            duration_s=base_spec.duration_s,
            pad_s=base_spec.pad_s,
            logical_w=WIDTH,
            logical_h=HEIGHT,
            scale=1,
        )
        if cut_index == 1:
            return _scene_1_html(mapped_spec, cues)
        if cut_index == 2:
            return _scene_2_html(mapped_spec, cues)
        if cut_index == 3:
            return _scene_3_html(mapped_spec, raw_dir, cues)
        if cut_index == 4:
            return _scene_4_html(mapped_spec, raw_dir, cues)
        if cut_index == 5:
            return _scene_5_html(mapped_spec, raw_dir, cues)
        if cut_index == 6:
            return _scene_6_html(mapped_spec, cues)
        return _scene_7_html(mapped_spec, cues)

    # 9:16 commercial portrait cuts (1080x1920) with canvas backdrop, orbiting beams & kinetic motion
    mock = extract_mock_telemetry(raw_dir)
    extra_css = """
.vp-col { display: flex; flex-direction: column; gap: 22px; justify-content: center; height: 100%; }
.vp-h1 { font-size: 62px; font-weight: 800; line-height: 1.07; letter-spacing: -0.03em; }
.vp-card { padding: 24px 26px; display: flex; flex-direction: column; gap: 12px; background: rgba(12, 16, 22, 0.94); }
.vp-kpi-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.vp-kpi-num { font-size: 54px; font-weight: 800; color: var(--accent); line-height: 1.05; }
.vp-bar-track { height: 18px; background: var(--surface-2); border-radius: 6px; overflow: hidden; }
.vp-bar-fill { height: 100%; border-radius: 6px; width: 0%; }
"""
    if cut_index == 1:
        body_html = """
<div class="vp-col">
  <div class="beam-box"><div id="vp-b1" class="beam-spin"></div><div class="beam-inner vp-card mono" style="background:var(--code-bg);font-size:21px;line-height:1.5;">
    <span style="color:var(--accent)">$ uv run elves run</span>
    <span id="vp-typed"></span>
  </div></div>
  <h1 class="vp-h1">One command. A team of AI elves. <span style="color:var(--accent)">Zero code on your laptop.</span></h1>
  <div class="beam-box"><div id="vp-b2" class="beam-spin"></div><div class="beam-inner vp-card">
    <div style="font-size:74px;font-weight:800;color:var(--accent)" class="mono tabnum" id="vp-fork-s">0.0 s</div>
    <div style="font-size:24px;font-weight:800;">Parallel sandbox.fork()</div>
    <div class="mono" style="font-size:18px;color:var(--muted);">santa -&gt; elf-1 [claude] · elf-2 [claude] · elf-3 [codex]</div>
  </div></div>
</div>"""
        scene_js = """
const VP_CMD = '--task-file examples/secret-santa.md --team claude:2,codex:1';
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.12);
  setBeam('vp-b1', t * 110);
  setBeam('vp-b2', t * 110 + 180);
  document.getElementById('vp-typed').textContent = VP_CMD.slice(0, Math.floor(VP_CMD.length * prog(t, 0.1, 1.4)));
  document.getElementById('vp-fork-s').textContent = (8.8 * easeOut(prog(t, 1.2, 2.8))).toFixed(1) + ' s';
};"""
    elif cut_index == 2:
        tools_html = "".join(
            f'<div id="vp-t-{i}" class="card" style="padding:14px;text-align:center;font-family:var(--font-mono);font-size:18px;font-weight:700;">{name}</div>'
            for i, name in enumerate(("bash", "read_file", "write_file", "edit_file", "list_files", "grep", "chat_say", "chat_read", "board_update"))
        )
        body_html = f"""
<div class="vp-col">
  <h2 class="vp-h1" style="font-size:50px;">9 MCP Tools. <span style="color:var(--accent)">0 Local Tools.</span></h2>
  <div style="display:grid;grid-template-columns:repeat(3, 1fr);gap:14px;">{tools_html}</div>
  <div class="vp-card card" style="border-color:var(--accent);background:var(--accent-soft);">
    <div class="mono" style="font-size:22px;font-weight:800;color:var(--accent-strong);">claude isolated · codex isolated</div>
    <div class="mono" style="font-size:17px;color:var(--ink);">every Codex run: contained_dir_clean=true</div>
  </div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  const act = Math.floor((t * 3.2) % 9);
  for (let i = 0; i < 9; i++) {
    const el = document.getElementById('vp-t-' + i);
    el.style.borderColor = i === act ? '#34d399' : '#232c35';
    el.style.background = i === act ? 'rgba(12, 38, 29, 0.92)' : 'rgba(16, 21, 28, 0.88)';
    el.style.color = i === act ? '#6ee7b7' : '#f0f4f8';
  }
};"""
    elif cut_index == 3:
        body_html = """
<div class="vp-col">
  <h2 class="vp-h1" style="font-size:48px;">Replay #8 · Parallel Elves</h2>
  <div class="beam-box"><div id="vp3-b1" class="beam-spin"></div><div class="beam-inner vp-card">
    <div style="display:flex;justify-content:space-between;align-items:center;"><strong style="font-size:28px;">elf-1 · draw</strong><span class="pill-claude">claude</span></div>
    <div class="mono" style="font-size:18px;color:var(--accent-strong)">1f4fcf8 · lib/draw.js · 9 pass</div>
  </div></div>
  <div class="beam-box"><div id="vp3-b2" class="beam-spin"></div><div class="beam-inner vp-card">
    <div style="display:flex;justify-content:space-between;align-items:center;"><strong style="font-size:28px;">elf-2 · server</strong><span class="pill-claude">claude</span></div>
    <div class="mono" style="font-size:18px;color:var(--accent-strong)">e9f6be8 · server.js · @mention merged</div>
  </div></div>
  <div class="beam-box"><div id="vp3-b3" class="beam-spin"></div><div class="beam-inner vp-card">
    <div style="display:flex;justify-content:space-between;align-items:center;"><strong style="font-size:28px;">elf-3 · ui</strong><span class="pill-codex">codex</span></div>
    <div class="mono" style="font-size:18px;color:var(--info)">48190ea · public/index.html · 30/0/0 tests</div>
  </div></div>
  <div class="card vp-card" style="border-color:var(--brain-claude-border);background:var(--accent-soft);">
    <div class="mono" style="font-size:22px;font-weight:800;color:var(--accent-strong)">Ownership 3/3 clean · QA 65/65 passed · 11/11 HTTP</div>
  </div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.16);
  setBeam('vp3-b1', t * 95);
  setBeam('vp3-b2', t * 95 + 120);
  setBeam('vp3-b3', t * 95 + 240);
};"""
    elif cut_index == 4:
        body_html = """
<div class="vp-col">
  <h2 class="vp-h1" style="font-size:48px;">Auto-Merge DAG &amp; 6-Elf Scale</h2>
  <div class="beam-box"><div id="vp4-b" class="beam-spin"></div><div class="beam-inner vp-card">
    <svg viewBox="0 0 640 280" width="100%" height="260">
      <line x1="64" y1="262" x2="64" y2="24" stroke="#f0f4f8" stroke-width="3"/>
      <path id="vp-m1" d="M 64 232 C 118 232, 136 196, 136 178 C 136 160, 108 148, 64 148" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="280" stroke-dashoffset="0"/>
      <path id="vp-m2" d="M 64 228 C 165 228, 198 160, 198 124 C 198 92, 136 86, 64 86" fill="none" stroke="#34d399" stroke-width="3" stroke-dasharray="420" stroke-dashoffset="0"/>
      <path id="vp-m3" d="M 64 224 C 215 224, 258 134, 258 76 C 258 34, 165 30, 64 30" fill="none" stroke="#7dd3fc" stroke-width="3" stroke-dasharray="560" stroke-dashoffset="0"/>
      <circle cx="64" cy="30" r="9" fill="#6ee7b7"/>
      <circle cx="136" cy="178" r="7" fill="#34d399"/>
      <circle cx="198" cy="124" r="7" fill="#34d399"/>
      <circle cx="258" cy="76" r="7" fill="#7dd3fc"/>
      <text x="295" y="36" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" font-weight="800" fill="#6ee7b7">0390a33 HEAD (PASSED)</text>
      <text x="295" y="183" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#34d399">1f4fcf8 elf-1</text>
      <text x="295" y="129" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#34d399">e9f6be8 elf-2</text>
      <text x="295" y="81" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#7dd3fc">48190ea elf-3</text>
    </svg>
  </div></div>
  <div class="vp-kpi-grid">
    <div class="card vp-card"><div class="vp-kpi-num tabnum">0</div><div class="mono" style="font-size:18px;color:var(--muted)">Merge conflicts</div></div>
    <div class="card vp-card"><div class="vp-kpi-num tabnum">6 elves</div><div class="mono" style="font-size:18px;color:var(--muted)">Run #10 · 22 commits</div></div>
  </div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  setBeam('vp4-b', t * 110);
  document.getElementById('vp-m1').setAttribute('stroke-dashoffset', (280 * (1 - easeOut(prog(t, 0.1, 1.3)))).toFixed(1));
  document.getElementById('vp-m2').setAttribute('stroke-dashoffset', (420 * (1 - easeOut(prog(t, 0.4, 1.8)))).toFixed(1));
  document.getElementById('vp-m3').setAttribute('stroke-dashoffset', (560 * (1 - easeOut(prog(t, 0.7, 2.3)))).toFixed(1));
};"""
    elif cut_index == 5:
        body_html = f"""
<div class="vp-col" style="align-items:center;">
  <div id="vp-phone" style="width:400px;height:660px;border-radius:42px;background:#0d1117;border:2px solid var(--accent);padding:18px 14px;display:flex;flex-direction:column;gap:12px;align-items:center;box-shadow:0 28px 60px rgba(0,0,0,0.6),0 0 36px rgba(52,211,153,0.22);">
    <div style="width:74px;height:6px;border-radius:999px;background:var(--border-strong);"></div>
    <div style="width:100%;flex:1;border-radius:26px;overflow:hidden;border:1px solid var(--border);background:#122c1b;position:relative;display:flex;align-items:center;justify-content:center;">
      <div style="position:absolute;top:0;left:0;right:0;height:30px;background:rgba(9,11,13,0.78);border-bottom:1px solid rgba(255,255,255,0.1);display:flex;align-items:center;justify-content:center;font-family:var(--font-mono);font-size:12px;color:var(--accent-strong);z-index:2;">https://3000-...archil.app</div>
      <img src="{mock['phone_uri']}" style="width:185%;height:auto;display:block;"/>
    </div>
  </div>
  <div class="card vp-card" style="width:100%;border-color:var(--brain-claude-border);">
    <div class="mono" style="font-size:22px;font-weight:800;color:var(--accent-strong)">POST /api/items -&gt; 201 OK</div>
    <div class="mono" style="font-size:17px;color:var(--muted)">Live Archil URL · QR preview · safe elves pull · 6.9s fork</div>
  </div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  const ph = document.getElementById('vp-phone');
  ph.style.transform = `translateY(${(Math.sin(t * 2.5) * 6).toFixed(1)}px) rotateY(${lerp(12, 2, easeOut(prog(t, 0, 2.0))).toFixed(2)}deg)`;
};"""
    elif cut_index == 6:
        bars = "".join(
            f"""<div style="display:flex;flex-direction:column;gap:8px;">
              <div style="display:flex;justify-content:space-between;font-size:21px;font-weight:800;"><span>{escape(b['label'])}</span><span style="color:var(--accent)">{escape(b['speedup'])}</span></div>
              <div class="vp-bar-track"><div id="vp-bar-{idx}" data-pct="{round(b['parallel_s']/b['baseline_s']*100,1)}" class="vp-bar-fill" style="background:linear-gradient(90deg,#10b981,#6ee7b7);"></div></div>
              <div class="mono" style="font-size:16px;color:var(--muted)">{b['parallel_s']:.1f}s vs {b['baseline_s']:.1f}s · {escape(b['checks'])}</div>
            </div>"""
            for idx, b in enumerate(VERIFIED_BENCHMARKS)
        )
        body_html = f"""
<div class="vp-col">
  <h2 class="vp-h1" style="font-size:50px;">Verified Archil Results</h2>
  <div class="vp-kpi-grid">
    <div class="card vp-card"><div id="vp-k1" class="vp-kpi-num tabnum">10 / 10</div><div class="mono" style="font-size:18px;color:var(--muted)">Real runs done</div></div>
    <div class="card vp-card"><div id="vp-k2" class="vp-kpi-num tabnum">51 / 51</div><div class="mono" style="font-size:18px;color:var(--muted)">HTTP checks (runs #8–#10)</div></div>
  </div>
  <div class="card vp-card" style="gap:20px;">{bars}</div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.14);
  const p = easeOut(prog(t, 0.2, 2.2));
  document.getElementById('vp-k1').textContent = `${Math.round(10 * p)} / 10`;
  document.getElementById('vp-k2').textContent = `${Math.round(51 * p)} / 51`;
  for (let i = 0; i < 2; i++) {
    const b = document.getElementById('vp-bar-' + i);
    b.style.width = `${(parseFloat(b.getAttribute('data-pct')) * p).toFixed(1)}%`;
  }
};"""
    else:
        body_html = """
<div class="vp-col" style="align-items:center;text-align:center;">
  <div style="font-size:120px;font-weight:800;letter-spacing:-0.04em;text-shadow:0 0 40px rgba(52,211,153,0.3);">ELVES</div>
  <div style="width:180px;height:4px;background:linear-gradient(90deg,#34d399,#7dd3fc);border-radius:999px;"></div>
  <div style="font-size:38px;font-weight:700;color:var(--muted);">Brains on your laptop.<br/><span style="color:var(--accent)">Hands in Archil sandboxes.</span></div>
  <div class="beam-box"><div id="vp-end-b" class="beam-spin"></div><div class="beam-inner vp-card mono" style="font-size:26px;font-weight:800;">github.com/ph56jk/elves</div></div>
  <div class="mono" style="font-size:21px;color:var(--muted)">@archildata · #ArchilHolidayHack · MIT</div>
</div>"""
        scene_js = """
window.__setT = function(t) {
  updateSubtitle(t);
  drawCommercialBackdrop(t, 0.12);
  setBeam('vp-end-b', t * 100);
};"""

    return _wrap_html_doc(
        title=f"Elves Commercial · {base_spec.title}",
        section_label=base_spec.title,
        badge=base_spec.badge,
        global_start_s=base_spec.start_s,
        cues=cues,
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
        logical_w=lw,
        logical_h=lh,
    )


# ----------------------------------------------------------------------------- Thumbnail & GIF Loop


def build_thumbnail_html(raw_dir: Path) -> str:
    """Build crisp Minimal Tech thumbnail HTML at 1280x720 (scales cleanly to 2560x1440)."""
    _ = raw_dir
    extra_css = """
.frame { padding: 34px 50px; }
.th-grid { display: grid; grid-template-columns: 1.18fr 0.90fr; gap: 34px; height: 100%; align-items: center; }
.th-left { display: flex; flex-direction: column; gap: 18px; }
.th-brand { display: flex; align-items: center; gap: 12px; font-size: 25px; font-weight: 800; letter-spacing: 0.05em; }
.th-h1 { font-size: 52px; font-weight: 800; line-height: 1.07; letter-spacing: -0.03em; }
.th-cmd { padding: 14px 18px; background: var(--code-bg); border: 1px solid var(--border); border-radius: 10px; font-family: var(--font-mono); font-size: 15.5px; color: var(--code-ink); }
.th-pills { display: flex; gap: 10px; flex-wrap: wrap; }
.th-pill { font-family: var(--font-mono); font-size: 14px; font-weight: 700; padding: 7px 14px; border-radius: 999px; background: var(--accent-soft); border: 1px solid var(--brain-claude-border); color: var(--accent-strong); }
.th-right-inner { padding: 22px; background: rgba(12, 16, 22, 0.96); }
"""
    body_html = """
<div class="th-grid">
  <div class="th-left">
    <div class="th-brand"><span class="mint-dot"></span><span>ELVES</span><span style="color:var(--dim);font-weight:400">/</span><span style="color:var(--accent);font-size:17px;">30s LAUNCH FILM</span></div>
    <h1 class="th-h1">One command. A team of AI elves. <span style="color:var(--accent)">Zero code on your laptop.</span></h1>
    <div class="th-cmd"><span style="color:var(--accent)">$</span> uv run elves run --task-file examples/secret-santa.md --team claude:2,codex:1</div>
    <div class="th-pills">
      <span class="th-pill">8.8s fork</span>
      <span class="th-pill">10/10 runs done</span>
      <span class="th-pill">51/51 HTTP (#8–#10)</span>
      <span class="th-pill">3.04× speedup</span>
    </div>
  </div>
  <div class="beam-box">
    <div class="beam-spin" style="transform:rotate(28deg)"></div>
    <div class="beam-inner th-right-inner">
      <svg viewBox="0 0 460 440" width="100%" height="100%">
        <defs>
          <filter id="th-glow" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="3.5" result="b"/>
            <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>
        <path d="M 110 220 C 190 220, 210 74, 276 74" fill="none" stroke="#34d399" stroke-width="3" filter="url(#th-glow)"/>
        <path d="M 110 220 L 276 220" fill="none" stroke="#34d399" stroke-width="3" filter="url(#th-glow)"/>
        <path d="M 110 220 C 190 220, 210 366, 276 366" fill="none" stroke="#7dd3fc" stroke-width="3" filter="url(#th-glow)"/>
        <rect x="12" y="168" width="120" height="104" rx="12" fill="#141a21" stroke="#34d399" stroke-width="2.2"/>
        <text x="72" y="212" text-anchor="middle" font-family="Inter, Noto Sans, sans-serif" font-size="22" font-weight="800" fill="#f0f4f8">santa</text>
        <text x="72" y="242" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#34d399">8.8s fork</text>
        <rect x="276" y="26" width="172" height="96" rx="12" fill="#0d1117" stroke="#34d399" stroke-width="1.8"/>
        <text x="298" y="68" font-family="Inter, Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f0f4f8">elf-1</text>
        <text x="298" y="96" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#34d399">claude · draw</text>
        <rect x="276" y="172" width="172" height="96" rx="12" fill="#0d1117" stroke="#34d399" stroke-width="1.8"/>
        <text x="298" y="214" font-family="Inter, Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f0f4f8">elf-2</text>
        <text x="298" y="242" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#34d399">claude · server</text>
        <rect x="276" y="318" width="172" height="96" rx="12" fill="#0d1117" stroke="#7dd3fc" stroke-width="1.8"/>
        <text x="298" y="360" font-family="Inter, Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f0f4f8">elf-3</text>
        <text x="298" y="388" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#7dd3fc">codex · ui</text>
      </svg>
    </div>
  </div>
</div>
"""
    return _wrap_html_doc(
        title="Elves · Thumbnail",
        section_label="Archil Holiday Hackathon",
        badge="github.com/ph56jk/elves",
        global_start_s=0.0,
        cues=[],
        body_html=body_html,
        extra_css=extra_css,
        scene_js="window.__setT = function() { drawCommercialBackdrop(1.2, 0.14); };",
        logical_w=1280,
        logical_h=720,
        show_subtitle=False,
    )


def build_gif_loop_html(raw_dir: Path) -> str:
    """Compact 7.2s high-contrast Minimal Tech commercial loop for ``docs/img/demo.gif``."""
    mock = extract_mock_telemetry(raw_dir)
    extra_css = """
.g-wrap { display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 28px; height: 100%; align-items: center; }
.g-left { display: flex; flex-direction: column; gap: 18px; }
.g-cmd { padding: 14px 18px; background: var(--code-bg); border: 1px solid var(--border); border-radius: 10px; font-family: var(--font-mono); font-size: 16px; color: var(--code-ink); }
.g-panel { padding: 20px; background: rgba(12, 16, 22, 0.94); border: 1px solid var(--border); border-radius: 12px; display: flex; flex-direction: column; gap: 11px; }
.g-bar { height: 13px; background: var(--surface-2); border-radius: 999px; overflow: hidden; }
.g-fill { height: 100%; background: linear-gradient(90deg, #10b981, #6ee7b7); border-radius: 999px; width: 0%; }
"""
    body_html = f"""
<div class="g-wrap">
  <div class="g-left">
    <div style="font-size:44px;font-weight:800;line-height:1.1;">One command. <span style="color:var(--accent)">Parallel elves in Archil.</span></div>
    <div class="g-cmd"><span style="color:var(--accent)">$</span> uv run elves run --team claude:2,codex:1</div>
    <div class="beam-box"><div id="g-b" class="beam-spin"></div><div class="beam-inner g-panel">
      <div style="display:flex;justify-content:space-between;" class="mono"><span>elf-1 [claude] · draw</span><span style="color:var(--accent)">1f4fcf8</span></div>
      <div class="g-bar"><div id="gf-1" class="g-fill"></div></div>
      <div style="display:flex;justify-content:space-between;" class="mono"><span>elf-2 [claude] · server</span><span style="color:var(--accent)">e9f6be8</span></div>
      <div class="g-bar"><div id="gf-2" class="g-fill"></div></div>
      <div style="display:flex;justify-content:space-between;" class="mono"><span>elf-3 [codex] · ui</span><span style="color:var(--info)">48190ea</span></div>
      <div class="g-bar"><div id="gf-3" class="g-fill" style="background:linear-gradient(90deg,#0284c7,#7dd3fc)"></div></div>
    </div></div>
    <div class="mono" style="font-size:17px;color:var(--accent-strong);font-weight:800;">10/10 runs done · 0 conflicts · 51/51 HTTP (#8–#10) · 3.04× speedup</div>
  </div>
  <div style="display:flex;flex-direction:column;align-items:center;gap:12px;">
    <div id="g-phone" style="width:274px;height:520px;border-radius:34px;background:#0d1117;border:2px solid var(--accent);padding:12px 10px;display:flex;flex-direction:column;gap:8px;align-items:center;box-shadow:0 24px 48px rgba(0,0,0,0.55),0 0 26px rgba(52,211,153,0.18);">
      <div style="width:54px;height:5px;border-radius:999px;background:var(--border-strong);"></div>
      <div style="width:100%;flex:1;border-radius:20px;overflow:hidden;border:1px solid var(--border);background:#122c1b;position:relative;display:flex;align-items:center;justify-content:center;">
        <div style="position:absolute;top:0;left:0;right:0;height:24px;background:rgba(9,11,13,0.78);border-bottom:1px solid rgba(255,255,255,0.1);display:flex;align-items:center;justify-content:center;font-family:var(--font-mono);font-size:10px;color:var(--accent-strong);z-index:2;">https://3000-...archil.app</div>
        <img src="{mock['phone_uri']}" style="width:185%;height:auto;display:block;"/>
      </div>
    </div>
    <div class="mono" style="font-size:14px;color:var(--muted);">Live Archil run · mock elves · 201 OK</div>
  </div>
</div>
"""
    scene_js = """
drawCommercialBackdrop(1.2, 0.14);
window.__setT = function(t) {
  setBeam('g-b', t * 50);
  document.getElementById('gf-1').style.width = `${100 * easeOut(prog(t, 0.2, 2.4))}%`;
  document.getElementById('gf-2').style.width = `${100 * easeOut(prog(t, 1.2, 4.2))}%`;
  document.getElementById('gf-3').style.width = `${100 * easeOut(prog(t, 2.2, 5.6))}%`;
  document.getElementById('g-phone').style.transform = `translateY(${(Math.sin(t * Math.PI * 2 / 7.2) * 5).toFixed(1)}px)`;
};"""
    return _wrap_html_doc(
        title="Elves · README Demo Loop",
        section_label="8.8s Fork · 0 Host Writes",
        badge="10/10 runs · 51/51 HTTP (#8–#10)",
        global_start_s=0.0,
        cues=[],
        body_html=body_html,
        extra_css=extra_css,
        scene_js=scene_js,
        logical_w=WIDTH,
        logical_h=HEIGHT,
        show_subtitle=False,
    )
