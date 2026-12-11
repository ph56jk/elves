"""Reproducible 1080p demo video, X teaser, thumbnail PNG, and README GIF builder for Elves.

Reads persisted Archil job exports and offline doctor/mock captures from ``--raw-dir`` (never runs live Claude
sessions and never prints ``.env`` secrets). Uses Rich SVG captures, headless Chrome report screenshots,
``rsvg-convert``, and ``ffmpeg`` with ``libx264`` + ``libass`` burned-in subtitles.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from html import escape
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

import segno
from rich.console import Console
from rich.text import Text

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from elves.models import (  # noqa: E402
    BoardEntry,
    ChatMessage,
    JobMetadata,
    LogEvent,
    WorkshopPlan,
)
from elves.run_summary import print_run_summary  # noqa: E402
from elves.watch import render_watch_view, replay_time_bounds, snapshot_at  # noqa: E402
from elves.watch_format import format_elapsed  # noqa: E402

WIDTH = 1920
HEIGHT = 1080
FPS = 30
SUB_BAR_H = 148
TOP_BAR_H = 74
MAX_GIF_BYTES = 5 * 1024 * 1024


def _run(cmd: list[str], *, cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1200:]
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{tail}")


def _b64_png(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _app_uri_for_slot(src_png: Path, slot_w: int, slot_h: int, scale: int, work_dir: Path, tag: str) -> str:
    """Return base64 PNG URI, pre-upscaling raster captures with Lanczos when scale > 1."""
    if scale <= 1:
        return _b64_png(src_png)
    target_w, target_h = slot_w * scale, slot_h * scale
    dst = work_dir / f"{tag}_{target_w}x{target_h}.png"
    _run(
        [
            "magick",
            str(src_png),
            "-filter",
            "Lanczos",
            "-resize",
            f"{target_w}x{target_h}^",
            "-gravity",
            "center",
            "-extent",
            f"{target_w}x{target_h}",
            str(dst),
        ]
    )
    return _b64_png(dst)


def _rsvg(svg_path: Path, png_path: Path, width: int = WIDTH, height: int = HEIGHT) -> Path:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    _run(["rsvg-convert", "-w", str(width), "-h", str(height), str(svg_path), "-o", str(png_path)])
    return png_path


def _load_replay_dict(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    meta = JobMetadata.model_validate(raw["meta"]) if raw.get("meta") else None
    plan = WorkshopPlan.model_validate(raw["plan"]) if raw.get("plan") else None
    board = [BoardEntry.model_validate(item) for item in (raw.get("board") or [])]
    chat = [ChatMessage.model_validate(item) for item in (raw.get("chat") or [])]
    logs = {
        agent: [LogEvent.model_validate(ev) for ev in events]
        for agent, events in (raw.get("logs") or {}).items()
    }
    return {
        "job_id": raw["job_id"],
        "meta": meta,
        "task": raw.get("task") or "",
        "plan": plan,
        "board": board,
        "chat": chat,
        "logs": logs,
        "result": raw.get("result"),
    }


def _clean_rich_svg(svg: str) -> str:
    """Fix Rich export_svg spacing for librsvg and use installed JetBrainsMono Nerd Font."""
    svg = svg.replace("Fira Code", "JetBrainsMono Nerd Font")

    def shift_nbsp(match: re.Match[str]) -> str:
        attrs, spaces, rest = match.group(1), match.group(2), match.group(3)
        count = spaces.count("&#160;")
        attrs = re.sub(
            r'x="([0-9.]+)"',
            lambda xm: f'x="{float(xm.group(1)) + count * 12.2:.1f}"',
            attrs,
            count=1,
        )
        return f"<text {attrs}>{rest}</text>"

    svg = re.sub(r"<text ([^>]*)>((?:&#160;)+)([^<]*)</text>", shift_nbsp, svg)
    return re.sub(r' textLength="[^"]*"', "", svg)


def _studio_chrome_header(title: str, badge: str, badge_bg: str, badge_fg: str) -> str:
    pill_w = max(240, min(640, len(badge) * 11 + 48))
    pill_x = WIDTH - 48 - pill_w
    return (
        f'<rect width="{WIDTH}" height="{TOP_BAR_H}" fill="#0b1220"/>'
        f'<line x1="0" y1="{TOP_BAR_H - 1}" x2="{WIDTH}" y2="{TOP_BAR_H - 1}" stroke="#1e293b" stroke-width="2"/>'
        f'<circle cx="44" cy="37" r="9" fill="#ef4444"/>'
        f'<circle cx="70" cy="37" r="9" fill="#22c55e"/>'
        f'<text x="98" y="44" font-family="Noto Sans, sans-serif" font-size="25" font-weight="700" fill="#f8fafc">'
        f"{escape(title)}</text>"
        f'<rect x="{pill_x}" y="17" width="{pill_w}" height="40" rx="20" fill="{badge_bg}" stroke="{badge_fg}" stroke-width="1.5"/>'
        f'<text x="{pill_x + pill_w // 2}" y="44" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" '
        f'font-size="18" font-weight="700" fill="{badge_fg}">{escape(badge)}</text>'
    )


def _studio_footer_bar() -> str:
    y = HEIGHT - SUB_BAR_H
    return (
        f'<rect x="0" y="{y}" width="{WIDTH}" height="{SUB_BAR_H}" fill="#070b14"/>'
        f'<line x1="0" y1="{y}" x2="{WIDTH}" y2="{y}" stroke="#1e293b" stroke-width="2"/>'
    )


def _extract_rich_inner_svg(svg_text: str) -> tuple[float, float, str]:
    vb = re.search(r'viewBox="0 0 ([0-9.]+) ([0-9.]+)"', svg_text)
    vw = float(vb.group(1)) if vb else 1480.0
    vh = float(vb.group(2)) if vb else 720.0
    body_match = re.search(r"<svg[^>]*>(.*)</svg>", svg_text, re.S)
    inner = body_match.group(1) if body_match else svg_text
    return vw, vh, inner


def _render_terminal_frame(
    render_fn: Any,
    out_png: Path,
    work_dir: Path,
    *,
    header_title: str,
    badge: str,
    badge_bg: str = "#112a36",
    badge_fg: str = "#5eead4",
    cols: int = 122,
    rows: int = 33,
    right_panel_svg: str = "",
    right_panel_width: int = 0,
    scale: int = 1,
) -> Path:
    console = Console(
        record=True,
        file=io.StringIO(),
        width=cols,
        height=rows,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    render_fn(console)
    raw_svg = _clean_rich_svg(console.export_svg(title=header_title, clear=True))
    vw, vh, inner = _extract_rich_inner_svg(raw_svg)

    stage_x = 48
    stage_y = TOP_BAR_H + 18
    avail_w = WIDTH - 96 - (right_panel_width + 28 if right_panel_svg else 0)
    avail_h = HEIGHT - TOP_BAR_H - SUB_BAR_H - 36
    fit_scale = min(avail_w / max(vw, 1.0), avail_h / max(vh, 1.0))
    scaled_w = vw * fit_scale
    scaled_h = vh * fit_scale
    offset_x = stage_x + max(0.0, (avail_w - scaled_w) / 2.0) if not right_panel_svg else stage_x
    offset_y = stage_y + max(0.0, (avail_h - scaled_h) / 2.0)

    svg_doc = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#0f172a"/>'
        f"{_studio_chrome_header(header_title, badge, badge_bg, badge_fg)}"
        f'<g transform="translate({offset_x:.2f},{offset_y:.2f}) scale({fit_scale:.5f})">{inner}</g>'
        f"{right_panel_svg}"
        f"{_studio_footer_bar()}"
        f"</svg>"
    )
    svg_path = work_dir / f"{out_png.stem}.svg"
    svg_path.write_text(svg_doc, encoding="utf-8")
    return _rsvg(svg_path, out_png, width=WIDTH * scale, height=HEIGHT * scale)


def _still_clip(
    png_path: Path,
    duration: float,
    out_mp4: Path,
    *,
    out_w: int = WIDTH,
    out_h: int = HEIGHT,
    crf: int = 19,
) -> Path:
    _run(
        [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            str(png_path),
            "-t",
            f"{duration:.3f}",
            "-r",
            str(FPS),
            "-vf",
            f"scale={out_w}:{out_h}:flags=lanczos,format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            str(crf),
            "-an",
            str(out_mp4),
        ]
    )
    return out_mp4


def _slideshow_clip(
    frames_and_durations: list[tuple[Path, float]],
    out_mp4: Path,
    work_dir: Path,
    *,
    out_w: int = WIDTH,
    out_h: int = HEIGHT,
    crf: int = 19,
) -> Path:
    parts: list[Path] = []
    for idx, (png, dur) in enumerate(frames_and_durations):
        part = work_dir / f"{out_mp4.stem}_part{idx:02d}.mp4"
        _still_clip(png, dur, part, out_w=out_w, out_h=out_h, crf=crf)
        parts.append(part)
    list_file = work_dir / f"{out_mp4.stem}_concat.txt"
    list_file.write_text("".join(f"file '{p.resolve()}'\n" for p in parts), encoding="utf-8")
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_mp4)])
    return out_mp4


# ----------------------------------------------------------------------------- individual scenes


def _build_scene_1_hook(raw_dir: Path, work_dir: Path, *, scale: int = 1) -> Path:
    out_w, out_h = WIDTH * scale, HEIGHT * scale
    inter_crf = 12 if scale > 1 else 19
    app_uri = _app_uri_for_slot(raw_dir / "mock-app-desktop.png", 820, 525, scale, work_dir, "scene1_app")
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <defs>
    <linearGradient id="hbg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#090f1e"/>
      <stop offset="55%" stop-color="#141e38"/>
      <stop offset="100%" stop-color="#0d2629"/>
    </linearGradient>
    <clipPath id="appClip"><rect x="1030" y="160" width="820" height="525" rx="14"/></clipPath>
  </defs>
  <rect width="{WIDTH}" height="{HEIGHT}" fill="url(#hbg)"/>
  {_studio_chrome_header("Elves · Archil Holiday Hackathon", "10 / 10 live Archil runs done", "#132e24", "#6ee7b7")}

  <text x="80" y="206" font-family="Noto Sans, sans-serif" font-size="76" font-weight="800" fill="#ffffff">One command.</text>
  <text x="80" y="294" font-family="Noto Sans, sans-serif" font-size="66" font-weight="800" fill="#5eead4">Claude + Codex elves.</text>
  <text x="80" y="370" font-family="Noto Sans, sans-serif" font-size="40" font-weight="700" fill="#e2e8f0">Every line runs in Archil sandboxes.</text>

  <rect x="80" y="424" width="880" height="96" rx="14" fill="#0f172a" stroke="#334155" stroke-width="2"/>
  <text x="108" y="463" font-family="JetBrainsMono Nerd Font, monospace" font-size="20" fill="#93c5fd">$ uv run elves run --task-file examples/secret-santa.md \\</text>
  <text x="132" y="497" font-family="JetBrainsMono Nerd Font, monospace" font-size="20" fill="#93c5fd">--team claude:2,codex:1</text>

  <g transform="translate(80, 560)">
    <rect width="275" height="146" rx="14" fill="#111c33" stroke="#2dd4bf" stroke-width="1.5"/>
    <text x="24" y="54" font-family="Noto Sans, sans-serif" font-size="44" font-weight="800" fill="#5eead4">8.8 s</text>
    <text x="24" y="96" font-family="Noto Sans, sans-serif" font-size="21" font-weight="600" fill="#cbd5e1">Parallel sandbox.fork()</text>
    <text x="24" y="124" font-family="Noto Sans, sans-serif" font-size="18" fill="#94a3b8">Santa → 3–6 warm elves</text>

    <rect x="302" width="275" height="146" rx="14" fill="#111c33" stroke="#38bdf8" stroke-width="1.5"/>
    <text x="326" y="54" font-family="Noto Sans, sans-serif" font-size="44" font-weight="800" fill="#7dd3fc">51 / 51</text>
    <text x="326" y="96" font-family="Noto Sans, sans-serif" font-size="21" font-weight="600" fill="#cbd5e1">Live HTTP checks pass</text>
    <text x="326" y="124" font-family="Noto Sans, sans-serif" font-size="18" fill="#94a3b8">109/109 tests · 0 conflicts</text>

    <rect x="604" width="275" height="146" rx="14" fill="#111c33" stroke="#a78bfa" stroke-width="1.5"/>
    <text x="628" y="54" font-family="Noto Sans, sans-serif" font-size="44" font-weight="800" fill="#c4b5fd">~$0.05</text>
    <text x="628" y="96" font-family="Noto Sans, sans-serif" font-size="21" font-weight="600" fill="#cbd5e1">Per 3-elf demo run</text>
    <text x="628" y="124" font-family="Noto Sans, sans-serif" font-size="18" fill="#94a3b8">0 host files written</text>
  </g>

  <rect x="1024" y="152" width="832" height="585" rx="18" fill="#0b1322" stroke="#4ecdc4" stroke-width="2"/>
  <image x="1030" y="160" width="820" height="525" clip-path="url(#appClip)" preserveAspectRatio="xMidYMid slice" xlink:href="{app_uri}"/>
  <text x="1440" y="716" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#94a3b8">Live preview card: Santa&apos;s Wish List served from Archil (mock run)</text>
  {_studio_footer_bar()}
</svg>"""
    svg_path = work_dir / "scene1.svg"
    png_path = work_dir / "scene1.png"
    svg_path.write_text(svg, encoding="utf-8")
    _rsvg(svg_path, png_path, width=out_w, height=out_h)
    return _still_clip(png_path, 6.0, work_dir / "scene1.mp4", out_w=out_w, out_h=out_h, crf=inter_crf)


def _build_scene_2_doctor_and_run(raw_dir: Path, work_dir: Path, *, scale: int = 1) -> Path:
    doc = json.loads((raw_dir / "doctor-offline.json").read_text(encoding="utf-8"))
    rows_by_brain = {item["brain"]: item for item in doc.get("results", [])}

    def draw_doctor(c: Console) -> None:
        c.print(Text("$ uv run elves doctor --offline", style="bold cyan"))
        c.print()
        c.print("  Brain    Auth login          Isolation   Host execution")
        c.print("  ──────────────────────────────────────────────────────────────────────")
        for b in ("claude", "codex"):
            info = rows_by_brain.get(b, {})
            c.print(
                f"  {b:<8} {info.get('auth_method', '-'):<19} ",
                end="",
            )
            c.print(Text(f"{info.get('isolation', 'isolated'):<11}", style="bold green"), end="")
            c.print(" 0 local tools (sandbox MCP only)")
        c.print()
        c.print(Text("  ✓ Both Claude Code and Codex CLI verified isolated (zero host tools).", style="green"))

    def draw_launch(c: Console) -> None:
        draw_doctor(c)
        c.print()
        c.print(
            Text(
                "$ uv run elves run --task-file examples/secret-santa.md --team claude:2,codex:1 --allow-contained --keep-alive 10",
                style="bold cyan",
            )
        )
        c.print()
        c.print("1/6 INIT · 0s ──────────────────────────────────────────────────────────────────────────")
        c.print(">> Job 20261210-1611Z-secret-santa-web-app-build-a-s (Claude): creating Santa's sandbox")
        c.print("   follow along in another terminal: uv run elves watch 20261210-1611Z-secret-santa-web-app-build-a-s")
        c.print("2/6 PLAN · 10s ─────────────────────────────────────────────────────────────────────────")
        c.print(">> Santa is planning with Claude (opus, effort medium)")
        c.print("   Plan attempt 1: 27s, 3,271 output tokens")
        c.print("   plan: 3 tasks for 3 elves, 1 parallel dependency wave")

    p1 = _render_terminal_frame(
        draw_doctor,
        work_dir / "scene2_a.png",
        work_dir,
        header_title="elves doctor · Brain Isolation Verification",
        badge="Offline auth + live doctor verified",
        cols=116,
        rows=24,
        scale=scale,
    )
    p2 = _render_terminal_frame(
        draw_launch,
        work_dir / "scene2_b.png",
        work_dir,
        header_title="elves run · Real Run #8 (claude:2, codex:1)",
        badge="Mixed Claude + Codex team launch",
        cols=116,
        rows=24,
        scale=scale,
    )
    return _slideshow_clip(
        [(p1, 5.5), (p2, 6.5)],
        work_dir / "scene2.mp4",
        work_dir,
        out_w=WIDTH * scale,
        out_h=HEIGHT * scale,
        crf=12 if scale > 1 else 19,
    )


def _build_scene_3_replay_run8(raw_dir: Path, work_dir: Path, *, scale: int = 1) -> Path:
    data = _load_replay_dict(raw_dir / "run8" / "replay.json")
    start_ms, end_ms = replay_time_bounds(data)

    # 16 key chronological moments from recorded Run #8 timestamps (40.0 s total -> 2.5 s per step).
    offsets_s = [
        4, 22, 42, 49, 64, 80, 102, 128,
        155, 178, 198, 225, 249, 256, 278, (end_ms - start_ms) / 1000.0,
    ]
    total_txt = format_elapsed((end_ms - start_ms) / 1000.0)

    def render_one(args: tuple[int, float]) -> tuple[Path, float]:
        idx, off_s = args
        at_ms = min(end_ms, start_ms + int(off_s * 1000))
        elapsed_txt = format_elapsed(max(0.0, (at_ms - start_ms) / 1000.0))
        banner = f"Replay of real run #8 (20x speed) · +{elapsed_txt} / {total_txt}"
        snap = snapshot_at(data, at_ms, speed=20.0, banner=banner)
        png = _render_terminal_frame(
            lambda c: c.print(render_watch_view(snap, chat_lines=8, height=34, live=True)),
            work_dir / f"scene3_{idx:02d}.png",
            work_dir,
            header_title="elves watch 20261210-1611Z-secret-santa-web-app-build-a-s --replay --speed 20",
            badge="Replay of real run #8 (20x speed)",
            badge_bg="#2b1b0e",
            badge_fg="#fb923c",
            cols=128,
            rows=35,
            scale=scale,
        )
        return png, 2.5

    with ThreadPoolExecutor(max_workers=6) as pool:
        frames = list(pool.map(render_one, enumerate(offsets_s)))
    return _slideshow_clip(
        frames,
        work_dir / "scene3.mp4",
        work_dir,
        out_w=WIDTH * scale,
        out_h=HEIGHT * scale,
        crf=12 if scale > 1 else 19,
    )


def _overlay_bars(
    title: str,
    badge: str,
    badge_bg: str,
    badge_fg: str,
    work_dir: Path,
    tag: str,
    *,
    scale: int = 1,
) -> tuple[Path, Path]:
    top_svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{TOP_BAR_H}" viewBox="0 0 {WIDTH} {TOP_BAR_H}">'
        f"{_studio_chrome_header(title, badge, badge_bg, badge_fg)}</svg>"
    )
    bot_svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{SUB_BAR_H}" viewBox="0 0 {WIDTH} {SUB_BAR_H}">'
        f'<rect width="{WIDTH}" height="{SUB_BAR_H}" fill="#070b14"/>'
        f'<line x1="0" y1="0" x2="{WIDTH}" y2="0" stroke="#1e293b" stroke-width="2"/></svg>'
    )
    top_s = work_dir / f"bar_top_{tag}.svg"
    bot_s = work_dir / f"bar_bot_{tag}.svg"
    top_p = work_dir / f"bar_top_{tag}.png"
    bot_p = work_dir / f"bar_bot_{tag}.png"
    top_s.write_text(top_svg, encoding="utf-8")
    bot_s.write_text(bot_svg, encoding="utf-8")
    _rsvg(top_s, top_p, WIDTH * scale, TOP_BAR_H * scale)
    _rsvg(bot_s, bot_p, WIDTH * scale, SUB_BAR_H * scale)
    return top_p, bot_p


def _build_report_scene(
    report_html: Path,
    work_dir: Path,
    *,
    tag: str,
    pan_start_y: int,
    pan_end_y: int,
    hold_top_s: float,
    pan_s: float,
    title: str,
    badge: str,
    scale: int = 1,
) -> Path:
    out_w, out_h = WIDTH * scale, HEIGHT * scale
    top_bar_h, bot_bar_h = TOP_BAR_H * scale, SUB_BAR_H * scale
    view_h = (HEIGHT - TOP_BAR_H - SUB_BAR_H) * scale
    dpr = 1.35 * scale
    inter_crf = 12 if scale > 1 else 19

    top_png = work_dir / f"{tag}_top.png"
    _run(
        [
            "google-chrome-stable",
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            f"--force-device-scale-factor={dpr:.2f}",
            "--window-size=1423,900",
            "--virtual-time-budget=2500",
            f"--screenshot={top_png}",
            f"file://{report_html.resolve()}",
        ]
    )

    shift_css = round(pan_start_y / 1.35)
    pan_travel = (pan_end_y - pan_start_y) * scale
    pan_win_css = math.ceil((pan_travel + view_h + 120) / dpr)
    shifted_html = work_dir / f"{tag}_shifted.html"
    src_html = report_html.read_text(encoding="utf-8")
    inject_css = f"<style>html{{background:var(--bg,#f7f3ea);}}body{{position:relative;top:-{shift_css}px!important;}}</style></head>"
    shifted_html.write_text(src_html.replace("</head>", inject_css, 1), encoding="utf-8")

    pan_png = work_dir / f"{tag}_pan.png"
    _run(
        [
            "google-chrome-stable",
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            f"--force-device-scale-factor={dpr:.2f}",
            f"--window-size=1423,{pan_win_css}",
            "--virtual-time-budget=2500",
            f"--screenshot={pan_png}",
            f"file://{shifted_html.resolve()}",
        ]
    )

    top_bar, bot_bar = _overlay_bars(title, badge, "#102838", "#7dd3fc", work_dir, tag, scale=scale)

    def render_window(src_png: Path, crop_expr_y: str, dur: float, out_mp4: Path) -> Path:
        _run(
            [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(src_png),
                "-i",
                str(top_bar),
                "-i",
                str(bot_bar),
                "-t",
                f"{dur:.3f}",
                "-r",
                str(FPS),
                "-filter_complex",
                f"[0:v]crop={out_w}:{view_h}:0:'{crop_expr_y}'[view];"
                f"color=c=#0b1220:s={out_w}x{out_h}:r={FPS}[base];"
                f"[base][view]overlay=0:{top_bar_h}[v1];"
                f"[v1][1:v]overlay=0:0[v2];"
                f"[v2][2:v]overlay=0:{out_h - bot_bar_h},format=yuv420p[out]",
                "-map",
                "[out]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                str(inter_crf),
                "-an",
                str(out_mp4),
            ]
        )
        return out_mp4

    part_top = render_window(top_png, "0", hold_top_s, work_dir / f"{tag}_top.mp4")
    # Smooth cosine-eased pan over the lower visual sections (Multi-model, Timeline, Board, Ownership, Merge Graph, QA)
    ease = f"0+({pan_travel})*(0.5-0.5*cos(PI*min(1,t/{pan_s:.3f})))"
    part_pan = render_window(pan_png, ease, pan_s, work_dir / f"{tag}_pan.mp4")

    concat_txt = work_dir / f"{tag}_concat.txt"
    concat_txt.write_text(f"file '{part_top.resolve()}'\nfile '{part_pan.resolve()}'\n", encoding="utf-8")
    out_mp4 = work_dir / f"{tag}.mp4"
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(out_mp4)])
    return out_mp4


def _build_scene_6_live_mock(raw_dir: Path, work_dir: Path, *, scale: int = 1) -> Path:
    out_w, out_h = WIDTH * scale, HEIGHT * scale
    inter_crf = 12 if scale > 1 else 19
    mock_summary = json.loads((raw_dir / "mock-summary.json").read_text(encoding="utf-8"))
    mock_run_lines = (raw_dir / "mock-run.txt").read_text(encoding="utf-8").splitlines()
    mock_ps_elves = (raw_dir / "mock-ps-elves.txt").read_text(encoding="utf-8").splitlines()
    mock_pull_lines = (raw_dir / "mock-pull.txt").read_text(encoding="utf-8").splitlines()
    app_url = str(mock_summary.get("app_url") or "")
    replay_path = raw_dir / "mock-replay.json"
    replay_job_id = (
        str(json.loads(replay_path.read_text(encoding="utf-8")).get("job_id") or "")
        if replay_path.is_file()
        else ""
    )
    bundle_parts = str(mock_summary.get("bundle_key") or "").split("/")
    bundle_job_id = bundle_parts[1] if len(bundle_parts) >= 2 and bundle_parts[0] == "jobs" else ""
    job_id = str(mock_summary.get("job_id") or replay_job_id or bundle_job_id)

    badge = "Live Archil run · mock elves (no LLM)"
    b_bg, b_fg = "#1d1838", "#c4b5fd"

    # 6a: Phase stream + mid-run `elves ps` showing 4 live Archil sandboxes
    def draw_6a(c: Console) -> None:
        c.print(
            Text(
                '$ uv run elves run "Build a tiny Secret Santa wish-list web app" --mock --elves 3 --keep-alive 2',
                style="bold cyan",
            )
        )
        for line in mock_run_lines[:24]:
            if line.strip():
                c.print(line)
        c.print()
        c.print(Text("$ uv run elves ps   # captured mid-run while elves work on Archil", style="bold cyan"))
        for line in mock_ps_elves:
            c.print(line)

    png_6a = _render_terminal_frame(
        draw_6a,
        work_dir / "scene6_a.png",
        work_dir,
        header_title="Live Archil Mock Run · Parallel Fork & Active Sandboxes",
        badge=badge,
        badge_bg=b_bg,
        badge_fg=b_fg,
        cols=116,
        rows=34,
        scale=scale,
    )

    # 6b: Summary box + crisp vector segno QR for the real Archil HTTPS URL
    summary_start = next((i for i, line in enumerate(mock_run_lines) if "Elves run summary" in line), 24)
    summary_end = next((i for i, line in enumerate(mock_run_lines[summary_start:], summary_start) if "QR         Scan" in line), len(mock_run_lines))
    qr = segno.make(app_url)
    qr_buf = io.BytesIO()
    qr.save(qr_buf, kind="svg", scale=7, border=2, dark="#0f172a", light="#ffffff", xmldecl=False)
    qr_svg = qr_buf.getvalue().decode("utf-8")
    _, _, qr_inner = _extract_rich_inner_svg(qr_svg)
    qr_panel = (
        '<rect x="1390" y="185" width="465" height="580" rx="20" fill="#111c33" stroke="#4ecdc4" stroke-width="2"/>'
        '<text x="1622" y="236" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="24" font-weight="700" fill="#f8fafc">Scan live Archil URL</text>'
        '<rect x="1472" y="268" width="300" height="300" rx="14" fill="#ffffff"/>'
        f'<g transform="translate(1485,281) scale(1.06)">{qr_inner}</g>'
        '<text x="1622" y="612" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#5eead4">Real HTTPS sandbox endpoint</text>'
        f'<text x="1622" y="646" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#cbd5e1">{escape(app_url[:42])}</text>'
        f'<text x="1622" y="672" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#cbd5e1">{escape(app_url[42:])}</text>'
        f'<text x="1622" y="724" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="19" font-weight="700" fill="#a7f3d0">Cost: ~$0.009 (2.7 sandbox-min)</text>'
    )

    def draw_6b(c: Console) -> None:
        c.print(Text(f"Summary box · {job_id}", style="bold green"))
        c.print()
        for line in mock_run_lines[summary_start:summary_end]:
            c.print(line)
        c.print("─" * 92)

    png_6b = _render_terminal_frame(
        draw_6b,
        work_dir / "scene6_b.png",
        work_dir,
        header_title="Live Archil Mock Run · Summary Box, HTTPS URLs & Scannable QR",
        badge=badge,
        badge_bg=b_bg,
        badge_fg=b_fg,
        cols=104,
        rows=24,
        right_panel_svg=qr_panel,
        right_panel_width=495,
        scale=scale,
    )

    # 6c: Live Chrome screenshot of mock-app-desktop.png + real curl JSON telemetry
    app_uri = _app_uri_for_slot(raw_dir / "mock-app-desktop.png", 1140, 726, scale, work_dir, "scene6c_app")
    items_json = (raw_dir / "mock-items.json").read_text(encoding="utf-8").strip()
    health_json = (raw_dir / "mock-health.json").read_text(encoding="utf-8").strip()
    svg_6c = f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <defs><clipPath id="liveAppClip"><rect x="64" y="168" width="1140" height="726" rx="14"/></clipPath></defs>
  <rect width="{WIDTH}" height="{HEIGHT}" fill="#0f172a"/>
  {_studio_chrome_header("Live Archil Mock Run · Real Public HTTPS App in Headless Chrome", badge, b_bg, b_fg)}
  <rect x="64" y="114" width="1140" height="44" rx="10" fill="#1e293b" stroke="#334155" stroke-width="1.5"/>
  <circle cx="90" cy="136" r="7" fill="#22c55e"/>
  <text x="112" y="143" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#cbd5e1">{escape(app_url)}</text>
  <image x="64" y="168" width="1140" height="726" clip-path="url(#liveAppClip)" preserveAspectRatio="xMidYMid slice" xlink:href="{app_uri}"/>

  <rect x="1238" y="114" width="618" height="780" rx="18" fill="#111c33" stroke="#334155" stroke-width="2"/>
  <text x="1272" y="166" font-family="Noto Sans, sans-serif" font-size="26" font-weight="800" fill="#5eead4">Verified Live HTTP Calls</text>
  <text x="1272" y="218" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#93c5fd">$ curl -sSf {escape(app_url[:24])}.../api/health</text>
  <rect x="1272" y="236" width="550" height="58" rx="10" fill="#09111f"/>
  <text x="1290" y="272" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#86efac">{escape(health_json[:52])}</text>

  <text x="1272" y="346" font-family="JetBrainsMono Nerd Font, monospace" font-size="17" fill="#93c5fd">$ curl -X POST .../api/items (2 wishes)</text>
  <rect x="1272" y="364" width="550" height="170" rx="10" fill="#09111f"/>
  <text x="1290" y="404" font-family="JetBrainsMono Nerd Font, monospace" font-size="17" fill="#f8fafc">HTTP 201 Created</text>
  <text x="1290" y="440" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#cbd5e1">• id: 1  &quot;Hand-knitted scarf for Santa&quot;</text>
  <text x="1290" y="472" font-family="JetBrainsMono Nerd Font, monospace" font-size="16" fill="#cbd5e1">• id: 2  &quot;Fresh gingerbread cookies&quot;</text>
  <text x="1290" y="508" font-family="JetBrainsMono Nerd Font, monospace" font-size="14" fill="#94a3b8">{escape(items_json[:46])}...</text>

  <rect x="1272" y="582" width="550" height="270" rx="14" fill="#17142b" stroke="#a78bfa" stroke-width="1.5"/>
  <text x="1302" y="628" font-family="Noto Sans, sans-serif" font-size="24" font-weight="700" fill="#ddd6fe">Honesty note: mock elves</text>
  <text x="1302" y="668" font-family="Noto Sans, sans-serif" font-size="20" fill="#cbd5e1">• Uses real Archil VMs + fork + disk</text>
  <text x="1302" y="704" font-family="Noto Sans, sans-serif" font-size="20" fill="#cbd5e1">• Scripted Node template (no LLM calls)</text>
  <text x="1302" y="740" font-family="Noto Sans, sans-serif" font-size="20" fill="#cbd5e1">• Real LLM outputs shown in Run #8 &amp; #10</text>
  <text x="1302" y="786" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#6ee7b7">Archil compute: ~$0.009 · 0 host writes</text>
  {_studio_footer_bar()}
</svg>"""
    svg_6c_path = work_dir / "scene6_c.svg"
    png_6c = work_dir / "scene6_c.png"
    svg_6c_path.write_text(svg_6c, encoding="utf-8")
    _rsvg(svg_6c_path, png_6c, width=out_w, height=out_h)

    # 6d: Safe `elves pull` (zero local code execution) + cleanup to 0 running sandboxes
    def draw_6d(c: Console) -> None:
        c.print(Text(f"$ uv run elves pull {job_id} ./pulled-mock", style="bold cyan"))
        for line in mock_pull_lines:
            c.print(line)
        c.print()
        c.print(Text(f"$ uv run elves cleanup --job {job_id}", style="bold cyan"))
        c.print("Deleted 1 sandbox(es).")
        c.print()
        c.print(Text("$ uv run elves ps", style="bold cyan"))
        c.print(Text("No sandboxes labelled app=elves in aws-us-east-1.", style="bold green"))

    png_6d = _render_terminal_frame(
        draw_6d,
        work_dir / "scene6_d.png",
        work_dir,
        header_title="Safe Git Bundle Pull (Zero Local Execution) & Sandbox Cleanup",
        badge=badge,
        badge_bg=b_bg,
        badge_fg=b_fg,
        cols=108,
        rows=26,
        scale=scale,
    )

    return _slideshow_clip(
        [(png_6a, 7.0), (png_6b, 7.0), (png_6c, 8.0), (png_6d, 6.0)],
        work_dir / "scene6.mp4",
        work_dir,
        out_w=out_w,
        out_h=out_h,
        crf=inter_crf,
    )


def _build_scene_7_security_and_results(work_dir: Path, *, scale: int = 1) -> Path:
    out_w, out_h = WIDTH * scale, HEIGHT * scale
    inter_crf = 12 if scale > 1 else 19
    # 7a: Updated docs/img/architecture.svg (rendered with Chrome so CSS custom properties resolve accurately)
    arch_svg = REPO_ROOT / "docs" / "img" / "architecture.svg"
    arch_png = work_dir / "arch_diagram.png"
    _run(
        [
            "google-chrome-stable",
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            f"--force-device-scale-factor={1.24 * scale:.2f}",
            "--window-size=1000,600",
            "--default-background-color=0f172a",
            f"--screenshot={arch_png}",
            f"file://{arch_svg.resolve()}",
        ]
    )
    arch_uri = _b64_png(arch_png)
    svg_7a = f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <rect width="{WIDTH}" height="{HEIGHT}" fill="#0f172a"/>
  {_studio_chrome_header("Security Architecture · Brains Isolated, Hands in Archil", "Claude + Codex both isolated", "#132e24", "#6ee7b7")}
  <image x="60" y="138" width="1240" height="744" xlink:href="{arch_uri}"/>
  <g transform="translate(1332, 138)">
    <rect width="528" height="744" rx="18" fill="#111c33" stroke="#334155" stroke-width="2"/>
    <text x="32" y="54" font-family="Noto Sans, sans-serif" font-size="28" font-weight="800" fill="#5eead4">Zero Local Execution</text>
    <text x="32" y="106" font-family="Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f8fafc">• Claude Code (isolated)</text>
    <text x="48" y="138" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">--tools &quot;&quot; + --strict-mcp-config</text>
    <text x="48" y="166" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">0 local tools; claude.ai login only</text>

    <text x="32" y="226" font-family="Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f8fafc">• Codex CLI (isolated)</text>
    <text x="48" y="258" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">Stripped -c model_catalog_json</text>
    <text x="48" y="286" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">10 --disable flags + -s read-only</text>
    <text x="48" y="314" font-family="Noto Sans, sans-serif" font-size="18" fill="#6ee7b7">Live doctor: 0 local / 2 MCP calls</text>

    <text x="32" y="374" font-family="Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f8fafc">• Per-job /workshop mount</text>
    <text x="48" y="406" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">SandboxMountSpec subdirectory</text>
    <text x="48" y="434" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">masks other jobs on shared disk</text>

    <text x="32" y="494" font-family="Noto Sans, sans-serif" font-size="21" font-weight="700" fill="#f8fafc">• Clean keys &amp; safe pull</text>
    <text x="48" y="526" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">Secrets scrubbed from brain env</text>
    <text x="48" y="554" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">0600 child.env + hooks disabled</text>

    <rect x="32" y="608" width="464" height="100" rx="12" fill="#0d2a24" stroke="#2dd4bf" stroke-width="1.5"/>
    <text x="264" y="648" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="20" font-weight="700" fill="#6ee7b7">Archil TTL + label cleanup</text>
    <text x="264" y="682" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="18" fill="#cbd5e1">1800+ offline &amp; Hypothesis tests pass</text>
  </g>
  {_studio_footer_bar()}
</svg>"""
    svg_7a_path = work_dir / "scene7_a.svg"
    png_7a = work_dir / "scene7_a.png"
    svg_7a_path.write_text(svg_7a, encoding="utf-8")
    _rsvg(svg_7a_path, png_7a, width=out_w, height=out_h)

    # 7b: 10/10 verified live runs summary table matching README.md / docs/RESULTS.md
    rows = [
        ("Baseline", "Secret Santa", "claude:3 (create)", "380.0s", "0 / 0", "PASS", "-", "~$0.072"),
        ("#1", "Secret Santa", "claude:3 (create)", "226.4s", "0 / 0", "PASS", "52/52", "-"),
        ("#2", "North Pole DAG", "claude:3,codex:3 (create)", "678.0s", "0 / 0", "PASS", "152/152", "-"),
        ("#3", "North Pole DAG", "claude:3,codex:3 (create)", "677.1s", "0 / 0", "PASS", "134/134", "-"),
        ("#4", "Secret Santa", "claude:3 (fork)", "814.0s", "0 / 0", "PASS", "68/68", "~$0.164"),
        ("#5", "North Pole Dashboard", "claude:3,codex:3 (fork)", "1912.9s", "0 / 0", "56/0/0", "143/143", "~$0.682"),
        ("#6", "Todo REST API", "claude:3 (fork)", "724.0s", "0 / 0", "28/0/0", "104/104", "~$0.145"),
        ("#7", "Secret Santa", "claude:2,codex:1 (fork)", "364.7s", "0 / 0", "24/0/0", "68/68", "~$0.069"),
        ("#8 *", "Secret Santa (Wave 1)", "claude:2,codex:1 (fork 8.8s)", "300.7s", "0 / 0", "30/0/0 · 11/11 HTTP", "65/65", "~$0.054"),
        ("#9 *", "Todo REST API (Wave 1)", "claude:3 (fork 8.8s)", "238.2s", "0 / 0", "28/0/0 · 16/16 HTTP", "92/92", "~$0.041"),
        ("#10 *", "North Pole (Wave 1)", "claude:3,codex:3 (fork 8.8s)", "921.7s", "0 / 0", "51/0/0 · 24/24 HTTP", "138/138", "~$0.312"),
    ]
    row_svgs: list[str] = []
    for i, r in enumerate(rows):
        y = 224 + i * 54
        is_latest = "*" in r[0]
        fill = "#132a36" if is_latest else ("#111a2e" if i % 2 == 0 else "#0d1526")
        txt_c = "#6ee7b7" if is_latest else "#e2e8f0"
        row_svgs.append(
            f'<rect x="72" y="{y - 33}" width="1776" height="48" rx="8" fill="{fill}"/>'
            f'<text x="96" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" font-weight="700" fill="{txt_c}">{escape(r[0])}</text>'
            f'<text x="230" y="{y}" font-family="Noto Sans, sans-serif" font-size="19" fill="{txt_c}">{escape(r[1])}</text>'
            f'<text x="530" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="17" fill="#cbd5e1">{escape(r[2])}</text>'
            f'<text x="910" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="{txt_c}">{escape(r[3])}</text>'
            f'<text x="1040" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#86efac">{escape(r[4])}</text>'
            f'<text x="1180" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="17" fill="{txt_c}">{escape(r[5])}</text>'
            f'<text x="1505" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" fill="#cbd5e1">{escape(r[6])}</text>'
            f'<text x="1665" y="{y}" font-family="JetBrainsMono Nerd Font, monospace" font-size="18" font-weight="700" fill="#fde68a">{escape(r[7])}</text>'
        )

    svg_7b = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <rect width="{WIDTH}" height="{HEIGHT}" fill="#0f172a"/>
  {_studio_chrome_header("Verified Live Benchmarks on Archil (docs/RESULTS.md)", "10 / 10 real runs done · 0 conflicts", "#132e24", "#6ee7b7")}
  <text x="72" y="124" font-family="Noto Sans, sans-serif" font-size="28" font-weight="800" fill="#f8fafc">All Live Claude + Codex Archil Runs (* Wave 1 Parallel Soft Handoffs + HTTP Acceptance)</text>
  <rect x="72" y="144" width="1776" height="42" rx="8" fill="#1e293b"/>
  <text x="96" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Run</text>
  <text x="230" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Task</text>
  <text x="530" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Team &amp; Spawn</text>
  <text x="910" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Total</text>
  <text x="1040" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Confl/Rep</text>
  <text x="1180" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Tests &amp; HTTP Acceptance</text>
  <text x="1505" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">QA</text>
  <text x="1665" y="172" font-family="Noto Sans, sans-serif" font-size="18" font-weight="700" fill="#94a3b8">Archil Est.</text>
  {"".join(row_svgs)}
  <text x="72" y="844" font-family="Noto Sans, sans-serif" font-size="19" fill="#94a3b8">Wave 1 soft handoffs cut Todo API wall clock 3.04x (#9 vs #6) and North Pole 2.07x (#10 vs #5). 0 host writes across all runs.</text>
  {_studio_footer_bar()}
</svg>"""
    svg_7b_path = work_dir / "scene7_b.svg"
    png_7b = work_dir / "scene7_b.png"
    svg_7b_path.write_text(svg_7b, encoding="utf-8")
    _rsvg(svg_7b_path, png_7b, width=out_w, height=out_h)

    return _slideshow_clip(
        [(png_7a, 13.0), (png_7b, 13.0)],
        work_dir / "scene7.mp4",
        work_dir,
        out_w=out_w,
        out_h=out_h,
        crf=inter_crf,
    )


def _build_scene_8_end(work_dir: Path, *, scale: int = 1) -> Path:
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">
  <defs>
    <linearGradient id="ebg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#090f1e"/>
      <stop offset="55%" stop-color="#141e38"/>
      <stop offset="100%" stop-color="#0d2629"/>
    </linearGradient>
  </defs>
  <rect width="{WIDTH}" height="{HEIGHT}" fill="url(#ebg)"/>
  {_studio_chrome_header("Elves · Open Source (MIT)", "@archildata · #ArchilHolidayHack", "#132e24", "#6ee7b7")}
  <text x="960" y="270" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="84" font-weight="800" fill="#ffffff">Elves</text>
  <text x="960" y="346" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="36" font-weight="700" fill="#5eead4">Brains on your laptop. Hands in Archil sandboxes.</text>

  <rect x="400" y="420" width="1120" height="230" rx="20" fill="#0f172a" stroke="#334155" stroke-width="2"/>
  <text x="456" y="486" font-family="JetBrainsMono Nerd Font, monospace" font-size="25" font-weight="700" fill="#93c5fd">git clone https://github.com/ph56jk/elves &amp;&amp; cd elves</text>
  <text x="456" y="542" font-family="JetBrainsMono Nerd Font, monospace" font-size="25" fill="#e2e8f0">uv sync &amp;&amp; cp .env.example .env &amp;&amp; uv run elves init</text>
  <text x="456" y="598" font-family="JetBrainsMono Nerd Font, monospace" font-size="25" fill="#6ee7b7">./demo.sh --mock   # or ./demo.sh with Claude Code</text>

  <text x="960" y="756" text-anchor="middle" font-family="Noto Sans, sans-serif" font-size="34" font-weight="800" fill="#f8fafc">github.com/ph56jk/elves</text>
  <text x="960" y="814" text-anchor="middle" font-family="JetBrainsMono Nerd Font, monospace" font-size="26" fill="#7dd3fc">@archildata   ·   #ArchilHolidayHack   ·   Built Dec 2026</text>
  {_studio_footer_bar()}
</svg>"""
    svg_path = work_dir / "scene8.svg"
    png_path = work_dir / "scene8.png"
    svg_path.write_text(svg, encoding="utf-8")
    _rsvg(svg_path, png_path, width=WIDTH * scale, height=HEIGHT * scale)
    return _still_clip(
        png_path,
        12.0,
        work_dir / "scene8.mp4",
        out_w=WIDTH * scale,
        out_h=HEIGHT * scale,
        crf=12 if scale > 1 else 19,
    )


# ----------------------------------------------------------------------------- packaging outputs


def _burn_subtitles_and_encode(
    clips: list[Path],
    srt_path: Path,
    out_mp4: Path,
    work_dir: Path,
    *,
    crf: int = 20,
    preset: str = "medium",
    profile: str | None = None,
    audio_bitrate: str = "128k",
) -> Path:
    concat_file = work_dir / f"{out_mp4.stem}_concat.txt"
    concat_file.write_text("".join(f"file '{p.resolve()}'\n" for p in clips), encoding="utf-8")
    raw_mp4 = work_dir / f"{out_mp4.stem}_raw.mp4"
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(raw_mp4)])

    # Escape single quotes and colons for ffmpeg subtitles filter argument
    escaped_srt = str(srt_path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    style = (
        "FontName=Noto Sans,FontSize=15,PrimaryColour=&H00FFFFFF,"
        "BackColour=&H90070B14,BorderStyle=4,Outline=1,Shadow=0,MarginV=6,Alignment=2"
    )
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_mp4),
        "-f",
        "lavfi",
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf",
        f"subtitles='{escaped_srt}':force_style='{style}'",
        "-c:v",
        "libx264",
    ]
    if profile:
        cmd.extend(["-profile:v", profile])
    cmd.extend(
        [
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    _run(cmd)
    return out_mp4


def _build_teaser_mp4(
    work_dir: Path,
    out_mp4: Path,
    *,
    crf: int = 20,
    preset: str = "medium",
    profile: str | None = None,
    audio_bitrate: str = "128k",
) -> Path:
    # 24 s punchy highlight reel from already rendered PNGs (downscales 4K PNGs cleanly with Lanczos)
    teaser_frames = [
        (work_dir / "scene1.png", 4.0),
        (work_dir / "scene3_06.png", 4.0),
        (work_dir / "scene3_14.png", 4.0),
        (work_dir / "scene4_pan_thumb.png" if (work_dir / "scene4_pan_thumb.png").exists() else work_dir / "scene7_a.png", 4.0),
        (work_dir / "scene6_c.png", 4.5),
        (work_dir / "scene8.png", 3.5),
    ]
    teaser_srt = work_dir / "teaser.srt"
    teaser_srt.write_text(
        "\n".join(
            [
                "1\n00:00:00,000 --> 00:00:04,000\nOne command. Claude + Codex elves build & ship inside Archil sandboxes.\n",
                "2\n00:00:04,000 --> 00:00:12,000\nReplay #8: Santa forks 3 sandboxes in 8.8s; 30 tests & 65 QA checks pass.\n",
                "3\n00:00:12,000 --> 00:00:16,000\nClaude + Codex both isolated: 0 local tools, 0 host writes, 1 shared disk.\n",
                "4\n00:00:16,000 --> 00:00:20,500\nLive Archil app + 7-day HTML report share link + safe git bundle pull.\n",
                "5\n00:00:20,500 --> 00:00:24,000\ngithub.com/ph56jk/elves · @archildata #ArchilHolidayHack\n",
            ]
        ),
        encoding="utf-8",
    )
    raw_clip = _slideshow_clip(
        teaser_frames,
        work_dir / "teaser_base.mp4",
        work_dir,
        out_w=WIDTH,
        out_h=HEIGHT,
        crf=12 if crf <= 16 else 19,
    )
    return _burn_subtitles_and_encode(
        [raw_clip],
        teaser_srt,
        out_mp4,
        work_dir,
        crf=crf,
        preset=preset,
        profile=profile,
        audio_bitrate=audio_bitrate,
    )


def _build_demo_gif(work_dir: Path, gif_out: Path) -> Path:
    gif_frames = [
        (work_dir / "scene1.png", 1.8),
        (work_dir / "scene2_a.png", 1.5),
        (work_dir / "scene3_02.png", 1.4),
        (work_dir / "scene3_06.png", 1.5),
        (work_dir / "scene3_10.png", 1.4),
        (work_dir / "scene3_14.png", 1.6),
        (work_dir / "scene6_b.png", 1.6),
        (work_dir / "scene6_c.png", 1.8),
        (work_dir / "scene7_a.png", 1.6),
    ]
    clip = _slideshow_clip(gif_frames, work_dir / "gif_source.mp4", work_dir)
    palette = work_dir / "gif_palette.png"
    gif_out.parent.mkdir(parents=True, exist_ok=True)
    for scale_w, fps in ((960, 10), (800, 8), (680, 7)):
        _run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(clip),
                "-vf",
                f"fps={fps},scale={scale_w}:-1:flags=lanczos,palettegen=stats_mode=diff",
                str(palette),
            ]
        )
        _run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(clip),
                "-i",
                str(palette),
                "-lavfi",
                f"fps={fps},scale={scale_w}:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4",
                str(gif_out),
            ]
        )
        if gif_out.stat().st_size <= MAX_GIF_BYTES:
            return gif_out
    raise RuntimeError(f"demo.gif remained larger than {MAX_GIF_BYTES} bytes ({gif_out.stat().st_size} bytes)")


def _extract_review_frames(demo_mp4: Path, frames_dir: Path) -> list[Path]:
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("frame-*.png"):
        old.unlink()
    stamps = [3.0, 14.0, 34.0, 68.0, 92.0, 112.0, 120.0, 136.0, 149.0, 162.0]
    extracted: list[Path] = []
    for idx, ts in enumerate(stamps, start=1):
        out_png = frames_dir / f"frame-{idx:02d}.png"
        _run(["ffmpeg", "-y", "-ss", f"{ts:.1f}", "-i", str(demo_mp4), "-frames:v", "1", str(out_png)])
        extracted.append(out_png)
    return extracted


def build_profile(raw_dir: Path, out_dir: Path, gif_out: Path, *, mode: str = "standard") -> None:
    is_master = mode == "master"
    scale = 2 if is_master else 1
    out_dir.mkdir(parents=True, exist_ok=True)
    thumb_name = "thumbnail-2560.png" if is_master else "thumbnail.png"
    thumb_w, thumb_h = (2560, 1440) if is_master else (1280, 720)
    thumb_png = _rsvg(REPO_ROOT / "docs" / "video" / "thumbnail.svg", out_dir / thumb_name, width=thumb_w, height=thumb_h)

    with tempfile.TemporaryDirectory(prefix=f"elves-video-{mode}-") as tmp:
        work = Path(tmp)
        s1 = _build_scene_1_hook(raw_dir, work, scale=scale)
        s2 = _build_scene_2_doctor_and_run(raw_dir, work, scale=scale)
        s3 = _build_scene_3_replay_run8(raw_dir, work, scale=scale)
        s4 = _build_report_scene(
            raw_dir / "run8" / "report.html",
            work,
            tag="scene4",
            pan_start_y=2920,
            pan_end_y=5450,
            hold_top_s=4.5,
            pan_s=21.5,
            title="Real Run #8 HTML Report · Secret Santa (claude:2, codex:1)",
            badge="Real run #8 HTML report (7-day Archil share)",
            scale=scale,
        )
        # Capture one static still from mid-Timeline of Run #8 report for the X teaser reel
        _run(["ffmpeg", "-y", "-ss", "8.0", "-i", str(s4), "-frames:v", "1", str(work / "scene4_pan_thumb.png")])

        s5 = _build_report_scene(
            raw_dir / "run10" / "report.html",
            work,
            tag="scene5",
            pan_start_y=7030,
            pan_end_y=9900,
            hold_top_s=4.0,
            pan_s=14.0,
            title="Real Run #10 Report · 8-Package North Pole (claude:3, codex:3)",
            badge="Real run #10 report · 6 elves (claude:3, codex:3)",
            scale=scale,
        )
        s6 = _build_scene_6_live_mock(raw_dir, work, scale=scale)
        s7 = _build_scene_7_security_and_results(work, scale=scale)
        s8 = _build_scene_8_end(work, scale=scale)

        demo_name = "elves-demo-4k.mp4" if is_master else "elves-demo.mp4"
        teaser_name = "teaser-hq.mp4" if is_master else "teaser.mp4"
        demo_mp4 = _burn_subtitles_and_encode(
            [s1, s2, s3, s4, s5, s6, s7, s8],
            REPO_ROOT / "docs" / "video" / "subtitles.srt",
            out_dir / demo_name,
            work,
            crf=14 if is_master else 20,
            preset="slow" if is_master else "medium",
            profile="high" if is_master else None,
            audio_bitrate="192k" if is_master else "128k",
        )
        teaser_mp4 = _build_teaser_mp4(
            work,
            out_dir / teaser_name,
            crf=16 if is_master else 20,
            preset="slow" if is_master else "medium",
            profile="high" if is_master else None,
            audio_bitrate="192k" if is_master else "128k",
        )
        demo_gif = _build_demo_gif(work, gif_out) if not is_master else None
        frames = _extract_review_frames(demo_mp4, out_dir / "frames")

    print(f"Built {thumb_png} ({thumb_png.stat().st_size // 1024} KB)")
    print(f"Built {demo_mp4} ({demo_mp4.stat().st_size // 1024} KB)")
    print(f"Built {teaser_mp4} ({teaser_mp4.stat().st_size // 1024} KB)")
    if demo_gif is not None:
        print(f"Built {demo_gif} ({demo_gif.stat().st_size // 1024} KB)")
    print(f"Extracted {len(frames)} review frames into {out_dir / 'frames'}")


def build_all(raw_dir: Path, out_dir: Path, gif_out: Path) -> None:
    build_profile(raw_dir, out_dir, gif_out, mode="standard")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Elves demo MP4, teaser MP4, thumbnail PNG, and README GIF.")
    parser.add_argument("--raw-dir", type=Path, default=REPO_ROOT / "out" / "video" / "raw")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "out" / "video")
    parser.add_argument("--gif-out", type=Path, default=REPO_ROOT / "docs" / "img" / "demo.gif")
    parser.add_argument("--profile", choices=["standard", "master", "all"], default="standard")
    args = parser.parse_args()

    required_tools = ["ffmpeg", "ffprobe", "rsvg-convert", "google-chrome-stable"]
    if args.profile in ("master", "all"):
        required_tools.append("magick")
    for tool in required_tools:
        if shutil.which(tool) is None:
            raise SystemExit(f"Required tool not found on PATH: {tool}")
    if not (args.raw_dir / "run8" / "replay.json").is_file():
        raise SystemExit(f"Missing exported raw captures under {args.raw_dir}")

    # Touch unused import cleanly if needed: print_run_summary can also be used by custom terminal helpers
    _ = print_run_summary
    profiles = ["standard", "master"] if args.profile == "all" else [args.profile]
    for mode in profiles:
        build_profile(args.raw_dir, args.out_dir, args.gif_out, mode=mode)


if __name__ == "__main__":
    main()
