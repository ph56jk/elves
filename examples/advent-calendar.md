# Advent calendar with timed doors

Build a festive online advent calendar: 24 doors that unlock one per day in December, each hiding a small surprise, plus a live countdown to Christmas Eve. Dates and times can always be passed to the API explicitly, so the calendar can be demoed and tested on any day of the year.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory and is seeded when the server starts.

## Calendar rules

- There are exactly 24 doors, numbered 1 to 24. Each door has a `title` (a few words) and a `surprise` (one or two festive sentences: a joke, a fact or a tiny recipe). Seed all 24 with different content.
- "Today" is the `date` query parameter, a calendar date `YYYY-MM-DD`; without it, the current UTC date. A malformed or impossible date (for example `2026-02-30`) is a 400.
- Door `n` is unlocked from December `n` until December 31 of the same year, and locked on every other day. So on `2026-12-05` doors 1-5 are unlocked, on `2026-12-26` all 24 are unlocked, and on `2027-01-02` none is.
- A locked door's `surprise` is never sent to the browser, not even inside a list.
- Every door has a `cheers` counter that starts at 0.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`). Errors are `{ "error": "..." }`: HTTP 400 for an invalid `date` or `now`, 403 for a locked door, and 404 for unknown door numbers (anything that is not an integer from 1 to 24) and unknown `/api/` routes.

- `GET /api/health` returns `{ "status": "ok" }`.
- `GET /api/doors?date=2026-12-05` returns `{ "date": "2026-12-05", "doors": [{ "number": 1, "title": "...", "unlocked": true, "surprise": "...", "cheers": 0 }, ...] }`: all 24 doors in number order. Locked doors have no `surprise` field.
- `GET /api/doors/:n?date=...` returns `{ "door": { "number", "title", "unlocked": true, "surprise", "cheers" } }` for an unlocked door, and HTTP 403 `{ "error": "...", "opensOn": "2026-12-06" }` for a locked one, where `opensOn` is December `n` of the given date's year.
- `POST /api/doors/:n/cheers?date=...` adds one cheer to an unlocked door and returns HTTP 200 `{ "number": 3, "cheers": 4 }`; 403 for a locked door.
- `GET /api/countdown?now=2026-12-20T18:30:00Z` returns `{ "now": "2026-12-20T18:30:00Z", "target": "2026-12-24T00:00:00Z", "days": 3, "hours": 5, "minutes": 30, "seconds": 0, "totalSeconds": 279000 }`. The target is the first Christmas Eve midnight UTC strictly after `now`: at exactly `2026-12-24T00:00:00Z` the target is `2027-12-24T00:00:00Z`. `now` must look like `YYYY-MM-DDTHH:MM:SSZ`; without it, the current time is used. `days`, `hours`, `minutes` and `seconds` split `totalSeconds`.

`GET /` serves a festive, responsive single page that works on a phone, with plain HTML, CSS and JavaScript and no build step:

- a countdown to Christmas Eve at the top that ticks every second (re-synced with `/api/countdown` once a minute);
- a grid of the 24 doors; locked doors show the date they open; clicking an unlocked door flips it open to show its surprise, its cheer count and a "cheer" button;
- a "pretend today is" date input that reloads the doors with `?date=`, so the calendar can be demoed in any month.

## Suggested work packages (3 elves)

| Package | Owns | Depends on |
|---|---|---|
| `calendar` | `src/calendar.js` (pure date rules and countdown maths), `src/doors.js` (the 24 seeded doors and their cheers), `tests/calendar.test.js` | none |
| `api` | `package.json`, `server.js`, `src/app.js`, `tests/api.test.js` | `calendar` |
| `ui` | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `api` |

## Tests required

Write `node:test` tests for every package:

- `calendar`: the unlock rule on November 30, December 1, 24, 25 and 31, and January 1; invalid dates (`2026-02-30`, `2026-13-01`, `yesterday`) and a valid leap day (`2028-02-29`); the countdown one second before Christmas Eve midnight, exactly at it, and across the year boundary.
- `api`: list and single-door responses never contain a locked door's surprise; 403 with `opensOn`; 404 for doors `0`, `25` and `abc`; cheers counting; 400 for a malformed `date` or `now`; JSON 404 for unknown API routes. Start the server on an ephemeral port and use `fetch`.
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls `/api/doors` and `/api/countdown`.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET  /api/health -> 200 json .status == "ok"
GET  / -> 200 html
GET  /api/doors?date=2026-12-05 -> 200 json .date == "2026-12-05" .doors | length == 24 .doors[0].number == 1 .doors[23].number == 24 .doors[4].unlocked == true .doors[4].surprise .doors[5].unlocked == false .doors[5].surprise == null
GET  /api/doors/5?date=2026-12-05 -> 200 json .door.number == 5 .door.unlocked == true .door.title .door.surprise
GET  /api/doors/6?date=2026-12-05 -> 403 json .error .opensOn == "2026-12-06"
GET  /api/doors?date=2026-12-26 -> 200 json .doors[23].unlocked == true .doors[23].surprise
GET  /api/doors?date=2027-01-02 -> 200 json .doors[0].unlocked == false .doors[0].surprise == null
GET  /api/doors/1?date=2027-01-02 -> 403 json .opensOn == "2027-12-01"
GET  /api/doors/25?date=2026-12-05 -> 404 json .error
GET  /api/doors/abc?date=2026-12-05 -> 404 json .error
GET  /api/doors?date=2026-02-30 -> 400 json .error
GET  /api/doors?date=yesterday -> 400 json .error
POST /api/doors/3/cheers?date=2026-12-05 -> 200 json .number == 3 .cheers >= 1 .cheers as $cheers
POST /api/doors/3/cheers?date=2026-12-05 -> 200 json .cheers > $cheers
GET  /api/doors/3?date=2026-12-05 -> 200 json .door.cheers > $cheers
POST /api/doors/9/cheers?date=2026-12-05 -> 403 json .error
GET  /api/countdown?now=2026-12-20T18:30:00Z -> 200 json .now == "2026-12-20T18:30:00Z" .target == "2026-12-24T00:00:00Z" .days == 3 .hours == 5 .minutes == 30 .seconds == 0 .totalSeconds == 279000
GET  /api/countdown?now=2026-12-23T23:59:59Z -> 200 json .target == "2026-12-24T00:00:00Z" .totalSeconds == 1
GET  /api/countdown?now=2026-12-24T00:00:00Z -> 200 json .target == "2027-12-24T00:00:00Z" .days == 365 .totalSeconds == 31536000
GET  /api/countdown?now=2026-12-31T23:59:59Z -> 200 json .days == 357 .hours == 0 .minutes == 0 .seconds == 1 .totalSeconds == 30844801
GET  /api/countdown?now=tomorrow -> 400 json .error
GET  /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
