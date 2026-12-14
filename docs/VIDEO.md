# Demo video, X posts and YouTube text

This file is the final shot list and posting copy for the Archil Holiday Hackathon submission. [DEMO.md](DEMO.md) is the general recording guide; this file is what to film, say and post. Reproducible production assets synced with Runs `#8–#10` (`demo.tape`, `shot-list.md`, `subtitles.srt`, `thumbnail.svg`, `x-posts.md`) live in [docs/video/](video/shot-list.md). Every claim here was checked against the code, and `tests/test_video_doc.py` keeps the post lengths, chapter times, script timings and quoted commands honest.

## Before recording

These facts shape the script. Ignoring them would put a false claim in the video.

1. **Record a real Claude run, not `--mock`.** Mock mode always builds a fixed "Santa's Wish List" app with scripted chat lines (`elves/mock_elf.py`). Use `./demo.sh --mock` only to rehearse window layout and timing.
2. **@mentions in chat.** The orchestrator always posts these chat messages, and each @mentions the elves:
   - the plan message, `Plan ready: @elf-1 takes '…'; @elf-2 takes '…'; @elf-3 takes '…'. Read CONTRACT.md and own only your files.` When one elf's task depends on another elf's task, `Handoffs: @elf-1 -> @elf-2` is inserted before the last sentence.
   - after a fork spawn, `Forked myself into @elf-1 @elf-2 @elf-3 in 2.1s` (the number is the measured fork time);
   - the merge message, `Merged @elf-1, @elf-2, @elf-3. Tests PASSED.`

   The elf prompt (`elves/prompts/elf_work.md`) asks for three kinds of message:
   - a readiness message that @mentions the downstream teammates, with the pushed commit id (`attach_commit=true` has the bridge check it on `origin`; in the recorded Runs `#8`–`#10` a bug fixed later in `2f2c0e4` refused every such call, so the elves typed the id after `git ls-remote`);
   - a confirmation from a downstream elf once it has tested against that code;
   - one final note to @santa.

   Real plans must connect every task through `depends_on`, and a task starts only after the tasks it depends on have finished and been merged. So these handoffs arrive *between* waves: they are announcements and confirmations, not a live negotiation. They are prompt instructions, not guarantees. Narrate only messages that are really on screen.
3. **Board statuses.**
   - **Planning:** Santa's row shows `planning... Ns elapsed`, refreshed every few seconds, so the board is not empty.
   - **Elves:** they start as `queued`. Each elf is asked to post `working` when it starts and `done` at the end. A downstream elf stays `queued` until its wave starts.
   - **Live column:** "Latest tool call" is what updates live.
4. **Evidence that tests passed.** The video can show:
   - the watch header `tests=pass`
   - the chat line `Tests PASSED.`
   - the report's Tests card `PASS`, with the parsed counts under it (for example `23 passed · 0 failed · 0 skipped`)
   - the summary box line `Status     done, tests passed (23 passed, 0 failed, 0 skipped)`

   The counts are parsed from the `node --test` summary. The raw `npm test` log itself is not shown, so do not promise it.
5. **QA elf.** In a real run (never with `--mock`, and not with `--no-qa`), a QA elf checks the public app URL after showtime and posts its findings in chat as `qa-elf`. The terminal shows `>> QA elf round 1/2: verifying https://…`. If it finds problems, Santa gets one repair round and the QA elf checks again.
   - This adds a minute or more before the summary box appears.
   - QA findings never fail a finished job, and the summary box does not show the QA result. Check the chat or the report's "QA findings & repairs" section before saying "QA passed".
6. **Spawn is a fork.** Santa's sandbox is stopped once, forked into all elf sandboxes in parallel (`>> Forking Santa into 3 elf sandbox(es) in parallel`), then started again together with the live dashboard server. If the fork fails, a yellow `Fork spawn unavailable (…); falling back to fresh sandboxes.` line appears, and the run continues with `>> Spawning 3 elf sandbox(es) in parallel`. In Runs `#8–#10` the whole stop, fork and restart took `8.8 s` (the chat line `Forked myself into ... in 8.8s`) within a `9.3–10.0 s` total spawn phase; the fresh-sandbox fallback has not been timed on a live run. `./demo.sh --mock` uses the same spawn code, so rehearse with it and quote the time from the chat line.
7. **The app URL lives about 10 minutes.** `demo.sh` passes `--keep-alive 10`. Film the phone and app shots as soon as the `Elves run summary` box appears (there is no separate `Done.` line). In an interactive terminal the box ends with a QR code for the app URL. The report link lasts 7 days and still works after the sandbox is gone.
8. **Planning is the slow part.** In the verified run it took 287 s (4 min 47 s) of the whole job. Speed it up in the edit, and put the real time in a caption.
9. **Merging is plain git.** The merge itself is done by the deterministic orchestrator, which runs `git merge --no-ff` in Santa's sandbox. Santa's Claude brain is used only for repair rounds. The script's wording reflects this.
10. **Do not quote a total run time.** The report's Time card is measured before the report is published and the sandboxes are cleaned up, so it reads a few seconds lower than the CLI's `done in Ns`. Quote per-phase numbers instead.

Numbers marked ⟦like this⟧ come from the verified run in the [README](../README.md#verified-live-runs). That run (2026-12-10, 08:44 UTC) is older than several features: dependency waves, fork spawn, the live dashboard and the QA elf were all added later that day. Its timings will not match a run of the current code. Replace every ⟦number⟧ with the numbers from the run you actually record. The verified run's numbers are:
- 4 sandboxes (Santa + 3 elves)
- planning 287 s
- parallel work 63 s
- 0 merge conflicts and 0 repair rounds
- `npm test` passed

## Video script (2:52)

**Setup:**
- **Left terminal:** repository root, large font.
- **Right terminal:** repository root, for the watcher.
- **Phone:** screen recording ready.
- **Desktop browser:** a clean profile.
- Never show `.env`, and use a generic shell prompt.

| # | Time | What is on screen | Exact terminal command or page | Voice-over |
|---|---|---|---|---|
| 1 | 0:00-0:05 | **Hook.** Close-up of the phone: the Secret Santa app; a finger taps the draw button and the pairs appear. Caption: "Built by 3 Claude agents, running in an Archil sandbox." (This footage comes from shot 9.) | Page: the `App:` URL on the phone | "One command. Three AI elves. This app, live on my phone." |
| 2 | 0:05-0:15 | Title card "Elves: Santa's workshop for coding agents" over a simple sketch: laptop on the left, 4 Archil sandboxes and one shared Archil disk on the right. | (title card) | "This is Elves. The agents' brains, Claude Code, run on my laptop, but the code they write runs in Archil sandboxes." |
| 3 | 0:15-0:26 | Left terminal: type the command. The banner shows `uv run elves run --task-file examples/secret-santa.md --elves 3 --keep-alive 10`. Then `>> Job <job-id> (Claude): creating Santa's sandbox` appears. | `./demo.sh` | "Here's the one command using `examples/secret-santa.md`. It asks for a dependency-free Secret Santa web app (Node built-ins, a draw API, a festive UI, and tests) built by three elves." |
| 4 | 0:26-0:38 | Right terminal: start the watcher. The header shows `Status: planning   mode=claude  elves=3`, and Santa's board row counts up `planning... Ns elapsed`. The left terminal shows `>> Santa is planning with Claude (opus, effort medium)`. Speed ramp with the caption "Real time: Santa planned for ⟦4 min 47 s⟧, sped up." | `uv run elves watch <job-id> --until-done` (copy the id from the `>> Job` line, or find it with `uv run elves jobs`) | "A second window just watches. Santa, running Claude Opus, writes the plan and a contract, and gives each elf its own files. This part is sped up." |
| 5 | 0:38-0:52 | The watch Board fills: `santa` shows `working`, "waiting for the elves"; `elf-1`, `elf-2` and `elf-3` show `queued` with their task titles. The left terminal shows `>> Forking Santa into 3 elf sandbox(es) in parallel`, then `>> Elves are working (Claude sonnet)`, and the chat shows `Forked myself into @elf-1 @elf-2 @elf-3 in ⟦2.1⟧s`. *Optional third pane:* `elves ps` lists 4 sandboxes (`santa`, `elf-1`, `elf-2`, `elf-3`) with their sandbox IDs, status and TTL. | Optional, read-only: `uv run elves ps --job <job-id>` | "Santa's sandbox forks into three elf sandboxes at once, each with the contract already checked out. Every elf is Claude Sonnet with its own Linux box and git branch, on one shared Archil disk." |
| 6 | 0:52-1:08 | Watch, zoomed on the **Latest tool call** column as it ticks. The elves of the current wave show different activities at once, for example `bash(npm install && node --test …)` and `elf-2 writing public/app.js`. Downstream elves stay `queued` until their wave starts. Caption: "Real time: ⟦63 s⟧ of elf work." | same watch window | "This column is live. Every command and file write runs inside that elf's sandbox, not on my laptop, and the watcher only reads the shared disk. In this run the elves built their parts in about ⟦a minute⟧." |
| 7 | 1:08-1:24 | Zoom on the **Chat** panel. Santa's `Plan ready: @elf-1 takes '…'; …` appears, with each @mention bold, underlined and in that elf's color. Elf messages from the run appear below it, for example a readiness handoff that ends with the verified commit id. | same watch window | Default: "The team chat is just files on that shared disk. Santa hands out the work with @mentions, and every message shows up here, live." *Add only if it is really on screen:* "Here elf-1 hands its finished layer to elf-2 with a verified commit id." |
| 8 | 1:24-1:44 | The left terminal shows `>> Santa is merging the elf branches`, then `>> Starting the app` and `>> QA elf round 1/2: verifying https://…`. In the watch, the Status changes `integrating` → `showtime`, the header shows `tests=pass`, and the chat shows `Merged @elf-1, @elf-2, @elf-3. Tests PASSED.` | same two windows | "When all three elves are done, Santa's sandbox merges their branches into main with plain git, then runs npm install and npm test. ⟦Zero merge conflicts.⟧ Tests pass. If something broke, Santa's Claude brain would get up to two repair rounds." |
| 9 | 1:44-2:08 | The left terminal shows the `Elves run summary` box (`Status     done, tests passed (⟦N⟧ passed, 0 failed, 0 skipped)`, `App        https://3000-….archil.app`, `Dashboard  https://8080-….archil.app/live.html`, `Report     https://…`, `Pull       uv run elves pull <job-id>`), then a QR code for the app. Scan that QR code with the phone. Add at least three names, draw pairs, click a giver to reveal their recipient, and show that nobody drew themselves. | Page: the `App` URL (Archil `expose_port` hostname with `https://`) | "Archil exposes port 3000 as a public HTTPS link. This is the real app, running in Santa's sandbox, on my phone. Add four friends, click draw, tap a giver… and nobody gets themselves." |
| 10 | 2:08-2:28 | Desktop browser: open the `Report` link and scroll slowly through these sections:<br>• the summary cards (Status · Elves · Sandboxes · Time · Plan · Tests with counts · Merge conflicts · Repair rounds · Archil cost (est.) · App with QR code)<br>• Timeline (the per-agent swimlane)<br>• Board (with each agent's sandbox ID)<br>• Ownership guard<br>• Git merge graph<br>• Chat<br>• "What each agent did" (open one elf to show its commits and tool calls)<br>• QA findings & repairs<br>• "Plan and contract" | Page: the `Report` URL (`report.html` on a 7-day Archil share link) | "Every run also publishes one HTML report on an Archil share link that lasts seven days. It has the plan, the contract, the chat, and each elf's tool calls and commits, so anyone can check the work." |
| 11 | 2:28-2:42 | Back to the sketch, with the laptop boundary highlighted. Inset of the left terminal's last lines: `Cleaned up 3 elf sandbox(es).` and `Stays up   about 10 min (app and dashboard), then Archil deletes it`. | (sketch + terminal) | "Security, in one sentence: the brains think on my laptop with their built-in tools switched off, and their only hands act inside Archil, so code the agents write never runs on my machine." |
| 12 | 2:42-2:52 | Closing card: "Elves", REPO_URL, "@archildata  #ArchilHolidayHack". The report page is blurred behind it. | (closing card) | "One command, three elves, one shared Archil disk, one live app. That's Elves. The code is linked below." |

At about 2.5 words per second, every voice-over line fits its time slot. "@mentions" is read aloud as "at-mentions".

### Shooting order (the hook is filmed last)

1. **Rehearse.** Clear both terminals and run `./demo.sh --mock` once to check layout, the fork line and `elves ps`. The mock run still creates and forks real Archil sandboxes. It does not show the real app, real chat or the QA elf, and its timing is not representative.
2. **Start recording the screen.** Run `./demo.sh` on the left. When `>> Job …` appears, start `uv run elves watch <job-id> --until-done` on the right. The final frame stays on screen when the job ends.
3. **Sandbox list (optional).** If you want it, run `uv run elves ps --job <job-id>` as soon as `>> Elves are working` appears. Elf sandboxes are deleted when the job ends.
4. **App on the phone.** As soon as the `Elves run summary` box appears, start the phone's screen recording and scan the QR code under the box (shots 9 and 1). Do this within the 10-minute keep-alive.
5. **Report.** Record the report scroll (shot 10). The link stays valid for 7 days.
6. **Edit.** Record the voice-over separately. Speed up the planning wait and show its real time in a caption. Cut the dead air, then check the final length is between 2:30 and 3:00.

`elves ps` is read-only and prints no secrets: name, sandbox ID, job, agent, status and TTL of every sandbox labelled `app=elves`. Rehearse it once before relying on it.

### Optional second take: real elf-to-elf coordination

[`examples/north-pole.md`](../examples/north-pole.md) is a larger task with eight work packages built around one shared data layer. Its coordination rules have the data-layer owner announce `READY` with an @mention, and have the packages that consume it confirm against the pushed code. This gives the chat real reasons for elves to talk to each other:

```bash
uv run elves run --task-file examples/north-pole.md --team claude:3,codex:3 --keep-alive 10
```

This task ran live as Phase 5 `#10` with `--team claude:3,codex:3` (Santa + 6 elves): `921.7 s` total, `3` waves, `22` pulled commits, `51/0/0` `node:test` passed, `24/24` HTTP acceptance checks, `0` merge conflicts and `0` repair rounds. A fresh recording will still plan for longer than the Secret Santa demo and run much longer. Its dependency chain is deeper, so narrate only the @mentions that actually appear.

## X posts

Pick one of the three posts. Counts include the newlines.
- **Raw** is the text as written, with the placeholders.
- **On X** is the weighted count after REPO_URL and VIDEO_URL are replaced by real links. X counts every link as 23 characters, whatever its length.
- All three posts fit the 280-character limit under both counts. They use no emoji.

### Post A: the story (raw 243 · on X 272)

```text
I typed one command. 3 Claude elves built a Secret Santa app, each in its own @archildata sandbox, all sharing one disk for git and chat. Santa merged, tests passed, and the app went live on a public URL.

REPO_URL
VIDEO_URL
#ArchilHolidayHack
```

### Post B: the security angle (raw 241 · on X 270)

```text
Brains on your laptop, hands in @archildata sandboxes. Elves runs Claude agents with built-in tools off; their only hands are MCP tools that act in Archil, so code they write never runs on your machine.

REPO_URL
VIDEO_URL
#ArchilHolidayHack
```

### Post C: the numbers (raw 243 · on X 272)

```text
Real run: 1 command, 3 Claude elves, 4 @archildata sandboxes, 1 shared disk. Elves built in parallel in ~1 min. 0 merge conflicts, tests green, app live on an HTTPS URL, full report on a 7-day share link.

REPO_URL
VIDEO_URL
#ArchilHolidayHack
```

**Tips:**
- VIDEO_URL is the last link in each post, so X builds its preview card from it.
- Post C quotes the verified run, which predates dependency waves. Re-check "built in parallel in ~1 min" against the run you record, because dependent tasks now run in sequential waves. If the numbers differ, update the post and its counts.
- X tends to favor natively uploaded video. Consider attaching a 30-45 s cut (shots 1, 5-8 and 9) to the post.

## YouTube

**Title (62 characters):**

```text
Elves: 3 Claude Agents Build & Ship an App in Archil Sandboxes
```

Alternatives:
- `One Command, Three AI Elves, One Live App (Archil Sandboxes)` (60)
- `I Gave Santa One Command. 3 AI Elves Shipped the App.` (53)

**Description** (the chapters follow the script; every chapter is at least 10 s long and the first starts at 0:00, as YouTube requires):

```text
I typed one command, and three AI "elves" built, tested and launched a Secret Santa web app. None of the code they wrote ran on my laptop.

Elves is Santa's workshop for coding agents:
- Santa (Claude Opus) plans the work, writes a CONTRACT.md and gives each elf its own files.
- Santa's Archil sandbox is forked into one sandbox per elf, and each elf (Claude Sonnet) works on its own git branch.
- All sandboxes mount one shared Archil disk that holds the git repo, the task board, the chat and the logs.
- Santa's sandbox merges the branches with plain git and runs the tests. Santa's Claude brain only steps in to repair: at most two rounds for merge or test failures.
- Archil exposes the finished app on a public HTTPS URL, and a QA elf checks the live app there. Every run publishes a self-contained HTML report on a 7-day Archil share link.

Security in one line: the Claude brains run on my laptop with their built-in tools switched off. Their only hands are MCP tools that act inside Archil, so agent-written code never executes on my machine. Elves uses the Claude subscription login and never an API key.

This is a real run, not a mock. Santa planning is sped up in the video, and the real times are shown on screen.
Verified run: Santa + 3 elves = 4 Archil sandboxes, 63 s of parallel elf work, 0 merge conflicts, 0 repair rounds, npm test passed.

Code: REPO_URL

Try it (needs uv, Python 3.12+, an Archil API key, and Claude Code logged in with a claude.ai account; Codex CLI login is optional unless the team uses codex):
  uv sync
  cp .env.example .env        # set ARCHIL_API_KEY
  uv run elves init
  ./demo.sh --mock            # dry run: real Archil sandboxes, scripted elves, no Claude calls
  ./demo.sh                   # the real thing
  uv run elves watch <job-id> # live board, chat and tool calls from the shared disk

Chapters
0:00 One command, three elves, a live app
0:15 Running ./demo.sh
0:26 Santa plans (sped up)
0:38 Santa forks into three Archil sandboxes
0:52 Live watch: board and tool calls
1:08 Team chat with @mentions
1:24 Merge and tests
1:44 The live app on a phone
2:08 The shareable report
2:28 Security model and wrap-up

Built for the Archil Holiday Hackathon. Archil on X: @archildata

#ArchilHolidayHack #ClaudeCode #AIAgents
```

Before publishing:
- Replace REPO_URL.
- If you change the "Verified run" line to your recording's numbers, keep it consistent with Post C.
- Do not paste the report share link into the description unless you will refresh it. It expires after 7 days, and `uv run elves report <job-id>` prints a fresh one.

## Where the claims come from

| Claim | Code |
|---|---|
| One command using `examples/secret-santa.md`, 3 elves, 10-minute keep-alive | `demo.sh`, `examples/secret-santa.md` |
| Terminal stage lines and cleanup lines | `elves/orchestrator.py` (`run_job`) |
| Summary box (`Status` with test counts, `App`, `Dashboard`, `Report`, `Stays up`, `Pull`, QR code) | `elves/run_summary.py` (`summary_rows`, `print_run_summary`), `elves/qr.py` |
| Santa's @mention chat messages (plan, fork, merge result, app live) | `elves/orchestrator.py` (`run_job`) |
| Fork spawn (`Forking Santa into …`, `Forked myself into …`), with fresh sandboxes as the fallback (`node:24-bookworm`, labels, TTL, `/workshop` mount) | `elves/orchestrator.py` (`_spawn_elves_via_fork`, `_make_elf`), `elves/archil_client.py` (`create_elf_sandbox`) |
| One git branch per elf (`git checkout -B elf-N` in the forked `/work`; a fresh clone on the fallback path) | `elves/orchestrator.py` (`_fork_one_elf`, `_make_elf`) |
| Handoff and confirmation @mentions, final note to @santa | `elves/prompts/elf_work.md` (prompt instructions, not enforced) |
| Planning heartbeat on Santa's board row | `elves/orchestrator.py` (`_start_plan_heartbeat`) |
| Parsed test counts on the Tests card and in the summary box | `elves/report_visuals.py` (`parse_test_counts`, `format_test_counts`) |
| QA elf after showtime, one Santa repair if it finds problems | `elves/orchestrator.py` (`_run_qa_loop`), `elves/qa.py` |
| `elves ps` sandbox list | `elves/cli.py` (`ps`), `elves/archil_client.py` (`list_elves_sandboxes`) |
| Watch view (header, Board with latest tool call, Chat with highlighted @mentions); reads the disk only | `elves/watch.py`, `elves/watch_format.py` |
| Merge with `git merge --no-ff`, install/test, at most two repair rounds | `elves/orchestrator.py` (`_integrate`, `MAX_HEAL_ROUNDS`) |
| App started in Santa's sandbox, port exposed as `https://`, public URL checked | `elves/orchestrator.py`, `elves/archil_client.py` (`expose_port_url`) |
| Report sections and 7-day share link | `elves/report.py` (`render_report_html`, `SHARE_SECONDS`) |
| No built-in tools, nine MCP tools, commands run in the sandbox | `elves/brain_runner.py`, `elves/santa.py`, `elves/bridge.py`, [SECURITY.md](SECURITY.md) |
| Claude subscription login only | `elves/orchestrator.py`, `elves/brain_runner.py` (`claude_login_method`) |
| Verified-run numbers | [README](../README.md#verified-live-runs) |
