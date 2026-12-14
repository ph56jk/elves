# Markdown notes app

Build a small notes app where every note is written in a tiny Markdown subset and rendered to safe HTML on the server, with no rendering library: the team writes the renderer itself.

> Not yet run live: this task has no measured results yet (`docs/RESULTS.md` covers `secret-santa.md`, `todo-api.md` and `north-pole.md`); its acceptance checks are verified offline only.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory.

## The Markdown subset

`src/markdown.js` exports `renderMarkdown(source)`, which takes a string and returns an HTML string. These rules are exact: the unit tests and the acceptance checks compare whole HTML strings.

- First escape the source: `&` becomes `&amp;`, `<` becomes `&lt;`, `>` becomes `&gt;`. Raw HTML in a note must never reach the output, so `<script>alert(1)</script>` renders as text, not markup.
- Split the source into lines. Blank lines (empty or only whitespace) separate blocks. Consecutive non-blank lines of the same kind form one block:
  - A heading line starts with 1 to 3 `#` characters followed by a space. The heading text is the rest of the line, trimmed. `# text` renders as `<h1>text</h1>`, `## text` as `<h2>text</h2>`, `### text` as `<h3>text</h3>`. A heading is always a block of its own, even without blank lines around it. `#### four` or `#nospace` is an ordinary paragraph line.
  - A fenced code block runs from a line that is exactly three backticks to the next such line (or to the end of the source when there is none). The lines between the fences render as `<pre><code>line1\nline2</code></pre>`: escaped, joined with `\n`, no inline formatting, no trailing newline.
  - A line starting with `- ` is a list item. Consecutive items form one `<ul><li>one</li><li>two</li></ul>` with nothing between the `<li>` elements.
  - Anything else is a paragraph: `<p>lines joined by \n</p>`.
- Blocks are joined with a single `\n` in the output. The output has no leading or trailing whitespace. Empty source renders as the empty string.
- Inline formatting applies inside headings, list items and paragraphs, in this order, never nested:
  - `` `code` `` renders as `<code>code</code>` (escaped, no formatting inside);
  - `**bold**` renders as `<strong>bold</strong>`;
  - `*italic*` renders as `<em>italic</em>`;
  - `[label](url)` renders as `<a href="url">label</a>` when the url starts with `http://` or `https://`, with `"` in the url written as `&quot;`; any other url renders the whole `[label](url)` source literally.
- Unmatched markers (a `**` or `` ` `` without a closing partner) render literally. Formatting never nests: inside a code, bold or italic span no further formatting is applied.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`), except HTTP 204, which has no body. Errors are `{ "error": "..." }`: HTTP 400 for invalid input or malformed JSON, and 404 for unknown note ids and unknown `/api/` routes.

- `GET /api/health` returns `{ "status": "ok" }`.
- `POST /api/render` accepts `{ "markdown": "..." }` (a string of at most 10,000 characters; anything else is a 400) and returns HTTP 200 `{ "html": "..." }` with the rendered subset HTML. This endpoint is stateless.
- `POST /api/notes` accepts `{ "title": "...", "body": "..." }`. Both are trimmed; the title must be 1-120 characters and the trimmed body 1-10,000. Returns HTTP 201 `{ "note": { "id", "title", "body", "html", "createdAt", "updatedAt" } }` with integer ids starting at 1, `body` stored trimmed, `html` the rendered body, and `createdAt`/`updatedAt` equal ISO-8601 UTC timestamps.
- `GET /api/notes` returns `{ "notes": [...] }`, newest first, every note in full.
- `GET /api/notes/:id` returns `{ "note": ... }` or HTTP 404.
- `PATCH /api/notes/:id` accepts a JSON object containing `title` and/or `body`, validates them as on creation, re-renders `html`, refreshes `updatedAt` and returns `{ "note": ... }`. Reject empty patch objects with HTTP 400.
- `DELETE /api/notes/:id` returns HTTP 204 when deleted and HTTP 404 when the id does not exist. Non-numeric ids are 404, not 400.

`GET /` serves a clean, responsive single page that works on a phone, with plain HTML, CSS and JavaScript and no build step:

- the list of notes, newest first, each showing its title and rendered HTML, with edit and delete buttons;
- an editor with a title input, a large textarea for the Markdown source and a save button;
- a live preview next to the editor that re-renders through `POST /api/render` as the user types (debounced, not on every keystroke).

After each change, refresh the affected panels. Show API errors next to the form that caused them.

## Suggested work packages (3 elves)

| Package | Owns | Depends on |
|---|---|---|
| `markdown` | `src/markdown.js` (the pure renderer), `tests/markdown.test.js` | none |
| `api` | `package.json`, `server.js`, `src/store.js`, `src/app.js`, `tests/api.test.js` | `markdown` |
| `ui` | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `api` |

## Tests required

Write `node:test` tests for every package:

- `markdown`: exact output for headings, paragraphs of several lines, lists, fenced code (including an unclosed fence), inline code, bold, italic, links with allowed and disallowed schemes, unmatched markers, no nesting, and the escaping of `<script>`, `&` and quotes in link urls.
- `api`: the render endpoint (valid, wrong type, overlong), note creation with trimming, reading, patching with re-render, deleting, validation failures, malformed JSON, unknown ids and non-numeric ids, and response content types. Start the server on an ephemeral port and use `fetch`.
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls `/api/render` and the note endpoints.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET   /api/health -> 200 json .status == "ok"
GET   / -> 200 html
POST  /api/render {"markdown": "# Hello $RUN"} -> 200 json .html == "<h1>Hello $RUN</h1>"
POST  /api/render {"markdown": "**bold** and *italic* and `code`"} -> 200 json .html == "<p><strong>bold</strong> and <em>italic</em> and <code>code</code></p>"
POST  /api/render {"markdown": "[elves](https://example.com/docs)"} -> 200 json .html == "<p><a href=\"https://example.com/docs\">elves</a></p>"
POST  /api/render {"markdown": "[bad](ftp://example.com/file)"} -> 200 json .html == "<p>[bad](ftp://example.com/file)</p>"
POST  /api/render {"markdown": "<script>alert(1)</script>"} -> 200 json .html == "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"
POST  /api/render {"markdown": "- one\n- two"} -> 200 json .html == "<ul><li>one</li><li>two</li></ul>"
POST  /api/render {"markdown": "##nospace"} -> 200 json .html == "<p>##nospace</p>"
POST  /api/render {"markdown": "line one\nline two"} -> 200 json .html == "<p>line one\nline two</p>"
POST  /api/render {"markdown": 42} -> 400 json .error
POST  /api/render {"markdown": -> 400 json .error
POST  /api/notes {"title": "  shopping $RUN  ", "body": "# List\n\n- milk\n- **coffee**"} -> 201 json .note.title == "shopping $RUN" .note.body == "# List\n\n- milk\n- **coffee**" .note.html == "<h1>List</h1>\n<ul><li>milk</li><li><strong>coffee</strong></li></ul>" .note.createdAt matches "^[0-9]{4}-[0-9]{2}-[0-9]{2}T" .note.id as $id
GET   /api/notes/$id -> 200 json .note.id == $id .note.updatedAt == .note.createdAt
PATCH /api/notes/$id {"body": "- tea"} -> 200 json .note.html == "<ul><li>tea</li></ul>" .note.title == "shopping $RUN"
GET   /api/notes -> 200 json .notes | length >= 1 .notes[0].id == $id
POST  /api/notes {"title": "   ", "body": "x"} -> 400 json .error
POST  /api/notes {"title": "no body"} -> 400 json .error
PATCH /api/notes/$id {} -> 400 json .error
PATCH /api/notes/$id {"title": 42} -> 400 json .error
PATCH /api/notes/no-such-id {"title": "x"} -> 404 json .error
DELETE /api/notes/$id -> 204
GET   /api/notes/$id -> 404 json .error
DELETE /api/notes/$id -> 404 json .error
GET   /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
