"""``_run_live_qa`` must hand the QA loop the QA elf's report, whatever the Windows code page.

It ran ``claude -p ... --output-format json`` with ``text=True`` and no encoding, so Python decoded Claude's raw UTF-8
with the locale code page (cp1252 on Western Windows). A byte that code page does not define, such as 0x9D in "❌"
(E2 9D 8C), killed the reader thread: ``stdout`` came back ``None``, the round failed with "QA output is empty" and the
QA loop and its repair were skipped while the job still ended "done". A timeout was reported with the whole command
line (the multi-KB QA prompt and JSON schema).
"""

from __future__ import annotations

import json
import locale
import subprocess
import sys
from types import SimpleNamespace

import pytest

from elves import orchestrator
from elves.config import Settings

FINDING = "❌ an empty wish is accepted"  # E2 9D 8C: 0x9D is undefined in cp1252
SUMMARY = "1 problem — POST /api/wishes"  # E2 80 94: decodes in cp1252, but as "â€”"
# What `claude -p --output-format json --json-schema ...` prints: one envelope in raw UTF-8 (JSON.stringify keeps
# non-ASCII text as it is).
ENVELOPE = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "",
    "structured_output": {
        "passed": False,
        "checks_run": 3,
        "findings": [
            {
                "severity": "major",
                "endpoint_or_area": "POST /api/wishes",
                "summary": FINDING,
                "expected": "400",
                "actual": "201",
                "suspected_files": ["src/api.js"],
            }
        ],
        "summary": SUMMARY,
    },
}


@pytest.fixture
def windows_code_page(monkeypatch):
    """Decode as a Western Windows laptop does: ``text=True`` without an encoding uses the locale code page."""
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")


def _run() -> SimpleNamespace:
    return SimpleNamespace(job_id="job-1", santa=SimpleNamespace(id="sbx-santa"), settings=Settings())


@pytest.mark.parametrize("exit_code", [0, 1])
def test_the_qa_report_survives_utf8_the_code_page_cannot_decode(monkeypatch, tmp_path, windows_code_page, exit_code):
    data = json.dumps(ENVELOPE, ensure_ascii=False).encode("utf-8")
    child = f"import sys\nsys.stdout.buffer.write({data!r})\nsys.exit({exit_code})\n"
    real_run = subprocess.run
    seen: dict = {}

    def claude(argv, **kwargs):
        # The very arguments _run_live_qa passes: only the program is swapped for one that prints Claude's bytes.
        seen.update(kwargs)
        return real_run([sys.executable, "-c", child], **kwargs)

    monkeypatch.setattr(orchestrator.subprocess, "run", claude)
    report = orchestrator._run_live_qa(_run(), "Check the app.", brain_dir=str(tmp_path), env_file=None)
    assert [finding.summary for finding in report.findings] == [FINDING]
    assert report.summary == SUMMARY
    assert (seen.get("encoding"), seen.get("errors")) == ("utf-8", "replace")


def test_a_qa_elf_timeout_is_reported_without_its_command_line(monkeypatch, tmp_path):
    def claude(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(orchestrator.subprocess, "run", claude)
    with pytest.raises(orchestrator.OrchestratorError) as caught:
        orchestrator._run_live_qa(_run(), "Check the app.", brain_dir=str(tmp_path), env_file=None)
    assert str(caught.value) == "QA elf took longer than 300s to report"
