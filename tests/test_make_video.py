"""Offline unit tests for ``scripts/make_video.py`` (SVG generation, Chrome/Lanczos args, fallbacks, CLI)."""

from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_make_video() -> Any:
    spec = importlib.util.spec_from_file_location("elves_make_video", ROOT / "scripts" / "make_video.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["elves_make_video"] = module
    spec.loader.exec_module(module)
    return module


mv = _load_make_video()

TINY_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"


def _write_min_raw_dir(raw_dir: Path, *, include_replay: bool = True, bundle_key: str = "") -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "mock-app-desktop.png").write_bytes(TINY_PNG)
    (raw_dir / "doctor-offline.json").write_text(
        json.dumps(
            {
                "results": [
                    {"brain": "claude", "auth_method": "claude.ai", "isolation": "isolated"},
                    {"brain": "codex", "auth_method": "chatgpt", "isolation": "isolated"},
                ]
            }
        ),
        encoding="utf-8",
    )
    summary: dict[str, Any] = {
        "app_url": "https://3000-demo-sandbox.archil.app",
        "status": "done",
    }
    if bundle_key:
        summary["bundle_key"] = bundle_key
    (raw_dir / "mock-summary.json").write_text(json.dumps(summary), encoding="utf-8")
    if include_replay:
        (raw_dir / "mock-replay.json").write_text(json.dumps({"job_id": "20261211-replay-id"}), encoding="utf-8")
    (raw_dir / "mock-run.txt").write_text(
        "\n".join(
            [
                "1/6 INIT · 0s",
                "── Elves run summary: 20261211-demo ──",
                "Status   done",
                "QR         Scan live URL",
            ]
        ),
        encoding="utf-8",
    )
    (raw_dir / "mock-ps-elves.txt").write_text("santa running\nelf-1 running\n", encoding="utf-8")
    (raw_dir / "mock-pull.txt").write_text("Pulled repo -> 3 commit(s)\n", encoding="utf-8")
    (raw_dir / "mock-items.json").write_text('{"items":[{"id":1,"text":"Scarf"}]}', encoding="utf-8")
    (raw_dir / "mock-health.json").write_text('{"status":"ok"}', encoding="utf-8")


def test_clean_rich_svg_and_extract_viewbox() -> None:
    sample = (
        '<svg viewBox="0 0 1200 640">'
        '<g><text font-family="Fira Code" x="10.0" textLength="80">&#160;&#160;ok</text></g>'
        "</svg>"
    )
    cleaned = mv._clean_rich_svg(sample)
    assert "JetBrainsMono Nerd Font" in cleaned
    assert "Fira Code" not in cleaned
    assert "textLength=" not in cleaned
    # 2 leading spaces shift x=10.0 -> 10.0 + 2 * 12.2 = 34.4
    assert 'x="34.4"' in cleaned
    assert ">ok</text>" in cleaned

    vw, vh, inner = mv._extract_rich_inner_svg(cleaned)
    assert (vw, vh) == (1200.0, 640.0)
    assert "<text" in inner

    vw2, vh2, inner2 = mv._extract_rich_inner_svg("<svg><rect/></svg>")
    assert (vw2, vh2) == (1480.0, 720.0)
    assert "<rect/>" in inner2


def test_studio_chrome_header_and_footer_escape_xml() -> None:
    doc = (
        '<svg xmlns="http://www.w3.org/2000/svg">'
        + mv._studio_chrome_header('Title <A & "B">', "10 / 10 & green > all", "#112233", "#aabbcc")
        + mv._studio_footer_bar()
        + "</svg>"
    )
    root = ET.fromstring(doc)
    assert root.tag.endswith("svg")
    text_joined = "".join(root.itertext())
    assert 'Title <A & "B">' in text_joined
    assert "10 / 10 & green > all" in text_joined


def test_app_uri_for_slot_uses_lanczos_only_when_scaled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src.png"
    src.write_bytes(TINY_PNG)
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *, cwd: Path | None = None) -> None:
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(TINY_PNG)

    monkeypatch.setattr(mv, "_run", fake_run)

    uri_1x = mv._app_uri_for_slot(src, 820, 525, 1, tmp_path, "slot")
    assert uri_1x.startswith("data:image/png;base64,")
    assert calls == []

    uri_2x = mv._app_uri_for_slot(src, 820, 525, 2, tmp_path, "slot")
    assert uri_2x.startswith("data:image/png;base64,")
    assert len(calls) == 1
    assert calls[0][0] == "magick"
    assert "-filter" in calls[0] and "Lanczos" in calls[0]
    assert "1640x1050^" in calls[0] and "1640x1050" in calls[0]


def test_scene_builders_emit_valid_xml_and_honest_labels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_dir = tmp_path / "raw"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    _write_min_raw_dir(raw_dir)

    rsvg_sizes: list[tuple[str, int, int]] = []
    chrome_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *, cwd: Path | None = None) -> None:
        if cmd[0] == "google-chrome-stable":
            chrome_cmds.append(cmd)
            for arg in cmd:
                if arg.startswith("--screenshot="):
                    Path(arg.split("=", 1)[1]).write_bytes(TINY_PNG)
        elif cmd[0] == "magick":
            Path(cmd[-1]).write_bytes(TINY_PNG)

    def fake_rsvg(svg_path: Path, png_path: Path, width: int = mv.WIDTH, height: int = mv.HEIGHT) -> Path:
        # Validate every generated SVG parses cleanly as XML
        ET.fromstring(svg_path.read_text(encoding="utf-8"))
        rsvg_sizes.append((svg_path.name, width, height))
        png_path.parent.mkdir(parents=True, exist_ok=True)
        png_path.write_bytes(TINY_PNG)
        return png_path

    monkeypatch.setattr(mv, "_run", fake_run)
    monkeypatch.setattr(mv, "_rsvg", fake_rsvg)
    monkeypatch.setattr(mv, "_still_clip", lambda png, dur, out_mp4, **kw: out_mp4)
    monkeypatch.setattr(mv, "_slideshow_clip", lambda items, out_mp4, w, **kw: out_mp4)

    mv._build_scene_1_hook(raw_dir, work_dir, scale=2)
    scene1_svg = (work_dir / "scene1.svg").read_text(encoding="utf-8")
    assert "Live preview card: Santa&apos;s Wish List served from Archil (mock run)" in scene1_svg

    mv._build_scene_2_doctor_and_run(raw_dir, work_dir, scale=2)
    scene2_svg = (work_dir / "scene2_b.svg").read_text(encoding="utf-8")
    assert "--allow-contained" in scene2_svg

    mv._build_scene_7_security_and_results(work_dir, scale=2)
    mv._build_scene_8_end(work_dir, scale=2)

    assert ("scene1.svg", 3840, 2160) in rsvg_sizes
    assert ("scene7_a.svg", 3840, 2160) in rsvg_sizes
    assert ("scene8.svg", 3840, 2160) in rsvg_sizes
    assert any("--force-device-scale-factor=2.48" in cmd and "--window-size=1000,600" in cmd for cmd in chrome_cmds)


@pytest.mark.parametrize(
    ("include_replay", "bundle_key", "expected_job_id"),
    [
        (True, "jobs/20261211-bundle-id/export/repo.bundle", "20261211-replay-id"),
        (False, "jobs/20261211-bundle-id/export/repo.bundle", "20261211-bundle-id"),
    ],
)
def test_scene_6_job_id_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    include_replay: bool,
    bundle_key: str,
    expected_job_id: str,
) -> None:
    raw_dir = tmp_path / "raw"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    _write_min_raw_dir(raw_dir, include_replay=include_replay, bundle_key=bundle_key)

    monkeypatch.setattr(mv, "_run", lambda cmd, **kw: None)
    monkeypatch.setattr(mv, "_rsvg", lambda s, p, *a, **kw: (p.write_bytes(TINY_PNG), p)[1])
    monkeypatch.setattr(mv, "_slideshow_clip", lambda items, out_mp4, w, **kw: out_mp4)

    mv._build_scene_6_live_mock(raw_dir, work_dir, scale=1)
    assert expected_job_id in (work_dir / "scene6_b.svg").read_text(encoding="utf-8")
    assert expected_job_id in (work_dir / "scene6_d.svg").read_text(encoding="utf-8")


def test_build_report_scene_4k_bounded_chrome_geometry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    report_html = tmp_path / "report.html"
    report_html.write_text("<html><head></head><body><div>Report</div></body></html>", encoding="utf-8")

    chrome_cmds: list[list[str]] = []
    ffmpeg_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *, cwd: Path | None = None) -> None:
        if cmd[0] == "google-chrome-stable":
            chrome_cmds.append(cmd)
            for arg in cmd:
                if arg.startswith("--screenshot="):
                    Path(arg.split("=", 1)[1]).write_bytes(TINY_PNG)
        elif cmd[0] == "ffmpeg":
            ffmpeg_cmds.append(cmd)

    monkeypatch.setattr(mv, "_run", fake_run)
    monkeypatch.setattr(mv, "_rsvg", lambda s, p, *a, **kw: (p.write_bytes(TINY_PNG), p)[1])

    out = mv._build_report_scene(
        report_html,
        work_dir,
        tag="r10",
        pan_start_y=7030,
        pan_end_y=9900,
        hold_top_s=4.0,
        pan_s=14.0,
        title="Run #10",
        badge="badge",
        scale=2,
    )
    assert out.name == "r10.mp4"
    assert len(chrome_cmds) == 2
    assert "--force-device-scale-factor=2.70" in chrome_cmds[0]
    assert "--window-size=1423,900" in chrome_cmds[0]

    assert "--force-device-scale-factor=2.70" in chrome_cmds[1]
    win_arg = next(a for a in chrome_cmds[1] if a.startswith("--window-size="))
    win_w, win_h = (int(x) for x in win_arg.split("=", 1)[1].split(","))
    assert win_w == 1423 and win_h < 3000

    shifted_text = (work_dir / "r10_shifted.html").read_text(encoding="utf-8")
    assert "top:-5207px!important;" in shifted_text
    assert any("crop=3840:1716:0:'0+" in " ".join(c) for c in ffmpeg_cmds)


def test_main_validation_and_profile_all_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_dir = tmp_path / "raw"
    (raw_dir / "run8").mkdir(parents=True)
    (raw_dir / "run8" / "replay.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(mv.shutil, "which", lambda tool: None if tool == "magick" else f"/usr/bin/{tool}")
    monkeypatch.setattr(sys, "argv", ["make_video.py", "--raw-dir", str(raw_dir), "--profile", "master"])
    with pytest.raises(SystemExit, match="Required tool not found on PATH: magick"):
        mv.main()

    monkeypatch.setattr(mv.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    empty_raw = tmp_path / "empty_raw"
    empty_raw.mkdir()
    monkeypatch.setattr(sys, "argv", ["make_video.py", "--raw-dir", str(empty_raw), "--profile", "standard"])
    with pytest.raises(SystemExit, match="Missing exported raw captures"):
        mv.main()

    modes: list[str] = []
    monkeypatch.setattr(mv, "build_profile", lambda r, o, g, *, mode: modes.append(mode))
    monkeypatch.setattr(
        sys,
        "argv",
        ["make_video.py", "--raw-dir", str(raw_dir), "--out-dir", str(tmp_path / "out"), "--profile", "all"],
    )
    mv.main()
    assert modes == ["standard", "master"]
