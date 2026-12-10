# URL shortener with a tiny UI

Build a small URL shortener that creates shareable links, redirects visitors, and shows how often each link was used.

## Stack

- Node.js 22 or newer, plain JavaScript, and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` must provide `npm start` (runs `server.js`) and `npm test` (runs `node --test`).
- Store links in memory; restarting the server may clear them.

## Behaviour

- `GET /` serves a small clean UI with one URL input, a submit button, and a list of created links with their visit counts.
- `POST /api/links` accepts JSON like `{ "url": "https://example.com/docs" }`. Trim the value, allow only valid `http:` or `https:` URLs up to 2048 characters, create a unique six-character alphanumeric code, and return HTTP 201 with `{ "code", "shortUrl", "url", "visits" }`.
- If the exact same trimmed URL is submitted again while the server is running, return HTTP 200 with the existing record instead of creating a duplicate.
- `shortUrl` uses the request host and the form `/r/<code>`.
- `GET /r/<code>` redirects to the stored URL with HTTP 302 and increments that link's visit count. Unknown codes return HTTP 404.
- `GET /api/links` returns `{ "links": [...] }`, newest first, including `code`, `shortUrl`, `url`, `visits`, and `createdAt` for every link.
- The UI uses these API endpoints without a build step, renders existing links, adds newly created links, and shows a clear error when validation fails.
- `GET /api/health` returns `{ "status": "ok" }`; malformed JSON and invalid URLs return HTTP 400 as JSON.

## Tests required

Write `node:test` tests that run the server on an ephemeral port and use `fetch` with manual redirect handling. Cover valid creation, duplicate-submit behaviour, invalid and overlong URLs, malformed JSON, redirect status and `Location` header, visit counting, unknown codes, the links listing, and the UI being served.

Must run with npm install && npm start on port 3000.
