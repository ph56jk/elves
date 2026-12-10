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
- `PATCH /api/todos/:id` accepts a JSON object containing `title` and/or `done`, validates their types, applies the update, and returns the updated todo. Reject empty patch objects.
- `DELETE /api/todos/:id` returns HTTP 204 when deleted and HTTP 404 when the id does not exist.
- Malformed JSON returns HTTP 400. Unknown API routes return HTTP 404. Error responses are JSON objects with an `error` string.

## Tests required

Write `node:test` tests that start the server on an ephemeral port and use `fetch`. Cover creation, listing, filtering, reading, patching, deleting, validation failures, malformed JSON, unknown ids, and response content types.

Must run with npm install && npm start on port 3000.
