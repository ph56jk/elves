#!/usr/bin/env python3
"""Debug helper: show what Claude Code sees from the bridge (system init event). Always cleans up."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elves.archil_client import create_client, create_elf_sandbox, open_workshop_disk  # noqa: E402
from elves.config import load_settings  # noqa: E402
from smoke_bridge import write_mcp_config, clean_env  # noqa: E402

settings = load_settings(ROOT / ".env")
client = create_client(settings)
disk = open_workshop_disk(settings)
job = time.strftime("%Y%m%d-%H%M") + "-dbg2"
sb = create_elf_sandbox(client, disk, name=f"elves-dbg-{int(time.time())}", job_id=job, agent="elf-smoke", max_ttl_seconds=600)
work = Path(tempfile.mkdtemp(prefix="elves-brain-"))
try:
    sb.exec("mkdir -p /work")
    cfg = write_mcp_config(work, job, sb.id)
    extra = sys.argv[1:]
    cmd = ["claude", "-p", "List the exact names of every tool you can call, then call bash with command 'echo hi'.",
           "--tools", "", "--mcp-config", str(cfg), "--strict-mcp-config", "--allowedTools", "mcp__elves__*",
           "--model", "sonnet", "--output-format", "stream-json", "--verbose"] + extra
    done = subprocess.run(cmd, cwd=work, env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=200)
    print("exit", done.returncode, "stderr:", done.stderr[:500])
    for line in done.stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "system":
            print("SYSTEM:", json.dumps({k: e.get(k) for k in ("subtype", "mcp_servers", "tools", "model")})[:900])
        elif e.get("type") == "result":
            print("RESULT:", str(e.get("result"))[:500], "is_error=", e.get("is_error"))
        elif e.get("type") == "assistant":
            for b in e["message"]["content"]:
                if b.get("type") == "tool_use":
                    print("TOOL_USE:", b.get("name"), json.dumps(b.get("input"))[:100])
finally:
    try:
        sb.stop()
    except Exception:
        pass
    try:
        sb.delete(); print("sandbox deleted")
    except Exception as exc:
        print("cleanup problem", exc)
