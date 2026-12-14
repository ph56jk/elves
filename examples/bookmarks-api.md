# URL bookmark API

Build a tiny bookmark keeper: a JSON API that stores links with tags, filters and searches them, and counts the tags — plus a small page that uses it. The interesting part is the query logic, so it lives in a pure store module of its own.

> Not yet run live: this task has no measured results yet (`docs/RESULTS.md` covers `secret-santa.md`, `todo-api.md` and `north-pole.md`); its acceptance checks are verified offline only.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory.

## Bookmarks

A bookmark is `{ "id": 1, "url": "https://example.com/docs", "title": "Example docs", "tags": ["docs", "node"], "starred": false, "createdAt": "..." }`:

- `id` is a sequential integer starting at 1; `createdAt` is an ISO-8601 UTC timestamp.
- `url` is trimmed, must be a valid `http:` or `https:` URL of at most 2048 characters, and must be unique: creating or patching a bookmark so that its URL exactly matches another bookmark's URL is a 409.
- `title` is trimmed, 1-200 characters.
- `tags` is optional and defaults to `[]`. Every tag is trimmed and lowercased; it must then match `^[a-z0-9][a-z0-9-]*$` and be at most 30 characters, or the whole request is a 400. Duplicates are dropped, keeping the first occurrence. At most 10 tags per bookmark.
- `starred` is optional, a boolean, and defaults to `false`. Any other type is a 400.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`), except HTTP 204, which has no body. Errors are `{ "error": "..." }`: HTTP 400 for invalid input or malformed JSON, 404 for unknown bookmark ids and unknown `/api/` routes, 409 for a duplicate URL.

- `GET /api/health` returns `{ "status": "ok" }`.
- `POST /api/bookmarks` accepts `{ "url", "title", "tags", "starred" }` and returns HTTP 201 `{ "bookmark": ... }`.
- `GET /api/bookmarks` returns `{ "bookmarks": [...], "total": 3, "page": 1, "pages": 2, "perPage": 2 }`, newest first (highest id first). Query parameters, combined with AND:
  - `tag`: only bookmarks carrying that tag, exactly as stored;
  - `q`: only bookmarks whose title or url contains the value, ignoring case;
  - `starred=true` or `starred=false`; any other value is a 400;
  - `page` (default 1) and `perPage` (default 20, at most 50): integers, written as plain digits. A `page` below 1 or a `perPage` outside 1-50 or not a number is a 400. `total` counts every match before pagination and `pages` is `total` divided by `perPage`, rounded up. Asking for a page beyond `pages` is not an error: the bookmarks list is simply empty.
- `GET /api/bookmarks/:id` returns `{ "bookmark": ... }` or HTTP 404.
- `PATCH /api/bookmarks/:id` accepts a JSON object containing any of `url`, `title`, `tags`, `starred`, validates them as on creation (including the URL uniqueness rule) and returns `{ "bookmark": ... }`. Reject empty patch objects with HTTP 400.
- `DELETE /api/bookmarks/:id` returns HTTP 204 when deleted and HTTP 404 when the id does not exist.
- `GET /api/tags` returns `{ "tags": [{ "tag": "docs", "count": 3 }, ...] }`: one entry per tag in use, sorted by count descending, ties alphabetical.

`GET /` serves a small, clean page that works on a phone, with plain HTML, CSS and JavaScript and no build step:

- an add form with url and title inputs, a comma-separated tags input and a starred checkbox;
- a search box, one chip per tag (clicking one filters by it) and a starred-only toggle;
- the bookmark list with a star toggle and a delete button on each bookmark, plus simple previous/next pagination controls.

After each change, refresh the affected panels. Show API errors next to the form that caused them.

## Suggested work packages (3 elves)

| Package | Owns | Depends on |
|---|---|---|
| `store` | `src/store.js` (the pure data layer: validation, filtering, pagination, tag counts), `tests/store.test.js` | none |
| `api` | `package.json`, `server.js`, `src/app.js`, `tests/api.test.js` | `store` |
| `ui` | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `api` |

`src/store.js` exports `createStore()`. The store object has `add(input)`, `get(id)`, `patch(id, changes)`, `remove(id)`, `query({ tag, q, starred, page, perPage })` and `tagCounts()`. It returns copies, so callers cannot change stored data by accident, and it never touches `req` or `res`, so it can be unit-tested with plain objects.

## Tests required

Write `node:test` tests for every package:

- `store`: url validation and uniqueness, title trimming, tag normalisation (lowercasing, dedupe order, bad characters, too many tags), the combined `tag`/`q`/`starred` filters, pagination arithmetic (exact multiples, partial last page, beyond the end, `total` and `pages`), tag-count ordering, and the copies-not-references rule.
- `api`: every route over HTTP, query-parameter validation (`page=0`, `perPage=51`, `starred=maybe`, `page=abc`), malformed JSON, the 409 on create and on patch, empty patches, unknown ids, and response content types. Start the server on an ephemeral port and use `fetch`.
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls `/api/bookmarks` and `/api/tags`.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET    /api/health -> 200 json .status == "ok"
GET    / -> 200 html
POST   /api/bookmarks {"url": "https://example.com/docs?run=$RUN", "title": "  Example docs $RUN  ", "tags": ["Docs", "node", "docs"], "starred": true} -> 201 json .bookmark.title == "Example docs $RUN" .bookmark.tags == ["docs", "node"] .bookmark.starred == true .bookmark.id as $first
POST   /api/bookmarks {"url": "https://example.com/docs?run=$RUN", "title": "duplicate $RUN"} -> 409 json .error
POST   /api/bookmarks {"url": "https://example.com/api?run=$RUN", "title": "API reference $RUN", "tags": ["docs", "api"]} -> 201 json .bookmark.tags == ["docs", "api"] .bookmark.starred == false .bookmark.id as $second
POST   /api/bookmarks {"url": "https://example.com/blog?run=$RUN", "title": "Blog $RUN"} -> 201 json .bookmark.tags == [] .bookmark.id as $third
GET    /api/bookmarks/$first -> 200 json .bookmark.id == $first .bookmark.url == "https://example.com/docs?run=$RUN" .bookmark.createdAt matches "^[0-9]{4}-[0-9]{2}-[0-9]{2}T"
GET    /api/bookmarks?q=$RUN -> 200 json .total == 3 .bookmarks | length == 3 .bookmarks[0].id == $third .bookmarks[1].id == $second .bookmarks[2].id == $first
GET    /api/bookmarks?q=$RUN&tag=docs -> 200 json .total == 2 .bookmarks[0].id == $second .bookmarks[1].id == $first
GET    /api/bookmarks?q=$RUN&starred=true -> 200 json .total == 1 .bookmarks[0].id == $first
GET    /api/bookmarks?q=$RUN&perPage=2&page=2 -> 200 json .total == 3 .pages == 2 .page == 2 .perPage == 2 .bookmarks | length == 1 .bookmarks[0].id == $first
GET    /api/bookmarks?q=$RUN&perPage=2&page=3 -> 200 json .total == 3 .bookmarks | length == 0
GET    /api/bookmarks?page=0 -> 400 json .error
GET    /api/bookmarks?perPage=51 -> 400 json .error
GET    /api/bookmarks?starred=maybe -> 400 json .error
GET    /api/tags -> 200 json .tags | length >= 3 body contains "\"docs\"" body contains "\"api\""
PATCH  /api/bookmarks/$third {"starred": true, "tags": ["reading"]} -> 200 json .bookmark.starred == true .bookmark.tags == ["reading"] .bookmark.title == "Blog $RUN"
PATCH  /api/bookmarks/$first {"url": "https://example.com/api?run=$RUN"} -> 409 json .error
PATCH  /api/bookmarks/$first {} -> 400 json .error
PATCH  /api/bookmarks/$first {"tags": ["valid", "bad tag!"]} -> 400 json .error
PATCH  /api/bookmarks/$first {"starred": "yes"} -> 400 json .error
PATCH  /api/bookmarks/999999 {"starred": true} -> 404 json .error
POST   /api/bookmarks {"url": "ftp://example.com/x", "title": "bad scheme"} -> 400 json .error
POST   /api/bookmarks {"url": "https://example.com/x", "title": "   "} -> 400 json .error
POST   /api/bookmarks {"url": -> 400 json .error
GET    /api/bookmarks/999999 -> 404 json .error
DELETE /api/bookmarks/$second -> 204
GET    /api/bookmarks/$second -> 404 json .error
DELETE /api/bookmarks/$second -> 404 json .error
GET    /api/bookmarks?q=$RUN -> 200 json .total == 2 .bookmarks[0].id == $third .bookmarks[1].id == $first
GET    /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
