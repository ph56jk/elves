"""Offline consistency checks for the ``docs/video/`` kit (SRT, SVG thumbnail, VHS tape, shot list, X posts)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import typer
from test_video_doc import X_LIMIT, x_weighted_length

from elves.cli import app

ROOT = Path(__file__).resolve().parents[1]
VIDEO_DIR = ROOT / "docs" / "video"
SRT_STAMP = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})$")


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


def test_subtitles_srt_is_sequential_non_overlapping_and_two_and_a_half_to_three_minutes() -> None:
    text = (VIDEO_DIR / "subtitles.srt").read_text(encoding="utf-8").strip()
    blocks = [block.strip() for block in re.split(r"\r?\n\r?\n+", text) if block.strip()]
    assert len(blocks) >= 5

    prev_end = 0
    for expected_idx, block in enumerate(blocks, start=1):
        lines = block.splitlines()
        assert len(lines) >= 3, f"SRT cue {expected_idx} lacks dialogue"
        assert int(lines[0].strip()) == expected_idx
        match = SRT_STAMP.fullmatch(lines[1].strip())
        assert match, f"bad SRT timestamp on cue {expected_idx}: {lines[1]!r}"
        start_ms = _to_ms(*match.groups()[:4])
        end_ms = _to_ms(*match.groups()[4:])
        assert start_ms >= prev_end, f"cue {expected_idx} overlaps previous cue"
        assert end_ms > start_ms, f"cue {expected_idx} has zero/negative duration"
        prev_end = end_ms

    assert 150_000 <= prev_end <= 180_000


def test_thumbnail_svg_is_valid_1280x720_and_self_contained() -> None:
    raw = (VIDEO_DIR / "thumbnail.svg").read_text(encoding="utf-8")
    root = ET.fromstring(raw)
    assert root.tag.endswith("svg")
    assert root.attrib.get("width") == "1280"
    assert root.attrib.get("height") == "720"
    assert "<script" not in raw.lower()
    without_ns = raw.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in without_ns.lower() and "https://" not in without_ns.lower()


def test_demo_tape_uses_only_registered_elves_subcommands() -> None:
    tape = (VIDEO_DIR / "demo.tape").read_text(encoding="utf-8")
    valid_commands = set(typer.main.get_command(app).commands)
    invoked = re.findall(r"\belves\s+([a-z][a-z-]*)", tape)
    assert invoked
    for cmd in invoked:
        assert cmd in valid_commands, f"demo.tape calls unknown command `elves {cmd}`"


def test_shot_list_cites_live_run_numbers() -> None:
    shot_list = (VIDEO_DIR / "shot-list.md").read_text(encoding="utf-8")
    for fact in ("300.7 s", "8.8 s", "30/0/0", "11/11", "65/65", "$0.054", "921.7 s", "51/0/0", "24/24", "22"):
        assert fact in shot_list


def _x_posts_in_kit() -> list[tuple[str, int, int, str]]:
    text = (VIDEO_DIR / "x-posts.md").read_text(encoding="utf-8")
    matches = re.findall(
        r"^### (Post [A-C]):[^\n]*\(raw (\d+) · on X (\d+)\)\n\n```text\n(.*?)\n```",
        text,
        re.S | re.M,
    )
    return [(name, int(raw), int(on_x), body) for name, raw, on_x, body in matches]


def test_x_posts_kit_has_three_valid_variants_under_280() -> None:
    posts = _x_posts_in_kit()
    assert [name for name, *_ in posts] == ["Post A", "Post B", "Post C"]
    for name, stated_raw, stated_on_x, body in posts:
        assert "@archildata" in body, name
        assert "#ArchilHolidayHack" in body, name
        assert body.count("REPO_URL") == 1, name
        assert body.count("VIDEO_URL") == 1, name
        assert len(body) == stated_raw <= X_LIMIT, name
        assert x_weighted_length(body) == stated_on_x <= X_LIMIT, name
