# Secret Santa web app

Build a small Secret Santa organizer that a group can open in a browser, fill in together, and use for a live draw.

## Stack

- Node.js 22 or newer, plain JavaScript, and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` must provide `npm start` (runs `server.js`) and `npm test` (runs `node --test`).
- Data may live in memory; no database is needed.

## Behaviour

- `GET /` serves a festive, responsive single-page UI from static files.
- The UI lets the user add and remove participant names before the draw. Require at least 3 and at most 20 non-empty, trimmed names; duplicates are not allowed, ignoring case. A name that is empty after trimming makes the whole list invalid.
- `POST /api/draw` accepts JSON like `{ "names": ["Ada", "Grace", "Linus"] }`. Use `node:crypto` randomness for the draw and return HTTP 200 with `{ "pairs": [{ "giver": "Ada", "recipient": "Grace" }] }`, using the trimmed names.
- Every participant must give exactly once and receive exactly once, and nobody may draw themselves. Return HTTP 400 with a JSON error `{ "error": "..." }` for malformed JSON or invalid names.
- After a successful draw, the UI shows the givers. Clicking a giver reveals their recipient; a reset button starts over.
- `GET /api/health` returns HTTP 200 with `{ "status": "ok" }`; unknown API routes return HTTP 404 with the same JSON error shape.

## Tests required

Write `node:test` integration/unit tests that cover name validation, malformed JSON, the health endpoint, the static UI being served, and the draw invariants (no self-draws and every name appears exactly once as giver and once as recipient) over repeated draws.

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

Must run with npm install && npm start on port 3000.
