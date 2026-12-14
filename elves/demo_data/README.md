# Recorded runs for `elves demo`

`elves demo` (no argument) replays the newest `*.snapshot.json.gz` file in this folder. Every file here must be a
recording of a real job, written by `elves export` from the workshop disk and committed unchanged:

```bash
uv run elves export <job-id> elves/demo_data --note "Live Run #N on Archil, <date>: <team>, <spawn mode>, <time>"
uv run elves demo elves/demo_data/<job-id>.snapshot.json.gz --no-open   # check it before committing
```

`elves export` only reads the disk, leaves out the bare `repo.git/` internals (`export/repo.bundle` keeps the
history), and redacts secrets in text objects. Never put a simulated or hand-edited snapshot here: the demo tells the
viewer that what they see is a recorded run.
