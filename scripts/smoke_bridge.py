#!/usr/bin/env python3
"""Live smoke test for the Elves MCP bridge (phase 1, steps 5a-5f).

Needs a populated .env (ARCHIL_API_KEY) and a logged-in `claude` binary. It creates ONE sandbox and always
deletes it in a finally block. It never prints .env, keys or tokens. Results are written to out/smoke_results.json.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from elves.archil_client import create_client, create_elf_sandbox, create_workshop_disk, open_workshop_disk  # noqa: E402
from elves.config import load_settings, update_env_disk_id  # noqa: E402

RESULTS: dict = {}
AGENT = "elf-smoke"
PROMPT_C = "Create hello.js that prints 'elf ready', run it with node, then call chat_say with the output"
PROMPT_D = "Call chat_say with the message 'bare test'"


def step(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.setdefault("steps", {})[name] = {"ok": ok, "detail": detail}
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


def clean_env() -> dict:
    env = dict(os.environ)
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(var, None)
    return env


def write_mcp_config(directory: Path, job_id: str, sandbox_id: str) -> Path:
    elves_bin = ROOT / ".venv" / "bin" / "elves"
    config = {
        "mcpServers": {
            "elves": {
                "command": str(elves_bin),
                "args": [
                    "bridge", "--job", job_id, "--agent", AGENT, "--sandbox", sandbox_id,
                    "--cwd", "/work", "--env-file", str(ROOT / ".env"),
                ],
            }
        }
    }
    path = directory / "mcp-config.json"
    path.write_text(json.dumps(config))
    return path


def run_brain(prompt: str, mcp_config: Path, cwd: Path, extra: list[str] | None = None, timeout: int = 300) -> dict:
    cmd = [
        "claude", "-p", prompt, "--tools", "", "--mcp-config", str(mcp_config), "--strict-mcp-config",
        "--allowedTools", "mcp__elves__*", "--model", "sonnet", "--output-format", "stream-json", "--verbose",
    ] + (extra or [])
    start = time.monotonic()
    try:
        done = subprocess.run(
            cmd, cwd=cwd, env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
        code, out, err = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as exc:
        code, out, err = -9, (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or ""), "timeout"
    tools: list[str] = []
    final = ""
    is_error = None
    for line in out.splitlines():
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if evt.get("type") == "assistant":
            for block in evt.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    tools.append(block.get("name", "?"))
        if evt.get("type") == "result":
            final = str(evt.get("result", ""))[:400]
            is_error = evt.get("is_error")
    return {
        "exit_code": code, "seconds": round(time.monotonic() - start, 1), "tools_called": tools,
        "is_error": is_error, "final": final, "stderr": err[:300],
        "raw_head": out[:600] if is_error or code != 0 else "",
    }


def sx(sandbox, command: str, tries: int = 3):
    """sandbox.exec with a retry for transient connection drops."""
    for attempt in range(tries):
        try:
            return sandbox.exec(command)
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(2)


def audit_entries(disk, job_id: str) -> list[dict]:
    try:
        raw = disk.get_object(f"jobs/{job_id}/logs/{AGENT}.jsonl").decode()
    except Exception:
        return []
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def chat_messages(disk, job_id: str) -> list[str]:
    out = []
    listing = disk.list_objects(f"jobs/{job_id}/chat/", recursive=True)
    for obj in listing.objects:
        out.append(json.loads(disk.get_object(obj.key).decode()).get("message", ""))
    return out


def http_get(url: str, tries: int = 5) -> tuple[int | None, str]:
    last = ""
    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return resp.status, resp.read(4000).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(2)
    return None, last


def main() -> int:
    env_file = ROOT / ".env"
    settings = load_settings(env_file)
    client = create_client(settings)
    job_id = time.strftime("%Y%m%d-%H%M") + "-smoke"
    sandbox = None
    proc = None
    workdir = Path(tempfile.mkdtemp(prefix="elves-brain-"))
    try:
        # 5a: init
        if settings.elves_disk_id:
            disk = open_workshop_disk(settings)
            step("5a init", True, f"disk {disk.id} already configured")
        else:
            disk_id, disk = create_workshop_disk(settings)
            update_env_disk_id(env_file, disk_id)
            step("5a init", True, f"created disk {disk_id}; only the ELVES_DISK_ID line of .env was changed")
        RESULTS["disk_id"] = disk.id

        # 5b: sandbox
        t0 = time.monotonic()
        sandbox = create_elf_sandbox(
            client, disk, name=f"elves-smoke-{int(time.time())}", job_id=job_id, agent=AGENT, max_ttl_seconds=900
        )
        startup = round(time.monotonic() - t0, 2)
        sandbox.exec("mkdir -p /work")
        mount_ok = sandbox.exec("test -d /workshop && echo yes").stdout.strip() == "yes"
        step("5b sandbox", mount_ok, f"id={sandbox.id} startup={startup}s /workshop mounted={mount_ok}")
        RESULTS["sandbox_startup_s"] = startup
        RESULTS["sandbox_labels"] = dict(sandbox.labels or {})

        # 5c: real brain
        cfg = write_mcp_config(workdir, job_id, sandbox.id)
        brain = run_brain(PROMPT_C, cfg, workdir)
        RESULTS["brain_5c"] = brain
        if not brain["tools_called"]:  # MCP server may not have been connected yet on a cold start: retry once
            RESULTS["brain_5c_first_attempt"] = brain
            brain = run_brain(PROMPT_C, cfg, workdir)
            RESULTS["brain_5c"] = brain
        in_sandbox = sx(sandbox, "cat /work/hello.js").stdout
        node_out = sx(sandbox, "node /work/hello.js")
        laptop_clean = not (workdir / "hello.js").exists() and not Path("hello.js").exists()
        chats = chat_messages(disk, job_id)
        entries = audit_entries(disk, job_id)
        RESULTS["hello_js_in_sandbox"] = "elf ready" in in_sandbox
        RESULTS["node_stdout"] = node_out.stdout.strip()
        RESULTS["hello_js_on_laptop"] = not laptop_clean
        RESULTS["chat_messages"] = chats
        RESULTS["tool_latency_ms"] = [(e["tool"], e["duration_ms"], e["ok"]) for e in entries]
        ok_c = (
            brain["exit_code"] == 0 and "elf ready" in in_sandbox and node_out.stdout.strip() == "elf ready"
            and laptop_clean and any("elf ready" in c for c in chats)
        )
        step("5c brain", ok_c, f"tools={brain['tools_called']} exit={brain['exit_code']} {brain['seconds']}s")

        # 5d: --bare
        before = len(chat_messages(disk, job_id))
        bare = run_brain(PROMPT_D, cfg, workdir, extra=["--bare"], timeout=180)
        RESULTS["brain_5d_bare"] = bare
        bare_ok = bare["exit_code"] == 0 and not bare["is_error"] and len(chat_messages(disk, job_id)) > before
        RESULTS["bare_keeps_login"] = bare_ok
        step("5d --bare", bare_ok, f"exit={bare['exit_code']} is_error={bare['is_error']} final={bare['final'][:120]!r}")

        # 5e: expose_port
        proc = sandbox.run("python3 -m http.server 3000", cwd="/work")
        time.sleep(3)
        listening = sandbox.exec("python3 -c \"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:3000').status)\"")
        host = sandbox.expose_port(3000)
        url = host if host.startswith("http") else f"https://{host}"
        status, body = http_get(url)
        RESULTS["expose_port"] = {
            "raw_return": host, "inside_status": listening.stdout.strip(), "laptop_status": status,
            "has_hello_js": "hello.js" in body, "note": body[:80] if status is None else "",
        }
        step("5e expose_port", status == 200 and "hello.js" in body, f"host={host} status={status}")
    except Exception as exc:
        step("error", False, f"{type(exc).__name__}: {exc}")
        RESULTS["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        # 5f: always clean up
        cleaned = False
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        if sandbox is not None:
            try:
                try:
                    sandbox.stop()
                except Exception:
                    pass
                sandbox.delete()
                cleaned = True
            except Exception as exc:
                print(f"cleanup problem: {type(exc).__name__}: {exc}", flush=True)
        step("5f cleanup", sandbox is None or cleaned, f"sandbox deleted={cleaned}")
        shutil.rmtree(workdir, ignore_errors=True)
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        (out / "smoke_results.json").write_text(json.dumps(RESULTS, indent=2, default=str))
    return 0 if all(s["ok"] for s in RESULTS.get("steps", {}).values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
