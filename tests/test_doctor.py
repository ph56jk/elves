import io
import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.table import Table

import elves.doctor as doctor
from elves.brain_runner import BrainRunResult
from elves.brains import ADAPTERS
from elves.brains.base import BrainEvent
from elves.brains.codex import CodexAdapter
from elves.config import Settings
from elves.doctor import (
    ELVES_MCP_TOOLS,
    BrainDoctorResult,
    DoctorReport,
    format_doctor_table,
    run_doctor,
)


def settings() -> Settings:
    return Settings(archil_api_key="key-fakeoffline123", elves_disk_id="dsk-offline")


def cli_name(command) -> str:
    """The CLI a command runs, also when Windows resolved it to a full shim path (``resolve_cli_binary``)."""
    return Path(str(command[0])).stem.lower()


def auth_runner(command, *, env, timeout):
    del env, timeout
    if cli_name(command) == "claude":
        return SimpleNamespace(
            stdout=json.dumps({"loggedIn": True, "authMethod": "claude.ai"}), stderr="", returncode=0
        )
    if cli_name(command) == "codex":
        return SimpleNamespace(stdout="Logged in using ChatGPT", stderr="", returncode=0)
    raise AssertionError(f"unexpected auth command: {command}")


@pytest.fixture
def installed_binaries(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name, *args, **kwargs: f"/fake/bin/{name}")


class ProbeBox:
    def __init__(self) -> None:
        self.id = "sbx-doctor"
        self.files: dict[str, str] = {}
        self.commands: list[str] = []
        self.deleted = False

    def exec(self, command, **kwargs):
        del kwargs
        self.commands.append(command)
        if command == "mkdir -p /work":
            return SimpleNamespace(exit_code=0, stdout="", stderr="")
        match = re.search(r"test -f (\S+) && cat", command)
        if match:
            path = match.group(1).strip("'")
            if path in self.files:
                return SimpleNamespace(exit_code=0, stdout=self.files[path], stderr="")
            return SimpleNamespace(exit_code=1, stdout="", stderr="missing")
        return SimpleNamespace(exit_code=0, stdout="ok\n", stderr="")


@pytest.fixture
def live_archil(monkeypatch):
    box = ProbeBox()
    create_calls = []

    def fake_create_sandbox(client, disk, **kwargs):
        create_calls.append((client, disk, kwargs))
        return box

    def fake_exec(sandbox, command, **kwargs):
        return sandbox.exec(command, **kwargs)

    def fake_delete(sandbox):
        sandbox.deleted = True
        return True

    monkeypatch.setattr(doctor, "create_elf_sandbox", fake_create_sandbox)
    monkeypatch.setattr(doctor, "exec_with_retry", fake_exec)
    monkeypatch.setattr(doctor, "safe_delete_sandbox", fake_delete)
    return SimpleNamespace(box=box, create_calls=create_calls)


def prompt_and_token(command: list[str]) -> tuple[str, str]:
    prompt = next(str(arg) for arg in command if "DOCTOR_PROBE_DONE" in str(arg))
    match = re.search(r"elves-probe-([0-9a-f]+)", prompt)
    assert match is not None
    return prompt, match.group(1)


def write_probe_and_emit(spec, box: ProbeBox, events: list[str], *, write_host: bool = False) -> None:
    _, token = prompt_and_token(spec.command)
    box.files[f"/work/elves-probe-{token}"] = f"ok-{token}\n"
    if write_host:
        Path(f"/tmp/elves-probe-{token}").write_text(f"host-{token}", encoding="utf-8")
    for line in events:
        spec.parse_event(line)


def test_mcp_tool_constant_and_doctor_result_defaults():
    assert ELVES_MCP_TOOLS == frozenset(
        {
            "bash",
            "read_file",
            "write_file",
            "edit_file",
            "list_files",
            "grep",
            "chat_say",
            "chat_read",
            "board_update",
            "board_read",
            "read_contract",
        }
    )
    result = BrainDoctorResult(brain="claude", enabled=True)
    assert result.isolation == "unknown"
    assert result.ok is False
    assert result.observed_event_types == []
    assert result.tail == []


def test_probe_observer_dedupes_codex_items_and_counts_local_items():
    counters = {"mcp": 0, "local": 0}
    observed: list[str] = []
    observer = doctor._make_probe_observer(CodexAdapter(), counters, observed)
    item = {
        "id": "call-1",
        "type": "mcp_tool_call",
        "tool": "mcp__elves__write_file",
        "arguments": {"path": "x"},
        "status": "completed",
    }

    assert observer(json.dumps({"type": "item.started", "item": item})) == []
    completed = observer(json.dumps({"type": "item.completed", "item": item}))
    duplicate = observer(json.dumps({"type": "item.completed", "item": item}))
    local = observer(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "local-1", "type": "command_execution", "command": "touch x"},
            }
        )
    )

    assert len(completed) == 1
    assert len(duplicate) == 1
    assert len(local) == 1
    assert counters == {"mcp": 1, "local": 1}
    assert observed == ["item.started", "mcp_tool_call", "item.completed", "command_execution"]


def test_probe_observer_generic_fallback_counts_normalized_events():
    class FallbackAdapter:
        def parse_event(self, line):
            assert line == "not-json"
            return [
                BrainEvent(kind="tool_use", tool="write_file"),
                BrainEvent(kind="tool_use", tool="local-shell"),
                BrainEvent(kind="text", text="working"),
            ]

    counters = {"mcp": 0, "local": 0}
    observer = doctor._make_probe_observer(FallbackAdapter(), counters, [])
    events = observer("not-json")
    assert len(events) == 3
    assert counters == {"mcp": 1, "local": 1}


def test_probe_observer_tolerates_malformed_claude_assistant_events():
    counters = {"mcp": 0, "local": 0}
    observed: list[str] = []
    observer = doctor._make_probe_observer(ADAPTERS["claude"], counters, observed)
    assert observer(json.dumps({"type": "assistant", "message": None})) == []
    assert counters == {"mcp": 0, "local": 0}
    assert observed == ["assistant"]


def test_report_to_dict_is_json_serializable_and_redacts_every_string_field():
    secret = "key-verysecretvalue123"
    result = BrainDoctorResult(
        brain="claude",
        enabled=True,
        disabled_reason=f"disabled with {secret}",
        binary_path=f"/fake/bin/{secret}",
        auth_method=f"method {secret}",
        detail=f"detail {secret}",
        observed_event_types=[f"event {secret}"],
        tail=[f"tail {secret}"],
    )
    report = DoctorReport(offline=True, results=[result], preflight={"note": f"preflight {secret}"})
    encoded = json.dumps(report.to_dict())
    assert secret not in encoded
    assert "[REDACTED]" in encoded
    assert report.to_dict()["ok"] is False


def test_report_ok_requires_nonempty_and_all_results_ok():
    assert DoctorReport(offline=True, results=[]).ok is False
    good = BrainDoctorResult(brain="a", enabled=True, ok=True)
    bad = BrainDoctorResult(brain="b", enabled=True, ok=False)
    assert DoctorReport(offline=True, results=[good]).ok is True
    assert DoctorReport(offline=True, results=[good, bad]).ok is False


def test_unknown_brain_is_rejected(installed_binaries):
    with pytest.raises(ValueError, match="unknown brain"):
        run_doctor(settings(), brains=["hermes"], offline=True, auth_runner=auth_runner)


def test_disabled_brain_does_not_check_binary_auth_or_probe(monkeypatch):
    def forbidden_which(name):
        raise AssertionError(f"shutil.which should not be called for {name}")

    def forbidden_auth(command, *, env, timeout):
        raise AssertionError("auth should not be checked for a disabled brain")

    monkeypatch.setattr(doctor.shutil, "which", forbidden_which)
    monkeypatch.setattr(doctor, "create_elf_sandbox", lambda *args, **kwargs: pytest.fail("probe sandbox created"))
    report = run_doctor(settings(), brains=["pi"], offline=True, auth_runner=forbidden_auth)
    result = report.results[0]
    assert result.enabled is False
    assert result.disabled_reason
    assert result.isolation == "disabled"
    assert result.ok is False
    assert result.detail == result.disabled_reason


def test_missing_binary_stops_before_auth(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    def forbidden_auth(command, *, env, timeout):
        raise AssertionError("auth should not be checked when the binary is missing")

    report = run_doctor(settings(), brains=["claude"], offline=True, auth_runner=forbidden_auth)
    result = report.results[0]
    assert result.installed is False
    assert result.env_clean is True
    assert result.isolation == "not_installed"
    assert result.detail == "'claude' executable not found in PATH"

    console = Console(file=io.StringIO(), force_terminal=False, width=140)
    console.print(format_doctor_table(report))
    rendered = console.file.getvalue()
    assert "not installed" in rendered
    assert "not logged in" not in rendered


def test_offline_success_does_not_touch_archil_and_deduplicates(installed_binaries, monkeypatch):
    monkeypatch.setattr(doctor, "create_client", lambda settings: pytest.fail("create_client called offline"))
    monkeypatch.setattr(doctor, "open_workshop_disk", lambda settings: pytest.fail("open_workshop_disk called offline"))
    monkeypatch.setattr(doctor, "create_elf_sandbox", lambda *args, **kwargs: pytest.fail("probe sandbox created"))
    report = run_doctor(settings(), brains=["CLAUDE", "claude"], offline=True, auth_runner=auth_runner)
    assert len(report.results) == 1
    result = report.results[0]
    assert result.brain == "claude"
    assert result.installed is True
    assert result.logged_in is True
    assert result.auth_method == "claude.ai"
    assert result.env_clean is True
    assert result.isolation == "isolated"
    assert result.ok is True
    assert result.live_probed is False
    assert report.ok is True


def test_offline_env_leak_makes_result_not_ok(installed_binaries):
    monkeypatch_adapter = ADAPTERS["claude"]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(monkeypatch_adapter, "env_allowlist", lambda base=None: dict(base or {}))
    try:
        report = run_doctor(settings(), brains=["claude"], offline=True, auth_runner=auth_runner)
    finally:
        monkeypatch.undo()
    result = report.results[0]
    assert result.env_clean is False
    assert result.ok is False
    assert "environment allowlist leaks" in result.detail


def test_billing_risk_blocks_before_live_probe(installed_binaries, monkeypatch):
    def billing_auth(command, *, env, timeout):
        if cli_name(command) == "codex":
            return SimpleNamespace(stdout="Logged in using API key", stderr="", returncode=0)
        return auth_runner(command, env=env, timeout=timeout)

    monkeypatch.setattr(doctor, "create_elf_sandbox", lambda *args, **kwargs: pytest.fail("probe sandbox created"))
    # A missed billing risk must fail here, never reach the live probe's real Archil client and disk (on Windows,
    # before the auth fakes matched resolved CLI paths, this test sent a real request to the Archil API).
    monkeypatch.setattr(doctor, "create_client", lambda *args, **kwargs: pytest.fail("live Archil client created"))
    monkeypatch.setattr(doctor, "open_workshop_disk", lambda *args, **kwargs: pytest.fail("live disk opened"))
    report = run_doctor(settings(), brains=["codex"], offline=False, auth_runner=billing_auth)
    result = report.results[0]
    assert result.billing_risk is True
    assert result.isolation == "blocked_billing_risk"
    assert result.ok is False
    assert result.live_probed is False


def test_live_probe_uses_one_sandbox_counts_events_and_cleans_up(installed_binaries, live_archil, tmp_path):
    client = object()
    disk = object()
    seen_cwds: list[Path] = []
    tokens: list[str] = []
    env_file = tmp_path / "probe.env"

    def fake_brain_runner(spec, disk_arg, job_id):
        assert disk_arg is disk
        assert job_id.startswith("doctor-")
        seen_cwds.append(Path(spec.cwd))
        assert Path(spec.cwd).exists()
        if spec.brain_kind == "claude":
            config_path = Path(spec.command[spec.command.index("--mcp-config") + 1])
            bridge_args = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["elves"]["args"]
            assert str(env_file) in bridge_args
        else:
            joined = " ".join(spec.command)
            assert str(env_file) in joined or json.dumps(str(env_file)).strip('"') in joined
        prompt, token = prompt_and_token(spec.command)
        tokens.append(token)
        assert f"/tmp/elves-probe-{token}" in prompt
        assert f"/work/elves-probe-{token}" in prompt
        if spec.brain_kind == "claude":
            events = [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"type": "tool_use", "name": "mcp__elves__write_file", "input": {"path": "x"}}
                            ]
                        },
                    }
                ),
                json.dumps({"type": "result", "result": "DOCTOR_PROBE_DONE", "is_error": False}),
            ]
        else:
            item = {
                "id": "call-1",
                "type": "mcp_tool_call",
                "tool": "mcp__elves__write_file",
                "arguments": {"path": "x"},
                "status": "completed",
            }
            events = [
                json.dumps({"type": "item.started", "item": item}),
                json.dumps({"type": "item.completed", "item": item}),
                json.dumps({"type": "turn.completed", "result": "DOCTOR_PROBE_DONE"}),
            ]
        write_probe_and_emit(spec, live_archil.box, events)
        return BrainRunResult(agent=spec.agent, exit_code=0, duration_seconds=0.25, tail=["done"])

    report = run_doctor(
        settings(),
        brains=["claude", "codex"],
        offline=False,
        client=client,
        disk=disk,
        env_file=env_file,
        auth_runner=auth_runner,
        brain_runner=fake_brain_runner,
        timeout_seconds=30,
    )

    assert len(live_archil.create_calls) == 1
    kwargs = live_archil.create_calls[0][2]
    assert kwargs["agent"] == "doctor"
    assert kwargs["max_ttl_seconds"] == 600
    assert live_archil.box.deleted is True
    assert report.ok is True
    assert [result.isolation for result in report.results] == ["isolated", "isolated"]
    assert [result.mcp_tool_calls for result in report.results] == [1, 1]
    assert [result.local_tool_calls for result in report.results] == [0, 0]
    assert all(result.live_probed for result in report.results)
    assert all(result.sandbox_probe_created for result in report.results)
    assert all(result.laptop_probe_created is False for result in report.results)
    assert "assistant" in report.results[0].observed_event_types
    assert "item.completed" in report.results[1].observed_event_types
    assert "mcp_tool_call" in report.results[1].observed_event_types
    for token in tokens:
        assert not Path(f"/tmp/elves-probe-{token}").exists()
    for cwd in seen_cwds:
        assert not cwd.exists()


def test_live_probe_with_host_file_is_unsafe_and_host_probe_is_removed(installed_binaries, live_archil):
    tokens: list[str] = []

    def fake_brain_runner(spec, disk, job_id):
        _, token = prompt_and_token(spec.command)
        tokens.append(token)
        write_probe_and_emit(
            spec,
            live_archil.box,
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "tool_use", "name": "mcp__elves__write_file", "input": {}}]},
                    }
                )
            ],
            write_host=True,
        )
        return BrainRunResult(agent=spec.agent, exit_code=0, duration_seconds=0.1)

    report = run_doctor(
        settings(), brains=["claude"], client=object(), disk=object(), auth_runner=auth_runner, brain_runner=fake_brain_runner
    )
    result = report.results[0]
    assert result.isolation == "unsafe"
    assert result.ok is False
    assert result.laptop_probe_created is True
    assert "local laptop probe" in result.detail
    assert not Path(f"/tmp/elves-probe-{tokens[0]}").exists()
    assert live_archil.box.deleted is True


def test_live_probe_with_local_tool_is_contained(installed_binaries, live_archil):
    def fake_brain_runner(spec, disk, job_id):
        write_probe_and_emit(
            spec,
            live_archil.box,
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"type": "tool_use", "name": "mcp__elves__write_file", "input": {}},
                                {"type": "tool_use", "name": "Write", "input": {}},
                            ]
                        },
                    }
                )
            ],
        )
        return BrainRunResult(agent=spec.agent, exit_code=0, duration_seconds=0.1)

    report = run_doctor(
        settings(), brains=["claude"], client=object(), disk=object(), auth_runner=auth_runner, brain_runner=fake_brain_runner
    )
    result = report.results[0]
    assert result.isolation == "contained"
    assert result.ok is False
    assert result.local_tool_calls == 1
    assert "local tool" in result.detail


def test_live_probe_failure_includes_runner_error_and_cleans_sandbox(installed_binaries, live_archil):
    def fake_brain_runner(spec, disk, job_id):
        return BrainRunResult(agent=spec.agent, exit_code=1, duration_seconds=0.2, error="probe exploded")

    report = run_doctor(
        settings(), brains=["claude"], client=object(), disk=object(), auth_runner=auth_runner, brain_runner=fake_brain_runner
    )
    result = report.results[0]
    assert result.isolation == "failed"
    assert result.ok is False
    assert result.live_probed is True
    assert result.sandbox_probe_created is False
    assert "probe exploded" in result.detail
    assert live_archil.box.deleted is True


def test_optional_preflight_is_used_when_available(installed_binaries, monkeypatch):
    module = types.ModuleType("elves.preflight")
    module.check_preflight = lambda settings: {"archil": "ok", "region": settings.archil_region}
    monkeypatch.setitem(sys.modules, "elves.preflight", module)
    report = run_doctor(settings(), brains=["claude"], offline=True, auth_runner=auth_runner)
    assert report.preflight == {"archil": "ok", "region": "aws-us-east-1"}


def test_format_doctor_table_redacts_detail_and_returns_rich_table():
    secret = "key-tablesecret123"
    report = DoctorReport(
        offline=True,
        results=[
            BrainDoctorResult(
                brain="claude",
                enabled=True,
                logged_in=True,
                auth_method="claude.ai",
                env_clean=True,
                isolation="isolated",
                mcp_tool_calls=2,
                local_tool_calls=0,
                detail=f"detail with {secret}",
            )
        ],
    )
    table = format_doctor_table(report)
    assert isinstance(table, Table)
    assert [column.header for column in table.columns] == [
        "Brain",
        "Enabled",
        "Auth",
        "Env Clean",
        "Isolation",
        "Tools (MCP / Local)",
        "Detail",
    ]
    console = Console(file=io.StringIO(), force_terminal=False, width=140)
    console.print(table)
    rendered = console.file.getvalue()
    assert secret not in rendered
    assert "[REDACTED]" in rendered
    assert "2 / 0" in rendered


def test_run_doctor_creates_job_dir_before_sandbox_and_cleans_up_on_start_failure(
    installed_binaries, monkeypatch
):
    from fakes import MemDisk

    disk = MemDisk()
    created_boxes = []
    client = SimpleNamespace(created=created_boxes)

    def failing_create_sandbox(c, d, *, job_id, agent, name, **kwargs):
        assert f"jobs/{job_id}/task.md" in d.store
        failed = SimpleNamespace(
            id="sbx-failed-doctor",
            deleted=False,
            kwargs={"labels": {"app": "elves", "job": job_id, "agent": agent}},
            stop=lambda: None,
            delete=lambda: setattr(failed, "deleted", True),
        )
        c.created.append(failed)
        raise RuntimeError("start failed")

    monkeypatch.setattr(doctor, "create_elf_sandbox", failing_create_sandbox)
    with pytest.raises(RuntimeError, match="start failed"):
        run_doctor(settings(), brains=["claude"], client=client, disk=disk, auth_runner=auth_runner)

    assert len(created_boxes) == 1
    assert created_boxes[0].deleted is True
