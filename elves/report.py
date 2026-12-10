"""``result/report.html``: one self-contained page (inline CSS, no external assets) describing a finished job."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .archil_client import redact_secrets
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, WorkshopPlan
from .report_styles import ENHANCED_CSS, header_html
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
_URL_USERINFO = re.compile(r"(https?://)[^/@\s]+@")
_NOTABLE = {"bash", "write_file", "edit_file", "read_file", "grep", "list_files", "chat_say", "board_update", "chat_read"}
SHARE_SECONDS = 604800


def redact_url_userinfo(text: str) -> str:
    """Remove credentials embedded in HTTP(S) URLs while keeping the scheme and host visible."""
    return _URL_USERINFO.sub(r"\1[REDACTED]@", text)


def public_text(text: str) -> str:
    """Text safe to publish in a report: known token shapes and URL userinfo are redacted."""
    return redact_secrets(redact_url_userinfo(text))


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


def planning_summary(summary: dict[str, Any]) -> str | None:
    """Plan duration for the reports, e.g. ``92s; 1 attempt: 88s, 2,345 output tokens, 1 turn``; None if unknown."""
    plan_s = (summary.get("step_timings") or {}).get("plan_s")
    attempts = [a for a in (summary.get("plan_attempts") or []) if isinstance(a, dict)]
    if not isinstance(plan_s, (int, float)) and not attempts:
        return None
    parts = [f"{plan_s:.0f}s"] if isinstance(plan_s, (int, float)) else []
    if attempts:
        details = []
        for a in attempts:
            bits = [f"{a['seconds']:.0f}s" if isinstance(a.get("seconds"), (int, float)) else "?s"]
            if isinstance(a.get("output_tokens"), int):
                bits.append(f"{a['output_tokens']:,} output tokens")
            if isinstance(a.get("num_turns"), int):
                bits.append(f"{a['num_turns']} turn{'' if a['num_turns'] == 1 else 's'}")
            if a.get("problems"):
                bits.append("rejected")
            details.append(", ".join(bits))
        parts.append(f"{len(attempts)} attempt{'' if len(attempts) == 1 else 's'}: " + "; ".join(details))
    return "; ".join(parts)


def _esc(value: Any) -> str:
    return html.escape(public_text(str(value)), quote=True)


def _hue(agent: str, agents: list[str]) -> int:
    if agent == "santa":
        return 2
    others = sorted(a for a in agents if a != "santa")
    palette = [205, 145, 38, 285, 175, 325, 100, 15]
    return palette[others.index(agent) % len(palette)] if agent in others else 220


def _safe_link(url: str | None, label: str | None = None) -> str:
    """Render a URL as inert text: the public report must not contain external links."""
    return _esc(url or label or "-")


def _mentions(text: str, agents: list[str]) -> str:
    escaped = html.escape(public_text(text), quote=True)
    return _MENTION.sub(
        lambda m: f'<span class="chip" style="--h:{_hue(m.group(1), agents)}">@{m.group(1)}</span>', escaped
    )


def _badge(agent: str, agents: list[str]) -> str:
    return f'<span class="badge" style="--h:{_hue(agent, agents)}">{_esc(agent)}</span>'


def _arg_preview(ev: LogEvent) -> str:
    for key in ("command", "path", "pattern", "message", "status"):
        if key in ev.args:
            return public_text(str(ev.args[key]).replace("\n", " "))[:110]
    return ""


CSS = ENHANCED_CSS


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
    duration = summary.get("duration_seconds")
    if duration is None and meta:
        duration = meta.duration_seconds
    app_url = summary.get("app_url") or (meta.app_url if meta else None)
    status = summary.get("status") or (meta.status if meta else "unknown")
    timings = summary.get("step_timings") or {}
    plan_s = timings.get("plan_s")
    planning = planning_summary(summary)

    def card(key: str, value: str) -> str:
        return f'<div class="card"><div class="k">{_esc(key)}</div><div class="v">{value}</div></div>'

    cards = [
        card("Status", _esc(status)),
        card("Elves", str(elves)),
        card("Sandboxes", _esc(summary.get("sandboxes_used", elves + 1))),
        card("Time", _esc(f"{duration:.0f}s") if duration is not None else "-"),
        card("Planning", _esc(f"{plan_s:.0f}s") if isinstance(plan_s, (int, float)) else "-"),
        card("Tests", tests_html),
        card("Merge conflicts", _esc(len(summary.get("merge_conflicts", [])))),
        card("Repair rounds", _esc(summary.get("heal_rounds", 0))),
    ]
    if app_url:
        cards.append(card("App", _safe_link(app_url)))

    out: list[str] = []
    heading_title = _esc(data.task or (meta.task if meta else data.job_id))
    out.append(
        header_html(heading_title)
        + f'<p class="sub">Job <code>{_esc(data.job_id)}</code>'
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
    if planning:
        out.append(f'<p class="sub">Planning: {_esc(planning)}</p>')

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
