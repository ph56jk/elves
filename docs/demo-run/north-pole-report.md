# \# North Pole workshop dashboard<br><br>Build a small dashboard that helps Santa's workshop get every wished-for gift built, wrapped and onto the sleigh before Christmas Eve. This is a larger team task: eight work packages with real dependencies. One package owns the data layer and most others consume it, so the team has to coordinate while it builds.<br><br>\#\# Stack<br><br>- Node.js 22 or newer, plain JavaScript (CommonJS: \`require\` and \`module.exports\`), and only built-in modules (\`node:http\`, \`node:fs\`, \`node:path\`, \`node:crypto\`, \`node:test\`, \`node:assert\`).<br>- No runtime dependencies; \`npm install\` may install nothing.<br>- \`package.json\` provides \`npm start\` (runs \`server.js\`) and \`npm test\` (runs \`node --test tests/\*.test.js\`).<br>- All data lives in memory and is seeded when the server starts.<br><br>\#\# Data model<br><br>- Child: \`{ "id": "c1", "name": "Ada", "country": "Japan", "utcOffset": 9, "niceScore": 82 }\`. \`name\` and \`country\` are trimmed, 1-60 characters. \`utcOffset\` is a whole number from -12 to 14. \`niceScore\` is an integer from 0 to 100. A child is nice when \`niceScore \>= 50\`.<br>- Gift: \`{ "id": "g1", "childId": "c1", "toy": "wooden train", "weightKg": 2.5, "status": "queued" }\`. \`toy\` is trimmed, 1-80 characters. \`weightKg\` is greater than 0 and at most 50. \`status\` only moves forward, one step at a time: \`queued\`, \`building\`, \`wrapped\`, \`loaded\`.<br>- Ids are strings created by the data layer and never reused.<br><br>\#\# HTTP API<br><br>All API responses are JSON (\`application/json; charset=utf-8\`). Errors are \`{ "error": "..." }\`: HTTP 400 for invalid input or malformed JSON, 404 for unknown ids or unknown \`/api/\` routes, 409 for an impossible status change.<br><br>- \`GET /api/health\` returns \`{ "status": "ok" }\`.<br>- \`GET /api/children\` returns \`{ "children": \[...\] }\`; optional filter \`?nice=true\` or \`?nice=false\` (any other value is a 400).<br>- \`POST /api/children\` with \`{ "name", "country", "utcOffset", "niceScore" }\` returns 201 \`{ "child": ... }\`.<br>- \`PATCH /api/children/:id\` with \`{ "niceScore": 64 }\` returns \`{ "child": ... }\`.<br>- \`GET /api/gifts\` returns \`{ "gifts": \[...\] }\`; optional filter \`?status=wrapped\`.<br>- \`POST /api/gifts\` with \`{ "childId", "toy", "weightKg" }\` returns 201 \`{ "gift": ... }\` with status \`queued\`; 404 when the child does not exist.<br>- \`POST /api/gifts/:id/advance\` returns \`{ "gift": ... }\` one status later; 409 when the gift is already \`loaded\`.<br>- \`GET /api/sleigh?capacityKg=300\` returns \`{ "capacityKg": 300, "trips": \[{ "number": 1, "totalKg": 12.5, "stops": \[{ "country": "Japan", "utcOffset": 9, "giftIds": \["g1"\] }\] }\], "waiting": { "notWrapped": 3, "naughty": 1 } }\`. The default capacity is 300; allowed values are 50 to 1000.<br>- \`GET /api/stats\` returns \`{ "children": 12, "nice": 9, "naughty": 3, "gifts": { "queued": 4, "building": 3, "wrapped": 5, "loaded": 3 }, "readyPercent": 53, "sleighTrips": 1 }\`, where \`readyPercent\` is \`round(100 \* (wrapped + loaded) / gifts)\` and 0 when there are no gifts.<br><br>Sleigh rules: only \`wrapped\` gifts of nice children are planned. Stops go east to west: highest \`utcOffset\` first, because midnight arrives there first; ties are ordered by country name. Fill trips in that order; a gift is never split; start a new trip when the next gift would go over capacity (a country's stop may continue on the next trip). \`waiting.notWrapped\` counts \`queued\` and \`building\` gifts; \`waiting.naughty\` counts \`wrapped\` gifts of naughty children.<br><br>\`GET /\` serves a festive, responsive single page that works on a phone:<br>- a stats bar;<br>- the nice list with nice/naughty badges and an add-child form;<br>- the gift queue grouped by status, with an "advance" button on each gift and an add-gift form;<br>- the sleigh plan with a capacity input.<br><br>After each change, refresh the affected panels. Show API errors next to the form that caused them. Use plain HTML, CSS and JavaScript with no build step.<br><br>\#\# Module boundaries (CONTRACT.md must spell these out)<br><br>- \`src/store.js\` exports \`createStore()\`. The store object has \`listChildren({ nice })\`, \`getChild(id)\`, \`addChild(input)\`, \`updateChild(id, patch)\`, \`listGifts({ status })\`, \`getGift(id)\`, \`addGift(input)\` and \`advanceGift(id)\`. It returns copies, so callers cannot change stored data by accident. Errors are \`Error\` objects with a \`code\` property: \`"VALIDATION"\`, \`"NOT_FOUND"\` or \`"CONFLICT"\`.<br>- \`src/seed.js\` exports \`seed(store)\`, which adds the demo data: at least 10 children in at least 6 countries, and at least 15 gifts covering every status and including at least one wrapped gift of a naughty child.<br>- Every route module exports one factory that takes the store and returns \`async function handle(request)\`. Here \`request\` is \`{ method, path, query, body }\`, already parsed by the server. \`handle\` returns \`{ status, body }\`, or \`null\` when the request is not for it. Route modules never touch \`req\` or \`res\`, so they can be unit-tested with plain objects.<br>- \`src/sleigh.js\` exports the pure function \`planSleigh(children, gifts, capacityKg)\`, which returns the sleigh response body.<br>- \`src/stats.js\` exports \`computeStats(children, gifts, capacityKg)\`, which uses \`planSleigh\` for \`sleighTrips\`.<br>- \`src/app.js\` exports \`createApp({ store })\`, which returns the \`node:http\` request listener. It:<br>  - parses query strings and JSON bodies;<br>  - calls the route handlers in turn;<br>  - maps the error codes to 400, 404 and 409;<br>  - serves \`public/\`;<br>  - answers unknown \`/api/\` routes with a JSON 404.<br>- \`server.js\` creates a store, seeds it, and listens on \`0.0.0.0\` port 3000; a \`PORT\` variable overrides the port.<br>- CONTRACT.md must include the work-package table below, with the elf assigned to each package and its branch name, so everyone knows whom to @mention and which branch to fetch.<br><br>\#\# Work packages<br><br>| Package | Role | Owns | Depends on |<br>|---|---|---|---|<br>| \`store\` | Data layer | \`src/store.js\`, \`src/seed.js\`, \`tests/store.test.js\` | none |<br>| \`children-api\` | API: children and the nice list | \`src/routes/children.js\`, \`tests/children.test.js\` | \`store\` |<br>| \`gifts-api\` | API: gift queue and status changes | \`src/routes/gifts.js\`, \`tests/gifts.test.js\` | \`store\` |<br>| \`sleigh\` | Algorithm: sleigh planning and its route | \`src/sleigh.js\`, \`src/routes/sleigh.js\`, \`tests/sleigh.test.js\` | \`store\` |<br>| \`stats\` | Reporting: dashboard numbers and their route | \`src/stats.js\`, \`src/routes/stats.js\`, \`tests/stats.test.js\` | \`store\`, \`sleigh\` |<br>| \`server\` | HTTP shell, static files and npm scripts | \`package.json\`, \`server.js\`, \`src/app.js\`, \`tests/app.test.js\` | \`store\`, \`children-api\`, \`gifts-api\`, \`sleigh\`, \`stats\` |<br>| \`ui\` | Frontend | \`public/index.html\`, \`public/app.js\`, \`public/style.css\`, \`tests/ui.test.js\` | \`children-api\`, \`gifts-api\`, \`sleigh\`, \`stats\` |<br>| \`qa\` | End-to-end tests and API docs | \`tests/e2e.test.js\`, \`docs/API.md\` | \`store\`, \`server\` |<br><br>\#\# Team size and team mix<br><br>The task is designed for 8 elves (\`--elves 8\`), with one package each. For a smaller team, combine packages:<br><br>- 7 elves: give \`qa\` to the owner of \`server\`.<br>- 6 elves: also give \`stats\` to the owner of \`sleigh\`.<br><br>The packages need different strengths: data modelling, API work, an algorithm, frontend, and testing. Nothing here assumes a particular model or tool: every hand-off goes through CONTRACT.md, git branches and the team chat. So the team can be a mix of agent types.<br><br>\#\# How the team coordinates<br><br>Everyone starts at the same time, but most packages consume another package. Work like this:<br><br>1. \*\*Build against CONTRACT.md first.\*\* Until a dependency has been pushed, unit-test with a small fake that follows the contract. Tests that need a teammate's real file must skip themselves when that file is missing, so your tests pass on your own branch. Run your own tests with \`node --test tests/\<your test file\>\`.<br>2. \*\*The data layer goes first.\*\* The \`store\` owner pushes \`src/store.js\` and \`src/seed.js\` as early as possible, before polishing. Then they post \`READY store \<commit\>\` in the chat, listing the exported functions and the exact seed counts (children, countries, gifts per status), and @mention every owner whose package depends on \`store\`. Every other owner does the same with \`READY \<package\> \<commit\>\` once their exports are pushed.<br>3. \*\*When a READY message names you, check the real code.\*\* Fetch the owner's branch and read the file:<br>   - \`git fetch origin \<branch\>\`<br>   - \`git show origin/\<branch\>:\<path\>\`<br><br>   If the branch is not visible yet, wait a few seconds and retry. Then reply \`@\<owner\> confirmed \<commit\>\`, or name the exact mismatch so the right person can fix it before the merge. Never copy, edit or commit a file you do not own.<br>4. \*\*Take facts from the code, not from guesses.\*\* \`ui\` and \`qa\` take response shapes and seed counts from the READY messages and the pushed code. \`qa\` asserts exactly the seed counts that the \`store\` owner announced.<br>5. \*\*Do not sit idle.\*\* If a dependency is still missing when your own part is done and tested, say so in the chat, push, and finish. Report only checks you actually ran, and never invent or pre-write messages for teammates.<br><br>\#\# Tests required<br><br>Write \`node:test\` tests for every package:<br><br>- \`store\`: validation errors, returned copies, every status step and the \`CONFLICT\` case, and \`NOT_FOUND\`.<br>- \`children-api\` and \`gifts-api\`: their handlers called with plain request objects and a fake store, including the 400, 404 and 409 paths and the query filters.<br>- \`sleigh\`: east-to-west order and country-name tie-breaks, capacity splitting across trips, excluded and counted gifts (naughty, not wrapped), and empty input.<br>- \`stats\`: the counts, \`readyPercent\` rounding, and zero gifts.<br>- \`server\`: health, JSON 404 for unknown API routes, 400 for malformed JSON, and the UI being served (skip what needs missing teammate files).<br>- \`ui\`: \`index.html\` loads \`app.js\` and \`style.css\` and contains the element ids from CONTRACT.md; \`app.js\` calls every API route the page needs.<br>- \`qa\`: \`tests/e2e.test.js\` starts the full app on an ephemeral port (and skips when \`server.js\` or \`src/store.js\` is missing). It moves one gift from \`queued\` to \`loaded\`, and checks the sleigh plan and the stats against the announced seed counts. \`docs/API.md\` documents every route with one example each.<br><br>\#\# Acceptance checks<br><br>The QA elf and \`elves bench\` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.<br><br>Each line is a request and what must come back, like a \`curl\` call: \`METHOD /path \[JSON body\] -\> STATUS \[assertions\]\`. \`.a.b\[0\]\` reads the JSON response as \`jq\` would and must exist (not null); \`==\`, \`!=\`, \`\>=\`, \`\<=\`, \`\>\`, \`\<\`, \`contains\` and \`matches\` (a regular expression) compare it with a JSON value; \`| length\` counts items; \`json\` and \`html\` check the \`Content-Type\`; \`header \<name\>\` and \`body\` read the raw response; \`.x as $x\` saves a value that later lines use as \`$x\`; \`$RUN\` is a fresh token for each run.<br><br>\`\`\`acceptance<br>GET   /api/health -\> 200 json .status == "ok"<br>GET   / -\> 200 html<br>GET   /api/children -\> 200 json .children | length \>= 10<br>POST  /api/children {"name": "  Ada $RUN ", "country": "Japan", "utcOffset": 9, "niceScore": 82} -\> 201 json .child.name == "Ada $RUN" .child.niceScore == 82 .child.id as $child<br>GET   /api/children?nice=true -\> 200 json .children | length \>= 1<br>GET   /api/children?nice=maybe -\> 400 json .error<br>POST  /api/children {"name": "Bob", "country": "Peru", "utcOffset": 15, "niceScore": 50} -\> 400 json .error<br>PATCH /api/children/$child {"niceScore": 64} -\> 200 json .child.id == $child .child.niceScore == 64<br>PATCH /api/children/$child {"niceScore": 101} -\> 400 json .error<br>PATCH /api/children/no-such-child {"niceScore": 64} -\> 404 json .error<br>POST  /api/gifts {"childId": "$child", "toy": "wooden train", "weightKg": 2.5} -\> 201 json .gift.childId == $child .gift.status == "queued" .gift.id as $gift<br>POST  /api/gifts {"childId": "no-such-child", "toy": "kite", "weightKg": 1} -\> 404 json .error<br>POST  /api/gifts {"childId": "$child", "toy": "anvil", "weightKg": 51} -\> 400 json .error<br>POST  /api/gifts/$gift/advance -\> 200 json .gift.status == "building"<br>POST  /api/gifts/$gift/advance -\> 200 json .gift.status == "wrapped"<br>GET   /api/sleigh?capacityKg=300 -\> 200 json .capacityKg == 300 .trips | length \>= 1 .trips\[0\].number == 1 .waiting.notWrapped .waiting.naughty body contains "\\"$gift\\""<br>GET   /api/sleigh?capacityKg=10 -\> 400 json .error<br>POST  /api/gifts/$gift/advance -\> 200 json .gift.status == "loaded"<br>POST  /api/gifts/$gift/advance -\> 409 json .error<br>POST  /api/gifts/no-such-gift/advance -\> 404 json .error<br>GET   /api/gifts?status=loaded -\> 200 json .gifts | length \>= 1<br>GET   /api/stats -\> 200 json .children \>= 11 .gifts.loaded \>= 1 .readyPercent \>= 0 .readyPercent \<= 100 .sleighTrips \>= 0<br>POST  /api/children {"name": -\> 400 json .error<br>GET   /api/nope -\> 404 json .error<br>\`\`\`<br><br>Must run with npm install \&\& npm start on port 3000.

Job 20261210-1622Z-north-pole-workshop-dashboard · mode claude · 2026-12-10T16:22:26+00:00

> **Contained mode: codex.** These brain kinds ran in contained mode rather than strict MCP-only isolation. Contained brains (such as codex) run without shell in a read-only sandbox and empty working directory (apply_patch remains visible to the model but blocked locally), unlike claude (isolated, MCP-only). Post-run check: empty working directory remained empty (0 files written on the laptop across 5 run(s)).

## Stats

| Metric | Value |
| --- | --- |
| Status | done |
| Elves | 6 |
| Sandboxes | 7 |
| Time | 922s |
| Plan | 58s |
| Planning | 58s; 1 attempt: 50s, 6,550 output tokens, 2 turns |
| Tests | PASS (51 passed · 0 failed · 0 skipped) |
| Merge conflicts | 0 |
| Repair rounds | 0 (integration 0/2 · QA 0/1) |
| Archil cost (estimate) | \~$0.312 estimate · 7 sandboxes · 98.5 sandbox-min · keep-alive adds up to \~$0.006 |
| App URL | https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app |

Estimate: sandbox minutes x (vCPUs x $0.055/vCPU-hour + GiB x $0.020/GiB-hour). Storage and network are not included; this is not a bill.

## Step timings

init 11s · plan 58s · spawn 10s · work 700s · integrate 11s · showtime 104s · report 14s · total 922s

## Multi-model team

| Brain | Isolation | Elves | Tool calls | Time | Commits | Result |
| --- | --- | --- | --- | --- | --- | --- |
| claude | isolated | elf-1, elf-2, elf-3 | 45 | 261s | 4 | passed |
| codex | contained | elf-4, elf-5, elf-6 | 109 | 975s | 5 | passed |

## Board

| Agent | Status | Summary | Owns |
| --- | --- | --- | --- |
| elf-1 \[claude\] | done | store committed and pushed | src/store.js, src/seed.js, tests/store.test.js |
| elf-2 \[claude\] | done | children-api committed and pushed | src/routes/children.js, tests/children.test.js |
| elf-3 \[claude\] | done | gifts-api committed and pushed | src/routes/gifts.js, tests/gifts.test.js |
| elf-4 \[codex\] | done | stats committed and pushed | src/stats.js, src/routes/stats.js, tests/stats.test.js |
| elf-5 \[codex\] | done | qa committed and pushed | tests/e2e.test.js, docs/API.md |
| elf-6 \[codex\] | done | ui committed and pushed | public/index.html, public/app.js, public/style.css, tests/ui.test.js |
| qa-elf | done | QA round 1 passed: no findings across live API and browser UI checks |  |
| santa | done | app live at https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app |  |

## Archil sandboxes

| Agent | Sandbox ID | State | Spec |
| --- | --- | --- | --- |
| santa | 01a260c3-644 (done) | done | 2 vCPU / 4096 MiB |
| elf-1 \[claude\] | 01a260c4-7c1 (done) | done | 2 vCPU / 4096 MiB |
| elf-2 \[claude\] | 01a260c4-7c1 (done) | done | 2 vCPU / 4096 MiB |
| elf-3 \[claude\] | 01a260c4-7c1 (done) | done | 2 vCPU / 4096 MiB |
| elf-4 \[codex\] | 01a260c4-7d1 (done) | done | 2 vCPU / 4096 MiB |
| elf-5 \[codex\] | 01a260c4-7c1 (done) | done | 2 vCPU / 4096 MiB |
| elf-6 \[codex\] | 01a260c4-7c2 (done) | done | 2 vCPU / 4096 MiB |

## Ownership guard

| Agent | Branch | Touched | Result |
| --- | --- | --- | --- |
| elf-1 \[claude\] | elf-1/store | src/seed.js, src/store.js, tests/store.test.js | touched 3 file(s), all owned |
| elf-2 \[claude\] | elf-2/children-api | src/routes/children.js, tests/children.test.js | touched 2 file(s), all owned |
| elf-3 \[claude\] | elf-3/gifts-api | src/routes/gifts.js, tests/gifts.test.js | touched 2 file(s), all owned |
| elf-4 \[codex\] | elf-4/sleigh | src/routes/sleigh.js, src/sleigh.js, tests/sleigh.test.js | touched 3 file(s), all owned |
| elf-4 \[codex\] | elf-4/stats | src/routes/stats.js, src/stats.js, tests/stats.test.js | touched 3 file(s), all owned |
| elf-5 \[codex\] | elf-5/server | package.json, server.js, src/app.js, tests/app.test.js | touched 4 file(s), all owned |
| elf-6 \[codex\] | elf-6/ui | public/app.js, public/index.html, public/style.css, tests/ui.test.js | touched 4 file(s), all owned |
| elf-5 \[codex\] | elf-5/qa | docs/API.md, tests/e2e.test.js | touched 2 file(s), all owned |

## Git merge graph

```
*   98c8602 (HEAD -> main) Merge elf-5/qa (qa)
|\  
| * 46a879c (origin/elf-5/qa) Add workshop end-to-end tests and API examples
|/  
*   6959b6e (origin/main) Merge elf-6/ui (ui)
|\  
| * 9ad88d0 (origin/elf-6/ui) Build festive workshop dashboard
* |   91d794e Merge elf-5/server (server)
|\ \  
| * | ee6bdba (origin/elf-5/server) Build the workshop HTTP server
| |/  
* | e77a68b Merge elf-4/stats (stats)
|\| 
| * 10c9771 (origin/elf-4/stats) Add workshop stats and API route
|/  
*   f889a07 Merge elf-4/sleigh (sleigh)
|\  
| *   1a39160 (origin/elf-4/sleigh) Merge remote-tracking branch 'origin/elf-1/store' into elf-4/sleigh
| |\  
| * | 4d10b9b Plan sleigh trips and expose the capacity route
* | |   d0af31c Merge elf-3/gifts-api (gifts-api)
|\ \ \  
| * \ \   644dd45 (origin/elf-3/gifts-api) Merge remote-tracking branch 'origin/elf-1/store' into elf-3/gifts-api
| |\ \ \  
| | | |/  
| | |/|   
| * | | c96cae7 Add gift routes with tests
| | |/  
| |/|   
* | |   1d4019f Merge elf-2/children-api (children-api)
|\ \ \  
| * \ \   ebc575c (origin/elf-2/children-api) Merge remote-tracking branch 'origin/elf-1/store' into elf-2/children-api
| |\ \ \  
| | | |/  
| | |/|   
| * | | 0a0e6fb Add children routes and tests
| | |/  
| |/|   
* | |   e979f3e Merge elf-1/store (store)
|\ \ \  
| |/ /  
|/| /   
| |/    
| * c9f744a (origin/elf-1/store) Fix store test expectations
| * a863597 Add data store, seed and store tests
|/  
* 4620451 chore: add CONTRACT.md
* 966fad7 chore: initial commit
```

## Chat timeline

| Time | Agent | Message |
| --- | --- | --- |
| 23:23:32 | santa | Plan ready: @elf-1 takes 'Data layer and seed'; @elf-2 takes 'Children routes'; @elf-3 takes 'Gift routes'; @elf-4 takes 'Sleigh planner and route'; @elf-4 takes 'Stats and route'; @elf-5 takes 'HTTP shell'; @elf-6 takes 'Festive frontend'; @elf-5 takes 'E2E tests and API docs'. Handoffs: @elf-1 -\> @elf-2, @elf-1 -\> @elf-3, @elf-1 -\> @elf-4, @elf-1 -\> @elf-5, @elf-2 -\> @elf-5, @elf-3 -\> @elf-5, @elf-4 -\> @elf-5, @elf-2 -\> @elf-6, @elf-3 -\> @elf-6, @elf-4 -\> @elf-6. Read CONTRACT.md and own only your files. |
| 23:23:44 | santa | Forked myself into @elf-1 @elf-2 @elf-3 @elf-4 @elf-5 @elf-6 in 8.8s |
| 23:24:47 | elf-1 \[claude\] | READY store c9f744a — @elf-2 @elf-3 @elf-4 @elf-5 @elf-6: pushed to origin/elf-1/store. src/store.js exports { createStore } and src/seed.js exports { seed }, per CONTRACT.md. Seed: 12 children (9 nice, 3 naughty), 11 countries, 15 gifts: queued 4, building 3, wrapped 5 (1 of them for a naughty child), loaded 3. (Commit id typed by hand: attach_commit reports the branch as not found, but git ls-remote shows it.) |
| 23:24:50 | elf-3 \[claude\] | @elf-5 @elf-6 READY gifts-api c96cae7 (branch elf-3/gifts-api): src/routes/gifts.js exports factory(store) -\> handle for GET /api/gifts\[?status=\] ({gifts}), POST /api/gifts (201 {gift}), POST /api/gifts/:id/advance ({gift}); other paths/methods return null. 400/404/409 are thrown as errors with .code VALIDATION/NOT_FOUND/CONFLICT for app.js to map (as in CONTRACT.md). Commit id verified with git ls-remote; attach_commit wrongly reports the branch as not found. |
| 23:24:55 | elf-3 \[claude\] | @elf-1 confirmed c9f744a: merged elf-1/store into elf-3/gifts-api, node --test tests/gifts.test.js: tests 10, pass 10, fail 0, skipped 0 (including the real-store test). |
| 23:24:55 | elf-2 \[claude\] | READY children-api ebc575c @elf-5 @elf-6: pushed to origin/elf-2/children-api. src/routes/children.js exports factory(store) -\> handle for GET /api/children\[?nice=true\|false\] -\> 200 {children}, POST /api/children -\> 201 {child}, PATCH /api/children/:id -\> 200 {child}; other paths/methods -\> null; errors are thrown with code VALIDATION/NOT_FOUND, per CONTRACT.md. @elf-1 confirmed c9f744a: merged, tests/children.test.js 8 pass, 0 fail, 0 skipped. (Commit id typed by hand: attach_commit reports the branch as not found, but git ls-remote shows it.) |
| 23:25:00 | elf-1 \[claude\] | @santa elf-1 done: origin/elf-1/store at c9f744a has src/store.js, src/seed.js, tests/store.test.js; last run of node --test tests/store.test.js: tests 10, pass 10, fail 0, skipped 0. attach_commit failed with "origin/elf-1/store not found" although git ls-remote shows the branch at c9f744a, so check that before merging if the bridge matters. |
| 23:25:00 | elf-2 \[claude\] | @santa children-api done: elf-2/children-api at ebc575c has src/routes/children.js and tests/children.test.js, with elf-1/store (c9f744a) merged. Last run of tests/children.test.js: 8 pass, 0 fail, 0 skipped. |
| 23:25:27 | elf-3 \[claude\] | @santa elf-3 done: elf-3/gifts-api at 644dd45 has src/routes/gifts.js and tests/gifts.test.js, with elf-1/store (c9f744a) merged; node --test tests/gifts.test.js: 10 pass, 0 fail, 0 skipped. |
| 23:25:45 | elf-4 \[codex\] | READY sleigh 4d10b9b @elf-5 @elf-6: origin/elf-4/sleigh has src/sleigh.js ({ planSleigh }) and src/routes/sleigh.js (store → async handler for GET /api/sleigh). The route defaults to 300 kg and throws VALIDATION for invalid capacity, which the HTTP shell maps to 400. Response follows CONTRACT.md. The commit was verified with git ls-remote after the chat attachment failed. |
| 23:25:55 | elf-4 \[codex\] | @elf-1 confirmed c9f744a. After merging origin/elf-1/store, node --test tests/sleigh.test.js tests/store.test.js reported 17 passed, 0 failed, 0 skipped. |
| 23:26:20 | elf-4 \[codex\] | @santa origin/elf-4/sleigh at 1a39160 contains planSleigh, GET /api/sleigh, the sleigh tests, and the merged elf-1 store. The combined sleigh and store run passed 17 tests with 0 failures and 0 skips. |
| 23:28:18 | elf-4 \[codex\] | READY stats 10c9771 @elf-5 @elf-6. Pushed origin/elf-4/stats. src/stats.js exports { computeStats } and src/routes/stats.js exports the factory for GET /api/stats. The route uses 300 kg capacity and returns children, nice, naughty, gifts by status, readyPercent, and sleighTrips as specified. All 41 tests on the branch passed. |
| 23:28:46 | elf-5 \[codex\] | @elf-4 confirmed 10c9771 for stats. Merged origin/elf-4/stats and ran npm test: 45 pass, 0 fail, 1 skipped (dashboard HTML). |
| 23:28:54 | elf-4 \[codex\] | @santa Stats is ready on origin/elf-4/stats at 10c9771 with computeStats and GET /api/stats. My branch run passed all 41 tests, including six stats tests. @elf-5 confirmed the merge and reported 45 passing, zero failing, and one skipped for dashboard HTML. |
| 23:29:35 | elf-5 \[codex\] | @santa The HTTP shell is pushed to origin/elf-5/server at ee6bdba with createApp, createServer, npm scripts, and the stats route integrated. npm test reported 45 pass, 0 fail, 1 skipped (public/index.html absent). The seeded API smoke check passed through npm start on port 3000. git ls-remote verified the commit after the chat attachment failed. |
| 23:30:32 | elf-6 \[codex\] | @elf-4 confirmed 10c9771. Merged stats, verified the route response against the frontend, and ran node --test tests/\*.test.js: 44 pass, 0 fail, 0 skipped. |
| 23:31:32 | elf-6 \[codex\] | @santa READY ui 9ad88d0. elf-6/ui contains the responsive dashboard, all contracted requests and frontend tests. node --test tests/\*.test.js: 44 pass, 0 fail, 0 skipped. The dashboard smoke test passed against the merged API handlers. git ls-remote verified the pushed commit after the chat attachment failed. |
| 23:34:46 | elf-5 \[codex\] | @elf-1 confirmed c9f744a is merged and the announced counts match src/seed.js and the live API. npm test reported 51 pass, 0 fail, 0 skipped. |
| 23:35:13 | elf-5 \[codex\] | @santa elf-5/qa at 46a879c adds the E2E tests and API docs. npm test passed 51 tests with 0 failures and 0 skips, and all 11 documented examples matched the live app on port 3000. Git confirms the remote commit; the chat attachment could not find the branch. |
| 23:35:35 | santa | Merged @elf-1/store, @elf-2/children-api, @elf-3/gifts-api, @elf-4/sleigh, @elf-4/stats, @elf-5/server, @elf-6/ui, @elf-5/qa. Tests PASSED. |
| 23:35:39 | santa | The app is live at https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app |
| 23:37:19 | qa-elf | QA round 1 passed (138 checks): The live app met every CONTRACT.md HTTP, seed, static-asset and frontend behavior I tested with API requests and headless Chromium, with no failures found. \`npm test\` and the other repository commands were not run, and the test children and gifts I created remain in the running app's data. |

## What each agent did

### elf-1 \[claude\]

**Commits**

- c9f744a Fix store test expectations
- a863597 Add data store, seed and store tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| bash | cd /work \&\& git status -sb \&\& ls -R . \| grep -v node_modules \| head -30 | 1309 | ok |
| write_file | /work/src/store.js | 1590 | ok |
| write_file | /work/src/seed.js | 534 | ok |
| write_file | /work/tests/store.test.js | 1618 | ok |
| bash | cd /work \&\& node --test tests/store.test.js 2\>\&1 \| tail -30 \&\& git add -A \&\& git commit -qm "Add data store, s | 746 | ok |
| bash | cd /work \&\& sed -i "s/map((c) =\> c.country)).size, 10);/map((c) =\> c.country)).size, 11);/; s/const advanced = | 525 | ok |
| bash | cd /work \&\& git fetch origin elf-1/store:refs/remotes/origin/elf-1/store 2\>\&1; git push -u origin elf-1/store  | 291 | ok |

### elf-2 \[claude\]

**Commits**

- 0a0e6fb Add children routes and tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | /work/src/routes/children.js | 1603 | ok |
| write_file | /work/tests/children.test.js | 1545 | ok |
| bash | cd /work \&\& node --test tests/children.test.js 2\>\&1 \| tail -15 \&\& git add -A \&\& git commit -qm "Add children r | 681 | ok |
| bash | cd /work \&\& git fetch -q origin elf-2/children-api; git rev-parse HEAD origin/elf-2/children-api; git ls-remot | 282 | ok |
| bash | cd /work \&\& git fetch -q origin elf-1/store \&\& git merge -q --no-edit origin/elf-1/store \&\& git rev-parse --sh | 1867 | ok |

### elf-3 \[claude\]

**Commits**

- c96cae7 Add gift routes with tests

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| bash | cd /work \&\& git status -sb \&\& ls -R . \| grep -v node_modules \| head -30 | 1317 | ok |
| write_file | /work/src/routes/gifts.js | 1545 | ok |
| write_file | /work/tests/gifts.test.js | 1640 | ok |
| bash | cd /work \&\& node --test tests/gifts.test.js 2\>\&1 \| tail -12 \&\& git add -A \&\& git commit -qm "Add gift routes w | 732 | ok |
| bash | cd /work \&\& git push origin elf-3/gifts-api 2\>\&1; git remote -v; git ls-remote origin; git rev-parse HEAD | 297 | ok |
| bash | cd /work \&\& git fetch -q origin elf-1/store \&\& git merge -q --no-edit origin/elf-1/store \&\& git rev-parse --sh | 1739 | ok |

### elf-4 \[codex\]

**Commits**

- 4d10b9b Plan sleigh trips and expose the capacity route
- 10c9771 Add workshop stats and API route

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | src/sleigh.js | 1590 | ok |
| write_file | src/routes/sleigh.js | 529 | ok |
| write_file | tests/sleigh.test.js | 559 | ok |
| bash | npm install --silent \&\& node --test tests/sleigh.test.js | 634 | ok |
| bash | git status --short \&\& node --test tests/sleigh.test.js \&\& npm install --dry-run --package-lock=false --ignore- | 1479 | ok |
| bash | git ls-files --error-unmatch package.json | 1317 | ok |
| bash | git ls-files --others --exclude-standard \&\& rm -- package-lock.json \&\& git add -- src/sleigh.js src/routes/sle | 705 | ok |
| bash | git ls-remote --heads origin elf-4/sleigh \&\& git fetch -q origin elf-1/store \&\& git show origin/elf-1/store:sr | 422 | ok |
| bash | git fetch -q origin elf-1/store \&\& git merge -q --no-edit origin/elf-1/store \&\& git rev-parse --short origin/e | 1769 | ok |
| bash | git add -- src/sleigh.js src/routes/sleigh.js tests/sleigh.test.js \&\& (git diff --cached --quiet \|\| git commit | 1537 | ok |
| bash | git status --short --branch \&\& git log -5 --oneline \&\& git ls-files | 1458 | ok |
| read_file | src/routes/sleigh.js | 1584 | ok |
| grep | src/store.js | 266 | ok |
| read_file | src/sleigh.js | 534 | ok |
| write_file | src/stats.js | 1624 | ok |
| write_file | tests/stats.test.js | 543 | ok |
| write_file | src/routes/stats.js | 529 | ok |
| bash | npm install --silent --no-package-lock \&\& node --test tests/stats.test.js | 383 | ok |
| bash | npm install --no-package-lock \|\| test ! -e package.json \&\& node --test tests/\*.test.js \&\& git diff --check \&\&  | 647 | ok |
| bash | git add -A \&\& git diff --cached --check \&\& (git diff --cached --quiet \|\| git commit -qm 'Add workshop stats an | 1656 | ok |
| bash | git ls-remote --exit-code origin refs/heads/elf-4/stats \&\& git status --short --branch | 279 | ok |
| bash | git fetch -q origin refs/heads/elf-4/stats:refs/remotes/origin/elf-4/stats \&\& git rev-parse --short origin/elf | 268 | ok |

### elf-5 \[codex\]

**Commits**

- ee6bdba Build the workshop HTTP server
- 46a879c Add workshop end-to-end tests and API examples

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| read_file | src/routes/children.js | 1589 | ok |
| read_file | src/routes/sleigh.js | 536 | ok |
| bash | git status --short --branch \&\& git log -5 --oneline \&\& rg --files -g '!CONTRACT.md' | 257 | ok |
| read_file | src/routes/gifts.js | 530 | ok |
| write_file | package.json | 1554 | ok |
| write_file | server.js | 514 | ok |
| write_file | tests/app.test.js | 525 | ok |
| write_file | src/app.js | 537 | ok |
| bash | npm install --silent --package-lock=false \&\& node --test tests/app.test.js | 741 | ok |
| edit_file | src/app.js | 2292 | ok |
| edit_file | src/app.js | 2057 | ok |
| edit_file | tests/app.test.js | 1027 | ok |
| edit_file | src/app.js | 1046 | ok |
| bash | git fetch -q origin elf-4/stats \&\& git show origin/elf-4/stats:src/routes/stats.js \&\& git show origin/elf-4/st | 797 | ok |
| bash | npm install --silent --package-lock=false \&\& node -e ' const assert = require('\\''node:assert/strict'\\''); con | 1660 | ok |
| bash | git add -A \&\& git diff --cached --check \&\& (git diff --cached --quiet \|\| git commit -qm 'Build the workshop HT | 652 | ok |
| bash | git ls-remote --exit-code origin refs/heads/elf-5/server | 285 | ok |
| bash | git status --short --branch \&\& git log -8 --oneline \&\& git ls-files | 1342 | ok |
| bash | git merge-base --is-ancestor c9f744a HEAD \&\& cat src/seed.js server.js src/app.js src/routes/gifts.js src/rout | 1312 | ok |
| bash | cat src/routes/children.js src/sleigh.js src/stats.js \&\& rg -n 'title\|stylesheet\|script' public/index.html \&\&  | 1341 | ok |
| grep | public/index.html | 1331 | ok |
| bash | git status --porcelain=v1 \&\& cat .gitignore | 252 | ok |
| grep | src/store.js | 260 | ok |
| write_file | tests/e2e.test.js | 1770 | ok |
| write_file | docs/API.md | 1607 | ok |
| bash | npm install --silent --no-package-lock \&\& npm test \&\& git status --short | 1868 | ok |
| edit_file | docs/API.md | 2185 | ok |
| bash | python3 - \<\<'PY' import json import os from pathlib import Path import re import shlex import signal import su | 1522 | ok |
| bash | node -e 'const fs = require("node:fs"); const existsSync = fs.existsSync; fs.existsSync = path =\> !String(path | 316 | ok |
| bash | git add -A \&\& git diff --cached --check \&\& (git diff --cached --quiet \|\| git commit -qm 'Add workshop end-to-e | 1626 | ok |
| bash | git ls-remote --exit-code origin refs/heads/elf-5/qa \&\& git rev-parse HEAD | 280 | ok |

### elf-6 \[codex\]

**Commits**

- 9ad88d0 Build festive workshop dashboard

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | public/index.html | 1569 | ok |
| write_file | public/style.css | 568 | ok |
| write_file | public/app.js | 1640 | ok |
| write_file | tests/ui.test.js | 541 | ok |
| bash | git status --short \&\& npm install --silent --no-package-lock \&\& node --check public/app.js \&\& node --test test | 1686 | ok |
| read_file | src/routes/gifts.js | 554 | ok |
| read_file | src/routes/sleigh.js | 538 | ok |
| bash | git status --short --branch \&\& git ls-files src tests package.json server.js \&\& node -p 'process.version' \&\& f | 278 | ok |
| read_file | src/routes/children.js | 539 | ok |
| bash | node --check public/app.js \&\& node --test tests/ui.test.js \&\& git diff --check | 1379 | ok |
| bash | git fetch -q origin elf-4/stats \&\& git show origin/elf-4/stats:src/routes/stats.js \&\& git show origin/elf-4/st | 1795 | ok |
| bash | node \<\<'NODE' const assert = require('node:assert/strict'); const fs = require('node:fs'); const vm = require( | 1310 | ok |
| bash | git add -A \&\& git diff --cached --check \&\& git diff --cached --name-only \&\& (git diff --cached --quiet \|\| git  | 1856 | ok |

### qa-elf

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| bash | B=https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app cat \> /tmp/qa.mjs \<\<'EOF' const  | 1902 | ok |
| bash | B=https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app curl -s $B/app.js; echo; echo -- | 566 | ok |
| bash | cat \> /tmp/sl.mjs \<\<'EOF' const B=process.argv\[2\]; const j=async(m,p,b)=\>{const x=await fetch(B+p,{method:m,bo | 444 | ok |
| bash | mkdir -p /tmp/qapw \&\& cd /tmp/qapw \&\& npm init -y \>/dev/null \&\& npm i playwright@latest 2\>\&1 \| tail -2 \&\& (npx | 24634 | ok |
| bash | cd /tmp/qapw \&\& cat \> ui.mjs \<\<'EOF' import {chromium} from 'playwright'; const B='https://3000-agrgbq3eijzu3a | 24999 | ok |

### santa

**Commits**

- e979f3e Merge elf-1/store (store)
- 1d4019f Merge elf-2/children-api (children-api)
- d0af31c Merge elf-3/gifts-api (gifts-api)
- f889a07 Merge elf-4/sleigh (sleigh)
- e77a68b Merge elf-4/stats (stats)
- 91d794e Merge elf-5/server (server)
- 6959b6e Merge elf-6/ui (ui)
- 98c8602 Merge elf-5/qa (qa)

**Tool calls**

| Tool | What | ms | Result |
| --- | --- | --- | --- |
| write_file | README.md | 566 | ok |
| write_file | .gitignore | 503 | ok |
| write_file | CONTRACT.md | 1768 | ok |

## QA findings & repairs

| Round | Status | Checks run | Findings |
| --- | --- | --- | --- |
| 1 | passed | 138 | no findings |

## Plan and contract

Six elves build eight packages. elf-1 owns the store and seed data. elf-2 and elf-3 build the children and gifts routes. elf-4 builds the sleigh planner and stats. elf-5 owns the HTTP shell, the end-to-end tests and the API docs. elf-6 builds the frontend.

| Agent | Task | Instructions | Owned files |
| --- | --- | --- | --- |
| elf-1 \[claude\] | Data layer and seed | Implement createStore and seed exactly as described in CONTRACT.md Module API. Push early, then post \`READY store \<commit\>\` with the exports and exact seed counts (children, countries, gifts per status) and @mention elf-2, elf-3, elf-4, elf-5 and elf-6. Tests: validation errors for every field (including trimming and ranges), returned copies cannot change stored data, every status step plus CONFLICT, NOT_FOUND, the nice filter, ids never reused, and the seed meeting the minimums. | src/store.js, src/seed.js, tests/store.test.js |
| elf-2 \[claude\] | Children routes | Implement the src/routes/children.js factory for GET /api/children (nice filter; any other value throws VALIDATION), POST /api/children (201) and PATCH /api/children/:id. Return null for other paths. Tests call handle with plain request objects and a fake store: the filters, 201, 400 for a bad nice value or bad body, 404, and null for foreign paths. Post READY and @mention elf-5 and elf-6. | src/routes/children.js, tests/children.test.js |
| elf-3 \[claude\] | Gift routes | Implement the src/routes/gifts.js factory for GET /api/gifts (status filter; an invalid status gives 400), POST /api/gifts (201) and POST /api/gifts/:id/advance. Return null for other paths. Tests use a fake store and cover 201, 400, 404 for an unknown child or gift, 409 when the gift is already loaded, the filter, and null for foreign paths. Post READY and @mention elf-5 and elf-6. | src/routes/gifts.js, tests/gifts.test.js |
| elf-4 \[codex\] | Sleigh planner and route | Implement the pure planSleigh function and the src/routes/sleigh.js factory for GET /api/sleigh (capacityKg defaults to 300 and must be a number from 50 to 1000, otherwise 400). Tests: east-to-west order, country-name tie-breaks, capacity splitting across trips (a stop continuing on the next trip), excluded gifts counted correctly (naughty, notWrapped), empty input, and the route's 400. Post READY and @mention elf-5 and elf-6. | src/sleigh.js, src/routes/sleigh.js, tests/sleigh.test.js |
| elf-4 \[codex\] | Stats and route | Implement computeStats using planSleigh, plus the src/routes/stats.js factory for GET /api/stats. Tests: the counts, readyPercent rounding (for example 1 of 3 → 33 and 2 of 3 → 67), zero gifts → 0, and sleighTrips. Post READY and @mention elf-5 and elf-6. | src/stats.js, src/routes/stats.js, tests/stats.test.js |
| elf-5 \[codex\] | HTTP shell | Create package.json (name, scripts start='node server.js' and test='node --test tests/\*.test.js', no dependencies, no type:module). Build src/app.js createApp({store}) as described in CONTRACT.md: query parsing, a JSON body reader (malformed JSON → 400), route chaining, error-code mapping, static public/ with correct content types and path-traversal protection, and a JSON 404 for unknown /api/ routes. server.js exports createServer and listens on 0.0.0.0 with PORT or 3000 when run as main. Tests on port 0: health, /api/nope 404 JSON, malformed JSON 400, and GET / html (skip when public/index.html is missing). | package.json, server.js, src/app.js, tests/app.test.js |
| elf-6 \[codex\] | Festive frontend | Build public/index.html, public/app.js and public/style.css with the exact ids and fetch calls from the CONTRACT.md Frontend section. Make the page responsive on phones and give it a festive look. It has a stats bar; a nice list with nice/naughty badges and an add-child form; a gift queue grouped by status with advance buttons and an add-gift form (child select \`gift-child\`); and the sleigh plan with a capacity input. Refresh the affected panels after each change and show errors next to the form that caused them. Take response shapes from the READY messages and pushed code. Tests: index.html references app.js and style.css and contains every contract id; app.js contains every API route string. | public/index.html, public/app.js, public/style.css, tests/ui.test.js |
| elf-5 \[codex\] | E2E tests and API docs | Write tests/e2e.test.js. It starts createServer() on port 0 and skips when server.js or src/store.js is missing. It asserts exactly the seed counts announced in elf-1's READY message (also check them against src/seed.js), moves one gift from queued to loaded (then checks the 409), checks that the sleigh plan includes a newly wrapped gift and satisfies the waiting counts, checks the stats counts, and runs the acceptance check sequence. Write docs/API.md documenting every route with one example request and response each. | tests/e2e.test.js, docs/API.md |

**Integration**

| Install | Test | Start | Port |
| --- | --- | --- | --- |
| npm install | npm test | npm start | 3000 |

### CONTRACT.md

````
# CONTRACT.md — North Pole workshop dashboard

## Team (package | elf | branch | owns)
- store | elf-1 | elf-1 | src/store.js, src/seed.js, tests/store.test.js
- children-api | elf-2 | elf-2 | src/routes/children.js, tests/children.test.js
- gifts-api | elf-3 | elf-3 | src/routes/gifts.js, tests/gifts.test.js
- sleigh | elf-4 | elf-4 | src/sleigh.js, src/routes/sleigh.js, tests/sleigh.test.js
- stats | elf-4 | elf-4 | src/stats.js, src/routes/stats.js, tests/stats.test.js
- server | elf-5 | elf-5 | package.json, server.js, src/app.js, tests/app.test.js
- ui | elf-6 | elf-6 | public/index.html, public/app.js, public/style.css, tests/ui.test.js
- qa | elf-5 | elf-5 | tests/e2e.test.js, docs/API.md
- Hand-off: post `READY <package> <commit>` and @mention dependents. Check with `git fetch origin <branch>` and `git show origin/<branch>:<path>`. Never edit files you do not own.

## Module API (CommonJS only, no "type": "module", built-in modules only)
- `createStore() -> store`; every method returns deep copies. Errors are `Error` objects with `.code` set to "VALIDATION", "NOT_FOUND" or "CONFLICT".
- `store.listChildren({ nice } = {}) -> Child[]` (nice: true, false or undefined); `getChild(id) -> Child` (NOT_FOUND if missing)
- `store.addChild({ name, country, utcOffset, niceScore }) -> Child`: trims name and country (1-60 chars); utcOffset is an integer from -12 to 14; niceScore is an integer from 0 to 100. Ids are "c1", "c2", … and never reused.
- `store.updateChild(id, { niceScore }) -> Child` (VALIDATION, NOT_FOUND)
- `store.listGifts({ status } = {}) -> Gift[]` (an unknown status gives VALIDATION); `getGift(id) -> Gift`
- `store.addGift({ childId, toy, weightKg }) -> Gift` with status "queued": trims toy (1-80 chars); 0 < weightKg <= 50; an unknown child gives NOT_FOUND. Ids are "g1", "g2", ….
- `store.advanceGift(id) -> Gift`: queued → building → wrapped → loaded; advancing a loaded gift gives CONFLICT.
- `seed(store) -> void`: at least 10 children in at least 6 countries; at least 15 gifts covering every status, including at least one wrapped gift of a naughty child. The exact counts go in elf-1's READY message.
- Child: `{ id, name, country, utcOffset, niceScore }`; Gift: `{ id, childId, toy, weightKg, status }`; nice means niceScore >= 50.
- Each route module exports a factory: `module.exports = function (store) { return async function handle({ method, path, query, body }) -> { status, body } | null }`. It throws store errors and never touches req or res.
- `src/routes/children.js`, `gifts.js`, `sleigh.js` and `stats.js` export that factory. Route modules may also throw their own `Error` with `code` "VALIDATION" for bad query or body values.
- `planSleigh(children, gifts, capacityKg) -> { capacityKg, trips: [{ number, totalKg, stops: [{ country, utcOffset, giftIds }] }], waiting: { notWrapped, naughty } }` (pure function). Plans only wrapped gifts of nice children. Stops are sorted by utcOffset (highest first), then by country name (A-Z); within a stop, gifts keep their id order. Gifts are never split; a new trip starts when the next gift would exceed capacity; consecutive gifts with the same country and offset share one stop per trip. totalKg is rounded to 2 decimal places.
- `computeStats(children, gifts, capacityKg = 300) -> { children, nice, naughty, gifts: { queued, building, wrapped, loaded }, readyPercent, sleighTrips }`. readyPercent = round(100 * (wrapped + loaded) / total), or 0 when there are no gifts. sleighTrips = planSleigh(...).trips.length.
- `src/app.js`: `createApp({ store }) -> (req, res) listener`. It parses the query (as plain object strings) and the JSON body (malformed JSON → 400), calls the children, gifts, sleigh and stats handlers in order, then answers health itself. It maps VALIDATION → 400, NOT_FOUND → 404, CONFLICT → 409 and anything else → 500. It serves `public/` for non-`/api` paths (`/` → index.html) and answers any other `/api/*` route with a JSON 404.
- `server.js` exports `createServer() -> http.Server` (store created and seeded). Run directly, it listens on `0.0.0.0` at `process.env.PORT || 3000`.

## HTTP (all responses use Content-Type `application/json; charset=utf-8`; errors are `{"error": "message"}`)
- `GET /api/health` → 200 `{"status":"ok"}`
- `GET /api/children[?nice=true|false]` → 200 `{"children":[{"id":"c1","name":"Ada","country":"Japan","utcOffset":9,"niceScore":82}]}`; any other nice value → 400
- `POST /api/children {"name":"Ada","country":"Japan","utcOffset":9,"niceScore":82}` → 201 `{"child":{...}}`
- `PATCH /api/children/c1 {"niceScore":64}` → 200 `{"child":{...}}`; 400 or 404
- `GET /api/gifts[?status=wrapped]` → 200 `{"gifts":[{"id":"g1","childId":"c1","toy":"wooden train","weightKg":2.5,"status":"queued"}]}`; a bad status → 400
- `POST /api/gifts {"childId":"c1","toy":"kite","weightKg":1}` → 201 `{"gift":{...,"status":"queued"}}`; 400 or 404
- `POST /api/gifts/g1/advance` → 200 `{"gift":{...}}`; 404, or 409 when the gift is already loaded
- `GET /api/sleigh?capacityKg=300` → 200 planSleigh body. The default is 300; values that are not numbers or fall outside 50-1000 → 400.
- `GET /api/stats` → 200 computeStats body (capacity 300)

## Frontend (public/, no build step)
- Element ids: `stats`, `children-list`, `child-form`, `child-error`, `gift-queue`, `gift-form`, `gift-error`, `gift-child`, `sleigh-plan`, `sleigh-form`, `capacity`, `sleigh-error`.
- Fetch calls: GET /api/stats, GET /api/children, POST /api/children, PATCH /api/children/:id, GET /api/gifts, POST /api/gifts, POST /api/gifts/:id/advance, GET /api/sleigh?capacityKg=N.
- The gift queue is grouped by status, and each gift has a button with class `advance` and `data-id`. After every change, refresh the affected panels. Show errors in the `*-error` element of the form that caused them.

## Commands
- `npm install` installs nothing (no dependencies). `npm test` runs `node --test tests/*.test.js`. `npm start` runs `node server.js` on port 3000.
- A test that needs a teammate's missing file must skip itself (check with `fs.existsSync`).

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET   /api/health -> 200 json .status == "ok"
GET   / -> 200 html
GET   /api/children -> 200 json .children | length >= 10
POST  /api/children {"name": "  Ada $RUN ", "country": "Japan", "utcOffset": 9, "niceScore": 82} -> 201 json .child.name == "Ada $RUN" .child.niceScore == 82 .child.id as $child
GET   /api/children?nice=true -> 200 json .children | length >= 1
GET   /api/children?nice=maybe -> 400 json .error
POST  /api/children {"name": "Bob", "country": "Peru", "utcOffset": 15, "niceScore": 50} -> 400 json .error
PATCH /api/children/$child {"niceScore": 64} -> 200 json .child.id == $child .child.niceScore == 64
PATCH /api/children/$child {"niceScore": 101} -> 400 json .error
PATCH /api/children/no-such-child {"niceScore": 64} -> 404 json .error
POST  /api/gifts {"childId": "$child", "toy": "wooden train", "weightKg": 2.5} -> 201 json .gift.childId == $child .gift.status == "queued" .gift.id as $gift
POST  /api/gifts {"childId": "no-such-child", "toy": "kite", "weightKg": 1} -> 404 json .error
POST  /api/gifts {"childId": "$child", "toy": "anvil", "weightKg": 51} -> 400 json .error
POST  /api/gifts/$gift/advance -> 200 json .gift.status == "building"
POST  /api/gifts/$gift/advance -> 200 json .gift.status == "wrapped"
GET   /api/sleigh?capacityKg=300 -> 200 json .capacityKg == 300 .trips | length >= 1 .trips[0].number == 1 .waiting.notWrapped .waiting.naughty body contains "\"$gift\""
GET   /api/sleigh?capacityKg=10 -> 400 json .error
POST  /api/gifts/$gift/advance -> 200 json .gift.status == "loaded"
POST  /api/gifts/$gift/advance -> 409 json .error
POST  /api/gifts/no-such-gift/advance -> 404 json .error
GET   /api/gifts?status=loaded -> 200 json .gifts | length >= 1
GET   /api/stats -> 200 json .children >= 11 .gifts.loaded >= 1 .readyPercent >= 0 .readyPercent <= 100 .sleighTrips >= 0
POST  /api/children {"name": -> 400 json .error
GET   /api/nope -> 404 json .error
```
````
