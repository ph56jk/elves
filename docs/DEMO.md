# Demo video script

Target length: about 2 minutes 50 seconds. Record the real run with `./demo.sh` (three elves, `--keep-alive 10`). Use `./demo.sh --mock` only to rehearse the window layout and commands without spending Claude quota. Mock mode skips Claude planning and builds the fixed "Santa's Wish List" app (elf-3 adds a placeholder module), so it does not rehearse timing, chat content or the Secret Santa walkthrough.

Expect the real run to take about six minutes, most of it in planning. In the verified run, Santa planned for about 287 seconds, during which the board and chat stay empty, and the elves worked for about 63 seconds. Edit those waits out. Both terminal windows should start in the repository root, with a large font and no secrets visible. The first row delivers the one-line pitch; the second row gives the architecture in one sentence.

## Timed script

| Time | What is on screen | What is said |
|---|---|---|
| 0:00-0:12 | Title card: "Elves". Cut to a clean terminal in the repository. | "Elves is Santa's workshop for coding agents: give Santa one task, and a team of elves plans, builds, tests, merges, and ships the app." |
| 0:12-0:27 | A simple architecture sketch: laptop on the left, several Archil sandboxes and one shared Archil disk on the right. | "The architecture is: Claude Code brains run on the laptop, while every shell command, file write, test, and git operation is executed inside per-agent Archil sandboxes sharing one Archil disk." |
| 0:27-0:45 | Two terminals side by side. In the left terminal, run `./demo.sh`. The first output lines show the job id. In the right terminal, run `uv run elves jobs`, then `uv run elves watch <job>`. | "We ask three elves for a Secret Santa app: an Express API, a festive vanilla frontend, and node:test tests on port 3000 (the task text is in `demo.sh`; `examples/secret-santa.md` is a dependency-free variant for `--task-file`). `elves run` starts on the left; on the right, `elves jobs` finds the job id and `elves watch` follows it." |
| 0:45-1:05 | The live `elves watch` dashboard. Cut the planning wait (several minutes of "no board entries yet") and resume when the board fills with Santa's assignments, changes from queued to working, and the latest tool calls update. | "Santa writes a concrete contract, gives every elf disjoint files to own, and starts one isolated sandbox per elf. The board and tool feed are read live from the shared disk." |
| 1:05-1:25 | Zoom into the chat panel. Highlight messages containing `@elf-1`, `@elf-2`, `@elf-3`, and `@santa`. | "The chat is how the team coordinates: @mentions between elves pin down interfaces, report progress, and tell Santa when a branch is ready to merge." |
| 1:25-1:45 | The orchestrator reaches "Santa is merging the elf branches", then "Starting the app". Cut or speed up the wait. The run terminal does not print test output, so show the passing tests in the watch view instead: `tests=pass` in the header and Santa's chat line "Merged @elf-1, @elf-2, @elf-3. Tests PASSED." | "When the branches arrive, Santa merges them into main and runs `npm install` and `npm test`. In a Claude run, Santa gets up to two repair rounds for merge conflicts or failing tests instead of giving up immediately." |
| 1:45-2:05 | The left terminal prints `App:` followed by an Archil HTTPS URL. Open that URL in a clean browser window; create a group, add at least three people, and draw names. | "Archil exposes port 3000 as a live HTTPS URL. This is the real app running in Santa's sandbox: create a group, add people, draw names, and nobody gets themselves." |
| 2:05-2:22 | Back in the terminal, highlight `Report:` and its share link. Open the link and scroll through `report.html`: summary cards, board, chat, tool calls, commits, plan, and contract. | "Every run publishes `report.html` as a self-contained seven-day share link, so a reviewer can inspect the plan, the conversation, the commits, the tool calls, and the test result." |
| 2:22-2:40 | Return to the architecture sketch or a split screen with the laptop boundary highlighted. | "The security point is simple: brain on laptop, code only in Archil sandboxes. The agent can think locally, but its only hands are the MCP bridge, so generated code, shell commands, tests, and the running app never execute on the laptop." |
| 2:40-2:50 | Closing card with the repository link and the live report or app still visible behind it. | "One prompt, three elves, one shared workshop, and a running Secret Santa app. That is Elves." |

## Recording checklist

- [ ] Rehearse once with `./demo.sh --mock` to check window layout and commands; record the final feature demo without `--mock` so the elves really build the Secret Santa app. Mock timing is not representative.
- [ ] Confirm the workshop is configured before recording, but never open or print `.env`; use a clean shell profile and a generic directory name.
- [ ] Confirm Claude Code is logged in for the real run, `uv` is available, and `uv run elves jobs` works.
- [ ] Use a clean browser profile with no personal tabs, bookmarks, extensions, or saved sessions visible.
- [ ] Increase terminal font size, disable notifications, clear both terminals, and place them side by side before starting.
- [ ] Start recording before typing `./demo.sh`; keep the command and the Secret Santa task visible long enough to read.
- [ ] As soon as `>> Job <job>` appears, copy the job id into `uv run elves watch <job>` in the second terminal; if it scrolls away, find it with `uv run elves jobs`.
- [ ] Let the watch view show the board changing, at least one concrete tool call, and clear @mentions in the chat.
- [ ] Capture Santa merging the branches and the integration result: `tests=pass` in the watch header and Santa's "Tests PASSED" chat message.
- [ ] Capture the final `App:` and `Report:` lines in the terminal before opening either link.
- [ ] Open and record the app within about 10 minutes of `Done.`: `demo.sh` uses `--keep-alive 10`, after which Archil deletes Santa's sandbox and the app URL stops working. Raise `--keep-alive` if you need longer.
- [ ] Note that the report shows the app URL as plain text, not a link; open the app from the terminal's `App:` line.
- [ ] In the app, create a group, add at least three people, and draw names; point out that nobody is assigned to themselves.
- [ ] In `report.html`, scroll slowly through the summary cards, chat, per-agent tool calls, commits, plan, and contract.
- [ ] End with the architecture/security boundary visible, then edit pauses and long waits down to the 2-3 minute target.

## X post template

```text
Santa has coding elves now. Elves keeps Claude Code brains on the laptop while their hands build, test, merge, and ship a live app in isolated @archildata sandboxes on one shared disk.

Repo: <REPO_LINK>
Demo: <VIDEO_LINK>
#ArchilHolidayHack
```
