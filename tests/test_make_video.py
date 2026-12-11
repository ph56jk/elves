"""Offline unit tests for 30s commercial Video 2.0 renderer."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


v2s = _load_module("video_v2_scenes", ROOT / "scripts" / "video_v2_scenes.py")
mv = _load_module("elves_make_video", ROOT / "scripts" / "make_video.py")

TINY_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
EMOJI_CHECK_RE = re.compile(r"[\U0001F1E0-\U0001FAFF\u2600-\u27BF]")


def _write_min_raw_dir(raw_dir: Path) -> None:
    (raw_dir / "run8").mkdir(parents=True, exist_ok=True)
    (raw_dir / "run8" / "replay.json").write_text(
        json.dumps(
            {
                "job_id": "20261210-1611Z-secret-santa-web-app-build-a-s",
                "meta": {"sandboxes": [{"agent": "santa", "started_ms": 1796919063146}]},
                "chat": [
                    {
                        "ts_ms": 1796919104026,
                        "agent": "santa",
                        "mentions": ["elf-1"],
                        "message": "Plan ready ✅ 🎉",
                    }
                ],
                "logs": {
                    "elf-1": [
                        {
                            "ts_ms": 1796919122545,
                            "tool": "write_file",
                            "duration_ms": 1500,
                            "ok": True,
                            "args": {"path": "/work/lib/draw.js", "bytes": 1414},
                        }
                    ]
                },
                "result": {
                    "step_timings": {"total_s": 300.7},
                    "merge_graph": "* 0390a33 (HEAD -> main) Merge elf-3/ui\n* 1f4fcf8 Add draw",
                },
            }
        ),
        encoding="utf-8",
    )
    (raw_dir / "mock-app-desktop.png").write_bytes(TINY_PNG)
    (raw_dir / "mock-summary.json").write_text(
        json.dumps(
            {
                "app_url": "https://3000-demo.archil.app",
                "bundle_key": "jobs/20261211-demo/export/repo.bundle",
                "status": "done",
            }
        ),
        encoding="utf-8",
    )
    (raw_dir / "mock-run.txt").write_text("1/6 INIT · 0s\n3/6 SPAWN · 6.9s\n", encoding="utf-8")
    (raw_dir / "mock-ps-elves.txt").write_text("santa running\nelf-1 running\n", encoding="utf-8")
    (raw_dir / "mock-pull.txt").write_text("Pulled 8 commit(s)\n", encoding="utf-8")
    (raw_dir / "mock-health.json").write_text('{"status":"ok"}', encoding="utf-8")
    (raw_dir / "mock-items.json").write_text('{"items":[]}', encoding="utf-8")


def test_scene_specs_and_teaser_cuts_exact_30s_commercial_timelines() -> None:
    assert round(sum(s.duration_s for s in v2s.SCENE_SPECS), 3) == 30.0
    assert len(v2s.SCENE_SPECS) == 7
    assert len(v2s.SCENE_TRANSITIONS) == len(v2s.SCENE_SPECS) - 1
    for idx in range(len(v2s.SCENE_SPECS) - 1):
        cur, nxt = v2s.SCENE_SPECS[idx], v2s.SCENE_SPECS[idx + 1]
        assert round(cur.start_s + cur.duration_s, 3) == nxt.start_s
        assert cur.pad_s == v2s.XFADE_S
        assert round(cur.duration_s % 2.0, 3) in (0.0, 2.0)  # aligned to 120 BPM bars
    assert v2s.SCENE_SPECS[-1].pad_s == 0.0

    assert round(sum(c.duration_s for c in v2s.TEASER_CUTS), 3) == 30.0
    assert len(v2s.TEASER_CUTS) == 7
    assert all(c.pad_s == v2s.TEASER_XFADE_S for c in v2s.TEASER_CUTS[:-1])
    assert v2s.TEASER_CUTS[-1].pad_s == 0.0


def test_parse_srt_and_fallback(tmp_path: Path) -> None:
    fallback = v2s.parse_srt(tmp_path / "missing.srt")
    assert len(fallback) == 7
    assert fallback[0]["start"] == 0.2

    srt_file = tmp_path / "subs.srt"
    srt_file.write_text(
        "\ufeff1\n00:00:00,200 --> 00:00:03,800\nLine one ✅\nLine two 🎉\n\n"
        "2\n00:00:04,200 --> 00:00:07,800\nSecond cue\n",
        encoding="utf-8",
    )
    cues = v2s.parse_srt(srt_file)
    assert cues == [
        {"start": 0.2, "end": 3.8, "text": "Line one\nLine two"},
        {"start": 4.2, "end": 7.8, "text": "Second cue"},
    ]

    repo_srt = ROOT / "docs" / "video" / "subtitles.srt"
    if repo_srt.is_file():
        real_cues = v2s.parse_srt(repo_srt)
        assert len(real_cues) == 7
        assert all(c["end"] > c["start"] for c in real_cues)


def test_all_7_scenes_html_honest_labels_mcp_tools_benchmarks_and_zero_emoji(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    _write_min_raw_dir(raw_dir)
    scenes = v2s.build_all_scene_htmls(raw_dir, ROOT / "docs" / "video" / "subtitles.srt")
    assert len(scenes) == 7

    for spec, html in scenes:
        assert "<!DOCTYPE html>" in html
        assert "window.__setT" in html
        assert "bg-fx" in html
        assert "drawCommercialBackdrop" in html
        assert "#090b0d" in html
        assert "#34d399" in html
        assert "tabular-nums" in html
        assert "subtitle-box" in html
        assert not EMOJI_CHECK_RE.search(html), f"Emoji leaked into scene {spec.index}"

    html_by_idx = {spec.index: html for spec, html in scenes}
    assert "sandbox.fork()" in html_by_idx[1]
    assert "Zero code on your laptop." in html_by_idx[1]

    # Scene 2: all 9 real MCP tools + isolation badges
    for tool_name in ("bash", "read_file", "write_file", "edit_file", "list_files", "grep", "chat_say", "chat_read", "board_update"):
        assert tool_name in html_by_idx[2]
    assert "claude isolated" in html_by_idx[2]
    assert "codex isolated" in html_by_idx[2]
    assert "every Codex run: contained_dir_clean=true" in html_by_idx[2]

    # Scene 3: Run #8 parallel split + @mentions + proof pills
    assert "Replay of real run #8" in html_by_idx[3]
    assert "30 / 0 / 0 tests" in html_by_idx[3]
    assert "Ownership 3/3 clean" in html_by_idx[3]
    assert "65 / 65 QA" in html_by_idx[3]

    # Scene 4: Swimlane + merge DAG + Run #10 6-elf scale
    assert "Replay of real run #8" in html_by_idx[4]
    assert "0 MERGE CONFLICTS" in html_by_idx[4]
    assert "22 commits" in html_by_idx[4]

    # Scene 5: Live mock run + 3D phone + HTTP 201 OK
    assert "Live Archil run · mock elves (no LLM)" in html_by_idx[5]
    assert "POST /api/items -&gt; 201 OK" in html_by_idx[5]

    # Scene 6: Verified RESULTS.md metrics
    s6 = html_by_idx[6]
    for token in ("10 / 10", "51 / 51", "runs #8–#10", "before soft handoffs", "3.04×", "2.07×", "$0.041", "$0.312", "$0.054", "238.2", "724.0", "921.7", "1912.9", "300.7", "every Codex run: contained_dir_clean=true"):
        assert token in s6
    assert "2.71" not in s6
    assert "814.0" not in s6

    assert "github.com/ph56jk/elves" in html_by_idx[7]
    assert "ph56jk.github.io/elves" in html_by_idx[7]


def test_teaser_vertical_thumbnail_and_gif_html_geometry(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    _write_min_raw_dir(raw_dir)

    for idx in range(1, 8):
        land = v2s.build_teaser_cut_html(idx, raw_dir, portrait=False)
        vert = v2s.build_teaser_cut_html(idx, raw_dir, portrait=True)
        assert "width: 1920px;" in land and "height: 1080px;" in land
        assert "width: 1080px;" in vert and "height: 1920px;" in vert
        assert "window.__setT" in land and "window.__setT" in vert
        assert "drawCommercialBackdrop" in land and "drawCommercialBackdrop" in vert
        assert not EMOJI_CHECK_RE.search(land)
        assert not EMOJI_CHECK_RE.search(vert)

    thumb = v2s.build_thumbnail_html(raw_dir)
    assert "width: 1280px;" in thumb and "height: 720px;" in thumb
    assert "8.8s fork" in thumb
    assert "Zero code on your laptop." in thumb

    gif_html = v2s.build_gif_loop_html(raw_dir)
    assert "window.__setT" in gif_html
    assert "3.04× speedup" in gif_html


def test_chrome_cdp_and_ffmpeg_command_builders(tmp_path: Path) -> None:
    chrome_cmd = mv.build_chrome_cdp_command(
        tmp_path / "scene.html",
        tmp_path / "prof",
        logical_w=1920,
        logical_h=1080,
        scale=2,
    )
    assert chrome_cmd[0] == "google-chrome-stable"
    assert "--headless=new" in chrome_cmd
    assert "--window-size=1920,1080" in chrome_cmd
    assert "--force-device-scale-factor=2" in chrome_cmd
    assert "--remote-debugging-port=0" in chrome_cmd

    pipe_cmd = mv.build_image2pipe_ffmpeg_command(tmp_path / "s1.mp4", fps=30, crf=10, preset="veryfast")
    assert "image2pipe" in pipe_cmd and "png" in pipe_cmd and "30" in pipe_cmd

    durations = [s.duration_s for s in v2s.SCENE_SPECS]
    fg, vout = mv.build_xfade_filter_graph(durations, v2s.XFADE_S, transitions=v2s.SCENE_TRANSITIONS)
    assert vout == "[vout]"
    assert "offset=4.000" in fg
    assert "offset=26.000" in fg
    assert "transition=zoomin" in fg
    assert "transition=smoothleft" in fg
    assert "transition=fadefast" in fg

    clips = [tmp_path / f"s{i}.mp4" for i in range(1, 8)]
    mux_4k = mv.build_master_mux_command(
        clips,
        durations,
        v2s.XFADE_S,
        tmp_path / "audio.m4a",
        tmp_path / "out_4k.mp4",
        transitions=v2s.SCENE_TRANSITIONS,
    )
    joined_4k = " ".join(mux_4k)
    assert "-profile:v high -level:v 5.1 -preset slow -crf 14 -pix_fmt yuv420p" in joined_4k
    assert "-c:a aac -b:a 192k -t 30.000 -movflags +faststart" in joined_4k

    mux_null = mv.build_master_mux_command(clips, durations, v2s.XFADE_S, None, tmp_path / "silent.mp4")
    assert "anullsrc=channel_layout=stereo:sample_rate=44100" in mux_null

    down_cmd = mv.build_1080p_downscale_command(tmp_path / "out_4k.mp4", tmp_path / "out_1080.mp4")
    joined_down = " ".join(down_cmd)
    assert "scale=1920:1080:flags=lanczos" in joined_down
    assert "-crf 16" in joined_down and "+faststart" in joined_down

    aud_cmd = mv.build_audio_subprocess_command(
        ROOT / "scripts" / "make_audio.py",
        profile="full",
        duration_s=30.0,
        out_audio=tmp_path / "a.m4a",
    )
    assert aud_cmd[1].endswith("make_audio.py")
    assert ["--profile", "full", "--duration", "30.0", "--out"] == aud_cmd[2:7]
    assert aud_cmd[7] == str(tmp_path / "a.m4a")


def test_extract_review_frames_and_sheet_22_tiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_4k = tmp_path / "elves-demo-v2-4k.mp4"
    video_4k.write_bytes(b"fake-mp4")
    frames_dir = tmp_path / "frames-v2"

    ran_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *, cwd: Path | None = None) -> Any:
        ran_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"jpg-data")
        return None

    monkeypatch.setattr(mv, "_ffprobe_duration", lambda p: 30.0)
    monkeypatch.setattr(mv, "_run", fake_run)

    frames, sheet = mv.extract_review_frames_and_sheet(video_4k, frames_dir)
    assert len(frames) == 22
    names = [p.name for p in frames]
    assert names[0] == "even_01.jpg" and names[15] == "even_16.jpg"
    assert names[16:] == [
        "hero_01_fork.jpg",
        "hero_02_arch.jpg",
        "hero_03_mentions.jpg",
        "hero_04_swimlane.jpg",
        "hero_05_phone.jpg",
        "hero_06_bars.jpg",
    ]
    assert sheet == frames_dir / "sheet.jpg"
    montage_cmd = ran_cmds[-1]
    assert montage_cmd[0] == "montage"
    assert "4x6" in montage_cmd
    assert montage_cmd.count("-label") == 22


def test_main_validation_and_only_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_dir = tmp_path / "raw"
    _write_min_raw_dir(raw_dir)

    monkeypatch.setattr(mv.shutil, "which", lambda tool: None if tool == "montage" else f"/usr/bin/{tool}")
    monkeypatch.setattr(sys, "argv", ["make_video.py", "--raw-dir", str(raw_dir), "--only", "all"])
    with pytest.raises(SystemExit, match="Required tool not found on PATH: montage"):
        mv.main()

    monkeypatch.setattr(mv.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    empty_raw = tmp_path / "empty"
    empty_raw.mkdir()
    monkeypatch.setattr(sys, "argv", ["make_video.py", "--raw-dir", str(empty_raw), "--only", "main"])
    with pytest.raises(SystemExit, match="Missing exported raw captures"):
        mv.main()

    calls: list[dict[str, Any]] = []

    def fake_orch(r: Path, o: Path, g: Path, *, only: str, skip_audio: bool, max_workers: int) -> dict[str, Any]:
        calls.append({"only": only, "skip_audio": skip_audio, "max_workers": max_workers})
        return {}

    monkeypatch.setattr(mv, "orchestrate", fake_orch)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "make_video.py",
            "--raw-dir",
            str(raw_dir),
            "--out-dir",
            str(tmp_path / "out"),
            "--only",
            "vertical",
            "--skip-audio",
            "--max-workers",
            "2",
        ],
    )
    mv.main()
    assert calls == [{"only": "vertical", "skip_audio": True, "max_workers": 2}]
