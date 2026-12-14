"""`elves doctor` says what to do next, and its table reads in words (offline, no Archil, no brain CLI)."""

from __future__ import annotations

import io

import pytest
from rich.console import Console
from typer.testing import CliRunner

import elves.doctor as doctor
import elves.snapshot as snapshot_mod
from elves.cli import app
from elves.doctor import BrainDoctorResult, DoctorReport, doctor_next_steps, format_doctor_table
from elves.preflight import CLAUDE_INSTALL_COMMAND

runner = CliRunner()


@pytest.fixture(autouse=True)
def no_recording(monkeypatch):
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: [])


def _claude(**kw) -> BrainDoctorResult:
    base = {"brain": "claude", "enabled": True, "installed": True, "env_clean": True, "isolation": "isolated"}
    return BrainDoctorResult(**{**base, **kw})


def _codex(**kw) -> BrainDoctorResult:
    base = {"brain": "codex", "enabled": True, "installed": True, "env_clean": True, "isolation": "isolated"}
    return BrainDoctorResult(**{**base, **kw})


def _render(report: DoctorReport) -> str:
    console = Console(file=io.StringIO(), force_terminal=False, width=160)
    console.print(format_doctor_table(report))
    return console.file.getvalue()


def test_offline_table_says_not_probed_and_uses_words_not_enum_names():
    report = DoctorReport(
        offline=True,
        results=[
            _claude(logged_in=True, auth_method="claude.ai", ok=True),
            _codex(isolation="not_logged_in", detail="Codex is not logged in"),
        ],
    )
    out = _render(report)
    assert "not probed" in out and "0 / 0" not in out, "an offline check has no tool counts to show"
    assert "not logged in" in out and "not_logged_in" not in out
    live = DoctorReport(offline=False, results=[_claude(ok=True, live_probed=True, mcp_tool_calls=1)])
    assert "1 / 0" in _render(live)
    blocked = DoctorReport(offline=True, results=[_claude(isolation="blocked_billing_risk", billing_risk=True)])
    assert "blocked: billing risk" in _render(blocked)


def test_isolation_is_marked_declared_until_a_live_probe_checks_it():
    offline = _render(DoctorReport(offline=True, results=[_claude(logged_in=True, ok=True)]))
    assert "declared: isolated" in offline, "--offline never ran the probe, so it must not look like a verdict"
    probed = _render(DoctorReport(offline=False, results=[_claude(ok=True, live_probed=True, mcp_tool_calls=1)]))
    assert "isolated" in probed and "declared" not in probed
    unprepared = _claude(isolation="failed", detail="could not prepare invocation: OSError: boom")  # probe never started
    assert "declared" not in _render(DoctorReport(offline=False, results=[unprepared]))
    assert "declared: contained" in _render(DoctorReport(offline=True, results=[_claude(isolation="contained")]))


def test_nothing_is_cut_off_in_an_80_column_terminal():
    path = "C:/Users/someone/AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/cli.js"
    report = DoctorReport(
        offline=True,
        results=[_claude(logged_in=True, ok=True), _codex(isolation="not_installed", detail=f"not found: {path}")],
    )
    console = Console(file=io.StringIO(), force_terminal=False, width=80)
    console.print(format_doctor_table(report))
    out = console.file.getvalue()
    assert "…" not in out
    assert path in "".join(line.split("│")[-2].strip() for line in out.splitlines() if line.count("│") >= 2)


@pytest.mark.parametrize(
    ("result", "needle"),
    [
        (_claude(installed=False, isolation="not_installed"), f"Install Claude Code (`{CLAUDE_INSTALL_COMMAND}`)"),
        (_claude(isolation="not_logged_in"), "Run `claude` and type /login"),
        (_claude(isolation="blocked_billing_risk", billing_risk=True, auth_method="api_key"), "not using a claude.ai login"),
        (_claude(isolation="not_logged_in", auth_method="bedrock"), "not using a claude.ai login"),
        (_codex(installed=False, isolation="not_installed"), "Codex is optional"),
        (_codex(isolation="not_logged_in"), "run `codex login`"),
        (
            _claude(isolation="not_logged_in", detail="claude auth status failed: [WinError 2] file not found"),
            "Elves could not run `claude auth status`",
        ),
        (_codex(isolation="not_logged_in", detail="codex login status failed: timed out"), "could not run `codex login"),
        (
            _codex(isolation="blocked_billing_risk", logged_in=True, billing_risk=True, auth_method="api key"),
            "logged in with an API key, which bills per use",
        ),
        (_codex(isolation="not_logged_in", auth_method="chatgpt"), "`codex debug models` failed"),
        (_claude(logged_in=True, auth_method="claude.ai", env_clean=False), "failed the environment check"),
        (_codex(logged_in=True, auth_method="chatgpt", live_probed=True, local_tool_calls=1), "failed the live isolation"),
    ],
)
def test_each_problem_gets_the_same_fix_the_run_errors_give(result, needle):
    steps = doctor_next_steps(DoctorReport(offline=True, results=[result]))
    assert any(needle in step for step in steps), steps


def test_a_ready_claude_points_at_init_and_a_mock_run_and_codex_stays_optional(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # not an Elves clone: the hint says a bare `elves` (test_checkout_command_hints.py)
    report = DoctorReport(
        offline=True,
        results=[_claude(logged_in=True, auth_method="claude.ai", ok=True), _codex(isolation="not_logged_in")],
    )
    steps = doctor_next_steps(report)
    assert any(step.startswith("Codex is optional") for step in steps)
    assert any("`elves init`" in step and "--mock" in step for step in steps)
    assert not any("claude" in step.lower() and "/login" in step for step in steps)
    assert doctor_next_steps(DoctorReport(offline=False, results=[_claude(ok=True, live_probed=True)])) == []


CLAUDE_OK = {"logged_in": True, "auth_method": "claude.ai", "ok": True}


@pytest.mark.parametrize(
    ("results", "ready"),
    [
        ([_claude(**CLAUDE_OK), _codex(installed=False, isolation="not_installed")], True),
        ([_claude(**CLAUDE_OK), _codex(isolation="not_logged_in")], True),
        ([_claude(**CLAUDE_OK), _codex(logged_in=True, billing_risk=True, isolation="blocked_billing_risk")], True),
        ([_claude(**CLAUDE_OK), _codex(logged_in=True, auth_method="chatgpt", env_clean=False)], False),
        ([_claude(isolation="not_logged_in"), _codex(logged_in=True, auth_method="chatgpt", ok=True)], False),
        ([_codex(logged_in=True, auth_method="chatgpt", ok=True)], False),
    ],
    ids=["codex-missing", "codex-logged-out", "codex-billing-risk", "codex-logged-in-but-leaks", "no-claude", "codex-only"],
)
def test_exit_status_needs_claude_and_every_logged_in_brain_but_codex_is_optional(results, ready):
    from elves.doctor import doctor_ready

    report = DoctorReport(offline=True, results=results)
    assert doctor_ready(report) is ready
    assert doctor_ready(report, brains_explicit=True) is report.ok, "--brains: every listed brain must pass"


def test_cli_exit_is_zero_with_claude_ready_and_codex_missing_unless_codex_was_asked_for(monkeypatch, tmp_path):
    report = DoctorReport(
        offline=True, results=[_claude(**CLAUDE_OK), _codex(installed=False, isolation="not_installed")]
    )
    monkeypatch.setattr(doctor, "run_doctor", lambda settings, **kw: report)
    monkeypatch.chdir(tmp_path)
    default = runner.invoke(app, ["doctor", "--offline"])
    assert default.exit_code == 0, default.output
    assert "Codex is optional" in " ".join(default.stdout.split())
    assert runner.invoke(app, ["doctor", "--offline", "--brains", "claude,codex"]).exit_code == 1
    assert runner.invoke(app, ["doctor", "--offline", "--json"]).exit_code == 0


def test_the_demo_is_offered_only_when_a_recording_ships(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # not an Elves clone: the hint says a bare `elves` (test_checkout_command_hints.py)
    report = DoctorReport(offline=True, results=[_claude(isolation="not_logged_in")])
    assert not any("elves demo" in step for step in doctor_next_steps(report))
    monkeypatch.setattr(snapshot_mod, "bundled_snapshots", lambda: ["run10.snapshot.json.gz"])
    assert any(step.startswith("No Archil key yet? `elves demo`") for step in doctor_next_steps(report))
    live = DoctorReport(offline=False, results=report.results)
    assert not any("elves demo" in step for step in doctor_next_steps(live)), "a live doctor already has a key"


def test_cli_prints_the_next_steps_after_the_table_and_keeps_json_and_exit_code(monkeypatch, tmp_path):
    report = DoctorReport(offline=True, results=[_claude(isolation="not_logged_in", detail="Claude is not logged in")])
    monkeypatch.setattr(doctor, "run_doctor", lambda settings, **kw: report)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["doctor", "--offline"])
    assert result.exit_code == 1
    flat = " ".join(result.stdout.split())
    assert flat.index("Brain") < flat.index("- Run `claude` and type /login")
    as_json = runner.invoke(app, ["doctor", "--offline", "--json"])
    assert as_json.exit_code == 1 and "/login" not in as_json.stdout, "JSON stays machine-readable"
