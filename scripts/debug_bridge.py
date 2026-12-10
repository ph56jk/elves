#!/usr/bin/env python3
"""Debug helper: start a sandbox, exercise BridgeCore live, and test the MCP stdio handshake. Always cleans up."""
import json, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elves.archil_client import create_client, create_elf_sandbox, open_workshop_disk  # noqa: E402
from elves.bridge import BridgeCore  # noqa: E402
from elves.config import load_settings  # noqa: E402

settings = load_settings(ROOT / ".env")
client = create_client(settings)
disk = open_workshop_disk(settings)
job = time.strftime("%Y%m%d-%H%M") + "-debug"
sb = create_elf_sandbox(client, disk, name=f"elves-debug-{int(time.time())}", job_id=job, agent="elf-smoke", max_ttl_seconds=600)
try:
    sb.exec("mkdir -p /work")
    core = BridgeCore(sb, disk, job, "elf-smoke", "/work")
    for label, fn in [
        ("bash", lambda: core.bash("echo hi && node --version")),
        ("write", lambda: core.write_file("hello.js", "console.log('elf ready')\n")),
        ("read", lambda: core.read_file("hello.js")),
        ("edit", lambda: core.edit_file("hello.js", "elf ready", "elf ready!")),
        ("bash node", lambda: core.bash("node hello.js")),
        ("list", lambda: core.list_files(".")),
        ("grep", lambda: core.grep("elf")),
        ("chat_say", lambda: core.chat_say("hello @elf-2")),
        ("chat_read", lambda: core.chat_read()),
        ("board", lambda: core.board_update("working", "x")),
    ]:
        t = time.monotonic()
        out = fn()
        print(f"--- {label} ({int((time.monotonic()-t)*1000)}ms): {out[:200]!r}", flush=True)

    # MCP handshake over stdio exactly as Claude Code would start the bridge
    cmd = [str(ROOT / ".venv/bin/elves"), "bridge", "--job", job, "--agent", "elf-smoke", "--sandbox", sb.id,
           "--cwd", "/work", "--env-file", str(ROOT / ".env")]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    def send(obj): p.stdin.write(json.dumps(obj) + "\n"); p.stdin.flush()
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
    t = time.monotonic()
    line = p.stdout.readline()
    print("init reply after", round(time.monotonic() - t, 2), "s:", line[:300], flush=True)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    print("tools/list:", p.stdout.readline()[:200], flush=True)
    p.terminate()
    try:
        err = p.stderr.read()[:1500]
    except Exception:
        err = ""
    print("bridge stderr:", err, flush=True)
finally:
    try:
        sb.stop()
    except Exception:
        pass
    try:
        sb.delete()
        print("sandbox deleted", flush=True)
    except Exception as exc:
        print("cleanup problem", exc, flush=True)
