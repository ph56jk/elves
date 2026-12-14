# Demo video script

Target length: about 2 minutes 50 seconds for a full live terminal walkthrough (for the current 0:30 launch commercial kit, see [shot-list.md](video/shot-list.md)). Record the real run with `./demo.sh` (three elves, `--keep-alive 10`). Use `./demo.sh --mock` only to rehearse the window layout and commands without spending Claude quota. Mock mode skips Claude planning and the QA elf, and builds the fixed "Santa's Wish List" app (elf-3 adds a placeholder module). It does use the same fork spawn, dashboard, merge, bundle and cleanup code, so it is a good rehearsal of the window layout, the fork line and `elves ps`. It does not rehearse timing, chat content or the Secret Santa walkthrough.

**10/10 Phase 5 runs + 1 baseline** are recorded in [RESULTS.md](RESULTS.md) and [README.md](../README.md#verified-live-runs), culminating in Runs `#8–#10` with a `sandbox.fork()` spawn (`8.8 s` to stop Santa, fork the elves and restart him), Wave 1 parallel soft handoffs, live dashboard, and QA (`300.7 s` Secret Santa `#8`, `238.2 s` Todo API `#9`, `921.7 s` North Pole `#10`; earlier Baseline ran `380 s` with `287 s` planning and `63 s` parallel work before soft-handoff tuning). Time your own recording rather than quoting pre-recorded numbers verbatim. While Santa plans, his board row counts up `planning... Ns elapsed` and the chat stays quiet. Edit waits out and show the real elapsed time in a caption. Both terminal windows should start in the repository root, with a large font and no secrets visible. The first row delivers the one-line pitch; the second row gives the architecture in one sentence.

## Timed script

| Time | What is on screen | What is said |
|---|---|---|
| 0:00-0:12 | Title card: "Elves". Cut to a clean terminal in the repository. | "Elves is Santa's workshop for coding agents: give Santa one task, and a team of elves plans, builds, tests, merges, and ships the app." |
| 0:12-0:27 | A simple architecture sketch: laptop on the left, several Archil sandboxes and one shared Archil disk on the right. | "The architecture is: Claude Code brains run on the laptop, while every shell command, file write, test, and git operation is executed inside per-agent Archil sandboxes sharing one Archil disk." |
| 0:27-0:45 | Terminal on the left, browser on the right. Run `./demo.sh`. The first lines show the job id and `>> Live dashboard: https://...`. Open that URL in the browser: the LIVE banner pulses and the page refreshes every 3 seconds (optionally run `uv run elves watch <job>` in a small second terminal). | "We ask three elves for the dependency-free Secret Santa app in `examples/secret-santa.md`: built-in Node HTTP routes including `POST /api/draw`, a festive single-page UI, and `node:test` tests on port 3000. Before Santa even starts planning, its Archil sandbox is already serving a live dashboard of the job on port 8080." |
| 0:45-1:05 | The live dashboard: cut the long planning wait and resume as the board fills with Santa's assignments. The terminal shows `>> Forking Santa into 3 elf sandbox(es) in parallel` and the chat shows `Forked myself into @elf-1 @elf-2 @elf-3 in …s` (optionally run `uv run elves ps --job <job>` to show the four sandboxes). Rows change from queued to working, the tool-call feed grows and the Archil cost card ticks up. | "Santa writes a concrete contract, gives every elf disjoint files to own, and forks his own Archil sandbox into one sandbox per elf, each with the contract already checked out. The laptop writes this page to the shared Archil disk every three seconds, and Santa's sandbox serves the same file through its per-job `/workshop/result` mount. The cost card is an estimate from real sandbox minutes." |
| 1:05-1:25 | Zoom into the chat panel. Highlight messages containing `@elf-1`, `@elf-2`, `@elf-3`, and `@santa`. | "The chat is how the team coordinates. An elf whose work others depend on announces it with an @mention and the commit id it pushed. The next wave starts from Santa's merge of that work, tests against the real code and confirms or asks. Every elf tells Santa when its branch is ready to merge." (Say only what the real chat shows: in Runs `#8`–`#10` the elves typed those ids after `git ls-remote`, because a bug fixed later in `2f2c0e4` made the bridge refuse `attach_commit`.) |
| 1:25-1:45 | The orchestrator reaches "Santa is merging the elf branches", then "Starting the app", then "QA elf round 1/2: verifying https://…". Cut or speed up the wait, and show the passing integration status (`tests=pass` in `watch` or `Merged ... Tests PASSED.` in chat) and the `qa-elf` chat message. | "When the branches arrive, Santa merges them into main and runs `npm install` and `npm test`. In a Claude run, Santa gets up to two repair rounds for merge conflicts or failing tests instead of giving up immediately. Then a QA elf opens the public URL and checks the running app." |
| 1:45-2:05 | The left terminal ends with the "Elves run summary" box: status with test counts, App, Dashboard, Report, Time, Cost and Pull, followed by a QR code for the app. Scan the QR code with a phone (or open the App URL in a clean browser tab); add at least three names, draw pairs, and click a giver to reveal their recipient. | "The run ends with one summary: the test counts, the app, the dashboard, the report, the time, and an estimate of the Archil compute it used. Archil exposes port 3000 as a live HTTPS URL. This is the real app running in Santa's sandbox: add friends, run the draw, click a giver to reveal who they got, and nobody draws themselves." |
| 2:05-2:22 | Switch back to the dashboard tab: the banner now says "Final report" and the page has stopped refreshing. Then open the `Report:` share link and scroll through it: summary cards with test counts and cost, the timeline swimlane, the ownership guard, the git merge graph, board, chat, tool calls, commits, QA findings, plan, and contract. | "The live page turned into the final report by itself. Every run also publishes `report.html` as a self-contained seven-day share link, so a reviewer can inspect the plan, the timeline, the conversation, the commits, the tool calls, the test result, and the cost." |
| 2:22-2:40 | Return to the architecture sketch or a split screen with the laptop boundary highlighted. | "The security point is simple: brain on laptop, code only in Archil sandboxes. The agent can think locally, but its only hands are the MCP bridge, so generated code, shell commands, tests, and the running app never execute on the laptop." |
| 2:40-2:50 | Closing card with the repository link and the live report or app still visible behind it. | "One prompt, three elves, one shared workshop, and a running Secret Santa app. That is Elves." |

## Recording checklist

- [ ] Rehearse once with `./demo.sh --mock` to check window layout and commands; record the final feature demo without `--mock` so the elves really build the Secret Santa app. Mock timing is not representative.
- [ ] Confirm the workshop is configured before recording, but never open or print `.env`; use a clean shell profile and a generic directory name.
- [ ] Confirm Claude Code is logged in for the real run, `uv` is available, and `uv run elves jobs` works.
- [ ] Use a clean browser profile with no personal tabs, bookmarks, extensions, or saved sessions visible.
- [ ] Increase terminal font size, disable notifications, clear both terminals, and place them side by side before starting.
- [ ] Start recording before typing `./demo.sh`; keep the command and the Secret Santa task visible long enough to read.
- [ ] As soon as `>> Live dashboard:` appears, open the URL in the browser. If it is missing (an orange "live dashboard unavailable" warning), fall back to `uv run elves watch <job>` in a second terminal; `uv run elves jobs` finds the job id.
- [ ] Capture the spawn: the `>> Forking Santa into …` line and the `Forked myself into …` chat message. If you see the orange "Fork spawn unavailable … falling back to fresh sandboxes" warning instead, do not narrate a fork.
- [ ] Let the dashboard show the board changing, at least one concrete tool call, clear @mentions in the chat, and the cost card moving.
- [ ] Capture Santa merging the branches and the `npm install` / `npm test` integration result, then the QA elf's chat message.
- [ ] Capture the whole "Elves run summary" box and its QR code in the terminal before opening any link. Keep `--keep-alive` above 0 (the demo default is 10 minutes), otherwise the app and dashboard go offline when the run ends.
- [ ] Return to the dashboard tab and show the "Final report" banner.
- [ ] In the app, add at least three names, run the draw, click a giver to reveal their recipient, and verify that nobody is assigned to themselves.
- [ ] In `report.html`, scroll slowly through the summary cards, the timeline swimlane, the ownership guard, the merge graph, chat, per-agent tool calls, commits, QA findings, plan, and contract.
- [ ] Optionally finish with `uv run elves pull <job>` and `git log --graph --oneline` in the pulled folder: the code comes back to the laptop as a git bundle, and no agent code runs.
- [ ] End with the architecture/security boundary visible, then edit pauses and long waits down to the 2-3 minute target.

## X post template

```text
Santa has coding elves now. Elves keeps Claude Code brains on the laptop while their hands build, test, merge, and ship a live app in isolated @archildata sandboxes on one shared disk.

Repo: <REPO_LINK>
Demo: <VIDEO_LINK>
#ArchilHolidayHack
```
