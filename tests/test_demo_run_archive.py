"""The archived real-run HTML reports in docs/demo-run/ stay byte-identical, self-contained and consistent with RESULTS."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEMO_RUN = ROOT / "docs" / "demo-run"

ARCHIVE = {
    "run8-secret-santa-report.html": (
        "20261210-1611Z-secret-santa-web-app-build-a-s",
        "cfbfbd119b142a6c4d183023a3d395fff9c7129bf94cc62a59223df352c75625",
    ),
    "run9-todo-api-report.html": (
        "20261210-1617Z-todo-rest-api-build-a-compact",
        "770de110b243cf7b9e0eadaf4ca9f8f20140c2351c895de7087571c6297fc524",
    ),
    "run10-north-pole-report.html": (
        "20261210-1622Z-north-pole-workshop-dashboard",
        "b9a62e9d9d43ae70e60fe851820013d9b9f729032cf9d70e57541855af91a5b1",
    ),
}


def _results_rows() -> dict[str, dict]:
    data = json.loads((ROOT / "docs" / "RESULTS.json").read_text(encoding="utf-8"))
    return {row["job_id"]: row for row in data["rows"]}


@pytest.mark.parametrize("name", sorted(ARCHIVE))
def test_archived_report_is_the_unedited_share_link_copy(name):
    job, sha = ARCHIVE[name]
    data = (DEMO_RUN / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha, f"{name} must stay a byte-for-byte copy of the share-link report"
    html = data.decode("utf-8")
    assert job in html


@pytest.mark.parametrize("name", sorted(ARCHIVE))
def test_archived_report_is_self_contained_and_matches_results(name):
    job, _ = ARCHIVE[name]
    html = (DEMO_RUN / name).read_text(encoding="utf-8")
    assert "<script" not in html.lower()
    assert not re.search(r"""\b(?:src|srcset)\s*=\s*["']?https?:""", html, re.I), "no external assets"
    assert not re.search(r"<link\b[^>]*\bhref\s*=", html, re.I), "no external stylesheets"
    row = _results_rows()[job]
    counts = row["test_counts"]
    assert f"{counts['passed']} passed · {counts['failed']} failed · {counts['skipped']} skipped" in html


def test_provenance_note_lists_every_archived_report_with_its_hash():
    readme = (DEMO_RUN / "README.md").read_text(encoding="utf-8")
    for name, (job, sha) in ARCHIVE.items():
        assert f"[{name}]({name})" in readme and job in readme and sha in readme
    for target in re.findall(r"\]\(([^)\s#]+)\)", readme):
        assert (DEMO_RUN / target).exists(), f"docs/demo-run/README.md links to missing {target}"


def test_run_5_baseline_report_is_archived_unchanged_and_backs_the_readme_row():
    """Numbers judge, cycle 6: the 2.07x and 2.2x ratios divide by Run #5, which only a README row recorded. Its
    Markdown report, committed in 5c5c066 and later replaced by Run #8's, is restored byte for byte."""
    name = "run5-north-pole-report.md"
    data = (DEMO_RUN / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == "d81435bb97d70894adebd94f9355d3256af4b4543071cd9fba7b8c95ab548063"
    report = data.decode("utf-8")
    job = "20261210-1340Z-north-pole-workshop-dashboard"
    assert f"Job {job} · mode claude" in report and "| Time | 1913s |" in report
    assert "| Tests | PASS (56 passed · 0 failed · 0 skipped) |" in report and "| Elves | 6 |" in report
    row = next(line for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines() if line.startswith("| Phase 5 #5 |"))
    assert job in row and "`1912.9s / 47.9s / 1754.7s`" in row and f"(docs/demo-run/{name})" in row
    readme = (DEMO_RUN / "README.md").read_text(encoding="utf-8")
    assert f"[{name}]({name})" in readme and "`5c5c066`" in readme
    assert "Runs `#6` and `#7`, the baselines of 3.04× and 1.21×, have no archived report" in readme
    site = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert "comes directly from persisted Archil runs" not in site and "Run #5 as its Markdown report" in site
