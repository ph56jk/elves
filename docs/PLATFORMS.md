# Platforms: Linux, macOS, and Windows

Elves runs the local CLI, terminal watcher, and coding-agent brain processes on your machine, while all agent code, tests, and git merges execute inside Linux (`node:24-bookworm`) Archil sandboxes. Because of that split, cross-platform differences live mostly in the local Python launcher, subprocess environment filtering, console encoding, and `elves pull`.

## Support matrix

| Platform | Verification status | Notes |
|---|---|---|
| **Linux (x86_64)** | Verified live on Archil + CI (`ruff`, `pytest`) | Primary development environment; all 11 live Archil runs (10 Phase 5 + 1 baseline) and the live Codex `isolated` probe ran here. |
| **macOS** | Shared POSIX codebase (offline suite compatible; untested on physical macOS hardware) | Shares Python/POSIX subprocess, `os.chmod`, signal handling, and `sh` behavior with Linux; `elves pull` explicitly guards against APFS/HFS+ case collisions. |
| **Windows** | Hardened in code and verified offline via `os.name == "nt"` simulations; the offline suite also passes on a physical Windows 10 PC (Python 3.13), including tests that start the real `cmd.exe` and Node.js. On 2026-12-14 the zero-key path was also run there in a real Windows PowerShell 5.1 console window (Consolas and Lucida Console fonts, no Claude or Codex on `PATH`): `uvx --from git+... elves demo` (Ctrl+C included), `elves demo --pull`, `elves --help`, `elves doctor --offline`, and the README clone steps up to `elves init` | Offline test suite, CLI help/doctor/mock/watch flows, `.cmd`/`.exe` binary shim resolution, case-insensitive env allowlists, signal/chmod guards, and read-only pack deletion are implemented in code; live runs on Windows (real Archil sandboxes and Claude) were not executed. |

## What Elves hardens for Windows and macOS

- **Windows subprocess environment allowlist (`elves/brains/base.py`, `elves/brain_runner.py`):** When `os.name == "nt"`, `filter_env()` and `clean_claude_env()` match keys case-insensitively and preserve `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, and `TMP` so `claude` and `codex` can locate TLS certs, temp dirs, and home auth state. Secret-name denial (`ANTHROPIC_*`, `OPENAI_*`, `ARCHIL_*`, `*_API_KEY`, etc.) still takes precedence over every allow rule.
- **`.cmd` / `.exe` shim resolution (`resolve_cli_binary`, `spawn_argv` in `elves/brains/base.py`):** On Windows, Python `subprocess.run(["claude", ...])` without `shell=True` only finds `claude.exe`, not an npm `claude.cmd`, so `resolve_cli_binary("claude" | "codex")` calls `shutil.which()` on `nt` (and keeps the bare binary name on POSIX). A `.cmd` shim is never started itself: Windows would run it through `cmd.exe`, which ends the command at the first line break (a multi-line prompt loses every later flag, `--tools ""` and `--strict-mcp-config` included) and expands `%NAME%`. `spawn_argv()` starts the `.exe` or Node.js script that an npm, pnpm or yarn shim wraps instead, for every brain, the planner, the QA elf, auth checks and `elves hands`; for any other batch file it refuses arguments that `cmd.exe` would change.
- **UTF-8 child streams & legacy encodings:** Every child brain subprocess specifies `encoding="utf-8", errors="replace"` so Windows `cp1252` locales do not choke on Unicode glyphs. `elves watch` and `elves run` summary boxes automatically fall back to ASCII glyphs (`+`, `*`, `x`, `-`) when stdout cannot encode Unicode box characters. A classic Windows console window (conhost: what PowerShell and cmd open on Windows 10, drawn in Consolas or Lucida Console with no font fallback) has no `✓` or `✗`, so there `elves watch` and `elves demo` mark status with `√ • ○ ×` and `elves run` spins an ASCII spinner (`elves/term.py` `classic_windows_console`). Lucida Console, which `powershell` started from Win+R uses on Windows 10, also lacks heavy and rounded box pieces (`┏━┓`, `╭╮`), so there the CLI's tables and panels (`elves doctor`, the demo summary) are drawn with square ones (`┌─┐`, `elves/term.py` `FontSafeConsole`). Windows Terminal, VS Code and ConEmu keep the Unicode marks and Rich's usual boxes.
- **File permissions and signals (`elves/config.py`, `elves/hands.py`, `elves/orchestrator.py`):** `update_env_disk_id()`, `hands.py`, and `codex.py` skip POSIX `chmod` bit assertions on `nt`; `orchestrator.py` and `hands.py` wrap `signal.signal(SIGTERM/SIGHUP)` calls in `(ValueError, OSError, AttributeError)` guards.
- **Cross-platform keep-awake (`elves/keep_awake.py`):** `elves run` and `elves hands` inhibit idle sleep by default (pass `--no-keep-awake` to opt out) using `systemd-inhibit --what=idle` on Linux, `caffeinate -i -w <pid>` on macOS, and `SetThreadExecutionState` (`ES_CONTINUOUS | ES_SYSTEM_REQUIRED`) on Windows, always releasing cleanly on exit or `Ctrl+C` and falling back with a warning if unavailable. Tested offline across Linux, macOS, and Windows simulations; not yet verified live on physical macOS/Windows hardware.
- **Safe git checkouts & `elves pull` (`elves/pull.py`, `.gitattributes`):**
  - `.gitattributes` forces LF line endings across platforms (`* text=auto eol=lf`, `*.sh eol=lf`).
  - `elves/pull.py` rejects case collisions and trailing-dot filenames (`FOO` vs `foo`, `file.` on NTFS/APFS/HFS+), strips backslash paths, creates symlinks as plain text files, and uses `_force_remove` (`stat.S_IWRITE`) so Windows deletes read-only git pack files cleanly during rollback.
- **POSIX-only test guards:** Tests exercising POSIX permission modes (`0o600`/`0o700`) or host symlinks use `@pytest.mark.skipif(os.name == "nt", ...)`, while cross-platform tests pass cleanly.

## Windows quickstart (PowerShell)

No Archil key yet? Replay the recorded live Run #10 with no clone, no key, no sandbox and no LLM call (it needs [uv](https://docs.astral.sh/uv/) and git):

```powershell
uvx --from git+https://github.com/ph56jk/elves elves demo
```

To run Elves for real: `demo.sh` is a Bash script; on Windows without Git Bash or WSL, run the underlying CLI commands directly in PowerShell, one per line (`&&` is a parse error in Windows PowerShell 5.1):

```powershell
git clone https://github.com/ph56jk/elves
cd elves
uv sync
Copy-Item .env.example .env
# Edit .env and set ARCHIL_API_KEY=key-...
uv run elves doctor --offline
uv run elves init
uv run elves run --task-file examples/secret-santa.md --mock --elves 3
```

Then in a second PowerShell window:

```powershell
uv run elves watch JOB_ID --until-done
```

## Known platform caveats

- **`demo.sh` requires `bash`** (Git Bash, WSL, macOS, or Linux); use the direct `uv run elves ...` CLI commands on native PowerShell/CMD.
- **`elves hands` stdin/Ctrl+C forwarding** targets POSIX TTYs; interactive Ctrl+C passthrough to Claude Code has been exercised on Linux only.
- **`scripts/verify_quickstart.sh`** is a POSIX Bash script for Linux; CI (`.github/workflows/ci.yml`) does not run it, only `ruff` and `pytest`.
