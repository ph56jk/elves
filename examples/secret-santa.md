# Secret Santa web app

Build a small Secret Santa organizer that a group can open in a browser, fill in together, and use for a live draw.

## Stack

- Node.js 22 or newer, plain JavaScript, and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` must provide `npm start` (runs `server.js`) and `npm test` (runs `node --test`).
- Data may live in memory; no database is needed.

## Behaviour

- `GET /` serves a festive, responsive single-page UI from static files.
- The UI lets the user add and remove participant names before the draw. Require at least 3 and at most 20 non-empty, trimmed names; duplicates are not allowed, ignoring case.
- `POST /api/draw` accepts JSON like `{ "names": ["Ada", "Grace", "Linus"] }`. Use `node:crypto` randomness for the draw and return `{ "pairs": [{ "giver": "Ada", "recipient": "Grace" }] }`.
- Every participant must give exactly once and receive exactly once, and nobody may draw themselves. Return HTTP 400 with a JSON error for malformed JSON or invalid names.
- After a successful draw, the UI shows the givers. Clicking a giver reveals their recipient; a reset button starts over.
- `GET /api/health` returns HTTP 200 with `{ "status": "ok" }`; unknown API routes return HTTP 404 as JSON.

## Tests required

Write `node:test` integration/unit tests that cover name validation, malformed JSON, the health endpoint, the static UI being served, and the draw invariants (no self-draws and every name appears exactly once as giver and once as recipient) over repeated draws.

Must run with npm install && npm start on port 3000.
