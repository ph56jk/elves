# Todo REST API

Build a compact in-memory REST API for managing todos, with machine-tested JSON behaviour and no framework magic.

## Stack

- Node.js 22 or newer, plain JavaScript, and only built-in modules (`node:http` and related core modules).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` must provide `npm start` (runs `server.js`) and `npm test` (runs `node --test`).
- Keep todos in memory. A todo has an integer `id`, a string `title`, a boolean `done`, and an ISO-8601 `createdAt` timestamp.

## Behaviour

- JSON responses use the content type `application/json; charset=utf-8` (except HTTP 204, which has no body).
- `GET /api/health` returns `{ "status": "ok" }`.
- `GET /api/todos` returns `{ "todos": [...] }`; support `?done=true` and `?done=false` filters and reject any other `done` value with HTTP 400.
- `POST /api/todos` accepts `{ "title": "buy wrapping paper" }`, trims the title, requires it to be 1-200 characters, creates a todo with `done: false`, and returns HTTP 201 with `{ "todo": ... }`.
- `GET /api/todos/:id` returns `{ "todo": ... }` or HTTP 404.
- `PATCH /api/todos/:id` accepts a JSON object containing `title` and/or `done`, validates their types, applies the update, and returns `{ "todo": ... }` with the updated todo. Reject empty patch objects with HTTP 400.
- `DELETE /api/todos/:id` returns HTTP 204 when deleted and HTTP 404 when the id does not exist.
- Malformed JSON returns HTTP 400. Unknown API routes return HTTP 404. Error responses are JSON objects with an `error` string.

## Tests required

Write `node:test` tests that start the server on an ephemeral port and use `fetch`. Cover creation, listing, filtering, reading, patching, deleting, validation failures, malformed JSON, unknown ids, and response content types.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET    /api/health -> 200 header content-type == "application/json; charset=utf-8" .status == "ok"
POST   /api/todos {"title": "  buy wrapping paper $RUN  "} -> 201 json .todo.title == "buy wrapping paper $RUN" .todo.done == false .todo.createdAt matches "^[0-9]{4}-[0-9]{2}-[0-9]{2}T" .todo.id as $id
GET    /api/todos/$id -> 200 json .todo.id == $id .todo.title == "buy wrapping paper $RUN"
GET    /api/todos?done=false -> 200 json .todos | length >= 1
PATCH  /api/todos/$id {"done": true} -> 200 json .todo.done == true .todo.title == "buy wrapping paper $RUN"
GET    /api/todos/$id -> 200 json .todo.done == true
GET    /api/todos?done=true -> 200 json .todos | length >= 1
GET    /api/todos?done=maybe -> 400 json .error
PATCH  /api/todos/$id {} -> 400 json .error
PATCH  /api/todos/$id {"done": "yes"} -> 400 json .error
POST   /api/todos {"title": "   "} -> 400 json .error
POST   /api/todos {"title": -> 400 json .error
DELETE /api/todos/$id -> 204
GET    /api/todos/$id -> 404 json .error
DELETE /api/todos/$id -> 404 json .error
GET    /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
