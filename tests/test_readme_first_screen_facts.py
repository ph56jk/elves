"""Cycle-9 judges on the README: its first screen said how Elves works but not why, nor what the recorded Run #10
built (SUBMISSION.md says it "Explains problem"); the report screenshot shows red ▲ "failed call" marks on all six
elves with no word on them; under the stats sat a 135-word glossary with three commit hashes, which credited the
speed-ups to "two changes" although each pair spans 35-36 commits to elves/; the docs list led with the brand spec
and a video-recording checklist called "Demo guide"; and "it passed 138 checks" stated the QA elf's own count as fact.
Every number the new text gives is read here from the recording, docs/RESULTS.json or git."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUN_10 = "20261210-1622Z-north-pole-workshop-dashboard"
LEDE = "Give Santa (the planner) one task."


def _readme() -> str:
    return (ROOT / "README.md").read_text(encoding="utf-8")


def _run_10_objects() -> dict[str, bytes]:
    from elves.snapshot import bundled_snapshots, load_snapshot

    path = next(path for path in bundled_snapshots() if path.name.startswith(RUN_10))
    return load_snapshot(path).objects


def _tool_calls(objects: dict[str, bytes], agent: str) -> list[dict]:
    """The bridge's audit lines for one agent (``kind`` absent; the stream lines repeat them)."""
    lines = objects[f"logs/{agent}.jsonl"].decode("utf-8").splitlines()
    return [entry for entry in map(json.loads, filter(str.strip, lines)) if entry.get("kind") is None]


def _paragraph(readme: str, start: str) -> str:
    begin = readme.index(start)
    return readme[begin : readme.index("\n\n", begin)]


def test_the_first_screen_says_why_and_what_run_10_built_with_the_recorded_numbers() -> None:
    readme = _readme()
    assert readme.index(LEDE) < readme.index("**Why:**") < readme.index("**No Archil key yet? Start here.**")
    what = _paragraph(readme, "**Why:**")

    objects = _run_10_objects()
    summary = json.loads(objects["result/summary.json"])
    team = list(json.loads(objects["meta.json"])["team"].values())
    tasks = json.loads(objects["plan.json"])["tasks"]
    minutes, seconds = divmod(int(summary["step_timings"]["total_s"]), 60)
    tests = summary["test_counts"]
    [qa_round] = summary["qa_rounds"]
    rows = json.loads((ROOT / "docs" / "RESULTS.json").read_text(encoding="utf-8"))["rows"]
    [acceptance] = [row["acceptance"] for row in rows if row["job_id"] == RUN_10]
    cross_merges = re.findall(r"Merge remote-tracking branch 'origin/(elf-\d)/[^']+' into (elf-\d)/", summary["merge_graph"])

    assert "codex" in summary["contained_brains"] and summary["merge_conflicts"] == [] and summary["status"] == "done"
    assert any(source != target for source, target in cross_merges), "merged each other's work"
    for fact in (
        "**What it did for real (Run #10, 2026-12-10):**",
        f"into {len(team)} elves ({team.count('claude')} Claude, {team.count('codex')} Codex; the Codex elves ran "
        "[`contained`](docs/BRAINS.md), before Codex isolation)",
        f"built an {len(tasks)}-package North Pole workshop dashboard",
        f"pushed {len(summary['merged_branches'])} branches to a git remote on one shared Archil disk",
        "merged each other's work with 0 conflicts",
        f"shipped a live HTTPS app in {minutes} min {seconds} s",
        f"{tests['passed']}/{tests['total']} tests",
        f"{acceptance['passed']}/{acceptance['total']} HTTP checks",
        f"a {qa_round['checks_run']}-check QA pass (the QA elf's own count)",
        f"and an estimated ~${summary['cost_estimate']['usd']:.2f} of Archil compute",
    ):
        assert fact in what, fact
    assert qa_round["passed"] and tests["failed"] == 0 and acceptance["passed"] == acceptance["total"]
    assert "Explains problem" in (ROOT / "SUBMISSION.md").read_text(encoding="utf-8"), "SUBMISSION.md's claim now holds"


def test_the_report_screenshot_caption_says_what_its_red_marks_are() -> None:
    readme = _readme()
    shot = readme.index("](docs/img/report.png)")
    caption = readme[shot : readme.index("## How it works")]

    objects = _run_10_objects()
    elves = sorted({rel.split("/")[1][:-6] for rel in objects if re.fullmatch(r"logs/elf-\d+\.jsonl", rel)})
    failed = [call for elf in elves for call in _tool_calls(objects, elf) if not call["ok"]]
    assert {(call["tool"], call["args"].get("attach_commit")) for call in failed} == {("chat_say", True)}
    assert f"The red ▲ marks in its Timeline are {len(failed)} calls of one kind, `chat_say(attach_commit=true)`, " \
           "which a bridge bug refused (fixed after the run in `2f2c0e4`)" in caption
    elf_messages = [json.loads(data) for rel, data in objects.items() if re.fullmatch(r"chat/\d+-elf-\d+\.json", rel)]
    assert elf_messages and all(re.search(r"\b[0-9a-f]{7,40}\b", message["message"]) for message in elf_messages)
    assert "the elves typed their commit ids into the chat instead" in caption


def test_the_glossary_under_the_stats_is_short_and_the_full_one_says_what_the_pairs_span() -> None:
    readme = _readme()
    gloss = _paragraph(readme, "*Phase 5*: the 10 live runs of 2026-12-10.")
    assert readme.index("| Reliability | Speed | Verification |") < readme.index(gloss) < readme.index("**To run Elves for real**")
    assert len(gloss.split()) <= 50 and "[what changed](#verified-live-runs)" in gloss
    assert "35–36 commits to `elves/` (Wave 1 soft handoffs among them) and a longer task file" in gloss
    assert "two changes" not in readme and "two speed-ups" not in readme

    anchor = readme.index('<a id="verified-live-runs"></a>')
    full = _paragraph(readme, "*Phase 5* is the series of 10 live Archil runs")
    assert anchor < readme.index(full) < readme.index("</details>", anchor)
    assert "by commit time, 35–36 commits to `elves/` came between the two runs of each pair " \
           "(`git rev-list --no-merges df9b1c6..ea193f4 -- elves/` counts 36, 21 of them fixes)" in full
    assert "No run isolates one change, and every pair is n=1." in full
    brand = (ROOT / "docs" / "brand.md").read_text(encoding="utf-8")
    assert "Each pair is one run per side (n=1), and by commit time 35–36 commits to `elves/` came between its two " \
           "runs (`git rev-list --no-merges df9b1c6..ea193f4 -- elves/` counts 36)" in brand

    def subjects(revisions: str) -> list[str]:
        result = subprocess.run(["git", "-C", str(ROOT), "log", "--no-merges", "--format=%s", revisions, "--", "elves/"],
                                capture_output=True, text=True, encoding="utf-8", check=False)
        if result.returncode != 0:
            pytest.skip("this checkout lacks the Phase 5 history (shallow clone)")
        return result.stdout.splitlines()

    before_6, before_7 = subjects("df9b1c6..ea193f4"), subjects("2e45941..ea193f4")
    assert (len(before_6), len(before_7)) == (36, 35)
    assert sum(subject.startswith("fix") for subject in before_6) == 21


def test_the_docs_list_starts_with_what_judges_read_and_run_without_cloning_needs_no_clone() -> None:
    readme = _readme()
    assert "uvx --from . elves" not in readme, "`--from .` needs a clone, under 'Run without cloning'"
    assert "- **Judges and reviewers:** [FAQ](docs/FAQ.md) · [Live benchmark results](docs/RESULTS.md) · " \
           "[Submission map](SUBMISSION.md)" in readme
    assert "judges and reviewers" in (ROOT / "docs" / "FAQ.md").read_text(encoding="utf-8").splitlines()[2]
    assert "Submission Map" in (ROOT / "SUBMISSION.md").read_text(encoding="utf-8").splitlines()[0]
    assert "[Demo guide](docs/DEMO.md)" not in readme and "[Video recording guide](docs/DEMO.md)" in readme
    assert (ROOT / "docs" / "DEMO.md").read_text(encoding="utf-8").startswith("# Demo video script")


def test_readme_says_138_is_the_qa_elfs_own_count_and_what_its_tool_log_keeps() -> None:
    calls = _tool_calls(_run_10_objects(), "qa-elf")
    bash = [call for call in calls if call["tool"] == "bash"]
    assert len(bash) == 5 and not {"output", "stdout", "result"} & {key for call in calls for key in call}
    assert "the QA elf reported that it passed `138` checks with API requests and Playwright headless Chromium " \
           "(its own count: the tool log keeps its five `bash` commands, not their output)" in _readme()
