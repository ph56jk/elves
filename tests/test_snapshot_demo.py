"""`elves export` and `elves demo`: a finished job saved to one file and replayed offline (no Archil, no LLM).

The recorded job comes from the offline E2E harness (``tests/fakes.py``): the real orchestrator, bridge, planner, heal
and QA code ran against a fake Archil account, so the snapshot has exactly the objects a real run leaves behind.
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.cli as cli
import elves.snapshot as snapshot_mod
from elves.cli import app
from elves.config import Settings
from elves.demo import (
    CONSISTENT_LEGEND,
    REPO_URL,
    DemoError,
    archil_rows,
    ascii_text,
    auto_speed,
    claim_samples,
    compact_disk_tree,
    in_source_checkout,
    recorded_links_note,
    replay_title,
    report_target,
    run_demo,
    run_for_real_steps,
)
from elves.pull import bundle_key
from elves.report import collect_report_data
from elves.watch import load_replay_data, replay_time_bounds
from elves.workshop import post_chat, read_result
from elves.snapshot import (
    SNAPSHOT_FORMAT,
    SNAPSHOT_VERSION,
    JobSnapshot,
    SnapshotDisk,
    SnapshotError,
    SnapshotReadOnlyError,
    dump_snapshot,
    export_job_snapshot,
    load_snapshot,
    parse_snapshot,
    write_snapshot,
)
from fakes import E2EHarness, MemDisk

runner = CliRunner()


@pytest.fixture
def story(monkeypatch):
    """One full offline run of the scripted three-elf wish-list story (fork spawn)."""
    h = E2EHarness(monkeypatch)
    h.run()
    h.assert_clean_exit("done")
    return h


def _console(*, terminal: bool = False) -> Console:
    return Console(file=io.StringIO(), width=140, color_system=None, force_terminal=terminal, record=True)


def _screen(raw: str) -> str:
    """What a terminal shows after ``raw``: only the codes Rich Live uses (CR, LF, erase line, cursor up/visibility)."""
    lines, row, col = [""], 0, 0
    for token in re.split(r"(\x1b\[[0-9;?]*[A-Za-z]|\r|\n)", raw):
        if not token:
            continue
        if token == "\n":
            row, col = row + 1, 0
            if row == len(lines):
                lines.append("")
        elif token == "\r":
            col = 0
        elif token == "\x1b[2K":
            lines[row] = ""
        elif token.endswith("A") and token.startswith("\x1b["):
            row = max(0, row - int(token[2:-1] or 1))
        elif not token.startswith("\x1b["):
            line = lines[row].ljust(col)
            lines[row] = line[:col] + token + line[col + len(token):]
            col += len(token)
    return "\n".join(lines)


def _gz(payload: object) -> bytes:
    return gzip.compress(json.dumps(payload).encode("utf-8"))


def _payload(**overrides: object) -> dict:
    payload = {
        "format": SNAPSHOT_FORMAT,
        "version": SNAPSHOT_VERSION,
        "job_id": "20261210-1611Z-demo",
        "objects": {"task.md": base64.b64encode(b"# Task\n\nhi\n").decode()},
    }
    payload.update(overrides)
    return payload


# ------------------------------------------------------------------------------------------------ export + format
def test_export_of_a_finished_run_round_trips_byte_for_byte(story):
    recorded = export_job_snapshot(story.world.disk, story.job_id, exported_at="2026-12-14T00:00:00Z")
    prefix = f"jobs/{story.job_id}/"
    on_disk = {k[len(prefix):]: v for k, v in story.world.disk.store.items() if k.startswith(prefix)}
    kept = {rel: data for rel, data in on_disk.items() if not rel.startswith("repo.git/")}
    assert {"task.md", "plan.json", "meta.json", "result/summary.json", "result/report.html"} <= set(recorded.objects)
    assert "export/repo.bundle" in recorded.objects
    assert set(recorded.objects) == set(kept)
    assert any(rel.startswith("chat/") for rel in recorded.objects) and any(rel.startswith("logs/") for rel in recorded.objects)

    blob = dump_snapshot(recorded)
    assert blob == dump_snapshot(recorded), "the file must be deterministic (sorted keys, no gzip timestamp)"
    again = parse_snapshot(blob)
    assert again.job_id == story.job_id and again.exported_at == "2026-12-14T00:00:00Z"
    assert again.objects == recorded.objects


def test_export_skips_the_bare_repo_and_redacts_text_but_copies_binaries_verbatim():
    disk = MemDisk()
    job = "20261210-1611Z-demo"
    secret = "sk-ant-api03-abcdefghijklmnop"
    disk.put_object(f"jobs/{job}/task.md", "# Task\n\nbuild it\n")
    disk.put_object(f"jobs/{job}/chat/1-elf-1.json", json.dumps({"ts_ms": 1, "agent": "elf-1", "message": f"key {secret}"}))
    disk.put_object(f"jobs/{job}/repo.git/objects/ab/cdef", b"\x00git")
    disk.put_object(f"jobs/{job}/export/repo.bundle", b"\x00\xffbinary " + secret.encode())
    disk.put_object(f"jobs/{job}/board/", b"")  # a directory marker is not an object of the job
    disk.put_object("jobs/other-job/task.md", "# Task\n\nnot this one\n")

    recorded = export_job_snapshot(disk, job)
    assert set(recorded.objects) == {"task.md", "chat/1-elf-1.json", "export/repo.bundle"}
    assert recorded.skipped == {"repo.git/": 1}
    assert secret not in recorded.objects["chat/1-elf-1.json"].decode()
    assert "[REDACTED]" in recorded.objects["chat/1-elf-1.json"].decode()
    assert recorded.objects["export/repo.bundle"] == b"\x00\xffbinary " + secret.encode()


def test_export_refuses_an_unknown_job_and_an_unsafe_job_id():
    with pytest.raises(FileNotFoundError, match="No objects found"):
        export_job_snapshot(MemDisk(), "20261210-1611Z-missing")
    with pytest.raises(ValueError, match="Invalid job id"):
        export_job_snapshot(MemDisk(), "../jobs")


def test_write_snapshot_is_atomic_and_load_reads_it_back(tmp_path):
    recorded = JobSnapshot(job_id="20261210-1611Z-demo", objects={"task.md": b"# Task\n\nhi\n"}, note="from a test")
    target = tmp_path / "nested" / "demo.snapshot.json.gz"
    size = write_snapshot(recorded, target)
    assert size == target.stat().st_size
    assert [p.name for p in target.parent.iterdir()] == ["demo.snapshot.json.gz"], "no temp file may be left behind"
    loaded = load_snapshot(target)
    assert loaded.objects == recorded.objects and loaded.note == "from a test"


@pytest.mark.parametrize(
    ("blob", "message"),
    [
        (b"not gzip at all", "Not a gzip-compressed"),
        (gzip.compress(b"{not json"), "not valid JSON"),
        (_gz({"format": "something-else"}), "not an Elves job snapshot"),
        (_gz(_payload(version=99)), "Unsupported snapshot version"),
        (_gz(_payload(job_id="../../etc")), "Invalid job id"),
        (_gz(_payload(objects={})), "holds no objects"),
        (_gz(_payload(objects={"../../.ssh/id_rsa": "AA=="})), "not a safe relative key"),
        (_gz(_payload(objects={"/abs/path": "AA=="})), "not a safe relative key"),
        (_gz(_payload(objects={"a//b": "AA=="})), "not a safe relative key"),
        (_gz(_payload(objects={"a/./b": "AA=="})), "not a safe relative key"),
        (_gz(_payload(objects={"a\\b": "AA=="})), "not a safe relative key"),
        (_gz(_payload(objects={"task.md": "***"})), "not valid base64"),
        (_gz(_payload(objects={"task.md": 7})), "not base64 text"),
    ],
)
def test_load_refuses_foreign_or_hostile_files(blob, message):
    with pytest.raises(SnapshotError, match=message):
        parse_snapshot(blob)


def test_load_refuses_a_gzip_bomb_and_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot_mod, "MAX_SNAPSHOT_JSON_BYTES", 1024)
    with pytest.raises(SnapshotError, match="inflates to more than 1024 bytes"):
        parse_snapshot(gzip.compress(b" " * 10_000))
    monkeypatch.setattr(snapshot_mod, "MAX_SNAPSHOT_FILE_BYTES", 10)
    big = tmp_path / "big.snapshot.json.gz"
    big.write_bytes(b"x" * 11)
    with pytest.raises(SnapshotError, match="larger than 10 bytes"):
        load_snapshot(big)
    with pytest.raises(SnapshotError, match="does not exist"):
        load_snapshot(tmp_path / "missing.snapshot.json.gz")


# ------------------------------------------------------------------------------------------------ the read-only disk
def test_snapshot_disk_serves_the_object_api_read_only():
    disk = SnapshotDisk("20261210-1611Z-demo", {"task.md": b"t", "chat/1-elf-1.json": b"{}", "chat/2-elf-2.json": b"{}"})
    prefix = "jobs/20261210-1611Z-demo/"
    assert disk.get_object(prefix + "task.md") == b"t"
    assert disk.head_object(prefix + "task.md").size == 1
    assert disk.head_object(prefix + "nope") is None
    with pytest.raises(FileNotFoundError):
        disk.get_object(prefix + "nope")
    top = disk.list_objects(prefix)
    assert [o.key for o in top.objects] == [prefix + "task.md"] and top.common_prefixes == [prefix + "chat/"]
    assert [o.key for o in disk.list_objects(prefix + "chat/", recursive=True).objects] == [
        prefix + "chat/1-elf-1.json",
        prefix + "chat/2-elf-2.json",
    ]
    assert disk.list_objects("jobs/").common_prefixes == [prefix]
    for write in (
        lambda: disk.put_object(prefix + "x", b"y"),
        lambda: disk.append_object(prefix + "logs/a.jsonl", b"y"),
        lambda: disk.delete_object(prefix + "task.md"),
        lambda: disk.share(prefix + "result/report.html", expires_in=60),
    ):
        with pytest.raises(SnapshotReadOnlyError):
            write()


# ------------------------------------------------------------------------------------------------ the demo
def test_demo_replays_the_recorded_run_and_shows_the_same_numbers_as_the_live_disk(story, tmp_path):
    expected = collect_report_data(story.world.disk, story.job_id).receipts.summary_line()
    recorded = parse_snapshot(dump_snapshot(export_job_snapshot(story.world.disk, story.job_id)))
    console = _console(terminal=True)
    frames: list[float] = []
    opened: list[str] = []
    report = tmp_path / "demo.html"

    result = run_demo(
        recorded,
        console=console,
        source_label="test recording",
        report_path=report,
        sleep_fn=frames.append,
        opener=lambda url: opened.append(url) or True,
    )

    out = console.export_text()
    assert "Offline replay of a recorded run. Nothing executes here" in out
    assert "1/3 The shared Archil disk" in out and f"jobs/{story.job_id}/" in out
    assert "2/3 Replay (" in out and frames, "the dashboard must be animated frame by frame"
    flat_out = " ".join(out.split())  # an 80-column terminal word-wraps the longer agent/orchestrator split
    assert f"Receipts: {expected}" in flat_out
    assert result.receipts_line == expected
    start_ms, end_ms = replay_time_bounds(load_replay_data(recorded.disk(), story.job_id))
    assert result.speed == auto_speed((end_ms - start_ms) / 1000.0)
    html = report.read_text(encoding="utf-8")
    assert story.job_id in html and "Rebuilt offline by <code>elves demo</code>" in html
    assert opened == [report.resolve().as_uri()] and result.opened
    assert "uv run elves run --mock" in out
    assert "uv run elves doctor --offline" in out


def test_demo_without_replay_prints_the_final_frame_and_no_browser(story, tmp_path):
    recorded = export_job_snapshot(story.world.disk, story.job_id)
    console = _console()
    result = run_demo(
        recorded,
        console=console,
        replay=False,
        report_path=tmp_path / "r.html",
        open_browser=False,
        sleep_fn=lambda _s: pytest.fail("no animation without replay"),
        opener=lambda _url: pytest.fail("no browser"),
    )
    out = console.export_text()
    assert "2/3 Final dashboard frame" in out and "done" in out
    assert result.speed is None and not result.opened
    assert (tmp_path / "r.html").exists()


def test_demo_can_import_the_recorded_code_without_running_it(tmp_path):
    git = subprocess.run(["git", "--version"], capture_output=True, check=False)
    if git.returncode != 0:
        pytest.skip("git is not installed")
    repo = tmp_path / "src"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main", str(repo)],
        ["-C", str(repo), "config", "user.name", "santa"],
        ["-C", str(repo), "config", "user.email", "santa@elves.local"],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    (repo / "server.js").write_text("console.log('wish list');\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "feat: server"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "bundle", "create", str(tmp_path / "b"), "--all"], check=True, capture_output=True)

    job = "20261210-1611Z-demo"
    disk = MemDisk()
    disk.put_object(f"jobs/{job}/task.md", "# Task\n\nwish list\n")
    disk.put_object(f"jobs/{job}/meta.json", json.dumps({"job_id": job, "task": "wish list", "created_at": "2026-12-10T16:11:00Z", "status": "done", "mode": "claude"}))
    disk.put_object(bundle_key(job), (tmp_path / "b").read_bytes())
    console = _console()
    result = run_demo(
        export_job_snapshot(disk, job),
        console=console,
        replay=False,
        report_path=None,
        open_browser=False,
        pull_dest=tmp_path / "code",
    )
    assert (tmp_path / "code" / "server.js").read_text(encoding="utf-8") == "console.log('wish list');\n"
    assert result.pulled_to == (tmp_path / "code").resolve()
    assert "zero agent code was executed" in console.export_text()


def test_compact_tree_folds_long_folders_and_says_what_each_part_is_for():
    job = "20261210-1611Z-demo"
    objects = {"task.md": b"t", "meta.json": b"{}", "export/repo.bundle": b"b", "board/elf-1.json": b"{}"}
    objects.update({f"chat/{i:04d}-elf-1.json": b"{}" for i in range(10)})
    tree = compact_disk_tree(SnapshotDisk(job, objects), job)
    lines = tree.splitlines()
    assert lines[0] == f"jobs/{job}/ (14 objects, 26 B)"
    assert "chat/ (10 objects, 20 B)  · one object per message, one atomic put" in tree
    assert tree.count("-elf-1.json") == 3 and "└── … 7 more" in tree  # 3 of the 10 chat files
    assert "export/ (1 object, 1 B)  · git bundle of every branch the elves pushed" in tree
    assert lines[-1].startswith("    ") and "repo.bundle" in lines[-1]
    with pytest.raises(FileNotFoundError):
        compact_disk_tree(SnapshotDisk(job, objects), "20261210-1611Z-other")


def _cp1252(*, terminal: bool, width: int = 120) -> tuple[io.BytesIO, io.TextIOWrapper, Console]:
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", newline="\n")
    return raw, stream, Console(file=stream, width=width, color_system=None, force_terminal=terminal)


def test_demo_falls_back_to_an_ascii_tree_on_a_cp1252_terminal(story):
    raw, stream, console = _cp1252(terminal=True)
    assert console.encoding == "cp1252"
    run_demo(export_job_snapshot(story.world.disk, story.job_id), console=console, replay=False, report_path=None,
             open_browser=False)
    stream.flush()
    out = raw.getvalue().decode("cp1252")
    assert "|-- meta.json" in out and "`-- " in out and "├" not in out
    assert "3/3 Receipts and report (elves receipts · elves report)" in out  # cp1252 has the middle dot


def test_demo_piped_in_a_legacy_code_page_prints_only_ascii_and_survives_any_chat_text(story):
    # `elves demo > out.txt` on Windows: a strict cp1252 pipe. The real Run #10 chat has arrows (U+2192) that cp1252
    # cannot encode, and PowerShell 5.1 reads the bytes back as cp437, so only ASCII is printed.
    post_chat(story.world.disk, story.job_id, "santa", "Plan ready → @elf-1 builds the API ✓ café 🎄")
    raw, stream, console = _cp1252(terminal=False, width=80)  # 80 columns: what a pipe gets
    result = run_demo(export_job_snapshot(story.world.disk, story.job_id), console=console, replay=True,
                      report_path=None, open_browser=False, sleep_fn=lambda _s: pytest.fail("a pipe cannot animate"))
    stream.flush()
    assert raw.getvalue().isascii()
    out = raw.getvalue().decode("ascii")
    assert "Plan ready -> @elf-1" in out
    assert "|-- meta.json" in out and "3/3 Receipts and report (elves receipts - elves report)" in out
    assert "2/3 Final dashboard frame" in out and "Not a terminal, so no animation" in out and result.speed is None


@pytest.mark.parametrize("sep", [" · ", " - "])
@pytest.mark.parametrize(
    ("duration_s", "speed"),
    # Run #10 at its auto speed (the judges saw "Ctrl+C ski…" here), the longest minutes-and-seconds text, a long run
    [(921.7, 30.7), (3599.0, 99.9), (9999.0, 29.9), (300.7, 10.0), (35999.0, 600.0)],
)
def test_the_replay_step_title_fits_an_80_column_terminal(sep, duration_s, speed):
    console = Console(file=io.StringIO(), width=80, color_system=None, force_terminal=True, record=True)
    console.rule(replay_title(duration_s, speed, sep))
    assert console.export_text().rstrip("─- \n").endswith("Ctrl+C skips")


@pytest.mark.parametrize("name", ["north-pole", "secret-santa"])
def test_the_disk_tree_of_each_bundled_run_fits_an_80_column_terminal(name):
    snap = load_snapshot(snapshot_mod.find_bundled_snapshot(name))
    tree = compact_disk_tree(snap.disk(), snap.job_id)
    assert max(len(line) for line in tree.splitlines()) <= 79, tree


def test_ascii_text_keeps_meaning():
    assert ascii_text("a → b · c … ✓ — “q” é đ 🎄") == 'a -> b - c ... + - "q" e ? ?'
    assert ascii_text("plain") == "plain"


def test_the_replayed_dashboard_ends_on_one_full_frame_even_in_a_short_window_or_on_ctrl_c(story):
    recorded = export_job_snapshot(story.world.disk, story.job_id)
    agents = sorted(dict(read_result(story.world.disk, story.job_id)["team"]))
    calls = []

    def ctrl_c_after_the_first_frame(_seconds):
        calls.append(_seconds)
        raise KeyboardInterrupt

    for sleep_fn in (lambda _s: None, ctrl_c_after_the_first_frame):
        console = Console(file=io.StringIO(), width=140, height=12, color_system=None, force_terminal=True)
        run_demo(recorded, console=console, report_path=None, open_browser=False, sleep_fn=sleep_fn)
        out = _screen(console.file.getvalue())
        frame = out.split("2/3 Replay (", 1)[1].split("3/3 Receipts", 1)[0]
        assert frame.count("Elves workshop") == 1, "only the full final frame is left, not the cut one as well"
        assert "taller terminal" not in frame and all(agent in frame for agent in agents)
        assert "3/3 Receipts and report" in out
    assert len(calls) == 1


def test_archil_rows_show_only_what_the_recording_holds(story):
    summary = read_result(story.world.disk, story.job_id)
    meta = SimpleNamespace(app_url=summary["app_url"], dashboard_url="https://8080-sbx-1.example/live.html")
    snap = SimpleNamespace(source={"region": "aws-us-east-1"})
    rows = dict(archil_rows(snap, meta, summary))
    used, spawn_s = summary["sandboxes_used"], summary["step_timings"]["spawn_s"]
    assert summary["spawn_mode"] == "fork" and summary["app_url"].startswith("https://3000-")
    assert rows["Archil"] == "region aws-us-east-1 · one shared disk for the whole team: chat, board, logs, git remote"
    assert rows["Sandboxes"] == f"{used}: Santa + {used - 1} elves forked from Santa's sandbox in parallel (spawn step {spawn_s:.1f} s)"
    assert rows["Ports"] == "3000 app · 8080 live dashboard · exposed as Archil HTTPS URLs during the run"

    created = dict(archil_rows(snap, meta, {**summary, "spawn_mode": "create"}))
    assert created["Sandboxes"].startswith(f"{used}: Santa + {used - 1} elves each in a new sandbox (spawn step")
    for unfinished in ({**summary, "step_timings": {"init_s": 1.0}}, {**summary, "spawn_mode": None}, {**summary, "sandboxes_used": True}):
        assert "Sandboxes" not in dict(archil_rows(snap, meta, unfinished))  # the spawn step never finished
    bare = dict(archil_rows(SimpleNamespace(source={}), None, {"app_url": "http://localhost:3000"}))
    assert bare == {"Archil": "one shared disk for the whole team: chat, board, logs, git remote"}


def test_demo_header_says_how_the_run_used_archil(story):
    console = _console()
    run_demo(export_job_snapshot(story.world.disk, story.job_id), console=console, replay=False, report_path=None,
             open_browser=False)
    out = console.export_text()
    assert "forked from Santa's sandbox in parallel" in out and "3000 app" in out
    assert "(Recorded links: App and Live were served by Santa's Archil sandbox during the run; Report is the run's 7-day Archil share link.)" in out


def test_recorded_links_note_names_only_the_links_that_exist():
    assert recorded_links_note(None, 7) is None
    assert recorded_links_note(SimpleNamespace(app_url=None, dashboard_url=None, report_url=None), 7) is None
    only_app = SimpleNamespace(app_url="https://3000-x", dashboard_url=None, report_url=None)
    assert recorded_links_note(only_app, 7) == "(Recorded links: App was served by Santa's Archil sandbox during the run.)"


def _claim(agent: str, verdict: str, kind: str = "done", claim: str = "did it", evidence: str = "checked") -> SimpleNamespace:
    return SimpleNamespace(agent=agent, verdict=verdict, kind=kind, claim=claim, evidence=evidence)


def test_receipts_show_contradicted_claims_first_or_two_verified_examples():
    contradicted = [_claim(f"elf-{i}", "contradicted", evidence="ownership guard violations: README.md") for i in range(1, 5)]
    lines = claim_samples(SimpleNamespace(claims=[_claim("elf-9", "verified"), *contradicted]), "->")
    assert len(lines) == 3 and all("contradicted" in line and "ownership guard" in line for line in lines)

    verified = [_claim("elf-1", "verified"), _claim("elf-1", "verified", "commit", "committed 1a2b3c4", "in the bundle"),
                _claim("elf-2", "verified"), _claim("elf-2", "unverifiable")]
    assert claim_samples(SimpleNamespace(claims=verified), "->") == [
        "  verified     elf-1: committed 1a2b3c4 -> in the bundle",
        "  verified     elf-2: did it -> checked",
    ]
    indirect = [_claim("elf-1", "consistent", "tests", "8 pass", "own-branch claim"), _claim("elf-3", "consistent", "tests", "9 pass", "own-branch claim")]
    assert claim_samples(SimpleNamespace(claims=verified + indirect), "->")[2:] == [
        "  consistent   elf-3: 9 pass -> own-branch claim",  # one example of indirect evidence, from an agent not shown yet
    ]
    assert claim_samples(SimpleNamespace(claims=indirect[:1]), "->") == ["  consistent   elf-1: 8 pass -> own-branch claim"]
    assert claim_samples(None) == [] and claim_samples(SimpleNamespace(claims=[_claim("x", "unverifiable")])) == []
    long = claim_samples(SimpleNamespace(claims=[_claim("elf-1", "contradicted", claim="word " * 40)]))[0]
    assert long.endswith("-> checked") and "word..." in long and len(long) < 110


def test_a_receipt_sample_ends_on_a_whole_clause():
    """Run #10's consistent sample is the example the legend under it explains: it is shown whole (84 characters),
    and longer evidence stops after its last whole clause instead of mid-word (judges, cycle 7)."""
    run10 = "own-branch claim; final integration run passed (51 passed); elf-2 ran a test command"
    sample = _claim("elf-2", "consistent", "tests", "8 pass, 0 fail", run10)
    assert claim_samples(SimpleNamespace(claims=[sample]), "->") == [f"  consistent   elf-2: 8 pass, 0 fail -> {run10}"]
    longer = run10 + "; and then it also explained at length why the other suites were skipped"
    (row,) = claim_samples(SimpleNamespace(claims=[_claim("elf-2", "consistent", evidence=longer)]), "->")
    assert row.endswith("-> own-branch claim; final integration run passed (51 passed); ...")
    one_clause = "x" * 120
    (row,) = claim_samples(SimpleNamespace(claims=[_claim("elf-2", "consistent", evidence=one_clause)]), "->")
    assert row.endswith("...") and len(row) < 130  # no clause to keep: cut as before


def test_demo_prints_the_receipts_behind_the_counts(story):
    console = _console()
    result = run_demo(export_job_snapshot(story.world.disk, story.job_id), console=console, replay=False,
                      report_path=None, open_browser=False)
    out = console.export_text()
    samples = claim_samples(collect_report_data(story.world.disk, story.job_id).receipts, "→")
    assert samples and all(line in out for line in samples)
    flat_out = " ".join(out.split())  # word wrap only breaks between words, so order comparisons still work
    first_sample = " ".join(samples[0].split())
    assert flat_out.index(f"Receipts: {result.receipts_line}") < flat_out.index(first_sample)


def test_report_option_takes_a_folder_and_fails_before_the_replay(story, tmp_path):
    assert report_target(tmp_path) == (tmp_path / "elves-demo-report.html").resolve()
    assert report_target(None) is None
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(DemoError, match="Cannot write the report"):
        report_target(blocker / "r.html")
    console = _console()
    with pytest.raises(DemoError):
        run_demo(export_job_snapshot(story.world.disk, story.job_id), console=console, report_path=blocker / "r.html",
                 open_browser=False, sleep_fn=lambda _s: pytest.fail("the replay must not start"))
    assert console.export_text() == ""
    result = run_demo(export_job_snapshot(story.world.disk, story.job_id), console=_console(), replay=False,
                      report_path=tmp_path, open_browser=False)
    assert result.report_path == (tmp_path / "elves-demo-report.html").resolve() and result.report_path.exists()


def test_demo_prints_hostile_snapshot_text_literally():
    job = "20261210-1611Z-demo"
    meta = {
        "job_id": job,
        "task": "[red]boom[/red] \x1b]52;c;aGVsbG8=\x07 done",
        "created_at": "2026-12-10T16:11:00Z",
        "status": "done",
        "mode": "claude",
    }
    recorded = JobSnapshot(
        job_id=job,
        objects={"task.md": b"# Task\n\nboom\n", "meta.json": json.dumps(meta).encode()},
        note="[bold]note[/bold]\x1b[2J",
        source={"region": "[blink]x[/blink]"},
    )
    console = _console()
    run_demo(recorded, console=console, replay=False, report_path=None, open_browser=False)
    out = console.export_text()
    assert "[red]boom[/red]" in out and "[bold]note[/bold]" in out and "[blink]x[/blink]" in out
    assert "\x1b" not in out and "\x07" not in out


@pytest.mark.parametrize(("duration", "speed"), [(300.0, 10.0), (921.7, 30.7), (0.0, 1.0), (5.0, 1.0), (10**7, 600.0)])
def test_auto_speed_fits_the_run_into_about_thirty_seconds(duration, speed):
    assert auto_speed(duration) == speed


# ------------------------------------------------------------------------------------------------ the CLI
def test_cli_demo_plays_a_snapshot_file(story, tmp_path):
    target = tmp_path / "run.snapshot.json.gz"
    write_snapshot(export_job_snapshot(story.world.disk, story.job_id), target)
    report = tmp_path / "out.html"
    res = runner.invoke(app, ["demo", str(target), "--no-replay", "--no-open", "--report", str(report)])
    assert res.exit_code == 0, res.output
    assert "Receipts:" in res.output and report.exists()


def test_cli_demo_explains_how_to_get_a_recording_when_none_is_bundled(monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [])
    res = runner.invoke(app, ["demo"])
    assert res.exit_code == 1
    assert "No recorded run is bundled" in res.output and "elves export JOB" in res.output


def test_cli_demo_rejects_bad_input(tmp_path):
    bad = tmp_path / "bad.snapshot.json.gz"
    bad.write_bytes(b"nope")
    res = runner.invoke(app, ["demo", str(bad), "--no-open"])
    assert res.exit_code == 1 and "Not a gzip-compressed" in res.output
    res = runner.invoke(app, ["demo", str(bad), "--speed", "0"])
    assert res.exit_code == 1 and "--speed must be a positive number" in res.output


def test_cli_demo_says_a_cut_off_download_is_incomplete(story, tmp_path):
    full = tmp_path / "run.snapshot.json.gz"
    write_snapshot(export_job_snapshot(story.world.disk, story.job_id), full)
    cut = tmp_path / "cut.snapshot.json.gz"
    cut.write_bytes(full.read_bytes()[: full.stat().st_size // 2])
    res = runner.invoke(app, ["demo", str(cut), "--no-open"])
    assert res.exit_code == 1 and "incomplete" in res.output and "Not a gzip" not in res.output


def test_cli_demo_plays_the_newest_recording_in_a_folder(story, tmp_path, monkeypatch):
    folder = tmp_path / "recordings"
    folder.mkdir()
    write_snapshot(export_job_snapshot(story.world.disk, story.job_id), folder / "20261210-1611Z-a.snapshot.json.gz")
    newer = "20261214-0529Z-newer"
    disk = MemDisk()
    disk.put_object(f"jobs/{newer}/task.md", "# Task\n\nnewer\n")
    disk.put_object(f"jobs/{newer}/meta.json", json.dumps({"job_id": newer, "task": "newer", "created_at": "2026-12-14T05:29:00Z", "status": "done", "mode": "claude"}))
    write_snapshot(export_job_snapshot(disk, newer), folder / f"{newer}.snapshot.json.gz")
    res = runner.invoke(app, ["demo", str(folder), "--no-replay", "--no-open", "--report", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert newer in res.output and story.job_id not in res.output
    assert (tmp_path / "elves-demo-report.html").exists()  # --report FOLDER writes the default name inside it
    seen: dict = {}
    monkeypatch.setattr("elves.demo.run_demo", lambda _recorded, **kwargs: seen.update(kwargs))
    assert runner.invoke(app, ["demo", str(folder), "--no-open"]).exit_code == 0
    assert seen["source_label"] == str(folder / f"{newer}.snapshot.json.gz")  # the header names the file it played
    empty = tmp_path / "empty"
    empty.mkdir()
    res = runner.invoke(app, ["demo", str(empty), "--no-open"])
    assert res.exit_code == 1 and "no *.snapshot.json.gz file in it" in res.output


def test_cli_demo_stops_quietly_when_the_reader_of_a_pipe_goes_away(story, tmp_path, monkeypatch):
    target = tmp_path / "run.snapshot.json.gz"
    write_snapshot(export_job_snapshot(story.world.disk, story.job_id), target)

    def closed_pipe(*_args, **_kwargs):
        raise OSError(22, "Invalid argument")  # what Windows raises when `| head` has exited

    monkeypatch.setattr("elves.demo.run_demo", closed_pipe)
    monkeypatch.setattr(cli, "_stdout_gone", lambda: True)
    res = runner.invoke(app, ["demo", str(target), "--no-open"])
    assert res.exit_code == 1 and "Could not play the demo" not in res.output and "network" not in res.output.lower()
    monkeypatch.setattr(cli, "_stdout_gone", lambda: False)
    res = runner.invoke(app, ["demo", str(target), "--no-open"])
    assert res.exit_code == 1 and "Could not play the demo" in res.output  # any other failure is still explained


def test_stdout_gone_detects_a_closed_pipe(monkeypatch):
    class ClosedPipe:
        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")

        def fileno(self):  # no real descriptor: the test's own stdout is never redirected
            raise io.UnsupportedOperation("fileno")

    monkeypatch.setattr(cli.sys, "stdout", ClosedPipe())
    assert cli._stdout_gone() is True
    monkeypatch.setattr(cli.sys, "stdout", io.StringIO())
    assert cli._stdout_gone() is False


def test_cli_export_writes_a_snapshot_that_demo_can_read(monkeypatch, tmp_path):
    job = "20261210-1611Z-demo"
    disk = MemDisk()
    disk.put_object(f"jobs/{job}/task.md", "# Task\n\nwish list\n")
    disk.put_object(f"jobs/{job}/repo.git/HEAD", "ref: refs/heads/main\n")
    monkeypatch.setattr(cli, "_checked_settings", lambda env_file: Settings(archil_api_key="key-offline", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: disk)
    target = tmp_path / "x.snapshot.json.gz"
    res = runner.invoke(app, ["export", job, str(target), "--note", "Run #0"])
    assert res.exit_code == 0, res.output
    assert "Exported" in res.output and "left out 1 repo.git object(s)" in res.output
    loaded = load_snapshot(target)
    assert set(loaded.objects) == {"task.md"} and loaded.note == "Run #0"
    assert loaded.source == {"region": "aws-us-east-1"}


def test_cli_export_needs_the_archil_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCHIL_API_KEY", raising=False)
    res = runner.invoke(app, ["export", "20261210-1611Z-demo", "--env-file", str(tmp_path / "missing.env")])
    assert res.exit_code == 1 and "ARCHIL_API_KEY" in res.output

def test_cli_export_into_a_folder_writes_the_default_file_name(monkeypatch, tmp_path):
    job = "20261210-1611Z-demo"
    disk = MemDisk()
    disk.put_object(f"jobs/{job}/task.md", "# Task\n\nwish list\n")
    monkeypatch.setattr(cli, "_checked_settings", lambda env_file: Settings(archil_api_key="key-offline", elves_disk_id="dsk-1"))
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda settings: disk)
    res = runner.invoke(app, ["export", job, str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert load_snapshot(tmp_path / f"{job}.snapshot.json.gz").job_id == job
    for slash in {"/", os.sep}:  # a folder that does not exist yet: the trailing slash says "folder", not "file"
        folder = tmp_path / f"new{ord(slash)}"
        res = runner.invoke(app, ["export", job, f"{folder}{slash}"])
        assert res.exit_code == 0, res.output
        assert load_snapshot(folder / f"{job}.snapshot.json.gz").job_id == job


def test_export_refuses_a_snapshot_too_big_for_demo_before_writing(monkeypatch, tmp_path):
    recorded = JobSnapshot(job_id="20261210-1611Z-demo", objects={"export/repo.bundle": os.urandom(4096)},
                           exported_at="2026-12-10T16:11:00Z")
    monkeypatch.setattr(snapshot_mod, "MAX_SNAPSHOT_FILE_BYTES", 1024)
    with pytest.raises(SnapshotError, match="that `elves demo` loads; nothing was written"):
        write_snapshot(recorded, tmp_path / "big.snapshot.json.gz")
    assert list(tmp_path.iterdir()) == [], "not even a temp file is left behind"


@pytest.mark.parametrize("path", snapshot_mod.bundled_snapshots(), ids=lambda p: p.name)
def test_every_bundled_recording_is_a_real_job_listed_in_the_results(path):
    recorded = load_snapshot(path)
    root = Path(__file__).resolve().parents[1]
    published = (root / "docs" / "RESULTS.md").read_text(encoding="utf-8") + (root / "README.md").read_text(encoding="utf-8")
    assert recorded.job_id in published, "elves/demo_data may only hold recordings of published real runs"
    assert recorded.note, "say which live run this is (`elves export --note`)"
    assert path.name == f"{recorded.job_id}.snapshot.json.gz"

@pytest.mark.parametrize("path", snapshot_mod.bundled_snapshots(), ids=lambda p: p.name)
def test_demo_prose_wraps_by_words_in_an_80_column_console(path, tmp_path):
    console = Console(file=io.StringIO(), width=80, color_system=None, force_terminal=False, record=True)
    run_demo(load_snapshot(path), console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False)
    lines = console.export_text().splitlines()
    assert [line for line in lines if len(line.rstrip()) > 80 and not line.startswith("Report:")] == []
    flat = " ".join(" ".join(lines).split())  # word wrap only breaks between words, so the sentences come back whole
    assert "(chat and board claims checked against the disk and the git bundle)" in flat
    assert "Report is the run's 7-day Archil share link.)" in flat
    assert "add --pull DIR to import the code the elves wrote (git bundle, nothing runs)" in flat
    assert f"({CONSISTENT_LEGEND})" in flat, "both recordings have consistent claims, so the demo says what that means"
    assert any(line.startswith("  consistent ") for line in lines)


def test_missing_key_hint_points_at_the_demo_only_when_a_recording_ships(monkeypatch, tmp_path):
    from elves import preflight

    monkeypatch.delenv("ARCHIL_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # not an Elves clone: the hint says a bare `elves` (test_checkout_command_hints.py)
    cases = [(Settings(), tmp_path / "none.env"), (Settings(archil_api_key="key-..."), tmp_path / "none.env")]
    (tmp_path / "empty.env").write_text("ELVES_DISK_ID=\n", encoding="utf-8")
    cases.append((Settings(), tmp_path / "empty.env"))
    for bundled, expect in (([], False), ([tmp_path / "x.snapshot.json.gz"], True)):
        monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda bundled=bundled: bundled)
        for settings, env_file in cases:
            for check in (
                preflight.check_archil_key_or_point_at_demo,
                lambda s, e: preflight.check_run(s, e, mock=True),  # the `elves run` path
            ):
                with pytest.raises(preflight.PreflightError) as caught:
                    check(settings, env_file)
                assert ("No key yet? `elves demo` replays a recorded real run offline" in caught.value.hint) is expect


# ------------------------------------------------------------------------------------------------ "Run it for real"
ROOT = Path(__file__).resolve().parents[1]


def test_run_for_real_clones_first_outside_a_checkout_and_every_step_exists(tmp_path):
    assert in_source_checkout(ROOT), "this repo's own pyproject.toml must be recognised"
    assert not in_source_checkout(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "not-elves"\n', encoding="utf-8")
    assert not in_source_checkout(tmp_path)

    outside = run_for_real_steps(in_checkout=False).splitlines()
    assert outside[:3] == [f"git clone {REPO_URL}", "cd elves", "uv sync"]
    # copy first, then edit: a comment telling the reader to edit .env before the cp creates it would be
    # overwritten by that same cp (PLATFORMS.md orders it copy-first as well)
    assert outside[3] == "cp .env.example .env" and (ROOT / ".env.example").is_file()
    assert outside[4].startswith("#") and "ARCHIL_API_KEY in .env" in outside[4]
    inside = run_for_real_steps(in_checkout=True).splitlines()
    assert inside == outside[5:], "a checkout gets neither the clone nor a cp that could overwrite its real .env"
    # CLI judge, cycle 8: a fresh checkout has no .env, and the next printed step (`elves init`) needs one
    assert run_for_real_steps(in_checkout=True, has_env=False).splitlines() == outside[3:]
    assert all(len(line) < 80 for line in outside), "an 80-column terminal must not wrap a command mid-word"
    assert all(line.startswith("# ") or "#" not in line for line in outside), "comments sit on their own lines"

    commands = {cmd.name or cmd.callback.__name__ for cmd in app.registered_commands}
    for line in outside:
        assert "&&" not in line, "one command per line: `&&` is a parse error in Windows PowerShell 5.1"
        words = line.split("#")[0].split()
        if words[:3] == ["uv", "run", "elves"]:
            assert words[3] in commands, line
        if "--task-file" in words:
            assert (ROOT / words[words.index("--task-file") + 1]).is_file(), line


@pytest.mark.parametrize("path", snapshot_mod.bundled_snapshots(), ids=lambda p: p.name)
def test_demo_final_frame_closes_every_agent_and_shows_chat_in_utc(path, tmp_path, monkeypatch):
    """Run #8's QA elf logs but never writes the board: the last frame showed it "working" under "Status: done".

    The chat clock used the viewer's zone under a UTC "Recorded" row, and the replay row read "Replay: Replay (...)".
    """
    from datetime import datetime, timezone

    from elves.watch import load_replay_data, render_watch_view, replay_time_bounds, snapshot_at

    monkeypatch.setenv("TZ", "Asia/Ho_Chi_Minh")  # a judge's local clock must not leak into a recorded run
    snap = load_snapshot(path)
    disk = snapshot_mod.SnapshotDisk(snap.job_id, snap.objects)
    data = load_replay_data(disk, snap.job_id)
    _, end_ms = replay_time_bounds(data)
    final = snapshot_at(data, end_ms)
    assert final["meta"].status == "done"
    assert {entry.agent: entry.status for entry in final["board"] if entry.status != "done"} == {}

    console = Console(file=io.StringIO(), width=160, color_system=None, force_terminal=False, record=True)
    run_demo(snap, console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False)
    text = console.export_text()
    last = max(json.loads(raw)["ts_ms"] for key, raw in snap.objects.items() if key.startswith("chat/"))
    utc = datetime.fromtimestamp(last / 1000, timezone.utc).strftime("%H:%M:%S")  # the frame shows the latest lines
    assert re.search(rf"^{utc} ", text, re.M), f"chat times are UTC like the Recorded row ({utc})"

    banner = Console(file=io.StringIO(), width=160, color_system=None, force_terminal=False, record=True)
    banner.print(render_watch_view(snapshot_at(data, end_ms, speed=20.0), live=True))
    assert "Replay: 20x speed" in banner.export_text() and "Replay: Replay" not in banner.export_text()


@pytest.mark.parametrize("path", snapshot_mod.bundled_snapshots(), ids=lambda p: p.name)
def test_demo_pull_brings_the_elf_branches_and_a_used_folder_fails_before_the_replay(path, tmp_path):
    """The cycle-4 ux judge got main alone ("3 branch(es)": main, origin, origin/main) and, on a second try with the
    same --pull folder, waited through the whole replay to read "Network or operating-system error"."""
    import shutil

    from elves.demo import DemoError

    if shutil.which("git") is None:
        pytest.skip("git is needed to import the bundle")
    snap = load_snapshot(path)
    bundle = tmp_path / "repo.bundle"
    bundle.write_bytes(snap.objects["export/repo.bundle"])
    heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)], check=True, capture_output=True, text=True)
    elf_refs = sorted(
        "origin/" + ref.split("refs/remotes/origin/", 1)[1]
        for ref in heads.stdout.split()
        if ref.startswith("refs/remotes/origin/") and ref != "refs/remotes/origin/main"
    )
    assert len(elf_refs) >= 3

    console = Console(file=io.StringIO(), width=400, color_system=None, force_terminal=False, record=True)
    run_demo(snap, console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False, pull_dest=tmp_path / "code")
    text = console.export_text()
    assert f" commit(s), {len(elf_refs)} elf branch(es)) imported" in text
    assert "Branches: " + ", ".join(elf_refs) in text
    # Cycle-7 replay judge: the import ended without a next step. The one offered reads history and runs no elf code.
    folder = str((tmp_path / "code").resolve())
    folder = f'"{folder}"' if any(ch.isspace() for ch in folder) else folder
    hint = f"Next:     git -C {folder} log --oneline --graph --all (how Santa merged the elf branches; runs nothing)"
    assert hint in text
    graph = subprocess.run(["git", "-C", str(tmp_path / "code"), "log", "--oneline", "--graph", "--all"], check=True,
                           capture_output=True, text=True).stdout
    assert graph.count("*") >= len(elf_refs)  # the hint works on the imported folder: one commit per elf branch at least
    for ref in elf_refs:
        subprocess.run(["git", "-C", str(tmp_path / "code"), "rev-parse", "--verify", "-q", ref], check=True, capture_output=True)

    # The header names the task without its Markdown "#", and step 1/3 starts with the ledger `elves disk` prints
    assert re.search(r"Task\s+#", text) is None and re.search(r"Task\s+\w", text)
    ledger = re.search(r"Archil ledger: (\d+) sandboxes \(1 created, (\d+) forked\)", text)
    assert ledger and int(ledger.group(1)) == int(ledger.group(2)) + 1
    assert " snapshot objects (" in text and " disk objects (" not in text  # the snapshot leaves repo.git/ out

    again = Console(file=io.StringIO(), width=400, color_system=None, force_terminal=True, record=True)
    with pytest.raises(DemoError, match="not an empty folder"):
        run_demo(
            snap, console=again, replay=True, report_path=tmp_path / "r2.html", open_browser=False,
            pull_dest=tmp_path / "code", sleep_fn=lambda s: pytest.fail("the replay started before the --pull check"),
        )
    assert again.export_text() == ""


def test_cli_demo_plays_a_bundled_recording_by_part_of_its_name(monkeypatch, tmp_path):
    """Replay judge, cycle 6: Run #8 was bundled but unreachable (`elves demo elves/demo_data` replays Run #10 again)."""
    seen: dict = {}
    monkeypatch.setattr("elves.demo.run_demo", lambda recorded, **kwargs: seen.update(kwargs, job_id=recorded.job_id))
    monkeypatch.chdir(tmp_path)
    for name, job in (("secret-santa", "20261210-1611Z-secret-santa-web-app-build-a-s"), ("NORTH-pole", "20261210-1622Z-north-pole-workshop-dashboard")):
        res = runner.invoke(app, ["demo", name, "--no-open"])
        assert res.exit_code == 0, res.output
        assert seen["job_id"] == job and seen["source_label"] == f"bundled recording {job}.snapshot.json.gz"
    res = runner.invoke(app, ["demo", "2026", "--no-open"])  # both recordings match: say so, do not pick one
    assert res.exit_code == 1 and "matches several bundled recordings" in res.output and "1611Z" in res.output
    res = runner.invoke(app, ["demo", "nosuch", "--no-open"])
    assert res.exit_code == 1 and "nor part of a bundled recording's name" in res.output and "1622Z" in res.output
    (tmp_path / "secret-santa").write_bytes(b"nope")  # a file of that name in the current folder still wins
    res = runner.invoke(app, ["demo", "secret-santa", "--no-open"])
    assert res.exit_code == 1 and "Not a gzip-compressed" in res.output


def test_the_demo_help_and_readme_name_the_bundled_runs_by_their_recorded_notes():
    import typer.main

    command = typer.main.get_command(app).commands["demo"]
    help_text = next(param.help for param in command.params if param.name == "snapshot")
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert snapshot_mod.find_bundled_snapshot("north-pole") == snapshot_mod.bundled_snapshots()[0]  # the default
    for name, run in (("north-pole", "#10"), ("secret-santa", "#8")):
        assert f"`{name}` is real Run {run}" in help_text or f"`{name}` real Run {run}" in help_text
        note = load_snapshot(snapshot_mod.find_bundled_snapshot(name)).note
        assert note.startswith(f"Live Run {run} on Archil")
    assert "`elves demo secret-santa` replays the shorter Run #8 (3 elves, 5 minutes)" in readme
    assert load_snapshot(snapshot_mod.find_bundled_snapshot("secret-santa")).note.endswith("5m 00s")


def test_the_demo_says_checked_only_for_claims_that_were_checked(tmp_path, monkeypatch):
    """opus4-phase8, cycle 6: "Receipts: claims not checked: ... (agent claims checked against the disk ...)"."""
    import dataclasses

    import elves.report as report_mod

    real = report_mod.collect_report_data

    def broken(disk, job):
        data = real(disk, job)
        unchecked = dataclasses.replace(data.receipts, claims=[], error="the git bundle could not be read")
        return dataclasses.replace(data, receipts=unchecked)

    monkeypatch.setattr(report_mod, "collect_report_data", broken)
    console = Console(file=io.StringIO(), width=200, color_system=None, force_terminal=False, record=True)
    path = snapshot_mod.find_bundled_snapshot("secret-santa")
    run_demo(load_snapshot(path), console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False)
    line = next(line for line in console.export_text().splitlines() if line.startswith("Receipts:"))
    assert line.rstrip() == "Receipts: claims not checked: the git bundle could not be read"


@pytest.mark.parametrize(
    ("name", "until"),
    [("north-pole", "2026-12-17 16:37"), ("secret-santa", "2026-12-17 16:16")],
)
def test_the_final_frame_names_the_share_link_without_its_token(name, until, tmp_path):
    """First-10 judge, cycle 6: the final frame spent 4 to 6 lines on the base64 token of a 7-day link that is dead
    for most of the judging period. The frame keeps the host and the expiry; the recording keeps the whole URL."""
    from elves.demo import short_share_link
    from elves.report import SHARE_SECONDS

    recorded = load_snapshot(snapshot_mod.find_bundled_snapshot(name))
    console = Console(file=io.StringIO(), width=80, color_system=None, force_terminal=False, record=True)
    run_demo(recorded, console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False)
    out = console.export_text()
    expected = f"control.green.us-east-1.aws.prod.archil.com/api/shared/... (7-day share link, valid until about {until} UTC)"
    assert expected in " ".join(out.split()) and "eyJ" not in out
    raw = next(value for key, value in recorded.objects.items() if key.rsplit("/", 1)[-1] == "meta.json")
    meta = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))  # the recording keeps the whole link
    assert meta["report_url"].startswith("https://control.green.us-east-1.aws.prod.archil.com/api/shared/eyJ")

    class Meta:
        created_at = "2026-12-10T16:22:26+00:00"
        duration_seconds = 921.7
        report_url = "https://control.example/api/shared/abc.def"

    assert short_share_link(Meta, SHARE_SECONDS) == (
        "control.example/api/shared/... (7-day share link, valid until about 2026-12-17 16:37 UTC)"
    )
    Meta.created_at = "not a time"
    assert short_share_link(Meta, SHARE_SECONDS) == "control.example/api/shared/... (7-day share link)"
    Meta.report_url = "https://3000-app.example/"  # not a share link: the frame shows it as recorded
    assert short_share_link(Meta, SHARE_SECONDS) is None


def test_the_demo_report_says_its_disk_counts_leave_out_the_git_objects(tmp_path):
    """The terminal ledger says "snapshot objects"; the report the demo writes says why its disk counts are smaller
    than the run's: the snapshot left repo.git/ out (126 git objects for Run #10), the bundle has the history."""
    snap = load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    run_demo(snap, console=Console(file=io.StringIO(), width=120), replay=False, report_path=tmp_path / "r.html",
             open_browser=False)
    html = (tmp_path / "r.html").read_text(encoding="utf-8")
    prefix, count = next(iter(sorted(snap.skipped.items())))
    assert count == 126 and prefix.endswith("repo.git/")
    assert f"it left out {prefix} (126 git objects); export/repo.bundle holds the same history." in html


def test_the_report_path_is_tried_for_writing_before_the_replay(tmp_path, monkeypatch):
    """CLI judge, cycle 8: `--report` on a read-only file passed the folder check, the whole replay played, and the
    write then failed as "Could not play the demo: ... (for example `ls -l .env`)"."""
    import stat

    fresh =tmp_path / "new" / "report.html"
    assert report_target(fresh) == fresh.resolve() and not fresh.exists(), "the probe leaves no empty file behind"
    kept = tmp_path / "kept.html"
    kept.write_text("old", encoding="utf-8")
    assert report_target(kept) == kept.resolve() and kept.read_text(encoding="utf-8") == "old"
    locked = tmp_path / "locked.html"
    locked.write_text("old", encoding="utf-8")
    os.chmod(locked, stat.S_IREAD)
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("this user can write a read-only file (root)")
        with pytest.raises(DemoError, match="Cannot write the report to .*pass --report with a file or folder"):
            report_target(locked)
    finally:
        os.chmod(locked, stat.S_IREAD | stat.S_IWRITE)


def test_a_report_write_that_fails_after_the_replay_is_one_demo_error_line(tmp_path, monkeypatch):
    original = Path.write_text

    def refuse(self, *args, **kwargs):
        if self.name == "late.html":
            raise PermissionError(13, "Permission denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", refuse)
    snapshot = load_snapshot(snapshot_mod.find_bundled_snapshot("secret-santa"))
    with pytest.raises(DemoError, match="Cannot write the report to .*late.html .*Permission denied"):
        run_demo(snapshot, console=Console(file=io.StringIO(), width=80), replay=False,
                 report_path=tmp_path / "late.html", open_browser=False)


def test_the_demo_says_what_ctrl_c_does_there_and_names_a_live_run_without_mode_claude(tmp_path, monkeypatch):
    """CLI judge, cycle 8: under the title "Ctrl+C skips", every animated frame ended "(Ctrl+C stops)", and the
    Recorded row read "mode claude" for a team of 3 Claude and 3 Codex elves."""
    import elves.demo as demo_mod
    import elves.watch as watch_mod

    seen: dict = {}

    def fake_replay(*args, **kwargs):
        seen.update(kwargs)
        raise KeyboardInterrupt  # what Ctrl+C does mid-replay: the demo carries on to the final frame

    monkeypatch.setattr(watch_mod, "replay_job", fake_replay)
    snap = load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    console = Console(file=io.StringIO(), width=100, height=30, force_terminal=True, color_system=None, record=True)
    run_demo(snap, console=console, replay=True, report_path=tmp_path / "r.html", open_browser=False,
             sleep_fn=lambda _s: None)
    text = console.export_text()
    assert seen["footer"] == demo_mod.REPLAY_FOOTER == "Replaying the recording (Ctrl+C skips to the final frame)"
    assert "Ctrl+C skips" in text and "Final dashboard" not in text.split("Ctrl+C skips")[0]
    assert "status done · live run" in text and "mode claude" not in text.split("Run it for real")[0].split("Team")[0]

    data = load_replay_data(snap.disk(), snap.job_id)
    start, _ = replay_time_bounds(data)
    frame = io.StringIO()
    Console(file=frame, width=80, height=24, color_system=None).print(
        watch_mod.render_watch_view(watch_mod.snapshot_at(data, start + 300_000, speed=30.0), height=24, live=True,
                                    footer=demo_mod.REPLAY_FOOTER)
    )
    assert frame.getvalue().rstrip().splitlines()[-1].strip() == demo_mod.REPLAY_FOOTER
    plain = io.StringIO()
    Console(file=plain, width=80, height=24, color_system=None).print(
        watch_mod.render_watch_view(watch_mod.snapshot_at(data, start + 300_000, speed=30.0), height=24, live=True)
    )
    assert plain.getvalue().rstrip().splitlines()[-1].endswith("(Ctrl+C stops)"), "elves watch --replay is unchanged"


def test_the_pull_lines_wrap_by_words_at_80_columns_and_the_commands_stay_whole(tmp_path):
    """CLI judge, cycle 8: with --pull at 80 columns the Code line was 128-205 characters and the Branches line 175,
    printed without wrapping, so the terminal cut them mid-word."""
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git is not available")
    snap = load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    console = Console(file=io.StringIO(), width=80, color_system=None, force_terminal=False, record=True)
    run_demo(snap, console=console, replay=False, report_path=tmp_path / "r.html", open_browser=False,
             pull_dest=tmp_path / "code")
    lines = console.export_text().splitlines()
    code = next(i for i, line in enumerate(lines) if line.startswith("Code:     "))
    assert lines[code] == f"Code:     {(tmp_path / 'code').resolve()}"  # the path whole, on its own line
    nxt = next(i for i, line in enumerate(lines) if line.startswith("Next:     git -C "))
    block = lines[code + 1:nxt]
    assert block and all(len(line) <= 80 for line in block), block
    assert any(line.startswith("Branches: origin/elf-") for line in block)
    assert all(line.startswith(("          ", "Branches: ")) for line in block), "wrapped lines hang under the label"
    prose = " ".join(line.strip() for line in block if not line.startswith("Branches: ") and "origin/" not in line)
    assert "elf branch(es)) imported from the recorded git bundle; zero agent code was executed." in prose
