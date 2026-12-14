"""``elves bench``: rows from RunResult + summary.json, RESULTS.md/JSON, the job loop and the CLI (all offline)."""

from __future__ import annotations

import io
import json
import re
from dataclasses import fields
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.archil_client as archil_client
import elves.config as config
import elves.orchestrator as orchestrator
import elves.preflight as preflight
from elves import bench
from elves.acceptance import HttpResponse, http_fetch
from elves.bench import (
    BenchOptions,
    BenchRow,
    build_row,
    load_bench_task,
    qa_summary,
    render_results_markdown,
    run_bench,
    write_results,
)
from elves.brain_runner import BrainRunResult
from elves.cli import app
from elves.config import Settings
from elves.mock_elf import build_mock_plan
from elves.models import JobMetadata, RunResult
from elves.workshop import write_job_meta, write_result

from fakes import MemDisk, ScriptedClient
from http_fakes import FakeWishApp

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()

WISH_TASK = """# Wish list

Build the wish list app.

```acceptance
GET  /api/health -> 200 json .status == "ok"
POST /api/items {"text": " sled $RUN "} -> 201 json .item.text == "sled $RUN" .item.id as $id
GET  /api/items -> 200 .items[-1].id == $id
GET  /api/nope -> 404 json .error
```
"""


def quiet() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=140)


def task_file(tmp_path: Path, name: str = "wish.md", text: str = WISH_TASK) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def done_result(job_id: str, app_url: str | None, **extra) -> RunResult:
    values = dict(
        job_id=job_id,
        status="done",
        app_url=app_url,
        tests_passed=True,
        test_counts={"passed": 12, "failed": 0, "skipped": 1},
        step_timings={"init_s": 3.2, "plan_s": 287.0, "spawn_s": 9.0, "work_s": 63.0, "integrate_s": 5.5,
                      "showtime_s": 3.0, "report_s": 7.3, "total_s": 380.0},
        duration_seconds=380.0,
        merge_conflicts=["server.js"],
        heal_rounds=1,
        report_url=f"https://share.example/{job_id}/report.html",
        dashboard_url="https://8080-dash.example/live.html",
        cost_usd=0.0721,
        keep_alive_cost_usd=0.0158,
        sandbox_minutes=22.8,
        keep_alive_minutes=5,
    )
    values.update(extra)
    return RunResult(**values)


QA_ROUNDS = [
    {"round": 1, "passed": False, "checks_run": 14, "findings": [{"owner": "elf-1"}, {"owner": None}, {"owner": "elf-2"}]},
    {"round": 2, "passed": True, "checks_run": 15, "findings": []},
]


# ----------------------------------------------------------------------------- rows


def test_a_row_combines_the_run_result_with_summary_json_and_meta_json(tmp_path):
    task = load_bench_task(task_file(tmp_path))
    summary = {"team": {"elf-1": "claude", "elf-2": "codex", "elf-3": "claude"}, "qa_rounds": QA_ROUNDS,
               "status": "ignored: the in-process result wins", "heal_rounds": 9}
    row = build_row(task, done_result("job-1", "https://app.example"), summary, None, mode="claude")
    assert (row.example, row.title, row.job_id, row.status) == ("wish.md", "Wish list", "job-1", "done")
    assert row.elves == 3 and row.team["elf-2"] == "codex"
    assert row.merge_conflicts == 1 and row.heal_rounds == 1
    assert row.qa == {"ran": True, "rounds": 2, "found": 3, "left": 0, "passed": True, "checks_run": 29}
    assert row.step_timings["plan_s"] == 287.0 and row.test_counts == {"passed": 12, "failed": 0, "skipped": 1}
    assert row.report_url.endswith("job-1/report.html") and row.cost_usd == pytest.approx(0.0721)
    assert row.ok and not Path(row.example_path).is_absolute()


def test_the_team_falls_back_to_meta_json_and_failed_jobs_are_not_ok(tmp_path):
    task = load_bench_task(task_file(tmp_path))
    meta = JobMetadata(job_id="j", task="t", created_at="now", elves_count=2, team={"elf-1": "claude"},
                       report_url="https://share.example/r")
    failed = RunResult(job_id="j", status="failed", error="merge of elf-2 failed", tests_passed=False)
    row = build_row(task, failed, {}, meta, mode="claude")
    assert row.team == {"elf-1": "claude"} and row.elves == 1 and row.report_url == "https://share.example/r"
    assert not row.ok and row.error == "merge of elf-2 failed"
    tests_failed = build_row(task, done_result("j", "https://a.example", tests_passed=False), {}, None, mode="claude")
    assert not tests_failed.ok


@pytest.mark.parametrize(
    "rounds, expected",
    [
        (None, {"ran": False}),
        ("nonsense", {"ran": False}),
        ([{"passed": True, "checks_run": 7, "findings": []}],
         {"ran": True, "rounds": 1, "found": 0, "left": 0, "passed": True, "checks_run": 7}),
        ([{"passed": False, "checks_run": 5, "findings": [{}, {}]}, {"passed": False, "checks_run": True, "findings": [{}]}],
         {"ran": True, "rounds": 2, "found": 2, "left": 1, "passed": False, "checks_run": 5}),
    ],
)
def test_qa_summary_counts_first_round_bugs_and_what_was_left(rounds, expected):
    assert qa_summary(rounds) == expected


# ----------------------------------------------------------------------------- RESULTS.md and RESULTS.json


def test_the_committed_results_file_matches_the_renderer():
    empty = render_results_markdown([])
    assert "## Results" in empty and "## Time per phase" in empty and "| – | – |" in empty
    results_md = (ROOT / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    results_json = ROOT / "docs" / "RESULTS.json"
    if results_json.is_file():
        doc = json.loads(results_json.read_text(encoding="utf-8"))
        valid = {f.name for f in fields(BenchRow)}
        rows = [BenchRow(**{k: v for k, v in row.items() if k in valid}) for row in doc["rows"]]
        assert results_md == render_results_markdown(
            rows,
            command=doc.get("command", ""),
            generated_at=doc.get("generated_at", ""),
            out_dir=ROOT / "docs",
            note=doc.get("note", ""),
        )
    else:
        assert results_md == empty


def _rows(tmp_path) -> list[BenchRow]:
    task = load_bench_task(task_file(tmp_path))
    good = build_row(task, done_result("job-good", "https://app.example"), {"qa_rounds": QA_ROUNDS,
                     "team": {"elf-1": "claude", "elf-2": "claude"}}, None, mode="claude")
    good.acceptance = {"source": "example", "passed": 4, "failed": 0, "total": 4, "results": []}
    bad = build_row(task, RunResult(job_id="job-bad", status="failed", error="Tests failed", tests_passed=False,
                                    duration_seconds=95.0), {}, None, mode="claude")
    bad.acceptance = {"source": "example", "skipped": "the job did not finish", "total": 0}
    return [good, bad]


def test_results_markdown_has_the_outcome_table_the_phase_table_and_totals(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = _rows(tmp_path)
    rows[0].acceptance = {"source": "example", "passed": 3, "failed": 1, "total": 4, "results": [
        {"line": "GET /api/items -> 200 .items[-1].id == $id", "ok": False, "status": 200,
         "detail": ".items[-1].id: expected == 3, got 2", "curl": "curl -sS -i https://app.example/api/items"},
        {"line": "GET /api/health -> 200", "ok": True},
    ]}
    text = render_results_markdown(rows, command="elves bench --elves 2", generated_at="2026-12-10 09:00 UTC",
                                   out_dir=tmp_path)
    assert "Recorded 2026-12-10 09:00 UTC with `elves bench --elves 2`." in text
    assert "**1/2 jobs done** · tests 12 passed, 0 failed, 1 skipped · acceptance 3/4 checks · 1 conflict · " in text
    good = next(line for line in text.splitlines() if line.startswith("| [Wish list](wish.md)"))
    cells = [c.strip() for c in good.strip("|").split("|")]
    assert cells == ["[Wish list](wish.md)", "✅ done", "claude ×2", "2", "12 / 0 / 1", "❌ 3/4", "1", "1",
                     "3 found, 0 left ✅", "6m 20s", "~$0.072 (+≤~$0.016 keep-alive)",
                     "[app](https://app.example)", "[report](https://share.example/job-good/report.html)"]
    bad = next(line for line in text.splitlines() if "❌ failed" in line)
    assert "| FAILED |" in bad and "the job did not finish" in bad and bad.endswith("| – | – |")
    phases = next(line for line in text.splitlines() if line.startswith("| Wish list | 3.2s"))
    assert phases == "| Wish list | 3.2s | 4m 47s | 9.0s | 1m 03s | 5.5s | 3.0s | 7.3s | 6m 20s |"
    assert "  - ❌ `GET /api/items -> 200 .items[-1].id == $id`: .items&#91;-1&#93;.id: expected == 3, got 2" in text
    assert "    reproduce: `curl -sS -i https://app.example/api/items`" in text
    assert "  - error: Tests failed" in text


def test_agent_controlled_text_cannot_inject_markdown_html_or_links(tmp_path):
    rows = _rows(tmp_path)
    row = rows[1]
    row.title = 'Evil | <script>alert(1)</script> [click](javascript:alert(1))'
    row.error = "boom `rm -rf` <img src=x onerror=alert(1)> | ghp_" + "a" * 36
    row.app_url = "javascript:alert(1)"
    row.report_url = "https://ok.example/x) [y](https://evil.example"
    row.acceptance = {"source": "example", "passed": 0, "failed": 1, "total": 1, "results": [
        {"line": "GET / -> 200", "ok": False, "detail": "got <b>`x`</b> | [a](b)", "curl": "curl `whoami`"},
    ]}
    text = render_results_markdown(rows, out_dir=tmp_path)
    assert "(wish.md)" not in text  # the example is outside the working directory: no (broken) link
    assert "<script>" not in text and "<img" not in text and "<b>" not in text
    assert "](javascript:" not in text and "[click]" not in text and "evil.example" not in text.split("## Time")[0]
    assert "ghp_" + "a" * 36 not in text
    table_rows = [line for line in text.splitlines() if line.startswith("| Evil")]
    assert table_rows and all(line.count(" | ") == 12 for line in table_rows[:1])
    assert "`curl 'whoami'`" in text


def test_write_results_writes_markdown_and_json_with_relative_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = _rows(tmp_path)
    out, out_json = tmp_path / "docs" / "RESULTS.md", tmp_path / "docs" / "RESULTS.json"
    write_results(rows, out, out_json, command="elves bench", generated_at="2026-12-10 09:00 UTC")
    document = json.loads(out_json.read_text(encoding="utf-8"))
    assert document["version"] == 1 and document["command"] == "elves bench"
    assert document["totals"]["jobs"] == 2 and document["totals"]["done"] == 1 and document["totals"]["ok"] == 1
    assert document["totals"]["qa_bugs_found"] == 3 and document["totals"]["merge_conflicts"] == 1
    first = document["rows"][0]
    assert first["example_path"] == "wish.md" and first["ok"] is True and first["qa"]["found"] == 3
    assert str(tmp_path) not in out_json.read_text(encoding="utf-8")
    assert "[Wish list](../wish.md)" in out.read_text(encoding="utf-8")
    assert not list(out.parent.glob("*.tmp"))


# ----------------------------------------------------------------------------- the job loop with a fake runner


def fake_runner(disk, results, calls):
    """Stands in for run_job: records the call and stores summary.json and meta.json like the orchestrator."""

    def run(settings, task, **kwargs):
        calls.append((task, kwargs))
        result = results.pop(0)
        if isinstance(result, BaseException):
            raise result
        write_result(disk, result.job_id, {"team": {"elf-1": "claude", "elf-2": "claude"}, "qa_rounds": QA_ROUNDS})
        write_job_meta(disk, JobMetadata(job_id=result.job_id, task=task, created_at="now", report_url="https://m.example"))
        return result

    return run


def test_run_bench_runs_tasks_in_order_and_checks_each_live_app(tmp_path):
    disk, calls, saved = MemDisk(), [], []
    tasks = [load_bench_task(task_file(tmp_path, f"t{i}.md")) for i in range(2)]
    with FakeWishApp() as wish:
        results = [done_result("job-a", wish.url), done_result("job-b", wish.url)]
        options = BenchOptions(elves=3, keep_alive_minutes=5, enable_qa=False, brain_timeout=600)
        rows = run_bench(Settings(), tasks, options, console=quiet(), disk=disk, client="client",
                         runner=fake_runner(disk, results, calls), on_row=lambda r: saved.append(len(r)))
    assert [r.job_id for r in rows] == ["job-a", "job-b"] and saved == [1, 2]
    task_text, kwargs = calls[0]
    assert task_text == tasks[0].text
    assert kwargs["elves"] == 3 and kwargs["enable_qa"] is False and kwargs["keep_alive_minutes"] == 5
    assert kwargs["brain_timeout"] == 600 and kwargs["disk"] is disk and kwargs["client"] == "client"
    assert all(r.acceptance["passed"] == r.acceptance["total"] == 4 for r in rows)
    assert all(r.ok for r in rows) and rows[0].qa["found"] == 3


def test_acceptance_is_skipped_when_the_job_failed_or_the_app_is_gone(tmp_path):
    disk, calls = MemDisk(), []
    tasks = [load_bench_task(task_file(tmp_path, f"t{i}.md")) for i in range(3)]
    results = [
        RunResult(job_id="f", status="failed", error="boom"),
        done_result("n", None),
        done_result("k", "https://never.example"),
    ]
    fetched = []
    rows = run_bench(Settings(), tasks, BenchOptions(keep_alive_minutes=0), console=quiet(), disk=disk,
                     runner=fake_runner(disk, results, calls), fetch=lambda *a: fetched.append(a))
    assert [r.acceptance.get("skipped") for r in rows] == [
        "the job did not finish", "no app URL", "the app was deleted with --keep-alive 0"
    ]
    assert fetched == []


def test_errors_continue_the_bench_unless_fail_fast_and_cancel_stops_it(tmp_path):
    tasks = [load_bench_task(task_file(tmp_path, f"t{i}.md")) for i in range(3)]
    disk = MemDisk()
    with FakeWishApp() as wish:
        rows = run_bench(Settings(), tasks, BenchOptions(), console=quiet(), disk=disk,
                         runner=fake_runner(disk, [RuntimeError("capacity"), done_result("b", wish.url),
                                                   RunResult(job_id="c", status="cancelled")], []))
    assert [r.status for r in rows] == ["error", "done", "cancelled"]
    assert "capacity" in rows[0].error and rows[0].job_id is None

    rows = run_bench(Settings(), tasks, BenchOptions(fail_fast=True), console=quiet(), disk=disk,
                     runner=fake_runner(disk, [RuntimeError("capacity")], []))
    assert [r.status for r in rows] == ["error"]

    stopped = run_bench(Settings(), tasks, BenchOptions(), console=quiet(), disk=disk,
                        runner=fake_runner(disk, [KeyboardInterrupt()], []))
    assert [(r.status, r.error) for r in stopped] == [("cancelled", "cancelled by user")]


# ----------------------------------------------------------------------------- the real orchestrator, faked Archil


@pytest.fixture
def wired(monkeypatch):
    """run_job with ScriptedClient/MemDisk, no Claude, and successful brains (as in test_orchestrator_phase5)."""
    monkeypatch.setattr(orchestrator, "claude_login_method", lambda: "claude.ai")
    monkeypatch.setattr(orchestrator, "plan_with_santa", lambda task, tree, n, model, **kw: build_mock_plan(task, n))
    monkeypatch.setattr(
        orchestrator,
        "run_brains_parallel",
        lambda specs, disk, job_id, cancel=None, **kw: {
            s.agent: BrainRunResult(agent=s.agent, exit_code=0, tool_calls=3, duration_seconds=0.1) for s in specs
        },
    )
    monkeypatch.setattr(orchestrator, "heal_with_santa", lambda **kw: BrainRunResult(agent="santa", exit_code=0))
    monkeypatch.setattr(orchestrator, "http_check", lambda *a, **kw: (200, "ok"))


def rerouting_fetch(local_url):
    """Send requests for the fake sandbox app URL to the local fake app instead."""

    def fetch(method, url, body, headers, timeout):
        local = re.sub(r"^https://[^/]+", local_url, url)
        return http_fetch(method, local, body, headers, timeout)

    return fetch


@pytest.mark.parametrize("mock", [True, False], ids=["mock", "claude"])
def test_bench_drives_the_real_orchestrator_and_reads_back_summary_json(tmp_path, wired, mock):
    qa_calls = []

    def qa(prompt, url, plan, round_num):
        qa_calls.append(url)
        if round_num == 1:
            return {"passed": False, "checks_run": 9, "summary": "one bug", "findings": [{
                "severity": "major", "endpoint_or_area": "POST /api/items", "summary": "no trim",
                "expected": "trimmed", "actual": "untrimmed", "suspected_files": ["src/api.js"]}]}
        return {"passed": True, "checks_run": 9, "summary": "fixed", "findings": []}

    disk, client = MemDisk(), ScriptedClient({})
    task = load_bench_task(task_file(tmp_path))
    with FakeWishApp() as wish:
        rows = run_bench(
            Settings(),
            [task],
            BenchOptions(mock=mock, elves=2, keep_alive_minutes=5),
            console=quiet(),
            client=client,
            disk=disk,
            runner=lambda *a, **kw: orchestrator.run_job(*a, qa_runner=qa, **kw),
            fetch=rerouting_fetch(wish.url),
        )
    (row,) = rows
    assert row.status == "done", row.error
    assert row.job_id and json.loads(disk.store[f"jobs/{row.job_id}/result/summary.json"])["status"] == "done"
    assert row.mode == ("mock" if mock else "claude") and row.elves == 2
    assert row.app_url == "https://3000-fake.example.app" and row.report_url
    assert {"init_s", "plan_s", "spawn_s", "work_s", "integrate_s", "showtime_s"} <= set(row.step_timings)
    assert row.cost_usd is not None and row.tests_passed is True
    assert row.acceptance["source"] == ("mock app" if mock else "example")
    assert row.acceptance["passed"] == row.acceptance["total"] == (8 if mock else 4)
    assert row.qa == ({"ran": True, "rounds": 2, "found": 1, "left": 0, "passed": True, "checks_run": 18}
                      if mock else row.qa) and len(qa_calls) == 2
    assert row.ok


# ----------------------------------------------------------------------------- CLI


def test_bench_is_a_registered_command():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0 and "bench" in result.output


def test_dry_run_validates_every_example_without_touching_archil(monkeypatch):
    monkeypatch.setattr(config, "load_settings", lambda *a: pytest.fail("dry run must not load settings"))
    result = runner.invoke(app, ["bench", "--dry-run", "--mock"])
    assert result.exit_code == 0, result.output
    for name in ("secret-santa.md", "todo-api.md", "url-shortener.md", "north-pole.md", "advent-calendar.md",
                 "holiday-split.md"):
        assert name in result.output
    assert "--mock: every job builds the fixed demo app" in result.output


def test_dry_run_reports_the_file_and_line_of_a_bad_check(tmp_path):
    bad = task_file(tmp_path, "bad.md", "# Bad\n\ntext\n\n```acceptance\nGET /ok -> 200\nGET /x -> 200 .a == nope\n```\n")
    result = runner.invoke(app, ["bench", "--dry-run", str(bad)])
    assert result.exit_code == 1
    assert "bad.md:7: expected a JSON value" in result.output and "GET /x -> 200 .a == nope" in result.output
    empty = task_file(tmp_path, "empty.md", "# Empty\n\nno checks\n")
    result = runner.invoke(app, ["bench", "--dry-run", str(empty)])
    assert result.exit_code == 1 and "No acceptance block in: empty.md" in result.output


def test_check_url_runs_one_examples_checks_against_a_running_app(tmp_path):
    example = task_file(tmp_path)
    with FakeWishApp() as wish:
        good = runner.invoke(app, ["bench", "--check-url", wish.url, str(example)])
        mocked = runner.invoke(app, ["bench", "--mock", "--check-url", wish.url])
    assert good.exit_code == 0, good.output
    assert "4/4 acceptance checks passed" in good.output
    assert mocked.exit_code == 0 and "8/8 acceptance checks passed" in mocked.output
    with FakeWishApp(broken=True) as broken_app:
        bad = runner.invoke(app, ["bench", "--check-url", broken_app.url, str(example)])
    assert bad.exit_code == 1 and "FAIL" in bad.output and "curl -sS -i" in bad.output


@pytest.mark.parametrize(
    "args, message",
    [
        (["--check-url", "ftp://x.example"], "must be an http(s) URL"),
        (["--check-url", "https://x.example"], "pass exactly one task file"),
        (["--elves", "0"], "--elves must be between 1 and 19"),
        (["--keep-alive", "-1"], "--keep-alive must be 0 or more"),
        (["does-not-exist.md"], "Task file not found"),
    ],
)
def test_bad_options_fail_with_a_clear_message(args, message):
    result = runner.invoke(app, ["bench", *args])
    assert result.exit_code == 1 and message in result.output


def test_a_full_bench_from_the_cli_writes_results_and_exits_by_outcome(tmp_path, monkeypatch):
    settings = Settings(archil_api_key="key-test", elves_disk_id="disk-test")
    disk = MemDisk()
    monkeypatch.setattr(config, "load_settings", lambda *a: settings)
    monkeypatch.setattr(preflight, "check_run", lambda *a, **kw: None)
    monkeypatch.setattr(archil_client, "create_client", lambda s: "client")
    monkeypatch.setattr(archil_client, "open_workshop_disk", lambda s: disk)
    out, out_json = tmp_path / "RESULTS.md", tmp_path / "RESULTS.json"
    examples = [str(task_file(tmp_path, "a.md")), str(task_file(tmp_path, "b.md"))]
    with FakeWishApp() as wish:
        outcomes = [done_result("job-a", wish.url), done_result("job-b", wish.url)]
        monkeypatch.setattr(orchestrator, "run_job", fake_runner(disk, outcomes, []))
        result = runner.invoke(app, ["bench", *examples, "--mock", "--out", str(out), "--json", str(out_json)])
    assert result.exit_code == 0, result.output
    assert "Elves bench" in result.output and "Results written to" in result.output
    document = json.loads(out_json.read_text(encoding="utf-8"))
    assert [r["job_id"] for r in document["rows"]] == ["job-a", "job-b"]
    assert document["totals"]["acceptance"] == {"passed": 16, "total": 16}  # the mock app's checks, twice
    assert "**2/2 jobs done**" in out.read_text(encoding="utf-8")

    monkeypatch.setattr(orchestrator, "run_job", fake_runner(disk, [RunResult(job_id="x", status="failed")], []))
    failed = runner.invoke(app, ["bench", examples[0], "--out", str(out), "--json", str(out_json)])
    assert failed.exit_code == 1
    assert json.loads(out_json.read_text(encoding="utf-8"))["totals"]["done"] == 0


def test_cli_stops_before_any_job_when_preflight_fails(tmp_path, monkeypatch):
    from elves.config import ConfigError

    monkeypatch.setattr(config, "load_settings", lambda *a: Settings())

    def refuse(*a, **kw):
        raise ConfigError("ARCHIL_API_KEY is not set")

    monkeypatch.setattr(preflight, "check_run", refuse)
    monkeypatch.setattr(orchestrator, "run_job", lambda *a, **kw: pytest.fail("no job may start"))
    result = runner.invoke(app, ["bench", str(task_file(tmp_path)), "--out", str(tmp_path / "R.md")])
    assert result.exit_code == 1 and "ARCHIL_API_KEY is not set" in result.output
    assert not (tmp_path / "R.md").exists()


def test_the_recorded_command_line_never_holds_an_absolute_local_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inside, outside = tmp_path / "examples" / "a b.md", tmp_path.parent / "secret-dir" / "task.md"
    line = bench._command_line([str(inside), str(outside), f"--out={tmp_path / 'R.md'}", "--elves", "3"])
    assert line == "elves bench 'examples/a b.md' task.md --out=R.md --elves 3"
    assert str(tmp_path) not in line and "secret-dir" not in line


def test_default_examples_run_smallest_first(tmp_path):
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "big.md").write_text("# Big\n" + "x" * 500, encoding="utf-8")
    (tmp_path / "examples" / "small.md").write_text("# Small\n", encoding="utf-8")
    assert [p.name for p in bench.default_example_paths(tmp_path)] == ["small.md", "big.md"]
    assert HttpResponse(200, {}, "").status == 200


def test_report_links_say_the_day_their_seven_day_share_ends(tmp_path):
    """A share link is minted when the job ends: job id start + run time + report.SHARE_SECONDS (Run #8: 12-17 16:16Z)."""
    url = "https://control.example.archil.com/api/shared/abc"
    rows = [
        BenchRow(example="a", title="A", job_id="20261210-1611Z-secret-santa", duration_seconds=300.7, report_url=url),
        BenchRow(example="b", title="B", job_id="20261231-2350Z-late-job", duration_seconds=900.0, report_url=url),
        BenchRow(example="c", title="C", job_id="not-a-dated-id", duration_seconds=10.0, report_url=url),
        BenchRow(example="d", title="D", job_id="20261210-1611Z-no-link", duration_seconds=10.0, report_url=None),
    ]
    md = render_results_markdown(rows, out_dir=tmp_path)
    assert f"[report]({url}) (until 2026-12-17)" in md
    assert f"[report]({url}) (until 2027-01-08)" in md  # 23:50 + 15 min crosses midnight before the 7 days
    assert f"[report]({url}) |" in md and md.count("(until ") == 2
    assert "Archived copies" not in md
    (tmp_path / "demo-run").mkdir()
    (tmp_path / "demo-run" / "README.md").write_text("# copies\n", encoding="utf-8")
    assert "[demo-run/](demo-run/README.md)" in render_results_markdown(rows, out_dir=tmp_path)


def test_results_say_the_recorded_command_did_not_set_the_mixed_teams():
    """Numbers judge, cycle 6: one `elves bench` call gives every task the same --team (all Claude without one), so the
    recorded command cannot have produced the three different teams in the table."""
    doc = json.loads((ROOT / "docs" / "RESULTS.json").read_text(encoding="utf-8"))
    teams = {tuple(sorted(row["team"].values())) for row in doc["rows"]}
    if "--team" not in doc["command"] and len(teams) > 1:
        assert "The per-job team specs were not recorded." in doc.get("note", "")
        results_md = (ROOT / "docs" / "RESULTS.md").read_text(encoding="utf-8")
        recorded = results_md.index("Recorded ")
        assert results_md.index("That command alone cannot produce it") > recorded
    rows = [BenchRow(example="t.md", title="T", job_id="j", status="done")]
    plain = render_results_markdown(rows, command="elves bench")
    noted = render_results_markdown(rows, command="elves bench", note="Teams set  by\nhand.")
    assert noted == plain.replace("`elves bench`.\n\n", "`elves bench`.\n\nTeams set by hand.\n\n", 1) != plain
