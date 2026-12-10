# Holiday bill splitter

Build a small app that splits shared holiday costs (the dinner, the cabin, the gift-exchange budget) fairly between friends and tells everyone who pays whom: in exact cents, with as few transfers as possible.

## Stack

- Node.js 22 or newer, plain JavaScript (CommonJS: `require` and `module.exports`), and only built-in modules (`node:http`, `node:fs`, `node:path`, `node:crypto`, `node:test`, `node:assert`).
- No runtime dependencies; `npm install` may install nothing.
- `package.json` provides `npm start` (runs `server.js`) and `npm test` (runs `node --test tests/*.test.js`).
- All data lives in memory.

## Money rules

- Every amount is an integer number of cents (`amountCents`, from 1 to 10,000,000). Floating-point numbers are never used for money, and a non-integer amount is invalid.
- A group has a `name` (trimmed, 1-80 characters) and 2-12 `members`: trimmed names of 1-40 characters, unique ignoring case. Members keep the order in which they were given.
- An expense has a `payer`, `amountCents`, a `description` (trimmed, 1-80 characters) and `splitAmong`: a non-empty list of distinct members, by default every member in group order. `payer` and `splitAmong` must name members exactly as the group stores them.
- Shares: each of the `n` people in `splitAmong` owes `floor(amountCents / n)` cents, and the remaining cents go one each to the first people of `splitAmong`, in the order given. So 1000 cents split among Ada, Grace and Linus is 334, 333 and 333.
- A member's balance is `netCents = paidCents - owedCents` over all expenses of the group. The balances of a group always add up to 0.
- Settling up: while someone still owes money, the member who owes the most pays the member who is owed the most (ties go to the member listed first in the group), and the transfer is the smaller of the two amounts. This takes at most `members - 1` transfers and leaves every balance at 0.

## HTTP API

All API responses are JSON (`application/json; charset=utf-8`), except HTTP 204, which has no body. Errors are `{ "error": "..." }`: HTTP 400 for invalid input or malformed JSON, and 404 for unknown group or expense ids and unknown `/api/` routes.

- `GET /api/health` returns `{ "status": "ok" }`.
- `POST /api/groups` with `{ "name": "Christmas dinner", "members": ["Ada", "Grace", "Linus"] }` returns HTTP 201 `{ "group": { "id": "...", "name": "Christmas dinner", "members": ["Ada", "Grace", "Linus"] } }`.
- `GET /api/groups/:id` returns `{ "group": { "id", "name", "members" }, "expenses": [...] }`, with expenses in the order they were added.
- `POST /api/groups/:id/expenses` with `{ "payer": "Ada", "amountCents": 3000, "description": "turkey", "splitAmong": ["Ada", "Grace", "Linus"] }` (`splitAmong` is optional) returns HTTP 201 `{ "expense": { "id", "payer", "amountCents", "description", "splitAmong", "shares": { "Ada": 1000, "Grace": 1000, "Linus": 1000 } } }`.
- `DELETE /api/groups/:id/expenses/:expenseId` returns HTTP 204.
- `GET /api/groups/:id/balances` returns `{ "balances": [{ "member": "Ada", "paidCents": 3000, "owedCents": 1334, "netCents": 1666 }, ...] }` in member order.
- `GET /api/groups/:id/settle` returns `{ "transfers": [{ "from": "Linus", "to": "Ada", "cents": 883 }, ...] }` in the order the settling rule produces them.

`GET /` serves a festive, responsive single page that works on a phone, with plain HTML, CSS and JavaScript and no build step:

- a form to create a group (name and members); the group id then lives in the URL hash, so the page can be reloaded and shared;
- an add-expense form with a payer select, an amount in dollars (parse `12.5` to 1250 cents exactly, without floating-point maths) and one checkbox per member for the split;
- the expense list with a delete button on each expense;
- the balances as horizontal bars (owed in green, owing in red) and the settle-up list, for example "Linus pays Ada $8.83".

After each change, refresh the affected panels. Show API errors next to the form that caused them.

## Suggested work packages (3 elves)

| Package | Owns | Depends on |
|---|---|---|
| `ledger` | `src/ledger.js` (pure share, balance and settle-up maths), `tests/ledger.test.js` | none |
| `api` | `package.json`, `server.js`, `src/store.js`, `src/app.js`, `tests/api.test.js` | `ledger` |
| `ui` | `public/index.html`, `public/app.js`, `public/style.css`, `tests/ui.test.js` | `api` |

## Tests required

Write `node:test` tests for every package:

- `ledger`: remainder cents (1000 among 3, 1 among 3, 10,000,000 among 7) and their order, `splitAmong` subsets, balances that add up to 0, the settle-up order and tie-breaks, at most `members - 1` transfers, and every balance at 0 after applying the transfers, also for many random expense lists.
- `api`: validation (one member, duplicate members ignoring case, an unknown payer, amounts `0`, `12.5` and `"100"`, an empty description), malformed JSON, 404s, and balances changing after a delete. Start the server on an ephemeral port and use `fetch`.
- `ui`: `index.html` loads `app.js` and `style.css` and contains the element ids from CONTRACT.md; `app.js` calls every API route the page needs; the dollars-to-cents parser handles `12`, `12.5`, `12.05` and rejects `12.345`.

## Acceptance checks

The QA elf and `elves bench` run these checks, in order, against the live app URL. Copy this section into CONTRACT.md unchanged.

Each line is a request and what must come back, like a `curl` call: `METHOD /path [JSON body] -> STATUS [assertions]`. `.a.b[0]` reads the JSON response as `jq` would and must exist (not null); `==`, `!=`, `>=`, `<=`, `>`, `<`, `contains` and `matches` (a regular expression) compare it with a JSON value; `| length` counts items; `json` and `html` check the `Content-Type`; `header <name>` and `body` read the raw response; `.x as $x` saves a value that later lines use as `$x`; `$RUN` is a fresh token for each run.

```acceptance
GET    /api/health -> 200 json .status == "ok"
GET    / -> 200 html
POST   /api/groups {"name": " Christmas dinner ", "members": [" Ada", "Grace ", "Linus"]} -> 201 json .group.name == "Christmas dinner" .group.members == ["Ada", "Grace", "Linus"] .group.id as $g
POST   /api/groups/$g/expenses {"payer": "Ada", "amountCents": 3000, "description": "turkey"} -> 201 json .expense.amountCents == 3000 .expense.shares == {"Ada": 1000, "Grace": 1000, "Linus": 1000}
POST   /api/groups/$g/expenses {"payer": "Grace", "amountCents": 1000, "description": "crackers"} -> 201 json .expense.shares == {"Ada": 334, "Grace": 333, "Linus": 333} .expense.id as $crackers
POST   /api/groups/$g/expenses {"payer": "Linus", "amountCents": 901, "description": "mulled wine", "splitAmong": ["Linus", "Grace"]} -> 201 json .expense.shares == {"Linus": 451, "Grace": 450}
GET    /api/groups/$g/balances -> 200 json .balances | length == 3 .balances[0].member == "Ada" .balances[0].paidCents == 3000 .balances[0].owedCents == 1334 .balances[0].netCents == 1666 .balances[1].netCents == -783 .balances[2].netCents == -883
GET    /api/groups/$g/settle -> 200 json .transfers | length == 2 .transfers[0].from == "Linus" .transfers[0].to == "Ada" .transfers[0].cents == 883 .transfers[1].from == "Grace" .transfers[1].cents == 783
GET    /api/groups/$g -> 200 json .group.id == $g .expenses | length == 3 .expenses[0].description == "turkey"
DELETE /api/groups/$g/expenses/$crackers -> 204
GET    /api/groups/$g/settle -> 200 json .transfers | length == 2 .transfers[0].from == "Grace" .transfers[0].cents == 1450 .transfers[1].from == "Linus" .transfers[1].cents == 550
DELETE /api/groups/$g/expenses/$crackers -> 404 json .error
POST   /api/groups {"name": "Solo", "members": ["Ada"]} -> 400 json .error
POST   /api/groups {"name": "Twins", "members": ["Ada", "ada"]} -> 400 json .error
POST   /api/groups/$g/expenses {"payer": "Santa", "amountCents": 500, "description": "sleigh fuel"} -> 400 json .error
POST   /api/groups/$g/expenses {"payer": "Ada", "amountCents": 12.5, "description": "candles"} -> 400 json .error
POST   /api/groups/$g/expenses {"payer": "Ada", "amountCents": 100, "description": "   "} -> 400 json .error
GET    /api/groups/no-such-group/balances -> 404 json .error
POST   /api/groups {"name": -> 400 json .error
GET    /api/nope -> 404 json .error
```

Must run with npm install && npm start on port 3000.
