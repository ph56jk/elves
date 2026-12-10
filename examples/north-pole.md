# North Pole workshop dashboard

Build a small dashboard that helps Santa's workshop get every wished-for gift built, wrapped and onto the sleigh before Christmas Eve. This is a larger team task: eight work packages with real dependencies. One package owns the data layer and most others consume it, so the team has to coordinate while it builds.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory and is seeded when the server starts.

## Data model

- Child: `{ "id": "c1", "name": "Ada", "country": "Japan", "utcOffset": 9, "niceScore": 82 }`. `name` and `country` are trimmed, 1-60 characters. `utcOffset` is a whole number from -12 to 14. `niceScore` is an integer from 0 to 100. A child is nice when `niceScore >= 50`.
- Gift: `{ "id": "g1", "childId": "c1", "toy": "wooden train", "weightKg": 2.5, "status": "queued" }`. `toy` is trimmed, 1-80 characters. `weightKg` is greater than 0 and at most 50. `status` only moves forward, one step at a time: `queued`, `building`, `wrapped`, `loaded`.
- Ids are strings created by the data layer and never reused.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`). Errors are `{ "error": "..." }`: HTTP 400 for invalid input or malformed JSON, 404 for unknown ids or unknown `/api/` routes, 409 for an impossible status change.

- `GET /api/health` returns `{ "status": "ok" }`.
- `GET /api/children` returns `{ "children": [...] }`; optional filter `?nice=true` or `?nice=false` (any other value is a 400).
- `POST /api/children` with `{ "name", "country", "utcOffset", "niceScore" }` returns 201 `{ "child": ... }`.
- `PATCH /api/children/:id` with `{ "niceScore": 64 }` returns `{ "child": ... }`.
- `GET /api/gifts` returns `{ "gifts": [...] }`; optional filter `?status=wrapped`.
- `POST /api/gifts` with `{ "childId", "toy", "weightKg" }` returns 201 `{ "gift": ... }` with status `queued`; 404 when the child does not exist.
- `POST /api/gifts/:id/advance` returns `{ "gift": ... }` one status later; 409 when the gift is already `loaded`.
- `GET /api/sleigh?capacityKg=300` returns `{ "capacityKg": 300, "trips": [{ "number": 1, "totalKg": 12.5, "stops": [{ "country": "Japan", "utcOffset": 9, "giftIds": ["g1"] }] }], "waiting": { "notWrapped": 3, "naughty": 1 } }`. The default capacity is 300; allowed values are 50 to 1000.
- `GET /api/stats` returns `{ "children": 12, "nice": 9, "naughty": 3, "gifts": { "queued": 4, "building": 3, "wrapped": 5, "loaded": 3 }, "readyPercent": 53, "sleighTrips": 1 }`, where `readyPercent` is `round(100 * (wrapped + loaded) / gifts)` and 0 when there are no gifts.

Sleigh rules: only `wrapped` gifts of nice children are planned. Stops go east to west: highest `utcOffset` first, because midnight arrives there first; ties are ordered by country name. Fill trips in that order; a gift is never split; start a new trip when the next gift would go over capacity (a country's stop may continue on the next trip). `waiting.notWrapped` counts `queued` and `building` gifts; `waiting.naughty` counts `wrapped` gifts of naughty children.

`GET /` serves a festive, responsive single page that works on a phone:
- a stats bar;
- the nice list with nice/naughty badges and an add-child form;
- the gift queue grouped by status, with an "advance" button on each gift and an add-gift form;
- the sleigh plan with a capacity input.

After each change, refresh the affected panels. Show API errors next to the form that caused them. Use plain HTML, CSS and JavaScript with no build step.

## Module boundaries (CONTRACT.md must spell these out)

- `src/store.js` exports `createStore()`. The store object has `listChildren({ nice })`, `getChild(id)`, `addChild(input)`, `updateChild(id, patch)`, `listGifts({ status })`, `getGift(id)`, `addGift(input)` and `advanceGift(id)`. It returns copies, so callers cannot change stored data by accident. Errors are `Error` objects with a `code` property: `"VALIDATION"`, `"NOT_FOUND"` or `"CONFLICT"`.
- `src/seed.js` exports `seed(store)`, which adds the demo data: at least 10 children in at least 6 countries, and at least 15 gifts covering every status and including at least one wrapped gift of a naughty child.
- Every route module exports one factory that takes the store and returns `async function handle(request)`. Here `request` is `{ method, path, query, body }`, already parsed by the server. `handle` returns `{ status, body }`, or `null` when the request is not for it. Route modules never touch `req` or `res`, so they can be unit-tested with plain objects.
- `src/sleigh.js` exports the pure function `planSleigh(children, gifts, capacityKg)`, which returns the sleigh response body.
- `src/stats.js` exports `computeStats(children, gifts, capacityKg)`, which uses `planSleigh` for `sleighTrips`.
- `src/app.js` exports `createApp({ store })`, which returns the `node:http` request listener. It:
  - parses query strings and JSON bodies;
  - calls the route handlers in turn;
  - maps the error codes to 400, 404 and 409;
  - serves `public/`;
  - answers unknown `/api/` routes with a JSON 404.
- `server.js` creates a store, seeds it, and listens on `0.0.0.0` port 3000; a `PORT` variable overrides the port.
- CONTRACT.md must include the work-package table below, with the elf assigned to each package and its branch name, so everyone knows whom to @mention and which branch to fetch.

## Work packages

| Package | Role | Owns | Depends on |
|---|---|---|---|
| `store` | Data layer | `src/store.js`, `src/seed.js`, `tests/store.test.js` | none |
| `children-api` | API: children and the nice list | `src/routes/children.js`, `tests/children.test.js` | `store` |
| `gifts-api` | API: gift queue and status changes | `src/routes/gifts.js`, `tests/gifts.test.js` | `store` |
| `sleigh` | Algorithm: sleigh planning and its route | `src/sleigh.js`, `src/routes/sleigh.js`, `tests/sleigh.test.js` | `store` |
| `stats` | Reporting: dashboard numbers and their route | `src/stats.js`, `src/routes/stats.js`, `tests/stats.test.js` | `store`, `sleigh` |
| `server` | HTTP shell, static files and npm scripts | `package.json`, `server.js`, `src/app.js`, `tests/app.test.js` | `store`, `children-api`, `gifts-api`, `sleigh`, `stats` |
| `ui` | Frontend | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `children-api`, `gifts-api`, `sleigh`, `stats` |
| `qa` | End-to-end tests and API docs | `tests/e2e.test.js`, `docs/API.md` | `store`, `server` |

## Team size and team mix

The task is designed for 8 elves (`--elves 8`), with one package each. For a smaller team, combine packages:

- 7 elves: give `qa` to the owner of `server`.
- 6 elves: also give `stats` to the owner of `sleigh`.

The packages need different strengths: data modelling, API work, an algorithm, frontend, and testing. Nothing here assumes a particular model or tool: every hand-off goes through CONTRACT.md, git branches and the team chat. So the team can be a mix of agent types.

## How the team coordinates

Everyone starts at the same time, but most packages consume another package. Work like this:

1. **Build against CONTRACT.md first.** Until a dependency has been pushed, unit-test with a small fake that follows the contract. Tests that need a teammate's real file must skip themselves when that file is missing, so your tests pass on your own branch. Run your own tests with `node --test tests/<your test file>`.
2. **The data layer goes first.** The `store` owner pushes `src/store.js` and `src/seed.js` as early as possible, before polishing. Then they post `READY store <commit>` in the chat, listing the exported functions and the exact seed counts (children, countries, gifts per status), and @mention every owner whose package depends on `store`. Every other owner does the same with `READY <package> <commit>` once their exports are pushed.
3. **When a READY message names you, check the real code.** Fetch the owner's branch and read the file:
   - `git fetch origin <branch>`
   - `git show origin/<branch>:<path>`

   If the branch is not visible yet, wait a few seconds and retry. Then reply `@<owner> confirmed <commit>`, or name the exact mismatch so the right person can fix it before the merge. Never copy, edit or commit a file you do not own.
4. **Take facts from the code, not from guesses.** `ui` and `qa` take response shapes and seed counts from the READY messages and the pushed code. `qa` asserts exactly the seed counts that the `store` owner announced.
5. **Do not sit idle.** If a dependency is still missing when your own part is done and tested, say so in the chat, push, and finish. Report only checks you actually ran, and never invent or pre-write messages for teammates.

## Tests required

Write `node:test` tests for every package:

- `store`: validation errors, returned copies, every status step and the `CONFLICT` case, and `NOT_FOUND`.
- `children-api` and `gifts-api`: their handlers called with plain request objects and a fake store, including the 400, 404 and 409 paths and the query filters.
- `sleigh`: east-to-west order and country-name tie-breaks, capacity splitting across trips, excluded and counted gifts (naughty, not wrapped), and empty input.
- `stats`: the counts, `readyPercent` rounding, and zero gifts.
- `server`: health, JSON 404 for unknown API routes, 400 for malformed JSON, and the UI being served (skip what needs missing teammate files).
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls every API route the page needs.
- `qa`: `tests/e2e.test.js` starts the full app on an ephemeral port (and skips when `server.js` or `src/store.js` is missing). It moves one gift from `queued` to `loaded`, and checks the sleigh plan and the stats against the announced seed counts. `docs/API.md` documents every route with one example each.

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

Must run with npm install && npm start on port 3000.
