"""A deterministic sample job for ``docs/sample-report.html`` and for report layout tests.

Everything here is fake: no Archil sandbox, disk or share link and no Claude call is involved. Run

    uv run python -m elves.report_sample            # rewrite docs/sample-report.html
    uv run python -m elves.report_sample out.html   # or write somewhere else

The same builder makes teams of any size (``sample_report_data(elves=19)``) so tests can check the layout with
one elf, nineteen elves and very long messages.
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timezone
from pathlib import Path

from .brains import get_adapter
from .models import (
    BoardEntry,
    ChatMessage,
    IntegrationConfig,
    JobMetadata,
    LogEvent,
    SandboxUsage,
    TaskSpec,
    WorkshopPlan,
)
from .report import ReportData, render_report_html

SAMPLE_PATH = Path(__file__).resolve().parents[1] / "docs" / "sample-report.html"
SAMPLE_JOB_ID = "20261210-0900Z-secret-santa"
SAMPLE_APP_URL = "https://3000-sample-sandbox.example.com"
START = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)
START_MS = int(START.timestamp() * 1000)
PHASES = {"init_s": 6.2, "plan_s": 88.4, "spawn_s": 13.9, "work_s": 141.6, "integrate_s": 21.3, "showtime_s": 9.1}
SAMPLE_BANNER = (
    '<div class="notice-sample" role="note"><b>Sample report.</b> Generated offline from fake data by '
    "<code>uv run python -m elves.report_sample</code>: no Archil sandbox and no Claude call was used. "
    "The app address and its QR code are placeholders.</div>"
)
TASK = (
    "Build a Secret Santa web app: create a group, add participants with optional wish lists, draw names so "
    "nobody gets themselves, and give every participant a private reveal link.\n"
    "Keep it dependency-free (Node 22, node:test) and festive."
)
_FOCUS = [
    ("api", "API routes", "Implement POST /api/groups, POST /api/groups/:id/people and GET /api/reveal/:token.",
     ["server.js", "src/routes.js"]),
    ("ui", "Festive UI", "Build the single-page UI: group form, participant list, draw button and reveal page.",
     ["public/index.html", "public/app.js", "public/style.css"]),
    ("draw", "Draw algorithm", "Implement a derangement draw with exclusions and a seeded shuffle for tests.",
     ["src/draw.js"]),
    ("tests", "Tests", "Write node:test suites for the API contract and the draw invariants.",
     ["test/api.test.js", "test/draw.test.js"]),
    ("store", "Storage", "Keep groups in memory behind a small store module with TTL cleanup.", ["src/store.js"]),
]


def _phase_bounds() -> dict[str, tuple[int, int]]:
    bounds, cursor = {}, START_MS
    for key, seconds in PHASES.items():
        end = cursor + int(seconds * 1000)
        bounds[key[:-2]] = (cursor, end)
        cursor = end
    return bounds


def _brain(index: int) -> str:
    return "codex" if index % 3 == 0 else "claude"


def _task(index: int) -> TaskSpec:
    focus_id, title, instructions, owns = _FOCUS[(index - 1) % len(_FOCUS)]
    if index > len(_FOCUS):
        owns = [f"src/extra_{index}.js"]
        title = f"{title} (part {index})"
    return TaskSpec(id=f"{focus_id}-{index}", agent=f"elf-{index}", title=title, instructions=instructions, owns=owns)


def _events(
    rng: random.Random,
    agent: str,
    start: int,
    end: int,
    tools: list[str],
    count: int,
    write_paths: tuple[str, ...] = (),
) -> list[LogEvent]:
    """``count`` tool calls spread over ``[start, end]``; ``ts_ms`` is when each call finished, like the bridge.

    ``write_paths`` are the paths write_file/edit_file events may name: the files the agent owns, so the sample
    never shows an elf writing outside its ownership. Agents whose tool list never writes (Santa, the QA elf)
    need none.
    """
    events = []
    cursor = start + rng.randint(300, 1500)
    gap = max(400, (end - start) // max(1, count))
    for _ in range(count):
        tool = rng.choice(tools)
        duration = {
            "bash": rng.randint(900, 9000),
            "write_file": rng.randint(80, 400),
            "edit_file": rng.randint(80, 300),
            "read_file": rng.randint(40, 250),
            "list_files": rng.randint(40, 200),
            "grep": rng.randint(60, 300),
            "chat_say": rng.randint(60, 200),
            "chat_read": rng.randint(400, 2500),
            "board_update": rng.randint(50, 150),
        }[tool]
        finished = min(end, cursor + duration)
        if tool == "bash":
            args = {"command": rng.choice(["node --test", "npm test", "node --check server.js", "git status --short"])}
        elif tool in ("write_file", "edit_file"):
            args = {"path": rng.choice(write_paths)}
        elif tool == "read_file":
            args = {"path": rng.choice(["CONTRACT.md", "package.json", "src/store.js"])}
        elif tool == "list_files":
            args = {"path": "."}
        elif tool == "grep":
            args = {"pattern": rng.choice(["/api/groups", "reveal", "TODO"])}
        elif tool == "chat_say":
            args = {"message": "progress update"}
        elif tool == "board_update":
            args = {"status": "working"}
        else:  # chat_read
            args = {}
        ok = not (tool == "bash" and rng.random() < 0.12)
        events.append(
            LogEvent(ts_ms=finished, agent=agent, tool=tool, duration_ms=duration, ok=ok, args=args,
                     error=None if ok else "exit code 1")
        )
        cursor = finished + rng.randint(gap // 3, gap)
        if cursor >= end:
            break
    return events


def sample_report_data(elves: int = 4, *, long_message: bool = True, seed: int = 2026) -> ReportData:
    """A finished, successful job with ``elves`` elves, Santa and a QA elf; deterministic for a given seed."""
    elves = max(1, int(elves))
    rng = random.Random(seed)
    phases = _phase_bounds()
    names = [f"elf-{i}" for i in range(1, elves + 1)]
    team = {name: _brain(i) for i, name in enumerate(names, start=1)}
    # The sample team is claude/codex, and neither brain kind requires contained mode, so the report shows no
    # containment notice. The derivation follows the real adapter rule, so it stays right if the mix changes.
    contained = sorted({b for b in team.values() if get_adapter(b).requires_allow_contained})
    tasks = [_task(i) for i in range(1, elves + 1)]
    plan = WorkshopPlan(
        summary="Secret Santa app: an HTTP API, a festive single-page UI and node:test suites around a fair draw.",
        contract=(
            "# CONTRACT.md\n\n"
            "POST /api/groups {name} -> 201 {id}\n"
            "POST /api/groups/:id/people {name, wish?} -> 201 {personId}\n"
            "POST /api/groups/:id/draw -> 200 {pairs: n}  (nobody draws themselves)\n"
            "GET  /api/reveal/:token -> 200 {giver, receiver, wish}\n\n"
            "Errors are JSON: {error: string} with 400 or 404.\n"
        ),
        tasks=tasks,
        integration=IntegrationConfig(install="npm install", test="npm test", start="node server.js", port=3000),
    )

    work_start, work_end = phases["work"]
    plan_start, plan_end = phases["plan"]
    integrate_start, integrate_end = phases["integrate"]
    show_start, show_end = phases["showtime"]
    tool_logs: dict[str, list[LogEvent]] = {
        "santa": _events(rng, "santa", plan_start, plan_end, ["read_file", "list_files", "grep"], 6)
        + _events(rng, "santa", integrate_start, integrate_end, ["bash", "bash", "read_file", "board_update"], 7),
        "qa-elf": _events(rng, "qa-elf", show_start, show_end, ["bash", "chat_say"], 4),
    }
    work_tools = ["read_file", "write_file", "write_file", "edit_file", "bash", "bash", "grep", "chat_say", "chat_read",
                  "board_update"]
    for name, task in zip(names, tasks):
        tool_logs[name] = _events(
            rng, name, work_start, work_end, work_tools, rng.randint(14, 24), write_paths=tuple(task.owns)
        )

    commits_by_agent = {name: [f"{rng.getrandbits(28):07x} feat: {task.title.lower()}"] for name, task in zip(names, tasks)}
    commits_by_agent["santa"] = [f"{rng.getrandbits(28):07x} Merge {name}" for name in names] + [
        f"{rng.getrandbits(28):07x} fix: resolve route conflict in server.js"
    ]
    elf_results = {
        name: {"brain": team[name], "ok": True, "seconds": round(rng.uniform(95, 140), 1),
               "tool_calls": len(tool_logs[name])}
        for name in names
    }

    chat_lines = [
        (plan_end + 1_000, "santa", f"Plan is up: {elves} elf task{'s' if elves != 1 else ''}. Read CONTRACT.md first. "
                                     + " ".join(f"@{n}" for n in names[:6])),
        (work_start + 9_000, "elf-1", "@santa API skeleton is in server.js; routes return the contract shapes."),
    ]
    if elves >= 2:
        chat_lines.append((work_start + 21_000, "elf-2", "@elf-1 does POST /api/groups/:id/draw return the pair count?"))
        chat_lines.append((work_start + 26_000, "elf-1", "@elf-2 yes: {pairs: n}. Reveal tokens come from GET /api/reveal/:token."))
    if elves >= 3:
        chat_lines.append((work_start + 64_000, "elf-3", "@elf-1 the draw needs at least 2 people; I return 400 otherwise."))
    if long_message:
        detail = (
            "Draw invariants I am testing: every participant gives exactly one gift and receives exactly one; nobody "
            "draws themselves; exclusions (couples) are respected when possible and the API answers 409 when they "
            "cannot be; a seeded shuffle makes the tests repeatable. The tricky part turned out to be the retry "
            "loop: naive redraw-until-valid is fine for small groups, but with many exclusions it can spin for a "
            "while, so I build the derangement with a rejection cap and fall back to a constructive backtracking "
            "pass. Edge cases covered so far: two participants, three with one exclusion pair, and a twenty-person "
            "group with crossed exclusions. The API returns the pair count rather than the pairs themselves, since "
            "the reveal links carry the actual assignments. I also checked that a reshuffle after adding a late "
            "participant never reuses an old token. "
        )
        chat_lines.append((work_start + 88_000, names[-1], f"@santa {detail}Done for now, back to the board."))
    chat_lines += [
        (work_end - 4_000, names[0], "@santa all my tests pass locally (node --test)."),
        (integrate_start + 6_000, "santa", "Merging branches. Conflict in server.js between elf-1 and elf-2; repairing."),
        (integrate_end - 2_000, "santa", "Integration green: 23 passed, 1 skipped. Starting the app on port 3000."),
        (show_start + 4_000, "qa-elf", "@elf-2 the reveal page has no label on the token input. Round 1: 1 finding."),
        (show_end - 1_000, "qa-elf", "QA round 2 passed. Ship it!"),
    ]
    chat = [ChatMessage(ts_ms=ts, agent=agent, message=text) for ts, agent, text in sorted(chat_lines)]

    board = [BoardEntry(agent="santa", status="done", summary="Merged every branch, repaired one conflict, app is live.")]
    board += [
        BoardEntry(agent=name, status="done", summary=f"{task.title}: done and tested.", brain=team[name])
        for name, task in zip(names, tasks)
    ]
    board.append(BoardEntry(agent="qa-elf", status="done", summary="Two QA rounds against the live URL; 1 finding repaired."))

    spawn_start, _ = phases["spawn"]
    sandboxes = [
        SandboxUsage(agent="santa", sandbox_id="sbx-7f3a91c0d2e4b8", vcpu=2, mem_mib=4096, started_ms=START_MS + 2_000,
                     ended_ms=show_end + 4_000, keep_alive_seconds=600)
    ]
    for i, name in enumerate(names, start=1):
        sandboxes.append(
            SandboxUsage(agent=name, sandbox_id=f"sbx-{i:02d}{rng.getrandbits(40):010x}", vcpu=2, mem_mib=4096,
                         started_ms=spawn_start + 1_500 * i, ended_ms=work_end + 3_000 + 400 * i)
        )
    sandboxes.append(
        SandboxUsage(agent="qa-elf", sandbox_id="sbx-qa5e21b7aa90", vcpu=2, mem_mib=4096, started_ms=show_start,
                     ended_ms=show_end + 2_000)
    )
    duration = round(sum(PHASES.values()) + 5.0, 1)
    meta = JobMetadata(
        job_id=SAMPLE_JOB_ID,
        task=TASK,
        created_at=START.isoformat(timespec="seconds"),
        status="done",
        mode="claude",
        elves_count=elves,
        app_url=SAMPLE_APP_URL,
        tests_passed=True,
        duration_seconds=duration,
        team=team,
        contained_brains=contained,
        sandboxes=sandboxes,
    )
    graph_lines = [
        f"* {commits_by_agent['santa'][-1][:7]} (HEAD -> main, origin/main) fix: resolve route conflict in server.js",
    ]
    for name in names[::-1][:5]:
        graph_lines += [
            f"*   {rng.getrandbits(28):07x} Merge {name}",
            "|\\  ",
            f"| * {commits_by_agent[name][0][:7]} ({name}) {commits_by_agent[name][0][8:]}",
            "|/  ",
        ]
    graph_lines.append(f"* {rng.getrandbits(28):07x} (tag: plan) chore: contract and package.json from Santa")
    summary = {
        "status": "done",
        "tests_passed": True,
        "test_counts": {"passed": 23, "failed": 0, "skipped": 1, "total": 24},
        "duration_seconds": duration,
        "app_url": SAMPLE_APP_URL,
        "sandboxes_used": len(sandboxes),
        "merged_branches": names,
        "merge_conflicts": ["elf-2"] if elves >= 2 else [],
        "heal_rounds": 1 if elves >= 2 else 0,
        "spawn_mode": "fork",
        "step_timings": {**PHASES, "report_s": 5.0, "total_s": duration},
        "plan_attempts": [{"attempt": 1, "seconds": 84.9, "output_tokens": 3120, "num_turns": 1, "problems": []}],
        "commits_by_agent": commits_by_agent,
        "elf_results": elf_results,
        "team": team,
        "contained_brains": contained,
        "contained_dir_checks": [
            {"agent": name, "brain": team[name], "clean": True, "unexpected_entries": []}
            for name in names if team[name] in contained
        ],
        "ownership_checks": [
            {"agent": name, "branch": f"{name}/{task.id}", "touched": task.owns, "owned": task.owns,
             "violations": [], "clean": True}
            for name, task in zip(names, tasks)
        ],
        "merge_graph": "\n".join(graph_lines),
        "keep_alive_minutes": 10,
        "qa_rounds": [
            {"round": 1, "status": "failed", "checks": ["contract", "accessibility", "happy path"],
             "findings": [{"mention": "elf-2" if elves >= 2 else "elf-1",
                           "text": "the reveal page has no label on the token input", "repaired": True}]},
            {"round": 2, "status": "passed", "checks": ["contract", "accessibility", "happy path"], "findings": []},
        ],
    }
    return ReportData(
        job_id=SAMPLE_JOB_ID, task=TASK, meta=meta, plan=plan, summary=summary, board=board, chat=chat,
        tool_logs=tool_logs,
    )


def render_sample_report(elves: int = 4) -> str:
    """The sample page exactly as committed at ``docs/sample-report.html``."""
    now_ms = START_MS + int((sum(PHASES.values()) + 10) * 1000)
    return render_report_html(
        sample_report_data(elves), now_ms=now_ms, banner_html=SAMPLE_BANNER, title_prefix="Elves sample report"
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0]) if args else SAMPLE_PATH
    target.write_text(render_sample_report(), encoding="utf-8", newline="\n")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
