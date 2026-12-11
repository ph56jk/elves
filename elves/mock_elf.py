"""Mock elves: deterministic stand-ins for the Claude brains.

A mock elf is a Python process that uses the real bridge tools (``BridgeCore``) to write real code, run real tests,
chat, commit and push inside its own sandbox - without calling Claude. It lets the whole pipeline be tested and
demoed on real Archil infrastructure for free.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .models import IntegrationConfig, TaskSpec, WorkshopPlan

CONTRACT = """# Contract

Every elf must follow this contract. Files are owned by exactly one elf; do not edit files you do not own.

## HTTP API (Node, built-in `node:http`, no dependencies)

- `GET  /api/health` -> `200 {"status":"ok"}`
- `GET  /api/items`  -> `200 {"items":[{"id":1,"text":"..."}]}`
- `POST /api/items`  with JSON `{"text":"..."}` -> `201 {"item":{"id":1,"text":"..."}}`; empty text -> `400 {"error":"..."}`
- `GET  /` and any other `GET` path are served from the `public/` directory (`public/index.html` is the home page).

## Frontend

- `public/index.html` loads `/app.js` and contains a form with `id="item-form"` and a list with `id="item-list"`.
- `public/app.js` talks to `/api/items` with `fetch`.

## Commands

- `npm install` (no dependencies), `npm test` (`node --test tests/*.test.js`), `npm start` (port 3000).
"""

PACKAGE_JSON = """{
  "name": "tiny-node-app",
  "version": "1.0.0",
  "private": true,
  "description": "A tiny festive Node app built by a team of elves.",
  "scripts": {
    "start": "node server.js",
    "test": "node --test tests/*.test.js"
  }
}
"""

SERVER_JS = """'use strict';
const { createServer } = require('./src/api');

const port = Number(process.env.PORT) || 3000;
createServer().listen(port, '0.0.0.0', () => {
  console.log(`tiny-node-app listening on ${port}`);
});
"""

API_JS = """'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const PUBLIC_DIR = path.join(__dirname, '..', 'public');
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
};

function sendJson(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(data),
  });
  res.end(data);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let raw = '';
    req.on('data', (chunk) => {
      raw += chunk;
      if (raw.length > 1e6) {
        reject(new Error('body too large'));
        req.destroy();
      }
    });
    req.on('end', () => resolve(raw));
    req.on('error', reject);
  });
}

function serveStatic(req, res) {
  const url = new URL(req.url, 'http://localhost');
  const rel = url.pathname === '/' ? 'index.html' : decodeURIComponent(url.pathname).replace(/^\\/+/, '');
  const file = path.resolve(PUBLIC_DIR, rel);
  if (!file.startsWith(PUBLIC_DIR + path.sep)) {
    res.writeHead(403, { 'Content-Type': 'text/plain' });
    return res.end('forbidden');
  }
  fs.readFile(file, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'text/plain' });
      return res.end('not found');
    }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
}

function createServer() {
  const items = [];
  let nextId = 1;
  return http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url, 'http://localhost');
      if (url.pathname === '/api/health' && req.method === 'GET') {
        return sendJson(res, 200, { status: 'ok' });
      }
      if (url.pathname === '/api/items' && req.method === 'GET') {
        return sendJson(res, 200, { items });
      }
      if (url.pathname === '/api/items' && req.method === 'POST') {
        let body;
        try {
          body = JSON.parse((await readBody(req)) || '{}');
        } catch {
          return sendJson(res, 400, { error: 'invalid JSON' });
        }
        const text = typeof body.text === 'string' ? body.text.trim() : '';
        if (!text) return sendJson(res, 400, { error: 'text is required' });
        const item = { id: nextId++, text };
        items.push(item);
        return sendJson(res, 201, { item });
      }
      if (url.pathname.startsWith('/api/')) return sendJson(res, 404, { error: 'unknown endpoint' });
      if (req.method === 'GET') return serveStatic(req, res);
      res.writeHead(405);
      res.end();
    } catch (err) {
      sendJson(res, 500, { error: String((err && err.message) || err) });
    }
  });
}

module.exports = { createServer };
"""

API_TEST_JS = """'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { createServer } = require('../src/api');

function listen() {
  return new Promise((resolve) => {
    const server = createServer();
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

test('health, create and list items', async () => {
  const server = await listen();
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    let res = await fetch(`${base}/api/health`);
    assert.strictEqual(res.status, 200);
    assert.deepStrictEqual(await res.json(), { status: 'ok' });

    res = await fetch(`${base}/api/items`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ text: 'wrap presents' }),
    });
    assert.strictEqual(res.status, 201);

    res = await fetch(`${base}/api/items`);
    const data = await res.json();
    assert.strictEqual(data.items.length, 1);
    assert.strictEqual(data.items[0].text, 'wrap presents');

    res = await fetch(`${base}/api/items`, { method: 'POST', body: '{}' });
    assert.strictEqual(res.status, 400);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});
"""

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Santa's Wish List</title>
  <style>
    :root { color-scheme: dark; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; font-family: system-ui, sans-serif;
           background: radial-gradient(circle at top, #1c3b2a, #0c1a12); color: #f6f1e7; }
    main { width: min(34rem, 92vw); padding: 2rem; border-radius: 1.25rem; background: #12251a;
           box-shadow: 0 1rem 3rem #0008; border: 2px solid #c0392b; }
    h1 { margin-top: 0; }
    form { display: flex; gap: .5rem; }
    input { flex: 1; padding: .7rem 1rem; border-radius: .6rem; border: 0; font-size: 1rem; }
    button { padding: .7rem 1.2rem; border-radius: .6rem; border: 0; background: #c0392b; color: #fff;
             font-size: 1rem; cursor: pointer; }
    ul { list-style: none; padding: 0; }
    li { padding: .6rem .8rem; margin: .4rem 0; background: #1d3a29; border-radius: .6rem; }
  </style>
</head>
<body>
  <main>
    <h1>Santa's Wish List</h1>
    <form id="item-form">
      <input id="item-text" name="text" placeholder="Add a wish" autocomplete="off" required>
      <button type="submit">Add</button>
    </form>
    <ul id="item-list"></ul>
  </main>
  <script src="/app.js"></script>
</body>
</html>
"""

APP_JS = """'use strict';
const form = document.getElementById('item-form');
const input = document.getElementById('item-text');
const list = document.getElementById('item-list');

async function load() {
  const res = await fetch('/api/items');
  const data = await res.json();
  list.innerHTML = '';
  for (const item of data.items) {
    const li = document.createElement('li');
    li.textContent = item.text;
    list.appendChild(li);
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  await fetch('/api/items', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  input.value = '';
  await load();
});

load();
"""

UI_TEST_JS = """'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const pub = path.join(__dirname, '..', 'public');
const apiPath = path.join(__dirname, '..', 'src', 'api.js');

test('index.html wires up app.js and the form', () => {
  const html = fs.readFileSync(path.join(pub, 'index.html'), 'utf8');
  assert.match(html, /<script[^>]+src="\\/app\\.js"/);
  assert.match(html, /id="item-form"/);
  assert.match(html, /id="item-list"/);
});

test('app.js follows the API contract', () => {
  const js = fs.readFileSync(path.join(pub, 'app.js'), 'utf8');
  assert.match(js, /\\/api\\/items/);
  assert.match(js, /POST/);
});

// Runs once the API from the other elf has been merged.
test('the real server serves the UI', { skip: !fs.existsSync(apiPath) }, async () => {
  const { createServer } = require(apiPath);
  const server = createServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    const home = await fetch(`${base}/`);
    assert.strictEqual(home.status, 200);
    assert.match(await home.text(), /item-form/);
    const js = await fetch(`${base}/app.js`);
    assert.strictEqual(js.status, 200);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});
"""


def _extra_module(n: int) -> dict[str, str]:
    return {
        f"src/extra_{n}.js": f"'use strict';\nfunction describe() {{\n  return 'extra module {n}';\n}}\nmodule.exports = {{ describe }};\n",
        f"tests/extra_{n}.test.js": (
            "'use strict';\nconst test = require('node:test');\nconst assert = require('node:assert');\n"
            f"const {{ describe }} = require('../src/extra_{n}');\n\n"
            f"test('extra module {n}', () => {{\n  assert.strictEqual(describe(), 'extra module {n}');\n}});\n"
        ),
    }


MOCK_FILES: dict[str, dict[str, str]] = {
    "api": {
        "package.json": PACKAGE_JSON,
        "server.js": SERVER_JS,
        "src/api.js": API_JS,
        "tests/api.test.js": API_TEST_JS,
    },
    "ui": {
        "public/index.html": INDEX_HTML,
        "public/app.js": APP_JS,
        "tests/ui.test.js": UI_TEST_JS,
    },
}


def build_mock_plan(task: str, elves_count: int = 2) -> WorkshopPlan:
    """A fixed plan for a tiny dependency-free Node app. Every elf owns a disjoint set of files."""
    elves_count = max(1, elves_count)
    tasks = [
        TaskSpec(
            id="api",
            agent="elf-1",
            title="HTTP API and server",
            instructions="Implement the JSON API and static file serving from the contract, with node:test tests.",
            owns=["package.json", "server.js", "src/api.js", "tests/api.test.js"],
            provides="the /api/items routes from CONTRACT.md, served by server.js" if elves_count >= 2 else "",
        )
    ]
    if elves_count >= 2:
        tasks.append(
            TaskSpec(
                id="ui",
                agent="elf-2",
                title="Festive single-page UI",
                instructions="Build public/index.html and public/app.js against the contract, with node:test tests.",
                owns=["public/index.html", "public/app.js", "tests/ui.test.js"],
            )
        )
    for n in range(3, elves_count + 1):
        tasks.append(
            TaskSpec(
                id=f"extra-{n}",
                agent=f"elf-{n}",
                title=f"Extra module {n}",
                instructions=f"Add a small independent module src/extra_{n}.js with a test.",
                owns=[f"src/extra_{n}.js", f"tests/extra_{n}.test.js"],
            )
        )
    return WorkshopPlan(
        summary=f"Tiny Node app for: {task}",
        contract=CONTRACT,
        tasks=tasks,
        integration=IntegrationConfig(
            install="npm install", test="npm test", start="npm start", port=3000
        ),
    )


def files_for_task(task_id: str) -> dict[str, str]:
    if task_id in MOCK_FILES:
        return MOCK_FILES[task_id]
    if task_id.startswith("extra-"):
        return _extra_module(int(task_id.split("-", 1)[1]))
    raise KeyError(f"unknown mock task {task_id!r}")


def own_test_command(task_id: str) -> str:
    if task_id == "api":
        return "node --test tests/api.test.js"
    if task_id == "ui":
        return "node --test tests/ui.test.js"
    n = task_id.split("-", 1)[1]
    return f"node --test tests/extra_{n}.test.js"


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def push_command(task_id: str, agent: str) -> str:
    """Commit the work (only if something is staged) and push it.

    Safe to retry: after a failed push the work is already committed, and a plain ``git commit`` would then exit 1
    with "nothing to commit" and never reach the push again.
    """
    return (
        f"git add -A && (git diff --cached --quiet || git commit -q -m 'feat({task_id}): {agent} work') "
        f"&& git push -q origin {agent}"
    )


class MockElf:
    """Drives one agent's tools; prints Claude-style stream-json lines so the brain runner can capture them."""

    def __init__(self, core, agent: str, task_id: str, peers: list[str]) -> None:
        self.core = core
        self.agent = agent
        self.task_id = task_id
        self.peers = peers
        self.calls = 0

    def call(self, tool: str, **kwargs) -> str:
        self.calls += 1
        _emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": f"mcp__elves__{tool}", "input": kwargs}]},
            }
        )
        out = getattr(self.core, tool)(**kwargs)
        _emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": out[:300]}]}})
        return out

    def check(self, label: str, output: str) -> None:
        if output.startswith("ERROR") or "exit_code: 0" not in output and output.startswith("exit_code"):
            raise RuntimeError(f"{label} failed: {output[:400]}")

    def run(self) -> None:
        peer = self.peers[0] if self.peers else "santa"
        mention = f"@{peer}" if self.peers else "@santa"
        self.call("board_update", status="working", summary=f"starting task {self.task_id}")
        self.call("chat_say", message=f"{self.agent}: starting '{self.task_id}'. {mention} I follow CONTRACT.md.")
        contract = self.call("read_file", path="CONTRACT.md")
        self.check("read CONTRACT.md", contract)
        for rel, content in files_for_task(self.task_id).items():
            self.check(f"write {rel}", self.call("write_file", path=rel, content=content))
        tested = self.call("bash", command=own_test_command(self.task_id), timeout_seconds=120)
        self.check("own tests", tested)
        acked_operator = False
        chat_out = self.call("chat_read", since_ms=0)
        if "[from the human operator]" in chat_out:
            self.call(
                "chat_say",
                message=f"@you {self.agent} acknowledged operator message on '{self.task_id}'; keeping owned files clean.",
            )
            acked_operator = True
        self.call(
            "chat_say",
            message=f"{self.agent}: '{self.task_id}' done, own tests pass. {mention} @santa ready to merge.",
        )
        push = push_command(self.task_id, self.agent)
        last = ""
        for attempt in range(3):
            last = self.call("bash", command=push, timeout_seconds=120)
            if "exit_code: 0" in last:
                break
            time.sleep(2 * (attempt + 1))
        self.check("git push", last)
        if not acked_operator:
            late_chat = self.call("chat_read", since_ms=0)
            if "[from the human operator]" in late_chat:
                self.call(
                    "chat_say",
                    message=f"@you {self.agent} acknowledged operator message on '{self.task_id}'; keeping owned files clean.",
                )
        self.call("board_update", status="done", summary=f"{self.task_id} committed and pushed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="elves.mock_elf")
    parser.add_argument("--job", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--sandbox", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--cwd", default="/work")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--peers", default="", help="comma separated peer agent names")
    args = parser.parse_args(argv)

    from .archil_client import create_client, open_workshop_disk
    from .bridge import BridgeCore
    from .config import load_settings

    settings = load_settings(Path(args.env_file) if args.env_file else None)
    client = create_client(settings)
    disk = open_workshop_disk(settings)
    sandbox = client.sandboxes.get(args.sandbox)
    core = BridgeCore(sandbox, disk, job_id=args.job, agent=args.agent, cwd=args.cwd)
    peers = [p for p in args.peers.split(",") if p]
    try:
        MockElf(core, args.agent, args.task_id, peers).run()
    except Exception as exc:
        _emit({"type": "result", "is_error": True, "result": f"{type(exc).__name__}: {exc}"})
        print(f"mock elf failed: {exc}", file=sys.stderr)
        return 1
    _emit({"type": "result", "is_error": False, "result": f"{args.agent} finished {args.task_id}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
