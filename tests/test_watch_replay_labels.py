"""Replay display labels on the two bundled recordings (Runs #8 and #10).

``elves demo`` is the first thing a judge sees. Two labels in its replay were wrong on the real
recordings: the QA elf's Sandbox cell showed ``-`` although it runs inside Santa's sandbox, and
Santa's ``[claude]`` brain tag vanished once the replay crossed his first recorded board write
(+794 s into Run #10) because the reconstruction rebuilt his row without the brain field he never
writes himself. These tests scan every replay frame of both bundled runs, so a regression in the
reconstruction or in the recordings themselves fails loudly.
"""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from elves.snapshot import bundled_snapshots, load_snapshot
from elves.watch import load_replay_data, replay_time_bounds, render_watch_view, snapshot_at
from elves.watch_format import short_sandbox_id

BUNDLED = bundled_snapshots()
assert BUNDLED, "elves/demo_data must ship the recorded runs these tests scan"


def _replay(path):
    snap = load_snapshot(path)
    disk = snap.disk() if callable(snap.disk) else snap.disk
    data = load_replay_data(disk, snap.job_id)
    start, end = replay_time_bounds(data)
    return snap, data, start, end


def _frame(snapshot: dict, width: int) -> str:
    console = Console(file=io.StringIO(), width=width, force_terminal=False, legacy_windows=False)
    console.print(render_watch_view(snapshot))
    return console.file.getvalue()


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.name[:24])
def test_santa_brain_tag_never_drops_across_the_whole_replay(path):
    snap, data, start, end = _replay(path)
    span_s = int((end - start) / 1000)
    missing: list[int] = []
    # 15 s steps catch any transient reconstruction drop; the final frame is checked exactly.
    for secs in list(range(0, span_s + 1, 15)) + [span_s]:
        snap_at = snapshot_at(data, start + secs * 1000, speed=1.0)
        row = next((b for b in snap_at["board"] if b.agent == "santa"), None)
        if row is None or row.brain is None:
            missing.append(secs)
    assert missing == [], f"santa's brain tag drops at +{missing[0]}s (and {len(missing) - 1} other times)"


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.name[:24])
def test_santa_brain_tag_matches_the_recorded_run_brain(path):
    snap, data, start, end = _replay(path)
    final = snapshot_at(data, end, speed=1.0)
    row = next(b for b in final["board"] if b.agent == "santa")
    # Both bundled runs are single-brain claude runs: anything else means the fallback invented a brain.
    assert row.brain == "claude"


def test_qa_elf_sandbox_cell_shows_santas_id_annotated_in_wide_and_narrow():
    path = next(p for p in BUNDLED if "1622Z" in p.name)  # Run #10: the recording with QA rounds
    snap, data, start, end = _replay(path)
    meta = data["meta"]
    santa_usage = next(u for u in meta.sandboxes if u.agent == "santa")
    assert not any(u.agent == "qa-elf" for u in meta.sandboxes), "the QA elf shares Santa's sandbox"
    assert any(b.agent == "qa-elf" for b in data["board"]) or "qa-elf" in data["logs"]

    final = snapshot_at(data, end, speed=1.0)
    short = short_sandbox_id(santa_usage.sandbox_id)
    wide = _frame(final, 160)
    qa_wide = next((line for line in wide.splitlines() if line.startswith("qa-elf")), "")
    assert f"{short} (santa's)" in qa_wide, f"qa-elf sandbox cell in a wide frame: {qa_wide!r}"
    narrow = _frame(final, 80)
    qa_narrow = next((line for line in narrow.splitlines() if line.startswith("qa-elf")), "")
    # Narrow frames keep only the annotation: the full id would widen the column for every row.
    assert "(santa's)" in qa_narrow, f"qa-elf sandbox cell in a narrow frame: {qa_narrow!r}"


def test_agents_with_their_own_sandbox_are_not_annotated_santas():
    path = next(p for p in BUNDLED if "1622Z" in p.name)
    snap, data, start, end = _replay(path)
    final = snapshot_at(data, end, speed=1.0)
    frame = _frame(final, 160)
    elf_row = next(line for line in frame.splitlines() if line.startswith("elf-1"))
    assert "(santa's)" not in elf_row


def test_run8_replay_also_shows_the_qa_row_on_santas_sandbox():
    path = next(p for p in BUNDLED if "1611Z" in p.name)  # Run #8: QA elf only logs, never writes the board
    snap, data, start, end = _replay(path)
    assert "qa-elf" in (data.get("logs") or {}), "Run #8 should have QA log traffic"
    final = snapshot_at(data, end, speed=1.0)
    meta = data["meta"]
    santa_usage = next(u for u in meta.sandboxes if u.agent == "santa")
    short = short_sandbox_id(santa_usage.sandbox_id)
    frame = _frame(final, 160)
    qa_row = next((line for line in frame.splitlines() if line.startswith("qa-elf")), "")
    if qa_row:  # the QA row exists only once its first log event is visible; end state must show it
        assert f"{short} (santa's)" in qa_row
    else:
        pytest.fail("no qa-elf row in Run #8's final replay frame although its logs are in the recording")
    narrow = _frame(final, 80)
    qa_narrow = next((line for line in narrow.splitlines() if line.startswith("qa-elf")), "")
    assert "(santa's)" in qa_narrow
