"""Offline Windows/macOS portability tests (including os.name == 'nt' simulation on Linux)."""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest

import elves.brain_runner as brain_runner
import elves.brains.base as brain_base
import elves.config as config
import elves.orchestrator as orchestrator
from elves.brains.codex import CodexAdapter


def test_clean_claude_env_and_filter_env_preserve_windows_runtime_vars_and_block_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(brain_base.os, "name", "nt")
    monkeypatch.setattr(brain_runner.os, "name", "nt")
    sample = {
        "Path": r"C:\Windows\System32;C:\Users\santa\AppData\Roaming\npm",
        "SystemRoot": r"C:\Windows",
        "WinDir": r"C:\Windows",
        "ComSpec": r"C:\Windows\System32\cmd.exe",
        "PathExt": ".COM;.EXE;.BAT;.CMD",
        "UserProfile": r"C:\Users\santa",
        "HomeDrive": "C:",
        "HomePath": r"\Users\santa",
        "AppData": r"C:\Users\santa\AppData\Roaming",
        "LocalAppData": r"C:\Users\santa\AppData\Local",
        "Temp": r"C:\Temp",
        "Tmp": r"C:\Temp",
        "ANTHROPIC_API_KEY": "sk-ant-nope",
        "OpenAI_Api_Key": "sk-openai-nope",
        "Archil_Api_Key": "key-nope",
        "ELVES_MY_SECRET": "secret-nope",
        "RANDOM_UNRELATED": "drop-me",
    }

    cleaned = brain_runner.clean_claude_env(sample)
    for kept in ("Path", "SystemRoot", "WinDir", "ComSpec", "PathExt", "UserProfile", "AppData", "LocalAppData", "Temp", "Tmp"):
        assert kept in cleaned
    for blocked in ("ANTHROPIC_API_KEY", "OpenAI_Api_Key", "Archil_Api_Key", "ELVES_MY_SECRET", "RANDOM_UNRELATED"):
        assert blocked not in cleaned

    codex_env = CodexAdapter().env_allowlist({**sample, "codex_home": r"C:\Users\santa\.codex"})
    assert "SystemRoot" in codex_env
    assert "codex_home" in codex_env
    assert "OpenAI_Api_Key" not in codex_env


def test_resolve_cli_binary_uses_which_on_windows_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(brain_base.os, "name", "posix")
    monkeypatch.setattr(brain_base.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    assert brain_base.resolve_cli_binary("claude") == "claude"

    monkeypatch.setattr(brain_base.os, "name", "nt")
    monkeypatch.setattr(brain_base.shutil, "which", lambda name, *args, **kwargs: rf"C:\npm\{name}.CMD")
    assert brain_base.resolve_cli_binary("claude") == r"C:\npm\claude.CMD"
    assert brain_runner.build_claude_brain_cmd("hi", Path("m.json"))[0] == r"C:\npm\claude.CMD"


def test_update_env_disk_id_skips_chmod_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("ARCHIL_API_KEY=key-test\n", encoding="utf-8")
    called = {"chmod": 0}
    real_chmod = os.chmod

    def fake_chmod(path, mode):
        called["chmod"] += 1
        return real_chmod(path, mode)

    monkeypatch.setattr(config, "_on_windows", lambda: True)
    monkeypatch.setattr(config.os, "chmod", fake_chmod)
    config.update_env_disk_id(env_file, "disk-win")
    assert called["chmod"] == 0
    assert "ELVES_DISK_ID=disk-win" in env_file.read_text(encoding="utf-8")


def test_ignore_interrupts_tolerates_unsupported_platform_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    def bad_signal(sig, handler):
        if sig == signal.SIGTERM:
            raise ValueError("SIGTERM unsupported on this platform")
        return signal.default_int_handler

    monkeypatch.setattr(orchestrator.signal, "signal", bad_signal)
    restore = orchestrator._ignore_interrupts()
    restore()
