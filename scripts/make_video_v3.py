"""Render Elves video v3 (36 s): 4K + 1080p landscape, 1080x1920 vertical, thumbnail and a review contact sheet.

Reuses the Video 2.0 pipeline in ``scripts/make_video.py`` (headless Chrome CDP -> ffmpeg, ``xfade`` crossfades,
original music from ``scripts/make_audio.py``); the scenes live in ``scripts/video_v3_scenes.py``.

    uv run python scripts/make_video_v3.py --only preview     # fast 1080p check + contact sheet
    uv run python scripts/make_video_v3.py --only all         # every deliverable
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import shutil
import sys
import time

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
for p in (str(REPO_ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

from make_video import (  # noqa: E402
    _cached_clip_ok,
    _run,
    build_1080p_downscale_command,
    build_master_mux_command,
    generate_audio_track,
    render_html_sequence_to_mp4,
    render_html_to_png,
)
from video_v3_scenes import (  # noqa: E402
    FPS,
    HEIGHT,
    PORTRAIT_HEIGHT,
    PORTRAIT_WIDTH,
    SCENE_SPECS,
    SCENE_TRANSITIONS,
    TOTAL_S,
    WIDTH,
    XFADE_S,
    build_scene_html,
    build_thumbnail_html,
    srt_text,
)


def render_scenes(out_dir: Path, *, portrait: bool, scale: int, workers: int, tag: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    lw, lh = (PORTRAIT_WIDTH, PORTRAIT_HEIGHT) if portrait else (WIDTH, HEIGHT)

    def one(spec) -> Path:
        out = out_dir / f"{tag}_{spec.index:02d}_{spec.slug}.mp4"
        if _cached_clip_ok(out, spec.render_duration_s):
            print(f"[{tag}] scene {spec.index} {spec.slug}: cached", flush=True)
            return out
        partial = out_dir / f".{out.name}.part.mp4"
        t0 = time.monotonic()
        render_html_sequence_to_mp4(
            build_scene_html(spec.index, portrait=portrait),
            partial,
            duration_s=spec.render_duration_s,
            fps=FPS,
            logical_w=lw,
            logical_h=lh,
            scale=scale,
            crf=10 if scale > 1 else 12,
            preset="veryfast",
            threads=3,
        )
        os.replace(partial, out)
        print(f"[{tag}] scene {spec.index} {spec.slug}: {time.monotonic() - t0:.0f}s", flush=True)
        return out

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(one, SCENE_SPECS))


def mux(clips: list[Path], audio: Path | None, out: Path, *, crf: int, level: str | None) -> Path:
    _run(
        build_master_mux_command(
            clips,
            [s.duration_s for s in SCENE_SPECS],
            XFADE_S,
            audio,
            out,
            crf=crf,
            preset="slow",
            profile="high",
            level=level,
            transitions=SCENE_TRANSITIONS,
        )
    )
    return out


def contact_sheet(video: Path, out_jpg: Path, *, cols: int = 4, every_s: float = 2.25) -> Path:
    n = int(TOTAL_S // every_s)
    rows = (n + cols - 1) // cols
    _run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(video),
            "-vf", f"fps=1/{every_s},scale=640:-1,tile={cols}x{rows}:padding=6:color=0x222222",
            "-frames:v", "1", "-q:v", "3", str(out_jpg),
        ]
    )
    return out_jpg


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "out" / "video")
    ap.add_argument("--only", choices=["preview", "main", "vertical", "thumb", "all"], default="preview")
    ap.add_argument("--max-workers", type=int, default=2)
    ap.add_argument("--skip-audio", action="store_true")
    args = ap.parse_args()
    for tool in ("ffmpeg", "google-chrome-stable"):
        if shutil.which(tool) is None:
            raise SystemExit(f"Required tool not found on PATH: {tool}")

    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (REPO_ROOT / "docs" / "video" / "subtitles-v3.srt").write_text(srt_text(), encoding="utf-8")
    cache = out / "_cache_v3"
    audio = None
    if args.only != "thumb":
        audio = generate_audio_track(
            out / "elves-demo-v3-audio.m4a", profile="full", duration_s=TOTAL_S, skip_audio=args.skip_audio
        )

    if args.only == "preview":
        clips = render_scenes(cache / "preview", portrait=False, scale=1, workers=args.max_workers, tag="prev")
        video = mux(clips, audio, out / "elves-demo-v3-preview.mp4", crf=20, level=None)
        print(contact_sheet(video, out / "elves-demo-v3-sheet.jpg"))
        vclips = render_scenes(cache / "pvert", portrait=True, scale=1, workers=args.max_workers, tag="pvert")
        vvideo = mux(vclips, audio, out / "elves-demo-v3-vertical-preview.mp4", crf=20, level=None)
        print(contact_sheet(vvideo, out / "elves-demo-v3-vertical-sheet.jpg", cols=6, every_s=2.25))
        return
    if args.only in ("main", "all"):
        clips = render_scenes(cache / "main4k", portrait=False, scale=2, workers=args.max_workers, tag="4k")
        v4k = mux(clips, audio, out / "elves-demo-v3-4k.mp4", crf=14, level="5.1")
        _run(build_1080p_downscale_command(v4k, out / "elves-demo-v3-1080p.mp4"))
        contact_sheet(out / "elves-demo-v3-1080p.mp4", out / "elves-demo-v3-sheet.jpg")
    if args.only in ("vertical", "all"):
        clips = render_scenes(cache / "vert", portrait=True, scale=1, workers=args.max_workers, tag="vert")
        mux(clips, audio, out / "elves-demo-v3-vertical.mp4", crf=16, level=None)
    if args.only in ("thumb", "all"):
        html = build_thumbnail_html()
        render_html_to_png(html, out / "thumbnail-v3.png", logical_w=1280, logical_h=720, scale=1)
        render_html_to_png(html, out / "thumbnail-v3-2560.png", logical_w=1280, logical_h=720, scale=2)
    for f in sorted(out.glob("*v3*")):
        if f.is_file():
            print(f"{f} ({f.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
