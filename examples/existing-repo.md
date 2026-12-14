# Extend an Existing Node Service (--repo)

Use this task with `--repo <git-url>` to add search, JSON export, health telemetry, and `node:test` coverage on top of an existing HTTP service without breaking its existing routes or package scripts.

Example invocation against an existing Node.js repository (replace with your target public or SSH/HTTPS git URL):

```bash
uv run elves run --task-file examples/existing-repo.md --repo https://github.com/expressjs/express.git --elves 3
```

## Goals

- Keep the repository's existing routes and `package.json` entrypoints intact; run with `npm install && npm start` on `port 3000`.
- Add or wire `GET /api/health` returning HTTP 200 `{ "status": "ok", "service": "existing-repo" }` with `application/json; charset=utf-8`.
- Add `POST /api/notes` accepting `{ "text": "...", "tag": "optional" }` (trim `text`, require 1-240 chars, assign sequential integer `id` and ISO `createdAt`, return HTTP 201 `{ "note": ... }`).
- Add `GET /api/notes` with optional `?q=` case-insensitive substring search and `?tag=` exact filter, plus `GET /api/notes/export` returning downloadable JSON `{ "count": N, "notes": [...] }`.
- Validate bad payloads (empty text, invalid tag types, malformed JSON, unknown ids -> HTTP 400 / 404 with `{ "error": "..." }`).

## Tests required

- Write `node:test` suites (`tests/*.test.js`) starting the server on port `0` (`node --test`).
- Cover health telemetry, note creation/filtering/search, JSON export, validation errors, and unknown routes without mutating files outside owned paths.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET    /api/health -> 200 header content-type == "application/json; charset=utf-8" .status == "ok"
POST   /api/notes {"text": "  Audit existing routes $RUN  ", "tag": "ops"} -> 201 json .note.text == "Audit existing routes $RUN" .note.tag == "ops" .note.id as $id
POST   /api/notes {"text": "Release prep $RUN", "tag": "release"} -> 201 json .note.id as $id2
GET    /api/notes/$id -> 200 json .note.id == $id .note.text == "Audit existing routes $RUN"
GET    /api/notes?q=Audit -> 200 json .notes | length >= 1
GET    /api/notes?tag=ops -> 200 json .notes[0].tag == "ops"
GET    /api/notes/export -> 200 json .count >= 2 .notes | length >= 2
POST   /api/notes {"text": "   "} -> 400 json .error
POST   /api/notes {"text": -> 400 json .error
GET    /api/notes/999999 -> 404 json .error
GET    /api/unknown-route -> 404 json .error
```

Must run with npm install && npm start on port 3000.
