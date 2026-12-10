"""Keep docs/VIDEO.md honest: post lengths, title length, chapter and script timings, and quoted facts.

Everything here is offline: it reads the Markdown file and the Elves source, never Archil or Claude.
"""

from pathlib import Path
import re

import pytest
import typer

from elves.brain_runner import build_claude_brain_cmd
from elves.bridge import TOOL_NAMES
from elves.cli import app
from elves.config import Settings
from elves.orchestrator import MAX_HEAL_ROUNDS
from elves.report import SHARE_SECONDS

REPO_ROOT = Path(__file__).resolve().parents[1]
VIDEO_DOC = REPO_ROOT / "docs" / "VIDEO.md"
DOC = VIDEO_DOC.read_text(encoding="utf-8")

X_LIMIT = 280
X_LINK_WEIGHT = 23  # X shortens every link to a t.co URL that counts as 23 characters
# twitter-text v3: code points in these ranges weigh 1, all others (CJK, most emoji, arrows...) weigh 2.
X_LIGHT_RANGES = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
PLACEHOLDERS = ("REPO_URL", "VIDEO_URL")


def _section(title: str) -> str:
    """Text of the level-2 section ``title`` up to the next level-2 heading."""
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", DOC, re.S | re.M)
    assert match, f"docs/VIDEO.md has no '## {title}' section"
    return match.group(1)


def _seconds(stamp: str) -> int:
    minutes, seconds = stamp.split(":")
    return int(minutes) * 60 + int(seconds)


def x_weighted_length(text: str) -> int:
    """Length as X counts it once each placeholder is replaced by a real link."""
    for placeholder in PLACEHOLDERS:
        text = text.replace(placeholder, "\0")
    total = 0
    for ch in text:
        if ch == "\0":
            total += X_LINK_WEIGHT
        elif any(low <= ord(ch) <= high for low, high in X_LIGHT_RANGES):
            total += 1
        else:
            total += 2
    return total


def _x_posts() -> list[tuple[str, int, int, str]]:
    posts = re.findall(
        r"^### (Post [A-Z]):[^\n]*\(raw (\d+) · on X (\d+)\)\n\n```text\n(.*?)\n```",
        _section("X posts"),
        re.S | re.M,
    )
    return [(name, int(raw), int(on_x), body) for name, raw, on_x, body in posts]


def test_x_weighted_length_counts_links_as_23_and_wide_characters_as_2():
    assert x_weighted_length("abc") == 3
    assert x_weighted_length("REPO_URL") == 23
    assert x_weighted_length("see VIDEO_URL") == 4 + 23
    assert x_weighted_length("—") == 1  # em dash is in a light range
    assert x_weighted_length("→") == 2  # arrows are not
    assert x_weighted_length("\U0001f385") == 2  # an emoji


def test_there_are_three_alternative_x_posts():
    assert [name for name, *_ in _x_posts()] == ["Post A", "Post B", "Post C"]


@pytest.mark.parametrize("post", _x_posts(), ids=lambda post: post[0])
def test_x_post_fits_the_limit_and_its_stated_counts_are_exact(post):
    _, stated_raw, stated_on_x, body = post

    assert "@archildata" in body
    assert "#ArchilHolidayHack" in body
    for placeholder in PLACEHOLDERS:
        assert body.count(placeholder) == 1
    assert len(body) == stated_raw
    assert x_weighted_length(body) == stated_on_x
    assert stated_raw <= X_LIMIT
    assert stated_on_x <= X_LIMIT


def test_youtube_titles_fit_70_characters_and_their_stated_counts_are_exact():
    youtube = _section("YouTube")
    main = re.search(r"\*\*Title \((\d+) characters\):\*\*\n\n```text\n(.*?)\n```", youtube, re.S)
    assert main
    titles = [(main.group(2), int(main.group(1)))]
    titles += [(title, int(count)) for title, count in re.findall(r"^- `([^`]+)` \((\d+)\)$", youtube, re.M)]

    assert len(titles) == 3
    for title, stated in titles:
        assert len(title) == stated
        assert len(title) <= 70


def _chapters() -> list[tuple[int, str]]:
    youtube = _section("YouTube")
    block = youtube.split("\nChapters\n", 1)[1].split("\n\n", 1)[0]
    return [(_seconds(stamp), title) for stamp, title in re.findall(r"^(\d+:\d\d) (.+)$", block, re.M)]


def _script_rows() -> list[tuple[int, int, int]]:
    rows = re.findall(r"^\| (\d+) \| (\d+:\d\d)-(\d+:\d\d) \|", _section("Video script (2:52)"), re.M)
    return [(int(number), _seconds(start), _seconds(end)) for number, start, end in rows]


def test_script_rows_are_contiguous_and_the_video_runs_two_and_a_half_to_three_minutes():
    rows = _script_rows()

    assert [number for number, _, _ in rows] == list(range(1, len(rows) + 1))
    assert rows[0][1] == 0
    assert rows[0][2] <= 5, "the hook must land in the first five seconds"
    for (_, _, end), (_, next_start, _) in zip(rows, rows[1:]):
        assert end == next_start
    total = rows[-1][2]
    assert 150 <= total <= 180
    assert "## Video script ({}:{:02d})".format(*divmod(total, 60)) in DOC


def test_youtube_chapters_follow_youtube_rules_and_fit_inside_the_video():
    chapters = _chapters()
    video_end = _script_rows()[-1][2]
    starts = [start for start, _ in chapters] + [video_end]

    assert len(chapters) >= 3
    assert chapters[0][0] == 0
    for start, next_start in zip(starts, starts[1:]):
        assert next_start - start >= 10, "YouTube ignores chapters shorter than 10 seconds"


def test_every_chapter_starts_at_a_script_row():
    row_starts = {start for _, start, _ in _script_rows()}

    assert {start for start, _ in _chapters()} <= row_starts


def _cli_options() -> dict[str, set[str]]:
    group = typer.main.get_command(app)
    return {
        name: {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
        for name, command in group.commands.items()
    }


def test_every_quoted_elves_command_and_option_exists():
    options = _cli_options()
    quoted = re.findall(r"uv run elves ([a-z]+)([^`\n#]*)", DOC)

    assert {command for command, _ in quoted} >= {"run", "watch", "jobs", "report", "init"}
    for command, rest in quoted:
        assert command in options, f"`elves {command}` does not exist"
        for flag in re.findall(r"(?<!\S)(--[a-z][a-z-]*)", rest):
            assert flag in options[command], f"`elves {command}` has no option {flag}"


def test_every_quoted_demo_script_option_exists():
    demo = (REPO_ROOT / "demo.sh").read_text(encoding="utf-8")

    for flag in re.findall(r"\./demo\.sh (--[a-z][a-z-]*)", DOC):
        assert f"{flag})" in demo, f"demo.sh does not accept {flag}"
    assert "--elves 3 --keep-alive 10" in demo
    assert "--keep-alive 10" in DOC


def test_example_task_linked_from_the_doc_exists():
    for target in re.findall(r"\]\(\.\./(examples/[^)]+)\)", DOC):
        assert (REPO_ROOT / target).is_file()
    assert "examples/north-pole.md" in DOC


def _source(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


# (text quoted in docs/VIDEO.md, file that must produce it, fragments that file must contain)
QUOTED_OUTPUT = [
    (">> Job <job-id> (Claude): creating Santa's sandbox", "elves/orchestrator.py", ["'Claude'", "): creating Santa's sandbox"]),
    (">> Santa is planning with Claude (opus, effort medium)", "elves/orchestrator.py", ["Santa is planning with Claude (", ", effort {santa_effort})"]),
    ("planning... Ns elapsed", "elves/orchestrator.py", ['f"planning... {elapsed}s elapsed"']),
    (">> Forking Santa into 3 elf sandbox(es) in parallel", "elves/orchestrator.py", ["Forking Santa into ", " elf sandbox(es) in parallel"]),
    ("Forked myself into @elf-1 @elf-2 @elf-3 in", "elves/orchestrator.py", ['f"Forked myself into {']),
    ("Fork spawn unavailable (…); falling back to fresh sandboxes.", "elves/orchestrator.py", ['f"Fork spawn unavailable (', "falling back to fresh sandboxes."]),
    (">> Spawning 3 elf sandbox(es) in parallel", "elves/orchestrator.py", ["Spawning ", " elf sandbox(es) in parallel"]),
    (">> QA elf round 1/2: verifying https://", "elves/orchestrator.py", ['f"QA elf round {round_num}/{MAX_QA_ROUNDS}: verifying ']),
    ("Pull       uv run elves pull <job-id>", "elves/run_summary.py", ['("Pull", f"uv run elves pull ']),
    (">> Elves are working (Claude sonnet)", "elves/orchestrator.py", ["Elves are working", " (Claude {settings.elves_model})"]),
    (">> Santa is merging the elf branches", "elves/orchestrator.py", ["Santa is merging the elf branches"]),
    (">> Starting the app", "elves/orchestrator.py", ["Starting the app"]),
    ("Plan ready: @elf-1 takes", "elves/orchestrator.py", ['"Plan ready: "', "@{t.agent} takes '{t.title}'"]),
    ("Read CONTRACT.md and own only your files.", "elves/orchestrator.py", ["Read CONTRACT.md and own only your files."]),
    ("Merged @elf-1, @elf-2, @elf-3. Tests PASSED.", "elves/orchestrator.py", ['f"Merged ', "'PASSED'"]),
    ("Stays up   about 10 min (app and dashboard), then Archil deletes it", "elves/run_summary.py", ["about {keep_alive_minutes} min (app and dashboard), then Archil deletes it"]),
    ("Cleaned up 3 elf sandbox(es).", "elves/orchestrator.py", ['f"Cleaned up {len(deleted)} elf sandbox(es)']),
    ("App        https://", "elves/run_summary.py", ['("App", _offline(app_url, kept)']),
    ("Status: planning   mode=claude  elves=3", "elves/watch.py", ['"Status: "', "   mode={meta.mode}  elves={meta.elves_count}"]),
    ("tests=pass", "elves/watch.py", ['"   tests=" + ("pass"']),
    ("Latest tool call", "elves/watch.py", ['"Latest tool call"']),
    ('"What each agent did"', "elves/report.py", ["What each agent did"]),
    ('"Plan and contract"', "elves/report.py", ["Plan and contract"]),
    ("Merge conflicts · Repair rounds", "elves/report.py", ['card("Merge conflicts"', 'card("Repair rounds"']),
    ("--elves 3 --keep-alive 10", "demo.sh", ["--elves 3 --keep-alive 10"]),
]


@pytest.mark.parametrize(("doc_text", "source_file", "fragments"), QUOTED_OUTPUT, ids=[q[0][:40] for q in QUOTED_OUTPUT])
def test_quoted_terminal_chat_and_report_text_is_really_produced_by_the_code(doc_text, source_file, fragments):
    assert doc_text in DOC
    source = _source(source_file)
    for fragment in fragments:
        assert fragment in source, f"{source_file} no longer contains {fragment!r}"


def test_quoted_numbers_and_defaults_match_the_code():
    assert Settings().elves_santa_model == "opus"
    assert Settings().elves_model == "sonnet"
    assert SHARE_SECONDS == 7 * 24 * 60 * 60 and "7-day" in DOC
    assert MAX_HEAL_ROUNDS == 2 and "two repair rounds" in DOC
    assert len(TOOL_NAMES) == 9
    cmd = build_claude_brain_cmd("prompt", Path("mcp.json"))
    assert cmd[cmd.index("--tools") + 1] == ""  # "built-in tools switched off"
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__elves__*"


def test_verified_run_numbers_match_the_readme():
    readme = _source("README.md")

    assert "Santa + 3 elves = 4 Archil sandboxes" in readme
    assert "plan 287s, parallel work 63s" in readme
    assert "0 merge conflicts, 0 repair rounds" in readme
    for claim in ("4 min 47 s", "287 s", "63 s", "0 merge conflicts", "0 repair rounds"):
        assert claim in DOC
