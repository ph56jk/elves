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
- `GET /api/health` returns `{ "status": "ok" }`; malformed JSON and invalid URLs return HTTP 400 with a JSON error `{ "error": "..." }`.

## Tests required

Write `node:test` tests that run the server on an ephemeral port and use `fetch` with manual redirect handling. Cover valid creation, duplicate-submit behaviour, invalid and overlong URLs, malformed JSON, redirect status and `Location` header, visit counting, unknown codes, the links listing, and the UI being served.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET  /api/health -> 200 json .status == "ok"
GET  / -> 200 html
POST /api/links {"url": "  https://example.com/docs?run=$RUN  "} -> 201 json .url == "https://example.com/docs?run=$RUN" .visits == 0 .code matches "^[A-Za-z0-9]{6}$" .shortUrl matches "/r/[A-Za-z0-9]{6}$" .shortUrl contains .code .code as $code
POST /api/links {"url": "https://example.com/docs?run=$RUN"} -> 200 json .code == $code .visits == 0
GET  /r/$code -> 302 header location == "https://example.com/docs?run=$RUN"
GET  /api/links -> 200 json .links[0].code == $code .links[0].visits == 1 .links[0].url == "https://example.com/docs?run=$RUN" .links[0].createdAt
GET  /r/zzzzzz -> 404
POST /api/links {"url": "ftp://example.com/file"} -> 400 json .error
POST /api/links {"url": "not a url"} -> 400 json .error
POST /api/links {"url": -> 400 json .error
```

Must run with npm install && npm start on port 3000.
