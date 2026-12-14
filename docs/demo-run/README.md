# Recorded real-run artifacts

Permanent, offline-readable copies of what live Archil runs produced. Numbers and job ids match [docs/RESULTS.md](../RESULTS.md).

| File | Run | Job | What it is |
|---|---|---|---|
| [run8-secret-santa-report.html](run8-secret-santa-report.html) | Phase 5 #8 | `20261210-1611Z-secret-santa-web-app-build-a-s` | HTML report (30/0/0 tests, QA 65 checks) |
| [run9-todo-api-report.html](run9-todo-api-report.html) | Phase 5 #9 | `20261210-1617Z-todo-rest-api-build-a-compact` | HTML report (28/0/0 tests, QA 92 checks) |
| [run10-north-pole-report.html](run10-north-pole-report.html) | Phase 5 #10 | `20261210-1622Z-north-pole-workshop-dashboard` | HTML report (51/0/0 tests, claude ×3 + codex ×3) |
| [report.md](report.md) · [PATCH_NOTES.md](PATCH_NOTES.md) | Phase 5 #8 | `20261210-1611Z-secret-santa-web-app-build-a-s` | Markdown report and patch notes |
| [north-pole-report.md](north-pole-report.md) · [north-pole-PATCH_NOTES.md](north-pole-PATCH_NOTES.md) | Phase 5 #10 | `20261210-1622Z-north-pole-workshop-dashboard` | Markdown report and patch notes |
| [run5-north-pole-report.md](run5-north-pole-report.md) | Phase 5 #5 (the baseline of 2.07× and 2.2×) | `20261210-1340Z-north-pole-workshop-dashboard` | Markdown report (56/0/0 tests, 1913s, claude ×3 + codex ×3), restored unchanged from commit `5c5c066` (2026-12-10) |
| [say-watch-mock.txt](say-watch-mock.txt) | `elves say` live check (mock elves) | `20261211-1037Z-live-elves-say-mock-demo` | `elves watch` capture |

Runs `#6` and `#7`, the baselines of 3.04× and 1.21×, have no archived report; their README rows are all that is left.

The Markdown reports were rendered on 2026-12-10 by the Elves of that day: their chat times are the recording laptop's local clock (UTC+7), so Santa's plan at 16:23:32 UTC reads 23:23:32 in north-pole-report.md. Reports rendered today print chat times in UTC.

## Provenance of the HTML reports

The three HTML files are byte-for-byte copies of the seven-day `disk.share()` report links in [docs/RESULTS.md](../RESULTS.md), downloaded on 2026-12-14, before those links expire on 2026-12-17. Nothing in them was edited. They were rendered by the Elves version of 2026-12-10, so they predate the Receipts and Patch notes report sections, and the app, live-dashboard and share links inside them have expired. `tests/test_demo_run_archive.py` pins these hashes:

| File | SHA-256 |
|---|---|
| `run8-secret-santa-report.html` | `cfbfbd119b142a6c4d183023a3d395fff9c7129bf94cc62a59223df352c75625` |
| `run9-todo-api-report.html` | `770de110b243cf7b9e0eadaf4ca9f8f20140c2351c895de7087571c6297fc524` |
| `run10-north-pole-report.html` | `b9a62e9d9d43ae70e60fe851820013d9b9f729032cf9d70e57541855af91a5b1` |
