"""Video v3 stays honest and readable: timings add up, captions fit their scenes, numbers match the docs."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import video_v3_scenes as v3  # noqa: E402


def test_scenes_are_contiguous_and_last_about_36_seconds():
    t = 0.0
    for spec in v3.SCENE_SPECS:
        assert spec.start_s == pytest.approx(t)
        t += spec.duration_s
    assert v3.TOTAL_S == pytest.approx(36.0)
    assert len(v3.SCENE_TRANSITIONS) == len(v3.SCENE_SPECS) - 1


def test_captions_sit_inside_one_scene_and_are_short():
    for cue in v3.SUBTITLES:
        scene = [s for s in v3.SCENE_SPECS if s.start_s <= cue["start"] < s.start_s + s.duration_s]
        assert len(scene) == 1
        assert cue["end"] <= scene[0].start_s + scene[0].duration_s
        assert len(cue["text"]) <= 70
    srt = v3.srt_text()
    assert srt.count("-->") == len(v3.SUBTITLES)


def test_numbers_match_the_published_docs():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    results = (ROOT / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    for needle in ("10/10 Phase 5 runs", "0 merge conflicts", "51/51 HTTP checks", "109/109 elf-written app tests"):
        assert needle in readme
    assert "8.8 s to stop Santa, fork 3 or 6 elves and restart him" in readme
    totals = v3.RECEIPT_TOTALS
    assert (
        f"{totals['claims']} claims checked ({totals['verified']} verified, {totals['consistent']} consistent, "
        f"{totals['contradicted']} contradicted"
    ) in results
    assert "examples/north-pole.md" in results and "claude ×3, codex ×3" in results


def test_no_retired_or_personal_text_in_any_frame():
    pages = [v3.build_scene_html(i, portrait=p) for i in range(1, 8) for p in (False, True)]
    pages.append(v3.build_thumbnail_html())
    for html in pages:
        text = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", html)
        for banned in ("93/93", "38/38", "fork() in", "/home/", "3.04"):
            assert banned not in text
        assert not re.search(r"[\U0001F300-\U0001FAFF]", text)


def test_receipt_rows_are_real_claims_from_run_10():
    from elves.report import collect_report_data
    from elves.snapshot import load_snapshot

    snap = load_snapshot(ROOT / "elves" / "demo_data" / "20261210-1622Z-north-pole-workshop-dashboard.snapshot.json.gz")
    receipts = collect_report_data(snap.disk(), snap.job_id).receipts
    assert receipts is not None
    assert (receipts.total, receipts.verified, receipts.consistent, receipts.contradicted) == tuple(
        v3.RECEIPT_TOTALS[k] for k in ("claims", "verified", "consistent", "contradicted")
    )
    real = {(c.verdict, c.claim) for c in receipts.claims}
    for verdict, _agent, claim, _evidence in v3.RECEIPT_ROWS:
        assert any(v == verdict and claim in text for v, text in real), claim
