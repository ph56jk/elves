# Pomodoro timer web app

Build a small pomodoro timer that a user runs in a browser: one timer at a time, the classic 25/5 rhythm with a long break after every fourth work phase, and a log of finished pomodoros per task. The server is the source of truth for the timer state, and every timestamp can be passed explicitly, so the whole state machine can be demoed and tested at any speed.

> Not yet run live: this task has no measured results yet (`docs/RESULTS.md` covers `secret-santa.md`, `todo-api.md` and `north-pole.md`); its acceptance checks are verified offline only.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory.

## Timer rules

- Durations are fixed: a work phase is 25 minutes, a short break 5 minutes, a long break 15 minutes.
- The timeline of a timer is one endless sequence: work, short break, work, short break, work, short break, work, long break, then again from the top. The break after work phases 4, 8, 12, ... is the long one; every other break is short. So a timer started at 09:00:00 works 09:00-09:25, breaks 09:25-09:30, works 09:30-09:55, and its first long break runs 10:55-11:10.
- Phases advance by the clock only: there is no pause button. A phase covers the half-open interval `[start, end)`: exactly at a phase's end the next phase has already begun.
- One work phase is one pomodoro. `pomodoro` counts work phases from 1 and never resets: inside a work phase it is that phase's number, during a break it is the number of the work phase that break follows. `completedPomodoros` is the number of work phases that ended at or before the asked-for moment.
- All timestamps are UTC ISO-8601 of the form `YYYY-MM-DDTHH:MM:SSZ`, whole seconds only. Any other shape (for example `yesterday` or `2026-12-14T09:00:00`) is invalid.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`). Errors are `{ "error": "..." }`: HTTP 400 for invalid input or malformed JSON, 404 for unknown `/api/` routes, and 409 for a state conflict.

- `GET /api/health` returns `{ "status": "ok" }`.
- `POST /api/timer/start` accepts `{ "task": "write the report", "startedAt": "2026-12-14T09:00:00Z" }`. `task` is trimmed and must be 1-80 characters. `startedAt` is optional and defaults to the current time. At most one timer may be running: a second start is a 409. Returns HTTP 201 `{ "timer": { "task", "startedAt" } }`.
- `GET /api/timer` returns `{ "timer": null }` when no timer is running. When one is, it returns `{ "timer": { "task", "startedAt", "now", "phase", "pomodoro", "completedPomodoros", "phaseStartedAt", "endsAt", "remainingSeconds" } }`, where `phase` is `"work"`, `"short-break"` or `"long-break"`, `phaseStartedAt` and `endsAt` bound the current phase and `remainingSeconds` is `endsAt` minus `now` in whole seconds. The optional `now` query parameter overrides the current time; a `now` earlier than `startedAt` is a 400.
- `POST /api/timer/stop` accepts an optional `{ "stoppedAt": "..." }` (defaulting to the current time; earlier than `startedAt` is a 400), stops the timer and returns HTTP 200 `{ "summary": { "task", "startedAt", "stoppedAt", "completedPomodoros", "workMinutes" } }`, where `completedPomodoros` counts the work phases that ended at or before `stoppedAt` and `workMinutes` is 25 times that. The pomodoros are added to the log under the task. Stopping with no timer running is a 409.
- `GET /api/stats` returns `{ "pomodoros": 9, "workMinutes": 225, "tasks": [{ "task": "write the report", "pomodoros": 5 }, ...] }`: all-time totals over stopped timers, with one entry per task in the order the tasks were first logged. A timer that is still running contributes nothing yet.

`GET /` serves a clean, responsive single page that works on a phone, with plain HTML, CSS and JavaScript and no build step:

- a task input with a start button while idle, and a stop button while running;
- a big countdown that ticks every second and stays in step with `GET /api/timer` (polled without a `now` parameter), plus a phase badge that is clearly different for work, short break and long break;
- the stats panel: total pomodoros and the per-task list.

After each change, refresh the affected panels. Show API errors next to the element that caused them.

## Suggested work packages (3 elves)

| Package | Owns | Depends on |
|---|---|---|
| `timer` | `src/pomodoro.js` (the pure phase machine), `tests/pomodoro.test.js` | none |
| `api` | `package.json`, `server.js`, `src/store.js` (timer state and the pomodoro log), `src/app.js`, `tests/api.test.js` | `timer` |
| `ui` | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `api` |

`src/pomodoro.js` exports `phaseAt(startedAt, now)`, which takes two millisecond timestamps and returns `{ "phase", "pomodoro", "completedPomodoros", "phaseStartedAt", "endsAt", "remainingSeconds" }` (timestamps in milliseconds), or throws when `now` is earlier than `startedAt`. Everything the API serves comes from this one function.

## Tests required

Write `node:test` tests for every package:

- `timer`: the exact phase boundaries (one second before a phase ends, exactly at its end), the long break after the fourth but not the third work phase, `pomodoro` numbering across the cycle boundary, `remainingSeconds`, and the throw for a `now` before `startedAt`.
- `api`: start conflict, stop conflict, both 400s for bad timestamps, the full state shape at a fixed `now`, stopping at an exact phase boundary, stats before and after a stop, malformed JSON, and JSON 404 for unknown API routes. Start the server on an ephemeral port and use `fetch`.
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls `/api/timer`, `/api/timer/start`, `/api/timer/stop` and `/api/stats`.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET  /api/health -> 200 json .status == "ok"
GET  / -> 200 html
GET  /api/timer?now=2026-12-14T09:00:00Z -> 200 json .timer == null
POST /api/timer/start {"task": "write report $RUN", "startedAt": "2026-12-14T09:00:00Z"} -> 201 json .timer.task == "write report $RUN" .timer.startedAt == "2026-12-14T09:00:00Z"
POST /api/timer/start {"task": "double $RUN", "startedAt": "2026-12-14T09:01:00Z"} -> 409 json .error
GET  /api/timer?now=2026-12-14T09:00:00Z -> 200 json .timer.phase == "work" .timer.pomodoro == 1 .timer.completedPomodoros == 0 .timer.remainingSeconds == 1500 .timer.phaseStartedAt == "2026-12-14T09:00:00Z" .timer.endsAt == "2026-12-14T09:25:00Z"
GET  /api/timer?now=2026-12-14T09:24:59Z -> 200 json .timer.phase == "work" .timer.remainingSeconds == 1
GET  /api/timer?now=2026-12-14T09:25:00Z -> 200 json .timer.phase == "short-break" .timer.pomodoro == 1 .timer.completedPomodoros == 1 .timer.remainingSeconds == 300 .timer.phaseStartedAt == "2026-12-14T09:25:00Z" .timer.endsAt == "2026-12-14T09:30:00Z"
GET  /api/timer?now=2026-12-14T09:30:00Z -> 200 json .timer.phase == "work" .timer.pomodoro == 2 .timer.remainingSeconds == 1500 .timer.phaseStartedAt == "2026-12-14T09:30:00Z" .timer.endsAt == "2026-12-14T09:55:00Z"
GET  /api/timer?now=2026-12-14T10:54:30Z -> 200 json .timer.phase == "work" .timer.pomodoro == 4 .timer.completedPomodoros == 3 .timer.remainingSeconds == 30 .timer.phaseStartedAt == "2026-12-14T10:30:00Z" .timer.endsAt == "2026-12-14T10:55:00Z"
GET  /api/timer?now=2026-12-14T10:55:00Z -> 200 json .timer.phase == "long-break" .timer.pomodoro == 4 .timer.completedPomodoros == 4 .timer.remainingSeconds == 900 .timer.phaseStartedAt == "2026-12-14T10:55:00Z" .timer.endsAt == "2026-12-14T11:10:00Z"
GET  /api/timer?now=2026-12-14T11:10:00Z -> 200 json .timer.phase == "work" .timer.pomodoro == 5 .timer.completedPomodoros == 4 .timer.remainingSeconds == 1500 .timer.phaseStartedAt == "2026-12-14T11:10:00Z" .timer.endsAt == "2026-12-14T11:35:00Z"
GET  /api/timer?now=2026-12-14T08:59:59Z -> 400 json .error
GET  /api/timer?now=yesterday -> 400 json .error
GET  /api/stats -> 200 json .pomodoros as $before
POST /api/timer/stop {"stoppedAt": "2026-12-14T11:40:00Z"} -> 200 json .summary.task == "write report $RUN" .summary.startedAt == "2026-12-14T09:00:00Z" .summary.stoppedAt == "2026-12-14T11:40:00Z" .summary.completedPomodoros == 5 .summary.workMinutes == 125
POST /api/timer/stop {} -> 409 json .error
GET  /api/timer?now=2026-12-14T11:40:00Z -> 200 json .timer == null
GET  /api/stats -> 200 json .pomodoros > $before .tasks[-1].task == "write report $RUN" .tasks[-1].pomodoros == 5
POST /api/timer/start {"task": "   "} -> 400 json .error
POST /api/timer/start {"task": "x", "startedAt": "yesterday"} -> 400 json .error
POST /api/timer/start {"task": -> 400 json .error
GET  /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
