"""Minimal Tech Video 2.0 renderer for Elves (4K, 1080p, X teaser, 9:16 vertical, thumbnails, GIF, frame sheet).

Renders deterministic HTML5/CSS/SVG scenes at 30 fps via headless Google Chrome CDP
(``websockets.sync.client`` + ``Emulation.setDeviceMetricsOverride`` + ``Page.captureScreenshot``)
piped straight into ``ffmpeg`` ``image2pipe``, crossfades scenes with ``xfade``, and muxes
original mastered audio synthesized lazily via ``scripts/make_audio.py``.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.request

from websockets.sync.client import connect

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from video_v2_scenes import (  # noqa: E402
    FPS,
    HEIGHT,
    PORTRAIT_HEIGHT,
    PORTRAIT_WIDTH,
    SCENE_SPECS,
    SCENE_TRANSITIONS,
    TEASER_CUTS,
    TEASER_SUBTITLES,
    TEASER_XFADE_S,
    WIDTH,
    XFADE_S,
    SceneSpec,
    build_gif_loop_html,
    build_scene_html,
    build_teaser_cut_html,
    build_thumbnail_html,
    parse_srt,
)

MAX_GIF_BYTES = 5 * 1024 * 1024
HERO_MOMENTS: tuple[tuple[str, float], ...] = (
    ("hero_01_fork.jpg", 3.2),
    ("hero_02_arch.jpg", 6.8),
    ("hero_03_mentions.jpg", 11.8),
    ("hero_04_swimlane.jpg", 16.6),
    ("hero_05_phone.jpg", 20.6),
    ("hero_06_bars.jpg", 24.8),
)


def _run(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1400:]
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{tail}")
    return proc


def _ffprobe_duration(media_path: Path) -> float:
    proc = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
    )
    return float(proc.stdout.strip())


def build_chrome_cdp_command(
    html_path: Path,
    prof_dir: Path,
    *,
    logical_w: int,
    logical_h: int,
    scale: int,
) -> list[str]:
    """Build headless Chrome CDP launch command for exact pixel-scaled capture."""
    return [
        "google-chrome-stable",
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-scrollbars",
        "--remote-debugging-port=0",
        f"--user-data-dir={prof_dir}",
        f"--window-size={logical_w},{logical_h}",
        f"--force-device-scale-factor={scale}",
        f"file://{html_path.resolve()}",
    ]


def build_image2pipe_ffmpeg_command(
    out_mp4: Path,
    *,
    fps: int = FPS,
    crf: int = 10,
    preset: str = "veryfast",
    threads: int = 3,
) -> list[str]:
    """Build ``ffmpeg`` command reading raw PNG frames from stdin."""
    return [
        "ffmpeg",
        "-y",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-framerate",
        str(fps),
        "-i",
        "-",
        "-threads",
        str(threads),
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-x264-params",
        "rc-lookahead=15:ref=2",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(out_mp4),
    ]


def wait_for_cdp_ws_url(
    prof_dir: Path,
    chrome_proc: subprocess.Popen[bytes],
    *,
    timeout_s: float = 15.0,
) -> str:
    """Wait for Chrome's ``DevToolsActivePort`` and resolve the page WebSocket URL."""
    dap_path = prof_dir / "DevToolsActivePort"
    deadline = time.monotonic() + timeout_s
    port: int | None = None
    while time.monotonic() < deadline:
        if chrome_proc.poll() is not None:
            raise RuntimeError(f"Chrome exited early with code {chrome_proc.returncode}")
        if dap_path.is_file():
            lines = dap_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines and lines[0].strip().isdigit():
                port = int(lines[0].strip())
                break
        time.sleep(0.05)

    if port is None:
        raise RuntimeError("Timed out waiting for Chrome DevToolsActivePort")

    list_url = f"http://127.0.0.1:{port}/json/list"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(list_url, timeout=2.0) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return str(target["webSocketDebuggerUrl"])
        except Exception:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"Timed out resolving CDP page WebSocket URL on port {port}")


def _cdp_call(ws: Any, msg_id: int, method: str, params: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    cid = msg_id
    ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
    while True:
        resp = json.loads(ws.recv())
        if resp.get("id") == cid:
            if "error" in resp:
                raise RuntimeError(f"CDP {method} failed: {resp['error']}")
            return cid + 1, resp.get("result") or {}


def _terminate_chrome(chrome_proc: subprocess.Popen[bytes]) -> None:
    if chrome_proc.poll() is not None:
        return
    try:
        os.killpg(chrome_proc.pid, signal.SIGTERM)
    except OSError:
        chrome_proc.terminate()
    try:
        chrome_proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(chrome_proc.pid, signal.SIGKILL)
        except OSError:
            chrome_proc.kill()
        chrome_proc.wait(timeout=3.0)


def render_html_sequence_to_mp4(
    html_text: str,
    out_mp4: Path,
    *,
    duration_s: float,
    fps: int = FPS,
    logical_w: int = WIDTH,
    logical_h: int = HEIGHT,
    scale: int = 2,
    crf: int = 10,
    preset: str = "veryfast",
    threads: int = 3,
) -> Path:
    """Render deterministic ``window.__setT(t)`` frames in Chrome CDP into ``out_mp4``."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    total_frames = max(1, round(duration_s * fps))
    with tempfile.TemporaryDirectory(prefix="elves-cdp-", ignore_cleanup_errors=True) as tmp:
        tmp_dir = Path(tmp)
        html_path = tmp_dir / "scene.html"
        prof_dir = tmp_dir / "chrome-prof"
        prof_dir.mkdir()
        html_path.write_text(html_text, encoding="utf-8")

        ffmpeg_log = tmp_dir / "ffmpeg.log"
        ffmpeg_cmd = build_image2pipe_ffmpeg_command(out_mp4, fps=fps, crf=crf, preset=preset, threads=threads)
        chrome_cmd = build_chrome_cdp_command(
            html_path,
            prof_dir,
            logical_w=logical_w,
            logical_h=logical_h,
            scale=scale,
        )
        with ffmpeg_log.open("wb") as log_fh:
            ffmpeg_proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=log_fh,
            )
            chrome_proc = subprocess.Popen(
                chrome_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                ws_url = wait_for_cdp_ws_url(prof_dir, chrome_proc)
                with connect(ws_url, max_size=64 * 1024 * 1024) as ws:
                    mid = 1
                    mid, _ = _cdp_call(
                        ws,
                        mid,
                        "Emulation.setDeviceMetricsOverride",
                        {"width": logical_w, "height": logical_h, "deviceScaleFactor": scale, "mobile": False},
                    )
                    mid, _ = _cdp_call(
                        ws,
                        mid,
                        "Runtime.evaluate",
                        {"expression": "document.fonts.ready", "awaitPromise": True},
                    )
                    assert ffmpeg_proc.stdin is not None
                    for idx in range(total_frames):
                        t_sec = idx / fps
                        mid, _ = _cdp_call(
                            ws,
                            mid,
                            "Runtime.evaluate",
                            {"expression": f"window.__setT({t_sec:.6f})"},
                        )
                        mid, shot = _cdp_call(
                            ws,
                            mid,
                            "Page.captureScreenshot",
                            {"format": "png", "fromSurface": True, "optimizeForSpeed": True},
                        )
                        try:
                            ffmpeg_proc.stdin.write(base64.b64decode(shot["data"]))
                        except BrokenPipeError as exc:
                            try:
                                ffmpeg_proc.stdin.close()
                            except OSError:
                                pass
                            ffmpeg_proc.wait(timeout=5.0)
                            tail = ffmpeg_log.read_text(encoding="utf-8", errors="replace")[-1400:]
                            raise RuntimeError(
                                f"ffmpeg pipe broke at frame {idx}/{total_frames} (rc={ffmpeg_proc.returncode}):\n{tail}"
                            ) from exc
                assert ffmpeg_proc.stdin is not None
                ffmpeg_proc.stdin.flush()
                ffmpeg_proc.stdin.close()
                rc = ffmpeg_proc.wait()
                if rc != 0:
                    tail = ffmpeg_log.read_text(encoding="utf-8", errors="replace")[-1400:]
                    raise RuntimeError(f"ffmpeg pipe failed ({rc}):\n{tail}")
            finally:
                if ffmpeg_proc.poll() is None:
                    if ffmpeg_proc.stdin and not ffmpeg_proc.stdin.closed:
                        ffmpeg_proc.stdin.close()
                    ffmpeg_proc.terminate()
                    ffmpeg_proc.wait(timeout=5.0)
                _terminate_chrome(chrome_proc)
    return out_mp4


def render_html_to_png(
    html_text: str,
    out_png: Path,
    *,
    logical_w: int,
    logical_h: int,
    scale: int = 1,
    t_sec: float = 0.0,
) -> Path:
    """Capture a single crisp PNG frame from an HTML scene via Chrome CDP."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="elves-cdp-png-", ignore_cleanup_errors=True) as tmp:
        tmp_dir = Path(tmp)
        html_path = tmp_dir / "still.html"
        prof_dir = tmp_dir / "chrome-prof"
        prof_dir.mkdir()
        html_path.write_text(html_text, encoding="utf-8")

        chrome_cmd = build_chrome_cdp_command(
            html_path,
            prof_dir,
            logical_w=logical_w,
            logical_h=logical_h,
            scale=scale,
        )
        chrome_proc = subprocess.Popen(
            chrome_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            ws_url = wait_for_cdp_ws_url(prof_dir, chrome_proc)
            with connect(ws_url, max_size=64 * 1024 * 1024) as ws:
                mid = 1
                mid, _ = _cdp_call(
                    ws,
                    mid,
                    "Emulation.setDeviceMetricsOverride",
                    {"width": logical_w, "height": logical_h, "deviceScaleFactor": scale, "mobile": False},
                )
                mid, _ = _cdp_call(
                    ws,
                    mid,
                    "Runtime.evaluate",
                    {"expression": "document.fonts.ready", "awaitPromise": True},
                )
                mid, _ = _cdp_call(
                    ws,
                    mid,
                    "Runtime.evaluate",
                    {"expression": f"if (window.__setT) window.__setT({t_sec:.6f})"},
                )
                mid, shot = _cdp_call(
                    ws,
                    mid,
                    "Page.captureScreenshot",
                    {"format": "png", "fromSurface": True},
                )
                out_png.write_bytes(base64.b64decode(shot["data"]))
        finally:
            _terminate_chrome(chrome_proc)
    return out_png


def build_xfade_filter_graph(
    durations: list[float],
    xfade_s: float,
    transitions: tuple[str, ...] | list[str] | None = None,
) -> tuple[str, str]:
    """Build chained ``xfade`` filter graph yielding exact ``sum(durations)`` output length."""
    if not durations:
        raise ValueError("durations must be non-empty")
    if len(durations) == 1:
        return "[0:v]format=yuv420p[vout]", "[vout]"

    stages: list[str] = []
    cur_label = "[0:v]"
    offset = 0.0
    for idx in range(1, len(durations)):
        offset += durations[idx - 1]
        out_label = "[vout]" if idx == len(durations) - 1 else f"[vx{idx}]"
        fmt_tail = ",format=yuv420p" if idx == len(durations) - 1 else ""
        trans = transitions[idx - 1] if transitions and idx - 1 < len(transitions) else "fade"
        stages.append(
            f"{cur_label}[{idx}:v]xfade=transition={trans}:duration={xfade_s:.3f}:offset={offset:.3f}{fmt_tail}{out_label}"
        )
        cur_label = out_label
    return ";".join(stages), "[vout]"


def build_master_mux_command(
    clip_paths: list[Path],
    durations: list[float],
    xfade_s: float,
    audio_path: Path | None,
    out_mp4: Path,
    *,
    crf: int = 14,
    preset: str = "slow",
    profile: str = "high",
    level: str | None = "5.1",
    audio_bitrate: str = "192k",
    transitions: tuple[str, ...] | list[str] | None = None,
) -> list[str]:
    """Build final ``ffmpeg`` ``xfade`` + H.264 High + AAC mux command."""
    if len(clip_paths) != len(durations):
        raise ValueError("clip_paths and durations length mismatch")
    total_s = round(sum(durations), 3)
    filter_graph, vout_label = build_xfade_filter_graph(durations, xfade_s, transitions=transitions)
    audio_idx = len(clip_paths)

    cmd: list[str] = ["ffmpeg", "-y"]
    for clip in clip_paths:
        cmd.extend(["-i", str(clip)])
    if audio_path is not None:
        cmd.extend(["-i", str(audio_path)])
    else:
        cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])

    full_filter = f"{filter_graph};[{audio_idx}:a]apad[aout]"
    cmd.extend(
        [
            "-filter_complex",
            full_filter,
            "-map",
            vout_label,
            "-map",
            "[aout]",
            "-threads",
            "6",
            "-c:v",
            "libx264",
        ]
    )
    if profile:
        cmd.extend(["-profile:v", profile])
    if level:
        cmd.extend(["-level:v", level])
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
            "-t",
            f"{total_s:.3f}",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    return cmd


def build_1080p_downscale_command(src_4k_mp4: Path, out_1080p_mp4: Path) -> list[str]:
    """Build Lanczos 4K -> 1080p H.264 High CRF 16 downscale command."""
    return [
        "ffmpeg",
        "-y",
        "-i",
        str(src_4k_mp4),
        "-vf",
        "scale=1920:1080:flags=lanczos",
        "-threads",
        "6",
        "-c:v",
        "libx264",
        "-profile:v",
        "high",
        "-preset",
        "slow",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(out_1080p_mp4),
    ]


def build_audio_subprocess_command(
    make_audio_script: Path,
    *,
    profile: str,
    duration_s: float,
    out_audio: Path,
) -> list[str]:
    """Build lazy subprocess invocation for ``scripts/make_audio.py``."""
    return [
        sys.executable,
        str(make_audio_script),
        "--profile",
        profile,
        "--duration",
        f"{duration_s:.1f}",
        "--out",
        str(out_audio),
    ]


def generate_audio_track(
    out_audio: Path,
    *,
    profile: str,
    duration_s: float,
    skip_audio: bool = False,
) -> Path | None:
    """Invoke ``scripts/make_audio.py`` lazily if present and enabled."""
    if skip_audio:
        return None
    script = REPO_ROOT / "scripts" / "make_audio.py"
    if not script.is_file():
        return None
    out_audio.parent.mkdir(parents=True, exist_ok=True)
    _run(build_audio_subprocess_command(script, profile=profile, duration_s=duration_s, out_audio=out_audio))
    return out_audio


def build_frame_sheet_entries(duration_s: float) -> list[tuple[str, float]]:
    """Return ordered list of ``(filename, timestamp_s)`` for 16 even + 6 hero frames."""
    even_entries: list[tuple[str, float]] = []
    start_t = 0.8
    end_t = max(start_t + 1.0, duration_s - 0.8)
    for idx in range(16):
        ts = start_t + (end_t - start_t) * (idx / 15.0)
        even_entries.append((f"even_{idx + 1:02d}.jpg", round(ts, 2)))
    return even_entries + [(name, ts) for name, ts in HERO_MOMENTS]


def build_contact_sheet_command(entries_with_paths: list[tuple[Path, str, float]], sheet_out: Path) -> list[str]:
    """Build ImageMagick ``montage`` command for labeled contact sheet ``sheet.jpg``."""
    cmd = ["montage"]
    for img_path, name, ts in entries_with_paths:
        cmd.extend(["-label", f"{name} ({ts:.1f}s)", str(img_path)])
    cmd.extend(
        [
            "-tile",
            "4x6",
            "-geometry",
            "640x360+10+10",
            "-background",
            "#090b0d",
            "-fill",
            "#f0f4f8",
            "-bordercolor",
            "#232c35",
            "-border",
            "1",
            "-pointsize",
            "18",
            str(sheet_out),
        ]
    )
    return cmd


def extract_review_frames_and_sheet(
    video_4k: Path,
    frames_dir: Path,
    *,
    duration_s: float | None = None,
) -> tuple[list[Path], Path]:
    """Extract 16 even + 6 hero JPEG frames and stitch ``sheet.jpg``."""
    if not video_4k.is_file():
        raise FileNotFoundError(f"Master video missing for frame extraction: {video_4k}")
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("*.jpg"):
        old.unlink()

    actual_dur = _ffprobe_duration(video_4k) if duration_s is None or duration_s <= 0 else duration_s
    entries = build_frame_sheet_entries(actual_dur)
    extracted: list[tuple[Path, str, float]] = []
    for name, ts in entries:
        out_jpg = frames_dir / name
        clamped_ts = min(max(0.1, ts), max(0.2, actual_dur - 0.1))
        _run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{clamped_ts:.2f}",
                "-i",
                str(video_4k),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_jpg),
            ]
        )
        extracted.append((out_jpg, name, clamped_ts))

    sheet_out = frames_dir / "sheet.jpg"
    _run(build_contact_sheet_command(extracted, sheet_out))
    return [item[0] for item in extracted], sheet_out


def build_gif(raw_dir: Path, gif_out: Path) -> Path:
    """Render compact <= 5 MB Minimal Tech ``docs/img/demo.gif`` via Chrome CDP + palettegen."""
    gif_out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="elves-gif-v2-") as tmp:
        work = Path(tmp)
        src_mp4 = work / "gif_src.mp4"
        palette = work / "palette.png"
        html_text = build_gif_loop_html(raw_dir)
        render_html_sequence_to_mp4(
            html_text,
            src_mp4,
            duration_s=7.2,
            fps=12,
            logical_w=WIDTH,
            logical_h=HEIGHT,
            scale=1,
            crf=10,
            preset="fast",
        )
        for scale_w, fps in ((960, 12), (800, 10), (680, 8), (640, 8)):
            _run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(src_mp4),
                    "-vf",
                    f"fps={fps},scale={scale_w}:-1:flags=lanczos,palettegen=max_colors=128:stats_mode=diff",
                    str(palette),
                ]
            )
            _run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(src_mp4),
                    "-i",
                    str(palette),
                    "-lavfi",
                    f"fps={fps},scale={scale_w}:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                    str(gif_out),
                ]
            )
            if gif_out.stat().st_size <= MAX_GIF_BYTES:
                return gif_out
    raise RuntimeError(f"demo.gif exceeded {MAX_GIF_BYTES} bytes ({gif_out.stat().st_size} bytes)")


def _cached_clip_ok(out_mp4: Path, expected_dur: float) -> bool:
    if not out_mp4.is_file() or out_mp4.stat().st_size < 4096:
        return False
    try:
        return abs(_ffprobe_duration(out_mp4) - expected_dur) < 0.25
    except Exception:
        return False


def _render_scenes_parallel(
    specs_and_htmls: list[tuple[SceneSpec, str]],
    work_dir: Path,
    *,
    max_workers: int,
    prefix: str,
) -> list[Path]:
    work_dir.mkdir(parents=True, exist_ok=True)
    total = len(specs_and_htmls)

    def _worker(spec_html: tuple[SceneSpec, str]) -> Path:
        spec, html = spec_html
        out_mp4 = work_dir / f"{prefix}_{spec.index:02d}_{spec.slug}.mp4"
        if _cached_clip_ok(out_mp4, spec.render_duration_s):
            print(f"[{prefix} {spec.index}/{total}] {spec.slug}: reused cached clip", flush=True)
            return out_mp4
        partial = work_dir / f".{out_mp4.name}.part.mp4"
        if partial.exists():
            partial.unlink()
        print(f"[{prefix} {spec.index}/{total}] {spec.slug}: rendering {spec.frame_count} frames...", flush=True)
        t0 = time.monotonic()
        render_html_sequence_to_mp4(
            html,
            partial,
            duration_s=spec.render_duration_s,
            fps=FPS,
            logical_w=spec.logical_w,
            logical_h=spec.logical_h,
            scale=spec.scale,
            crf=10 if spec.scale > 1 else 12,
            preset="veryfast",
            threads=3,
        )
        os.replace(partial, out_mp4)
        print(
            f"[{prefix} {spec.index}/{total}] {spec.slug}: done in {time.monotonic() - t0:.1f}s "
            f"({out_mp4.stat().st_size // 1024} KB)",
            flush=True,
        )
        return out_mp4

    workers = max(1, min(max_workers, len(specs_and_htmls)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_worker, specs_and_htmls))


def _build_main_videos(
    raw_dir: Path,
    out_dir: Path,
    *,
    srt_path: Path,
    audio_168: Path | None,
    max_workers: int,
) -> tuple[Path, Path]:
    cues = parse_srt(srt_path)
    specs_and_htmls = [(spec, build_scene_html(spec.index, raw_dir, srt_cues=cues)) for spec in SCENE_SPECS]
    cache_dir = out_dir / "_cache_scenes" / "main"
    clips = _render_scenes_parallel(specs_and_htmls, cache_dir, max_workers=max_workers, prefix="scene")
    durations = [s.duration_s for s in SCENE_SPECS]
    out_4k = out_dir / "elves-demo-v2-4k.mp4"
    print("[mux] Crossfading & encoding 4K master (H.264 High CRF 14 slow)...", flush=True)
    _run(
        build_master_mux_command(
            clips,
            durations,
            XFADE_S,
            audio_168,
            out_4k,
            crf=14,
            preset="slow",
            profile="high",
            level="5.1",
            audio_bitrate="192k",
            transitions=SCENE_TRANSITIONS,
        )
    )
    out_1080 = out_dir / "elves-demo-v2-1080p.mp4"
    print("[downscale] Encoding 1080p Lanczos master...", flush=True)
    _run(build_1080p_downscale_command(out_4k, out_1080))
    return out_4k, out_1080


def _build_teaser_video(
    raw_dir: Path,
    out_mp4: Path,
    *,
    portrait: bool,
    audio_24: Path | None,
    max_workers: int,
) -> Path:
    cues = [dict(c) for c in TEASER_SUBTITLES]
    lw = PORTRAIT_WIDTH if portrait else WIDTH
    lh = PORTRAIT_HEIGHT if portrait else HEIGHT
    specs = [
        SceneSpec(
            index=c.index,
            slug=c.slug,
            title=c.title,
            badge=c.badge,
            start_s=c.start_s,
            duration_s=c.duration_s,
            pad_s=c.pad_s,
            logical_w=lw,
            logical_h=lh,
            scale=1,
        )
        for c in TEASER_CUTS
    ]
    specs_and_htmls = [
        (spec, build_teaser_cut_html(spec.index, raw_dir, portrait=portrait, srt_cues=cues))
        for spec in specs
    ]
    tag = "vert" if portrait else "land"
    with tempfile.TemporaryDirectory(prefix=f"elves-v2-teaser-{tag}-") as tmp:
        work = Path(tmp)
        clips = _render_scenes_parallel(specs_and_htmls, work, max_workers=max_workers, prefix=tag)
        durations = [s.duration_s for s in specs]
        _run(
            build_master_mux_command(
                clips,
                durations,
                TEASER_XFADE_S,
                audio_24,
                out_mp4,
                crf=16,
                preset="slow",
                profile="high",
                level=None,
                audio_bitrate="192k",
                transitions=SCENE_TRANSITIONS,
            )
        )
    return out_mp4


def _build_thumbnails(raw_dir: Path, out_dir: Path) -> tuple[Path, Path]:
    html = build_thumbnail_html(raw_dir)
    p_720 = render_html_to_png(html, out_dir / "thumbnail-v2.png", logical_w=1280, logical_h=720, scale=1)
    p_1440 = render_html_to_png(html, out_dir / "thumbnail-v2-2560.png", logical_w=1280, logical_h=720, scale=2)
    return p_720, p_1440


def orchestrate(
    raw_dir: Path,
    out_dir: Path,
    gif_out: Path,
    *,
    only: str = "all",
    skip_audio: bool = False,
    max_workers: int = 2,
) -> dict[str, Any]:
    """Build requested Video 2.0 deliverables and return summary metadata."""
    out_dir.mkdir(parents=True, exist_ok=True)
    srt_path = REPO_ROOT / "docs" / "video" / "subtitles.srt"
    audio_30_path = out_dir / "elves-demo-v2-audio.m4a"
    audio_social_path = out_dir / "teaser-v2-audio.m4a"
    main_dur = round(sum(s.duration_s for s in SCENE_SPECS), 3)
    teaser_dur = round(sum(c.duration_s for c in TEASER_CUTS), 3)
    results: dict[str, Any] = {}

    if only in ("all", "audio"):
        results["audio_30"] = generate_audio_track(audio_30_path, profile="full", duration_s=main_dur, skip_audio=skip_audio)
        results["audio_social"] = generate_audio_track(audio_social_path, profile="teaser", duration_s=teaser_dur, skip_audio=skip_audio)

    if only in ("all", "thumbs"):
        t1, t2 = _build_thumbnails(raw_dir, out_dir)
        results["thumb_720"] = t1
        results["thumb_1440"] = t2

    if only in ("all", "main"):
        a_main = results.get("audio_30") or (
            audio_30_path if audio_30_path.is_file() and not skip_audio else generate_audio_track(audio_30_path, profile="full", duration_s=main_dur, skip_audio=skip_audio)
        )
        m4k, m1080 = _build_main_videos(raw_dir, out_dir, srt_path=srt_path, audio_168=a_main, max_workers=max_workers)
        results["main_4k"] = m4k
        results["main_1080p"] = m1080

    if only in ("all", "teaser", "vertical"):
        a_soc = results.get("audio_social") or (
            audio_social_path if audio_social_path.is_file() and not skip_audio else generate_audio_track(audio_social_path, profile="teaser", duration_s=teaser_dur, skip_audio=skip_audio)
        )
        if only in ("all", "teaser"):
            results["teaser"] = _build_teaser_video(
                raw_dir,
                out_dir / "teaser-v2.mp4",
                portrait=False,
                audio_24=a_soc,
                max_workers=max_workers,
            )
        if only in ("all", "vertical"):
            results["vertical"] = _build_teaser_video(
                raw_dir,
                out_dir / "teaser-v2-vertical.mp4",
                portrait=True,
                audio_24=a_soc,
                max_workers=max_workers,
            )

    if only in ("all", "gif"):
        results["gif"] = build_gif(raw_dir, gif_out)

    if only in ("all", "frames"):
        src_4k = Path(results.get("main_4k") or (out_dir / "elves-demo-v2-4k.mp4"))
        frames, sheet = extract_review_frames_and_sheet(src_4k, out_dir / "frames-v2")
        results["frames"] = frames
        results["sheet"] = sheet

    return results


def _required_tools_for_mode(only: str) -> list[str]:
    if only == "audio":
        return ["ffmpeg", "ffprobe"]
    if only == "frames":
        return ["ffmpeg", "ffprobe", "montage"]
    return ["ffmpeg", "ffprobe", "google-chrome-stable", "montage"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Minimal Tech Video 2.0 deliverables for Elves.")
    parser.add_argument("--raw-dir", type=Path, default=REPO_ROOT / "out" / "video" / "raw")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "out" / "video")
    parser.add_argument("--gif-out", type=Path, default=REPO_ROOT / "docs" / "img" / "demo.gif")
    parser.add_argument(
        "--only",
        choices=["all", "main", "teaser", "vertical", "thumbs", "gif", "frames", "audio"],
        default="all",
    )
    parser.add_argument("--skip-audio", action="store_true")
    parser.add_argument("--max-workers", type=int, default=2)
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()

    for tool in _required_tools_for_mode(args.only):
        if shutil.which(tool) is None:
            raise SystemExit(f"Required tool not found on PATH: {tool}")

    if args.only not in ("audio", "frames") and not (args.raw_dir / "run8" / "replay.json").is_file():
        raise SystemExit(f"Missing exported raw captures under {args.raw_dir}")

    if args.no_cache:
        cache_root = args.out_dir / "_cache_scenes"
        if cache_root.exists():
            shutil.rmtree(cache_root, ignore_errors=True)

    results = orchestrate(
        args.raw_dir,
        args.out_dir,
        args.gif_out,
        only=args.only,
        skip_audio=args.skip_audio,
        max_workers=max(1, args.max_workers),
    )
    for key, val in results.items():
        if isinstance(val, Path) and val.is_file():
            print(f"Built {key}: {val} ({val.stat().st_size // 1024} KB)")
        elif isinstance(val, list):
            print(f"Built {key}: {len(val)} file(s)")


if __name__ == "__main__":
    # Touch unused regex import cleanly if needed for future diagnostics.
    _ = re.compile
    main()
