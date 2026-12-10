"""``result/report.html``: one self-contained page (inline CSS, no external assets) describing a finished job."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, WorkshopPlan
from .workshop import (
    job_prefix,
    read_all_tool_logs,
    read_board,
    read_chat,
    read_job_meta,
    read_plan,
    read_result,
    read_task,
    write_job_meta,
    write_result,
)

_MENTION = re.compile(r"@([a-zA-Z0-9_-]+)")
_NOTABLE = {"bash", "write_file", "edit_file", "read_file", "grep", "list_files", "chat_say", "board_update", "chat_read"}
SHARE_SECONDS = 604800


@dataclass
class ReportData:
    job_id: str
    task: str = ""
    meta: JobMetadata | None = None
    plan: WorkshopPlan | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    board: list[BoardEntry] = field(default_factory=list)
    chat: list[ChatMessage] = field(default_factory=list)
    tool_logs: dict[str, list[LogEvent]] = field(default_factory=dict)


def collect_report_data(disk: Any, job_id: str) -> ReportData:
    return ReportData(
        job_id=job_id,
        task=read_task(disk, job_id).replace("# Task", "").strip(),
        meta=read_job_meta(disk, job_id),
        plan=read_plan(disk, job_id),
        summary=read_result(disk, job_id) or {},
        board=read_board(disk, job_id),
        chat=read_chat(disk, job_id),
        tool_logs=read_all_tool_logs(disk, job_id),
    )


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _hue(agent: str, agents: list[str]) -> int:
    if agent == "santa":
        return 2
    others = sorted(a for a in agents if a != "santa")
    palette = [205, 145, 38, 285, 175, 325, 100, 15]
    return palette[others.index(agent) % len(palette)] if agent in others else 220


def _safe_link(url: str | None, label: str | None = None) -> str:
    if url and url.startswith(("http://", "https://")):
        return f'<a href="{_esc(url)}" target="_blank" rel="noopener noreferrer">{_esc(label or url)}</a>'
    return _esc(url or "-")


def _mentions(text: str, agents: list[str]) -> str:
    escaped = html.escape(text, quote=True)
    return _MENTION.sub(
        lambda m: f'<span class="chip" style="--h:{_hue(m.group(1), agents)}">@{m.group(1)}</span>', escaped
    )


def _badge(agent: str, agents: list[str]) -> str:
    return f'<span class="badge" style="--h:{_hue(agent, agents)}">{_esc(agent)}</span>'


def _arg_preview(ev: LogEvent) -> str:
    for key in ("command", "path", "pattern", "message", "status"):
        if key in ev.args:
            return str(ev.args[key]).replace("\n", " ")[:110]
    return ""


CSS = """
:root { color-scheme: light dark; --bg:#f6f4ef; --card:#ffffff; --ink:#1d2330; --muted:#667085; --line:#e3e0d8;
  --accent:#b3261e; --ok:#1a7f4b; --bad:#b3261e; --code:#f0eee8; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0f1713; --card:#16221b; --ink:#eef3ee; --muted:#9fb0a5; --line:#27382d; --accent:#ff7a70;
    --ok:#5fd694; --bad:#ff8a80; --code:#0d1511; }
}
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }
.wrap { max-width:1000px; margin:0 auto; padding:2rem 1rem 4rem; }
h1 { margin:.2rem 0; font-size:1.8rem; } h2 { margin:2.2rem 0 .8rem; font-size:1.2rem; border-bottom:2px solid var(--line); padding-bottom:.3rem; }
.sub { color:var(--muted); margin:.2rem 0 1.2rem; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:.7rem; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:.8rem 1rem; }
.card .k { color:var(--muted); font-size:.75rem; text-transform:uppercase; letter-spacing:.06em; }
.card .v { font-size:1.35rem; font-weight:650; word-break:break-word; }
.pass { color:var(--ok); } .fail { color:var(--bad); }
table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
th,td { text-align:left; padding:.5rem .7rem; border-bottom:1px solid var(--line); vertical-align:top; font-size:.9rem; }
th { color:var(--muted); font-weight:600; font-size:.75rem; text-transform:uppercase; letter-spacing:.05em; }
tr:last-child td { border-bottom:0; }
.badge { display:inline-block; padding:.05rem .55rem; border-radius:999px; font-weight:600; font-size:.82rem;
  color:hsl(var(--h) 65% 28%); background:hsl(var(--h) 70% 90%); border:1px solid hsl(var(--h) 55% 70%); }
@media (prefers-color-scheme: dark) { .badge { color:hsl(var(--h) 80% 82%); background:hsl(var(--h) 40% 20%); border-color:hsl(var(--h) 40% 38%); } }
.chip { font-weight:700; padding:0 .3rem; border-radius:6px; color:hsl(var(--h) 65% 28%); background:hsl(var(--h) 85% 85%); }
@media (prefers-color-scheme: dark) { .chip { color:hsl(var(--h) 85% 85%); background:hsl(var(--h) 45% 24%); } }
.pill { padding:.05rem .5rem; border-radius:6px; font-size:.8rem; font-weight:600; background:var(--code); }
.pill.done { color:var(--ok); } .pill.failed,.pill.blocked { color:var(--bad); }
.chat { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:.4rem .9rem; }
.msg { display:grid; grid-template-columns:4.7rem 6.5rem 1fr; gap:.6rem; padding:.45rem 0; border-bottom:1px solid var(--line); }
.msg:last-child { border-bottom:0; } .msg .t { color:var(--muted); font-variant-numeric:tabular-nums; font-size:.82rem; }
details { background:var(--card); border:1px solid var(--line); border-radius:12px; margin:.6rem 0; padding:.55rem .9rem; }
summary { cursor:pointer; font-weight:600; }
code,pre { background:var(--code); border-radius:8px; font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace; }
code { padding:.05rem .3rem; } pre { padding:.8rem; overflow:auto; white-space:pre-wrap; word-break:break-word; }
a { color:var(--accent); } .muted { color:var(--muted); } footer { margin-top:3rem; color:var(--muted); font-size:.85rem; }
"""


def render_report_html(data: ReportData) -> str:
    meta, plan, summary = data.meta, data.plan, data.summary
    agents = sorted(
        {b.agent for b in data.board} | {m.agent for m in data.chat} | set(data.tool_logs)
        | ({t.agent for t in plan.tasks} if plan else set()) | {"santa"}
    )
    tests = summary.get("tests_passed", meta.tests_passed if meta else None)
    tests_html = (
        '<span class="pass">PASS</span>' if tests else '<span class="fail">FAIL</span>' if tests is False else "-"
    )
    elves = len([a for a in agents if a != "santa"])
    duration = summary.get("duration_seconds") or (meta.duration_seconds if meta else None)
    app_url = summary.get("app_url") or (meta.app_url if meta else None)
    status = summary.get("status") or (meta.status if meta else "unknown")
    timings = summary.get("step_timings") or {}

    def card(key: str, value: str) -> str:
        return f'<div class="card"><div class="k">{_esc(key)}</div><div class="v">{value}</div></div>'

    cards = [
        card("Status", _esc(status)),
        card("Elves", str(elves)),
        card("Sandboxes", _esc(summary.get("sandboxes_used", elves + 1))),
        card("Time", _esc(f"{duration:.0f}s") if duration else "-"),
        card("Tests", tests_html),
        card("Merge conflicts", _esc(len(summary.get("merge_conflicts", [])))),
        card("Repair rounds", _esc(summary.get("heal_rounds", 0))),
    ]
    if app_url:
        cards.append(card("App", _safe_link(app_url, "open the app")))

    out: list[str] = []
    out.append(
        f'<h1>{_esc(data.task or (meta.task if meta else data.job_id))}</h1>'
        f'<p class="sub">Job <code>{_esc(data.job_id)}</code>'
        + (f" &middot; mode {_esc(meta.mode)}" if meta else "")
        + (f" &middot; {_esc(meta.created_at)}" if meta and meta.created_at else "")
        + "</p>"
    )
    out.append('<div class="cards">' + "".join(cards) + "</div>")
    if timings:
        out.append(
            '<p class="sub">Steps: '
            + " &middot; ".join(f"{_esc(k.replace('_s', ''))} {v:.0f}s" for k, v in timings.items())
            + "</p>"
        )

    out.append("<h2>Board</h2><table><tr><th>Agent</th><th>Status</th><th>Summary</th><th>Owns</th></tr>")
    owns = {t.agent: ", ".join(t.owns) for t in plan.tasks} if plan else {}
    for b in data.board:
        out.append(
            f"<tr><td>{_badge(b.agent, agents)}</td><td><span class=\"pill {_esc(b.status)}\">{_esc(b.status)}</span></td>"
            f"<td>{_esc(b.summary)}</td><td><code>{_esc(owns.get(b.agent, ''))}</code></td></tr>"
        )
    if not data.board:
        out.append('<tr><td colspan="4" class="muted">no board entries</td></tr>')
    out.append("</table>")

    out.append("<h2>Chat</h2><div class=\"chat\">")
    for m in data.chat:
        stamp = datetime.fromtimestamp(m.ts_ms / 1000).strftime("%H:%M:%S")
        out.append(
            f'<div class="msg"><span class="t">{stamp}</span><span>{_badge(m.agent, agents)}</span>'
            f"<span>{_mentions(m.message, agents)}</span></div>"
        )
    if not data.chat:
        out.append('<p class="muted">no messages</p>')
    out.append("</div>")

    out.append("<h2>What each agent did</h2>")
    commits = summary.get("commits_by_agent", {})
    for agent in agents:
        events = [e for e in data.tool_logs.get(agent, []) if e.tool in _NOTABLE]
        agent_commits = commits.get(agent, [])
        if not events and not agent_commits:
            continue
        out.append(
            f"<details><summary>{_badge(agent, agents)} &nbsp;{len(events)} tool calls, {len(agent_commits)} commit(s)</summary>"
        )
        if agent_commits:
            out.append("<p><b>Commits</b></p><ul>" + "".join(f"<li><code>{_esc(c)}</code></li>" for c in agent_commits) + "</ul>")
        if events:
            out.append("<p><b>Tool calls</b></p><table><tr><th>Tool</th><th>What</th><th>ms</th><th></th></tr>")
            for ev in events[:120]:
                out.append(
                    f"<tr><td><code>{_esc(ev.tool)}</code></td><td>{_esc(_arg_preview(ev))}</td>"
                    f"<td>{ev.duration_ms}</td><td>{'<span class=\"pass\">ok</span>' if ev.ok else '<span class=\"fail\">failed</span>'}</td></tr>"
                )
            if len(events) > 120:
                out.append(f'<tr><td colspan="4" class="muted">{len(events) - 120} more not shown</td></tr>')
            out.append("</table>")
        out.append("</details>")

    out.append("<h2>Plan and contract</h2>")
    if plan:
        out.append(f"<p>{_esc(plan.summary)}</p><table><tr><th>Agent</th><th>Task</th><th>Owns</th></tr>")
        for t in plan.tasks:
            out.append(
                f"<tr><td>{_badge(t.agent, agents)}</td><td><b>{_esc(t.title)}</b><br>{_esc(t.instructions)}</td>"
                f"<td><code>{_esc(', '.join(t.owns))}</code></td></tr>"
            )
        out.append("</table>")
        i = plan.integration
        out.append(
            f"<p>Integration: install <code>{_esc(i.install)}</code>, test <code>{_esc(i.test)}</code>, "
            f"start <code>{_esc(i.start)}</code>, port <code>{_esc(i.port)}</code></p>"
        )
        out.append(f"<details open><summary>CONTRACT.md</summary><pre>{_esc(plan.contract)}</pre></details>")
    else:
        out.append('<p class="muted">no plan stored</p>')
    if summary.get("error"):
        out.append(f'<h2>Error</h2><pre class="fail">{_esc(summary["error"])}</pre>')

    out.append(
        "<footer>Built by Santa's elves. Everything on this page was read from a shared Archil disk "
        "(chat, board, logs and plan), and every agent worked in its own Archil sandbox.</footer>"
    )
    title = _esc(data.task or data.job_id)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Elves report: {title[:80]}</title><style>{CSS}</style></head>"
        f'<body><div class="wrap">{"".join(out)}</div></body></html>'
    )


def publish_report(disk: Any, job_id: str) -> str:
    """Render the report from the disk, upload it, create a 7-day share link and remember it."""
    data = collect_report_data(disk, job_id)
    key = f"{job_prefix(job_id)}/result/report.html"
    disk.put_object(key, render_report_html(data), "text/html; charset=utf-8")
    url = disk.share(key, expires_in=SHARE_SECONDS).url
    if data.meta:
        data.meta.report_url = url
        write_job_meta(disk, data.meta)
    summary = dict(data.summary)
    summary["report_url"] = url
    summary["report_generated_at"] = int(time.time())
    write_result(disk, job_id, summary)
    return url
