# Elves bench results

`elves bench` runs every task in `examples/` through the same pipeline as `elves run`, one job after another. After each job it reads the job's `result/summary.json` from the workshop disk, runs the example's `acceptance` checks against the live app URL, and rewrites this file and `docs/RESULTS.json`.

Recorded 2026-12-10 16:39 UTC with `elves bench examples/secret-santa.md examples/todo-api.md examples/north-pole.md`.

The Team column is each job's recorded team (meta.json). That command alone cannot produce it: one `elves bench` call gives every task the same `--team`, all Claude without one, and codex, a contained brain at the time, also needed `--allow-contained`. The per-job team specs were not recorded. Each recorded job kept its app up for 2 minutes after the run (`keep_alive_minutes: 2` in its summary.json).

**3/3 jobs done** · tests 109 passed, 0 failed, 0 skipped · acceptance 51/51 checks · 0 conflicts · 0 heal rounds · 24m 20s in total · ~$0.406 Archil estimate

## Results

| Task | Status | Team | Elves | Tests (pass / fail / skip) | Acceptance | Conflicts | Heal rounds | QA bugs | Time | Cost (est.) | App | Report |
|---|---|---|---:|---|---|---:|---:|---|---:|---|---|---|
| [Secret Santa web app](../examples/secret-santa.md) | ✅ done | claude ×2, codex ×1 | 3 | 30 / 0 / 0 | ✅ 11/11 | 0 | 0 | 0 found, 0 left ✅ | 5m 00s | ~$0.054 (+≤~$0.006 keep-alive) | [app](https://3000-agrgbohs4r5uxhvknvcand55my.prod-aws-us-east-1-green.archil.app) | [report](https://control.green.us-east-1.aws.prod.archil.com/api/shared/eyJkIjoiZnMtMDAwMDAwMDAwMDI5MDc5ZiIsImsiOiJqb2JzLzIwMjYxMjEwLTE2MTFaLXNlY3JldC1zYW50YS13ZWItYXBwLWJ1aWxkLWEtcy9yZXN1bHQvcmVwb3J0Lmh0bWwiLCJlIjoxNzk3NTI0MTYxfQ.MIGHAkIB4QRZsYTW8RGUxmkXQX5dPq5t_fNpy4d6-9Shj03NWJgZNXfT8Q95_E6s9tSD5qpKcUqSwL9MhLGx8V7oSfO6ejsCQW2vbeb2H9Ha_-EFmRyLTgZ0qe6DKQ0vSFSPSj6gYGwuAS3qZ-cqTPQwMhDDVjtsHkjTvyehMoF-PArGP_zNQcJJ) (until 2026-12-17) |
| [Todo REST API](../examples/todo-api.md) | ✅ done | claude ×3 | 3 | 28 / 0 / 0 | ✅ 16/16 | 0 | 0 | 0 found, 0 left ✅ | 3m 58s | ~$0.041 (+≤~$0.006 keep-alive) | [app](https://3000-agrgbpvxerzbtafg6qh3dpahne.prod-aws-us-east-1-green.archil.app) | [report](https://control.green.us-east-1.aws.prod.archil.com/api/shared/eyJkIjoiZnMtMDAwMDAwMDAwMDI5MDc5ZiIsImsiOiJqb2JzLzIwMjYxMjEwLTE2MTdaLXRvZG8tcmVzdC1hcGktYnVpbGQtYS1jb21wYWN0L3Jlc3VsdC9yZXBvcnQuaHRtbCIsImUiOjE3OTc1MjQ0Nzd9.MIGIAkIBurapaf28E78umqj2RnStoBQm3raBs_7nYvZa0MBYjaabIqDH4deth7BgIe441u9B7s57sGX3FpQrTwLu8ReBh8QCQgDOPVupy25eO25jyvryMcr8OKcSZvdjGDkXiigWzZwF3PqbLI4LFpr0HTouc2l8Pp6Nz5EhUPcitP2XaMM8-hIFfg) (until 2026-12-17) |
| [North Pole workshop dashboard](../examples/north-pole.md) | ✅ done | claude ×3, codex ×3 | 6 | 51 / 0 / 0 | ✅ 24/24 | 0 | 0 | 0 found, 0 left ✅ | 15m 21s | ~$0.312 (+≤~$0.006 keep-alive) | [app](https://3000-agrgbq3eijzu3apkc3eonzu3o4.prod-aws-us-east-1-green.archil.app) | [report](https://control.green.us-east-1.aws.prod.archil.com/api/shared/eyJkIjoiZnMtMDAwMDAwMDAwMDI5MDc5ZiIsImsiOiJqb2JzLzIwMjYxMjEwLTE2MjJaLW5vcnRoLXBvbGUtd29ya3Nob3AtZGFzaGJvYXJkL3Jlc3VsdC9yZXBvcnQuaHRtbCIsImUiOjE3OTc1MjU0Njd9.MIGIAkIBMVuFBE654FvUJwYnlrYUMbIZvJsR4KfpYMJSeH4d8M3I3CinPN_i6jzK_SlbKgFsyU6uyC72mQs-jXKJSmpBlmcCQgHwJHg8pq603JkSmwbwIKENvTvLS8VIDd1ZrRRGXkTXLT9cmnTuhnZda5OSna984sfrNNXiBekUw5gJtc_XL0lVdg) (until 2026-12-17) |

Archived copies of the reports, readable after the links expire: [demo-run/](demo-run/README.md).

## Time per phase

| Task | init | plan | spawn | work | integrate | showtime | report | total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Secret Santa web app | 10.6s | 32.6s | 9.4s | 3m 08s | 8.7s | 32.5s | 9.3s | 5m 00s |
| Todo REST API | 10.6s | 31.0s | 9.3s | 2m 13s | 8.2s | 31.1s | 9.4s | 3m 58s |
| North Pole workshop dashboard | 10.8s | 57.7s | 10.0s | 11m 40s | 11.4s | 1m 43s | 14.2s | 15m 21s |

## Acceptance checks

- **Secret Santa web app** (job `20261210-1611Z-secret-santa-web-app-build-a-s`): 11/11 checks from the example passed.
- **Todo REST API** (job `20261210-1617Z-todo-rest-api-build-a-compact`): 16/16 checks from the example passed.
- **North Pole workshop dashboard** (job `20261210-1622Z-north-pole-workshop-dashboard`): 24/24 checks from the example passed.

## Claim receipts

Offline verification against stored disk and git bundle (`export/repo.bundle`) artifacts (`elves receipts JOB`):

*Verified* means hard evidence (a recorded commit SHA, an attributed commit, a test run in the tool log); *consistent* means the evidence agrees but is indirect (for example a board says done and the branch exists, but no commit is attributed to that elf). Reproduce offline with `elves demo`.

- **Secret Santa web app** (job `20261210-1611Z-secret-santa-web-app-build-a-s`): 38 claims checked (33 verified, 5 consistent, 0 contradicted, 0 unverifiable).
- **North Pole workshop dashboard** (job `20261210-1622Z-north-pole-workshop-dashboard`): 93 claims checked (76 verified, 17 consistent, 0 contradicted, 0 unverifiable).

## How to read the tables

- **Tests** are the `node:test` counts parsed from the final `npm test` in Santa's sandbox.
- **Acceptance** counts the example's `acceptance` checks that passed against the live app URL (plain HTTP requests from the laptop; no agent code runs locally). With `--mock` every job builds the fixed demo app, so the mock app's own checks run instead.
- **Conflicts** are merge conflicts Santa had to repair; **heal rounds** are Santa's repair rounds (at most 2).
- **QA bugs**: findings of the QA elf's first round, and how many were still open after its last round.
- **Cost** is the Archil compute estimate of `elves/cost.py` (sandbox minutes x vCPU and GiB hourly rates), not a bill; Claude usage is not included. Keep-alive is the most Santa's kept-up sandbox can add.
- App links work while Santa's sandbox stays up (`--keep-alive`); report links are seven-day share links, minted when the job ends: the Report column gives the last day each one works.
