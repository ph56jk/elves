# Demo video, X posts and YouTube text

This file is the final shot list and posting copy for the Archil Holiday Hackathon submission. [DEMO.md](DEMO.md) is the general recording guide; this file is what to film, say and post. Every claim here was checked against the code, and `tests/test_video_doc.py` keeps the post lengths, chapter times, script timings and quoted commands honest.

## Before recording

These facts shape the script. Ignoring them would put a false claim in the video.

1. **Record a real Claude run, not `--mock`.** Mock mode always builds a fixed "Santa's Wish List" app with scripted chat lines (`elves/mock_elf.py`). Use `./demo.sh --mock` only to rehearse window layout and timing.
2. **@mentions in chat.** Two chat messages are always posted by the orchestrator, and both @mention every elf:
   - the plan message, `Plan ready: @elf-1 takes '…'; @elf-2 takes '…'; @elf-3 takes '…'. Read CONTRACT.md and own only your files.`
   - the merge message, `Merged @elf-1, @elf-2, @elf-3. Tests PASSED.`

   Elf-to-elf @mentions are **not** guaranteed. The elf prompt only asks for one when an interface has to be settled (`elves/prompts/elf_work.md`). The default voice-over line below claims only what is guaranteed.
3. **Board statuses.** Elves start as `queued`. Real elves are only asked to post `done` at the end, so a row can jump straight from `queued` to `done`. The "Latest tool call" column is what updates live.
4. **Evidence that tests passed.** The video can show:
   - the watch header `tests=pass`
   - the chat line `Tests PASSED.`
   - the report's Tests card `PASS`

   Raw `npm test` output is not shown anywhere, so do not promise it.
5. **The app URL lives about 10 minutes.** `demo.sh` passes `--keep-alive 10`. Film the phone and app shots right after `Done.` appears. The report link lasts 7 days and still works after the sandbox is gone.
6. **Planning is the slow part.** In the verified run it took 287 s (4 min 47 s) of the whole job. Speed it up in the edit, and put the real time in a caption.
7. **Merging is plain git.** The merge itself is done by the deterministic orchestrator, which runs `git merge --no-ff` in Santa's sandbox. Santa's Claude brain is used only for repair rounds. The script's wording reflects this.
8. **Do not quote a total run time.** The report's Time card is measured before the report is published and the sandboxes are cleaned up, so it reads a few seconds lower than the CLI's `done in Ns`. Quote per-phase numbers instead.

Numbers marked ⟦like this⟧ come from the verified run in the [README](../README.md#verified-live-run). Replace them with the numbers from the run you actually record. The verified run's numbers are:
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
| 4 | 0:26-0:38 | Right terminal: start the watcher. The header shows `Status: planning   mode=claude  elves=3`. The left terminal shows `>> Santa is planning with Claude (opus)`. Speed ramp with the caption "Real time: Santa planned for ⟦4 min 47 s⟧, sped up." | `uv run elves watch <job-id> --until-done` (copy the id from the `>> Job` line, or find it with `uv run elves jobs`) | "A second window just watches. Santa, running Claude Opus, writes the plan and a contract, and gives each elf its own files. This part is sped up." |
| 5 | 0:38-0:52 | The watch Board fills: `santa` shows `working`, "waiting for the elves"; `elf-1`, `elf-2` and `elf-3` show `queued` with their task titles. The left terminal shows `>> Spawning 3 elf sandbox(es) in parallel`, then `>> Elves are working (Claude sonnet)`. *Optional third pane:* the sandbox list prints 4 names ending in `-santa`, `-elf-1`, `-elf-2` and `-elf-3`, each `running`. | Optional, read-only: `uv run python -c "from elves.config import load_settings; from elves.archil_client import create_client; [print(b.name, b.status) for b in create_client(load_settings()).sandboxes.list(labels={'app': 'elves', 'job': '<job-id>'})]"` | "Now three sandboxes start in parallel, one per elf. Each elf is Claude Sonnet with its own Linux box and its own git branch, and they all mount one shared Archil disk." |
| 6 | 0:52-1:08 | Watch, zoomed on the **Latest tool call** column as it ticks. Three different activities show at once, for example `bash(npm install && node --test …)` and `elf-2 writing public/app.js`. Caption: "Real time: ⟦63 s⟧ of parallel work." | same watch window | "This column is live. Every command and file write runs inside that elf's sandbox, not on my laptop, and the watcher only reads the shared disk. In this run the elves built their parts in about ⟦a minute⟧." |
| 7 | 1:08-1:24 | Zoom on the **Chat** panel. Santa's `Plan ready: @elf-1 takes '…'; …` appears, with each @mention bold, underlined and in that elf's color. Elf messages from the run appear below it. | same watch window | Default: "The team chat is just files on that shared disk. Santa hands out the work with @mentions, and every message shows up here, live." *Add only if it is really on screen:* "Here elf-2 @mentions elf-1 to agree on the API before using it." |
| 8 | 1:24-1:44 | The left terminal shows `>> Santa is merging the elf branches`, then `>> Starting the app`. In the watch, the Status changes `integrating` → `showtime`, the header shows `tests=pass`, and the chat shows `Merged @elf-1, @elf-2, @elf-3. Tests PASSED.` | same two windows | "When all three elves are done, Santa's sandbox merges their branches into main with plain git, then runs npm install and npm test. ⟦Zero merge conflicts.⟧ Tests pass. If something broke, Santa's Claude brain would get up to two repair rounds." |
| 9 | 1:44-2:08 | The left terminal shows the `Elves run summary` box (`Status     done, tests passed`, `App        https://3000-….archil.app`, `Dashboard  https://8080-….archil.app/live.html`, `Report     https://…`). Open the App URL on the phone, either from a QR code in the desktop browser's share menu or by typing it. Add at least three names, draw pairs, click a giver to reveal their recipient, and show that nobody drew themselves. | Page: the `App` URL (Archil `expose_port` hostname with `https://`) | "Archil exposes port 3000 as a public HTTPS link. This is the real app, running in Santa's sandbox, on my phone. Add four friends, click draw, tap a giver… and nobody gets themselves." |
| 10 | 2:08-2:28 | Desktop browser: open the `Report` link and scroll slowly through these sections:<br>• the summary cards (Status · Elves · Sandboxes · Time · Tests · Merge conflicts · Repair rounds · App)<br>• Board<br>• Chat<br>• "What each agent did" (open one elf to show its commits and tool calls)<br>• "Plan and contract" | Page: the `Report` URL (`report.html` on a 7-day Archil share link) | "Every run also publishes one HTML report on an Archil share link that lasts seven days. It has the plan, the contract, the chat, and each elf's tool calls and commits, so anyone can check the work." |
| 11 | 2:28-2:42 | Back to the sketch, with the laptop boundary highlighted. Inset of the left terminal's last lines: `Cleaned up 3 elf sandbox(es).` and `Stays up   about 10 min (app and dashboard), then Archil deletes it`. | (sketch + terminal) | "Security, in one sentence: the brains think on my laptop with their built-in tools switched off, and their only hands act inside Archil, so code the agents write never runs on my machine." |
| 12 | 2:42-2:52 | Closing card: "Elves", REPO_URL, "@archildata  #ArchilHolidayHack". The report page is blurred behind it. | (closing card) | "One command, three elves, one shared Archil disk, one live app. That's Elves. The code is linked below." |

At about 2.5 words per second, every voice-over line fits its time slot. "@mentions" is read aloud as "at-mentions".

### Shooting order (the hook is filmed last)

1. **Rehearse.** Clear both terminals and run `./demo.sh --mock` once to check layout and timing. The mock run still creates real Archil sandboxes, so it also tests the optional sandbox-list command in shot 5. It does not show the real app or real chat.
2. **Start recording the screen.** Run `./demo.sh` on the left. When `>> Job …` appears, start `uv run elves watch <job-id> --until-done` on the right. The final frame stays on screen when the job ends.
3. **Sandbox list (optional).** If you want it, run the command as soon as `>> Elves are working` appears. Elf sandboxes are deleted when the job ends.
4. **App on the phone.** As soon as `Done.` appears, start the phone's screen recording and open the App URL (shots 9 and 1). Do this within the 10-minute keep-alive.
5. **Report.** Record the report scroll (shot 10). The link stays valid for 7 days.
6. **Edit.** Record the voice-over separately. Speed up the planning wait and show its real time in a caption. Cut the dead air, then check the final length is between 2:30 and 3:00.

The optional sandbox-list command is read-only and prints no secrets. It uses `client.sandboxes.list(labels=…)` and the sandbox `name` and `status` properties from the `archil` 0.27.0 SDK. Rehearse it once before relying on it.

### Optional second take: real elf-to-elf coordination

[`examples/north-pole.md`](../examples/north-pole.md) is a larger task with eight work packages built around one shared data layer. Its coordination rules have the data-layer owner announce `READY` with an @mention, and have the packages that consume it confirm against the pushed code. This gives the chat real reasons for elves to talk to each other:

```bash
uv run elves run --task-file examples/north-pole.md --elves 8 --keep-alive 10
```

This task has not been run live yet. It uses 9 sandboxes and will plan for longer than the Secret Santa demo. Narrate only the @mentions that actually appear.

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
- Post C quotes the verified run. If the run you record has different numbers, update the post.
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
- Each elf (Claude Sonnet) gets its own Archil sandbox and its own git branch.
- All sandboxes mount one shared Archil disk that holds the git repo, the task board, the chat and the logs.
- Santa's sandbox merges the branches with plain git and runs the tests. Santa's Claude brain only steps in to repair, at most two rounds.
- Archil exposes the finished app on a public HTTPS URL, and every run publishes a self-contained HTML report on a 7-day Archil share link.

Security in one line: the Claude brains run on my laptop with their built-in tools switched off. Their only hands are MCP tools that act inside Archil, so agent-written code never executes on my machine. Elves uses the Claude subscription login and never an API key.

This is a real run, not a mock. Santa planning is sped up in the video, and the real times are shown on screen.
Verified run: Santa + 3 elves = 4 Archil sandboxes, 63 s of parallel elf work, 0 merge conflicts, 0 repair rounds, npm test passed.

Code: REPO_URL

Try it (needs uv, Python 3.12+, an Archil API key, and Claude Code logged in with a claude.ai account):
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
0:38 Three Archil sandboxes in parallel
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
| Summary box (`App`, `Dashboard`, `Report`, `Stays up`) | `elves/run_summary.py` (`summary_rows`, `print_run_summary`) |
| Santa's @mention chat messages (plan, merge result, app live) | `elves/orchestrator.py` (`run_job`) |
| Parallel sandbox creation, `node:24-bookworm`, labels, TTL, `/workshop` mount | `elves/orchestrator.py`, `elves/archil_client.py` (`create_elf_sandbox`) |
| One clone and git branch per elf | `elves/orchestrator.py` (`_make_elf`) |
| Watch view (header, Board with latest tool call, Chat with highlighted @mentions); reads the disk only | `elves/watch.py`, `elves/watch_format.py` |
| Merge with `git merge --no-ff`, install/test, at most two repair rounds | `elves/orchestrator.py` (`_integrate`, `MAX_HEAL_ROUNDS`) |
| App started in Santa's sandbox, port exposed as `https://`, public URL checked | `elves/orchestrator.py`, `elves/archil_client.py` (`expose_port_url`) |
| Report sections and 7-day share link | `elves/report.py` (`render_report_html`, `SHARE_SECONDS`) |
| No built-in tools, nine MCP tools, commands run in the sandbox | `elves/brain_runner.py`, `elves/santa.py`, `elves/bridge.py`, [SECURITY.md](SECURITY.md) |
| Claude subscription login only | `elves/orchestrator.py`, `elves/brain_runner.py` (`claude_login_method`) |
| Verified-run numbers | [README](../README.md#verified-live-run) |
