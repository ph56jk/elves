# Elves bench results

`elves bench` runs every task in `examples/` through the same pipeline as `elves run`, one job after another. After each job it reads the job's `result/summary.json` from the workshop disk, runs the example's `acceptance` checks against the live app URL, and rewrites this file and `docs/RESULTS.json`.

_No bench run has been recorded yet._ Record one with:

```bash
uv run elves bench --mock   # real Archil sandboxes, no Claude: every task builds the fixed demo app
uv run elves bench          # Claude elves build every example task
```

## Results

| Task | Status | Team | Elves | Tests (pass / fail / skip) | Acceptance | Conflicts | Heal rounds | QA bugs | Time | Cost (est.) | App | Report |
|---|---|---|---:|---|---|---:|---:|---|---:|---|---|---|
| – | – | – | – | – | – | – | – | – | – | – | – | – |

## Time per phase

| Task | init | plan | spawn | work | integrate | showtime | report | total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| – | – | – | – | – | – | – | – | – |

## How to read the tables

- **Tests** are the `node:test` counts parsed from the final `npm test` in Santa's sandbox.
- **Acceptance** counts the example's `acceptance` checks that passed against the live app URL (plain HTTP requests from the laptop; no agent code runs locally). With `--mock` every job builds the fixed demo app, so the mock app's own checks run instead.
- **Conflicts** are merge conflicts Santa had to repair; **heal rounds** are Santa's repair rounds (at most 2).
- **QA bugs**: findings of the QA elf's first round, and how many were still open after its last round.
- **Cost** is the Archil compute estimate of `elves/cost.py` (sandbox minutes x vCPU and GiB hourly rates), not a bill; Claude usage is not included. Keep-alive is the most Santa's kept-up sandbox can add.
- App links work while Santa's sandbox stays up (`--keep-alive`); report links are seven-day share links.
