# \# Secret Santa web app<br><br>Build a small Secret Santa organizer that a group can open in a browser, fill in together, and use for a live draw.<br><br>\#\# Stack<br><br>- Node.js 22 or newer, plain JavaScript, and only built-in modules (\`node:http\`, \`node:fs\`, \`node:path\`, \`node:crypto\`).<br>- No runtime dependencies; \`npm install\` may install nothing.<br>- \`package.json\` must provide \`npm start\` (runs \`server.js\`) and \`npm test\` (runs \`node --test\`).<br>- Data may live in memory; no database is needed.<br><br>\#\# Behaviour<br><br>- \`GET /\` serves a festive, responsive single-page UI from static files.<br>- The UI lets the user add and remove participant names before the draw. Require at least 3 and at most 20 non-empty, trimmed names; duplicates are not allowed, ignoring case. A name that is empty after trimming makes the whole list invalid.<br>- \`POST /api/draw\` accepts JSON like \`{ "names": \["Ada", "Grace", "Linus"\] }\`. Use \`node:crypto\` randomness for the draw and return HTTP 200 with \`{ "pairs": \[{ "giver": "Ada", "recipient": "Grace" }\] }\`, using the trimmed names.<br>- Every participant must give exactly once and receive exactly once, and nobody may draw themselves. Return HTTP 400 with a JSON error \`{ "error": "..." }\` for malformed JSON or invalid names.<br>- After a successful draw, the UI shows the givers. Clicking a giver reveals their recipient; a reset button starts over.<br>- \`GET /api/health\` returns HTTP 200 with \`{ "status": "ok" }\`; unknown API routes return HTTP 404 with the same JSON error shape.<br><br>\#\# Tests required<br><br>Write \`node:test\` integration/unit tests that cover name validation, malformed JSON, the health endpoint, the static UI being served, and the draw invariants (no self-draws and every name appears exactly once as giver and once as recipient) over repeated draws.<br><br>\#\# Acceptance checks<br><br>The QA elf and \`elves bench\` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.<br><br>Each line is a request and what must come back, like a \`curl\` call: \`METHOD /path \[JSON body\] -\> STATUS \[assertions\]\`. \`.a.b\[0\]\` reads the JSON response as \`jq\` would and must exist (not null); \`==\`, \`!=\`, \`\>=\`, \`\<=\`, \`\>\`, \`\<\`, \`contains\` and \`matches\` (a regular expression) compare it with a JSON value; \`| length\` counts items; \`json\` and \`html\` check the \`Content-Type\`; \`header \<name\>\` and \`body\` read the raw response; \`.x as $x\` saves a value that later lines use as \`$x\`; \`$RUN\` is a fresh token for each run.<br><br>\`\`\`acceptance<br>GET  /api/health -\> 200 json .status == "ok"<br>GET  / -\> 200 html<br>POST /api/draw {"names": \["Ada", "Grace", "Linus"\]} -\> 200 json .pairs | length == 3 .pairs\[0\].giver != .pairs\[0\].recipient .pairs\[1\].giver != .pairs\[1\].recipient .pairs\[2\].giver != .pairs\[2\].recipient<br>POST /api/draw {"names": \[" Ada ", "Grace", "Linus", "Margaret"\]} -\> 200 json .pairs | length == 4 body contains "\\"Ada\\"" body contains "\\"Margaret\\""<br>POST /api/draw {"names": \["Ada", "Grace"\]} -\> 400 json .error<br>POST /api/draw {"names": \["Ada", "ada", "Linus"\]} -\> 400 json .error<br>POST /api/draw {"names": \["Ada", "   ", "Linus", "Grace"\]} -\> 400 json .error<br>POST /api/draw {"names": \["N1", "N2", "N3", "N4", "N5", "N6", "N7", "N8", "N9", "N10", "N11", "N12", "N13", "N14", "N15", "N16", "N17", "N18", "N19", "N20", "N21"\]} -\> 400 json .error<br>POST /api/draw {"names": "Ada, Grace, Linus"} -\> 400 json .error<br>POST /api/draw {"names": -\> 400 json .error<br>GET  /api/nope -\> 404 json .error<br>\`\`\`<br><br>Must run with npm install \&\& npm start on port 3000.

Job 20261210-1611Z-secret-santa-web-app-build-a-s · mode claude · 2026-12-10T16:11:02+00:00

> **Contained mode: codex.** These brain kinds ran in contained mode rather than strict MCP-only isolation. Contained brains (such as codex) run without shell in a read-only sandbox and empty working directory (apply_patch remains visible to the model but blocked locally), unlike claude (isolated, MCP-only). Post-run check: empty working directory remained empty (0 files written on the laptop across 1 run(s)).

## Stats

| Metric | Value |
| --- | --- |
| Status | done |
| Elves | 3 |
| Sandboxes | 4 |
| Time | 301s |
| Plan | 33s |
| Planning | 33s; 1 attempt: 27s, 3,271 output tokens, 2 turns |
| Tests | PASS (30 passed · 0 failed · 0 skipped) |
| Merge conflicts | 0 |
| Repair rounds | 0 (integration 0/2 · QA 0/1) |
| Archil cost (estimate) | \~$0.054 estimate · 4 sandboxes · 17.0 sandbox-min · keep-alive adds up to \~$0.006 |
| App URL | https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app |

Estimate: sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour). Storage and network are not included; this is not a bill.

## Step timings

init 11s · plan 33s · spawn 9s · work 188s · integrate 9s · showtime 32s · report 9s · total 301s

## Multi-model team

| Brain | Isolation | Elves | Tool calls | Time | Commits | Result |
| --- | --- | --- | --- | --- | --- | --- |
| claude | isolated | elf-1, elf-2 | 31 | 209s | 2 | passed |
| codex | contained | elf-3 | 17 | 183s | 1 | passed |

## Board

| Agent | Status | Summary | Owns |
| --- | --- | --- | --- |
| elf-1 \[claude\] | done | draw committed and pushed | package.json, lib/draw.js, tests/draw.test.js |
| elf-2 \[claude\] | done | server committed and pushed | server.js, tests/server.test.js |
| elf-3 \[codex\] | done | ui committed and pushed | public/index.html, public/style.css, public/app.js, tests/ui.test.js |
| santa | done | app live at https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app |  |

## Archil sandboxes

| Agent | Sandbox ID | State | Spec |
| --- | --- | --- | --- |
| santa | 01a260b8-f2e (done) | done | 2 vCPU / 4096 MiB |
| elf-1 \[claude\] | 01a260b9-a89 (done) | done | 2 vCPU / 4096 MiB |
| elf-2 \[claude\] | 01a260b9-a89 (done) | done | 2 vCPU / 4096 MiB |
| elf-3 \[codex\] | 01a260b9-a89 (done) | done | 2 vCPU / 4096 MiB |

## Ownership guard

| Agent | Branch | Touched | Result |
| --- | --- | --- | --- |
| elf-1 \[claude\] | elf-1/draw | lib/draw.js, package.json, tests/draw.test.js | touched 3 file(s), all owned |
| elf-2 \[claude\] | elf-2/server | server.js, tests/server.test.js | touched 2 file(s), all owned |
| elf-3 \[codex\] | elf-3/ui | public/app.js, public/index.html, public/style.css, tests/ui.test.js | touched 4 file(s), all owned |

## Git merge graph

```
*   0390a33 (HEAD -> main) Merge elf-3/ui (ui)
|\  
| * 48190ea (origin/elf-3/ui) Build festive Secret Santa UI and static serving tests
* | 3c39ffa Merge elf-2/server (server)
|\| 
| * e9f6be8 (origin/elf-2/server) Add HTTP server, API routes and integration tests
* | 63ae8d9 Merge elf-1/draw (draw)
|\| 
| * 1f4fcf8 (origin/elf-1/draw) Add draw module, package.json and draw tests
|/  
* 54a13ca (origin/main) chore: add CONTRACT.md
* edd133c chore: initial commit
```

## Chat timeline

| Time | Agent | Message |
| --- | --- | --- |
| 23:11:44 | santa | Plan ready: @elf-1 takes 'Draw module and package'; @elf-2 takes 'HTTP server and API'; @elf-3 takes 'Festive static UI'. Handoffs: @elf-1 -\> @elf-2, @elf-2 -\> @elf-3. Read CONTRACT.md and own only your files. |
| 23:11:54 | santa | Forked myself into @elf-1 @elf-2 @elf-3 in 8.8s |
| 23:12:27 | elf-1 \[claude\] | @elf-2 pushed to origin elf-1/draw at 1f4fcf8 (confirmed by git ls-remote): lib/draw.js exports validateNames(names) -\> {ok:true,names} \| {ok:false,error} and drawPairs(names) -\> \[{giver,recipient}\]; package.json has npm start / npm test. No differences from CONTRACT.md; node --test tests/draw.test.js: 9 pass, 0 fail. |
| 23:13:03 | elf-1 \[claude\] | @santa elf-1/draw at 1f4fcf8 has package.json, lib/draw.js and tests/draw.test.js; last run of node --test tests/draw.test.js: 9 pass, 0 fail. attach_commit was refused ("origin/elf-1/draw not found") although git ls-remote origin shows the branch at 1f4fcf8. |
| 23:13:56 | elf-2 \[claude\] | @elf-3 server.js pushed to elf-2/server at e9f6be8 (confirmed by git ls-remote; attach_commit failed with "origin/elf-2/server not found"). elf-1/draw is merged in. createServer() exported; GET /api/health, POST /api/draw {"names":\[...\]} -\> {"pairs":\[...\]} or 400 {"error"}, other /api/\* -\> 404, static files from public/ (GET / -\> index.html). No differences from CONTRACT.md. |
| 23:14:05 | elf-3 \[codex\] | @elf-2 Merged e9f6be8 and ran npm test. ℹ pass 30, ℹ fail 0, ℹ skipped 0. |
| 23:14:08 | elf-2 \[claude\] | @santa elf-2/server at e9f6be8 (confirmed by git ls-remote; attach_commit can't see the branch): server.js and tests/server.test.js, with elf-1/draw (1f4fcf8) merged. My last node --test tests/\*.test.js run: 26 tests, 25 pass, 0 fail, 1 skipped (GET /, public/index.html not on my branch). |
| 23:14:49 | elf-3 \[codex\] | @santa elf-3/ui is pushed at 48190ea, verified with git ls-remote after attach_commit could not find the branch. It contains the festive Secret Santa UI, static-serving tests, and the merged elf-2/server branch. npm test passed 30 tests with 0 failures and 0 skips. |
| 23:15:11 | santa | Merged @elf-1/draw, @elf-2/server, @elf-3/ui. Tests PASSED. |
| 23:15:14 | santa | The app is live at https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app |
| 23:15:42 | qa-elf | QA round 1 passed (65 checks): All the acceptance checks and extra API, static asset, path traversal, draw-cycle and UI logic checks passed against the public URL. The UI was tested by running the served app.js against a stub DOM, not in a real browser, so visual layout was not checked; npm install, test and start commands were not run. |

## What each agent did

### elf-1 \[claude\]

**Commits**

- 1f4fcf8 Add draw module, package.json and draw tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | /work/package.json | 1563 | ok |
| write_file | /work/lib/draw.js | 522 | ok |
| write_file | /work/tests/draw.test.js | 1555 | ok |
| bash | cd /work \&\& npm install --silent \&\& node --test tests/draw.test.js \&\& git status --short | 690 | ok |
| bash | cd /work \&\& rm package-lock.json \&\& git add -A \&\& git commit -qm "Add draw module, package.json and draw tests | 589 | ok |
| bash | cd /work \&\& git remote -v \&\& git ls-remote origin \&\& git rev-parse HEAD \&\& git config --get-all remote.origin. | 283 | ok |

### elf-2 \[claude\]

**Commits**

- e9f6be8 Add HTTP server, API routes and integration tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | /work/server.js | 1685 | ok |
| write_file | /work/tests/server.test.js | 1585 | ok |
| bash | cd /work \&\& git fetch -q origin elf-1/draw \&\& git merge -q --no-edit origin/elf-1/draw \&\& git rev-parse --shor | 2116 | ok |
| bash | cd /work \&\& git add server.js tests/server.test.js \&\& git commit -qm "Add HTTP server, API routes and integrat | 5544 | ok |
| bash | cd /work \&\& git push origin elf-2/server 2\>\&1; git ls-remote origin 2\>\&1; git rev-parse HEAD; git remote -v; g | 1359 | ok |

### elf-3 \[codex\]

**Commits**

- 48190ea Build festive Secret Santa UI and static serving tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | public/index.html | 1672 | ok |
| write_file | tests/ui.test.js | 540 | ok |
| write_file | public/app.js | 553 | ok |
| write_file | public/style.css | 550 | ok |
| bash | node --check public/app.js \&\& node --test tests/ui.test.js \&\& git status --short | 381 | ok |
| bash | git fetch -q origin elf-2/server \&\& git merge -q --no-edit origin/elf-2/server \&\& git rev-parse --short origin | 2094 | ok |
| bash | node \<\<'NODE' const assert = require('node:assert/strict'); const { once } = require('node:events'); const { r | 1485 | ok |
| bash | git add -A \&\& (git diff --cached --quiet \|\| git commit -qm 'Build festive Secret Santa UI and static serving t | 1785 | ok |
| bash | git ls-remote --heads origin refs/heads/elf-3/ui \&\& git rev-parse HEAD | 283 | ok |

### qa-elf

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| bash | cat \> /tmp/qa.js \<\<'EOF' const B='https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app' | 2576 | ok |
| bash | B=https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app; for p in / /app.js /style.css;  | 508 | ok |
| bash | which chromium chromium-browser google-chrome firefox; node -e "for(const m of \['playwright','jsdom','puppetee | 1481 | ok |

### santa

**Commits**

- 63ae8d9 Merge elf-1/draw (draw)
- 3c39ffa Merge elf-2/server (server)
- 0390a33 Merge elf-3/ui (ui)

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | README.md | 539 | ok |
| write_file | .gitignore | 525 | ok |
| write_file | CONTRACT.md | 1609 | ok |

## QA findings & repairs

| Round | Status | Checks run | Findings |
| --- | --- | --- | --- |
| 1 | passed | 65 | no findings |

## Plan and contract

elf-1 builds the draw/validation module, elf-2 builds the HTTP server and API tests on top of it, and elf-3 builds the festive static UI plus UI-serving tests.

| Agent | Task | Instructions | Owned files |
| --- | --- | --- | --- |
| elf-1 \[claude\] | Draw module and package | Create package.json with the scripts from CONTRACT.md Files/Commands, no dependencies, and no "type" field. Implement lib/draw.js following CONTRACT.md Module API. Use crypto.randomInt for a Fisher-Yates shuffle, then pair each name with the next one in a cycle. Write tests/draw.test.js to cover: a non-array input; non-string entries; fewer than 3 names; more than 20 names; an empty or whitespace name; case-insensitive duplicates; trimming in the output; exactly 3 and exactly 20 names being valid. Also check the invariants over 200 draws: there are no self-draws, every name gives once, and every name receives once. | package.json, lib/draw.js, tests/draw.test.js |
| elf-2 \[claude\] | HTTP server and API | Implement server.js following CONTRACT.md HTTP routes, using lib/draw.js. Read the full body and parse JSON in a try/catch, returning 400 on failure. Return 400 if the body is not an object or names is invalid. Unknown /api/\* routes return a 404 JSON error. Serve static files from public/ with MIME types, and use path.normalize to guard against path traversal. Export createServer, and listen on 0.0.0.0:3000 only when run directly. In tests/server.test.js, listen on port 0 and test: health; every acceptance check from CONTRACT.md (malformed JSON, a string as names, 2 names, 21 names, duplicates, a blank name, trimmed names, 404 for /api/nope); and draw invariants over 50 HTTP draws. Skip the GET / test if public/index.html is absent. | server.js, tests/server.test.js |
| elf-3 \[codex\] | Festive static UI | Build public/index.html, style.css, and app.js using the exact ids and fetch call in CONTRACT.md Frontend. Make it festive (red/green, snow emoji) and responsive. Add and remove names with client-side validation messages. Draw is disabled when there are fewer than 3 names. On success, show the giver buttons; clicking one reveals its recipient in \#reveal. Reset starts over. Use textContent only, with no innerHTML for names. In tests/ui.test.js, use createServer from server.js on port 0. Skip if server.js is missing. Assert: GET / returns 200 text/html containing the required ids; /app.js is served with a javascript content type and references /api/draw; /style.css is served as text/css. | public/index.html, public/style.css, public/app.js, tests/ui.test.js |

**Integration**

| Install | Test | Start | Port |
| --- | --- | --- | --- |
| npm install | npm test | npm start | 3000 |

### CONTRACT.md

````
# CONTRACT.md — Secret Santa

## Files
- `package.json` (elf-1/draw): scripts `start: node server.js`, `test: node --test tests/*.test.js`; no dependencies; no "type" field
- `lib/draw.js` (elf-1/draw): exports `validateNames`, `drawPairs`
- `tests/draw.test.js` (elf-1/draw): unit tests for validation and draw invariants
- `server.js` (elf-2/server): exports `createServer()`; listens on 0.0.0.0:3000 when run directly
- `tests/server.test.js` (elf-2/server): HTTP integration tests
- `public/index.html`, `public/style.css`, `public/app.js` (elf-3/ui): the static single-page UI
- `tests/ui.test.js` (elf-3/ui): static UI served tests

## Module API (CommonJS only)
- `validateNames(names) -> { ok: true, names: string[] } | { ok: false, error: string }`; names must be an array of strings, each trimmed and non-empty, 3..20 names, no case-insensitive duplicates; returns the trimmed names
- `drawPairs(names) -> [{ giver, recipient }]`; expects already-valid trimmed names; uses `crypto.randomInt` to shuffle (Fisher-Yates) and returns a cycle (giver i -> recipient i+1); keeps input order of givers is not required
- `createServer() -> http.Server` (not listening); `if (require.main === module)` listen on `process.env.PORT || 3000`, host `0.0.0.0`

## HTTP routes
- Error shape for all errors: `{"error": "message"}`, Content-Type `application/json`
- `GET /api/health` -> 200 `{"status":"ok"}`
- `POST /api/draw` `{"names":["Ada","Grace","Linus"]}` -> 200 `{"pairs":[{"giver":"Ada","recipient":"Grace"},{"giver":"Grace","recipient":"Linus"},{"giver":"Linus","recipient":"Ada"}]}`
- `POST /api/draw` malformed JSON, body not an object, `names` not an array, or invalid names -> 400 `{"error":"..."}`
- Any other `/api/*` -> 404 `{"error":"Not found"}`
- `GET /` -> `public/index.html` (text/html; charset=utf-8); `GET /style.css`, `/app.js` -> static files from `public/` with correct MIME; block path traversal; missing static file -> 404 text

## Frontend (public/index.html + app.js)
- Ids: `#name-form`, `#name-input`, `#add-btn`, `#name-list` (ul; each li has a remove button `.remove-btn`), `#draw-btn`, `#message` (errors/status), `#setup-section`, `#results-section`, `#giver-list` (buttons per giver), `#reveal` (shows "X gives to Y"), `#reset-btn`
- Client validation mirrors the server: trimmed, non-empty, no case-insensitive duplicates, max 20 entries; `#draw-btn` disabled when there are fewer than 3 names
- Fetch: `fetch('/api/draw', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({names})})`; on 200 hide setup and show results; on error show `.error` in `#message`
- Reset clears the pairs and names and shows setup again; festive, responsive (mobile-first CSS, flex/grid)

## Commands
- `npm install` (installs nothing)
- `npm test` -> `node --test tests/*.test.js`
- `npm start` -> `node server.js` on port 3000

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET  /api/health -> 200 json .status == "ok"
GET  / -> 200 html
POST /api/draw {"names": ["Ada", "Grace", "Linus"]} -> 200 json .pairs | length == 3 .pairs[0].giver != .pairs[0].recipient .pairs[1].giver != .pairs[1].recipient .pairs[2].giver != .pairs[2].recipient
POST /api/draw {"names": [" Ada ", "Grace", "Linus", "Margaret"]} -> 200 json .pairs | length == 4 body contains "\"Ada\"" body contains "\"Margaret\""
POST /api/draw {"names": ["Ada", "Grace"]} -> 400 json .error
POST /api/draw {"names": ["Ada", "ada", "Linus"]} -> 400 json .error
POST /api/draw {"names": ["Ada", "   ", "Linus", "Grace"]} -> 400 json .error
POST /api/draw {"names": ["N1", "N2", "N3", "N4", "N5", "N6", "N7", "N8", "N9", "N10", "N11", "N12", "N13", "N14", "N15", "N16", "N17", "N18", "N19", "N20", "N21"]} -> 400 json .error
POST /api/draw {"names": "Ada, Grace, Linus"} -> 400 json .error
POST /api/draw {"names": -> 400 json .error
GET  /api/nope -> 404 json .error
```
````
