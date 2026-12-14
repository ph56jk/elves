"""Offline checks for the committed sample report and for whole pages with 1, 4 and 19 elves."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from elves.report import render_report_html
from elves.report_sample import SAMPLE_APP_URL, SAMPLE_PATH, render_sample_report, sample_report_data

from test_report_polish import T0, assert_balanced


@pytest.mark.parametrize("elves", [1, 4, 19])
def test_sample_teams_render_balanced_pages_with_every_section(elves):
    data = sample_report_data(elves)
    page = render_report_html(data, now_ms=T0)
    assert_balanced(page)
    assert f'<div class="k">Elves</div><div class="v">{elves}</div>' in page
    for section in ("Timeline", "Board", "Archil sandboxes", "Ownership guard", "Git merge graph", "Chat",
                    "What each agent did", "QA findings &amp; repairs", "Plan and contract"):
        assert f"<h2>{section}</h2>" in page, section
    assert page.count('class="msg"') == len(data.chat)
    assert page.count("<details><summary>") == elves + 4  # agent details for every elf, Santa and QA, plus task and contract
    names = [f"elf-{i}" for i in range(1, elves + 1)]
    lane_positions = [page.index(f">{name}</text>") for name in names]
    assert lane_positions == sorted(lane_positions)
    badge_hues = {re.search(rf'class="badge" style="--h:(\d+)">{name}<', page).group(1) for name in names}
    assert len(badge_hues) == elves


# ----------------------------------------------------------------------------- committed sample


def test_committed_sample_report_is_up_to_date():
    committed = SAMPLE_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == render_sample_report(), "regenerate it with: uv run python -m elves.report_sample"


def test_sample_merge_graph_uses_the_same_santa_hashes_as_agent_activity():
    data = sample_report_data(4)
    santa_commits = data.summary["commits_by_agent"]["santa"]
    merge_graph = data.summary["merge_graph"]
    for index, name in enumerate(("elf-1", "elf-2", "elf-3", "elf-4")):
        line = next((line for line in merge_graph.splitlines() if line.endswith(f" Merge {name}")), "")
        assert line, name
        assert line.split()[1] == santa_commits[index][:7]


def test_sample_report_is_self_contained_and_labelled_as_fake():
    page = SAMPLE_PATH.read_text(encoding="utf-8")
    assert page.startswith("<!doctype html>")
    assert_balanced(page)
    assert "<script" not in page.lower() and "<link" not in page.lower() and "@import" not in page
    assert re.findall(r'\b(?:href|src)="([^"]+)"', page) == [SAMPLE_APP_URL]
    external = set(re.findall(r"https?://[^\s\"'<>)]+", page)) - {SAMPLE_APP_URL, "http://www.w3.org/2000/svg"}
    assert external == set(), external
    assert "Sample report." in page and "no Claude call was used" in page
    assert SAMPLE_APP_URL.endswith(".example.com")
    assert Path(SAMPLE_PATH).parent.name == "docs"
