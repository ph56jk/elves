"""``result/report.md``: a Markdown twin of the self-contained HTML job report."""

from __future__ import annotations

import re
from datetime import timezone
from typing import Any

from .cost import RATES_NOTE, describe_cost
from .models import LogEvent
from .report import (
    _CANONICAL_GITHUB_ISSUE_RE,
    ReportData,
    _review_revision_state,
    _short_task,
    brain_assignments,
    brain_summary_rows,
    contained_brain_kinds,
    contained_notice_notes,
    issue_summary_rows,
    job_cost,
    normalize_qa_rounds,
    planning_summary,
    public_text,
    repo_summary_rows,
)
from .report_visuals import agent_sort_key, format_test_counts, safe_float, safe_int, safe_time_hms
from .watch_format import short_sandbox_id

_NOTABLE_MARKDOWN_TOOLS = {"bash", "write_file", "edit_file", "read_file", "grep"}
_MAX_TOOL_EVENTS_PER_AGENT = 40
_INLINE_SPECIALS = re.compile(r"([\\`*\[\]<>&#~])")  # ~ too: GitHub renders ~text~ as strikethrough
_UNDERSCORE_EDGE = re.compile(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])")
_BACKTICK_RUN = re.compile(r"`+")


def _escape_inline(value: Any) -> str:
    """Redact sensitive text and escape inline Markdown punctuation so user text stays literal."""
    escaped = _INLINE_SPECIALS.sub(r"\\\1", public_text(str(value)))
    return _UNDERSCORE_EDGE.sub(r"\\\g<0>", escaped)


def _multiline(value: Any) -> str:
    """Escape inline Markdown and represent line breaks without creating new source lines."""
    return _escape_inline(value).replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")


def _cell(value: Any) -> str:
    """Escape text for a GitHub-flavored Markdown table cell."""
    return _multiline(value).replace("|", "\\|")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows)
    return lines


def _arg_preview(ev: LogEvent) -> str:
    for key in ("command", "path", "pattern", "message", "status"):
        if key in ev.args:
            return public_text(str(ev.args[key]).replace("\n", " "))[:110]
    return ""


def _fenced_block(text: str) -> str:
    text = public_text(text)
    longest = max((len(match.group(0)) for match in _BACKTICK_RUN.finditer(text)), default=0)
    fence = "`" * max(3, longest + 1)
    ending = "" if text.endswith("\n") else "\n"
    return f"{fence}\n{text}{ending}{fence}"


def _agent_label(agent: str, brains: dict[str, str]) -> str:
    if agent == "you":
        return "you (human operator)"
    brain = brains.get(agent)
    return f"{agent} [{brain}]" if brain else agent


def render_report_markdown(data: ReportData, *, now_ms: int | None = None) -> str:
    """Render a job report as Markdown using the same data and fallbacks as the HTML report."""
    meta, plan, summary = data.meta, data.plan, data.summary
    cost = job_cost(data, now_ms)
    raw_commits = summary.get("commits_by_agent")
    commits_by_agent = {str(k): v for k, v in raw_commits.items()} if isinstance(raw_commits, dict) else {}
    agents = sorted(
        {b.agent for b in data.board}
        | {m.agent for m in data.chat}
        | set(data.tool_logs)
        | ({t.agent for t in plan.tasks} if plan else set())
        | set(commits_by_agent)
        | (
            {str(k) for k in summary["elf_results"]}
            if isinstance(summary.get("elf_results"), dict)
            else set()
        )
        | {"santa"}
    )
    tests = summary.get("tests_passed", meta.tests_passed if meta else None)
    tests_text = "PASS" if tests else "FAIL" if tests is False else "-"
    counts_text = format_test_counts(summary.get("test_counts"))
    if counts_text:
        tests_text = f"{tests_text} ({counts_text})"
    from .review import is_reviewer_identity  # reviewer-<slot>: a reviewer, not a working elf

    elves = len([a for a in agents if a not in {"santa", "qa-elf", "you"} and not is_reviewer_identity(a)])
    duration = safe_float(summary.get("duration_seconds"))
    if duration is None and meta:
        duration = safe_float(meta.duration_seconds)
    app_url = summary.get("app_url") or (meta.app_url if meta else None)
    status = str(summary.get("status") or (meta.status if meta else "unknown"))
    raw_timings = summary.get("step_timings")
    timings = raw_timings if isinstance(raw_timings, dict) else {}
    brains = brain_assignments(data)
    contained = contained_brain_kinds(data)
    brain_rows = brain_summary_rows(data)
    qa_rounds = normalize_qa_rounds(summary.get("qa_rounds"))

    full_task = data.task or (meta.task if meta else data.job_id)
    headline = _short_task(full_task) or data.job_id
    lines: list[str] = [f"# {_multiline(headline)}", ""]
    job_bits = [f"Job {_multiline(data.job_id)}"]
    if meta:
        job_bits.append(f"mode {_multiline(meta.mode)}")
        if meta.created_at:
            job_bits.append(_multiline(meta.created_at))
    lines.extend([" · ".join(job_bits), ""])
    if contained:
        kinds = _escape_inline(", ".join(contained))
        notice_body = " ".join(_escape_inline(line) for line in contained_notice_notes(data))
        lines.extend(
            [
                f"> **Contained mode: {kinds}.** {notice_body}",
                "",
            ]
        )

    if full_task.strip() and full_task.strip() != headline:
        lines.extend(["## Task", "", _multiline(full_task), ""])

    heal_rounds = safe_int(summary.get("heal_rounds", 0))
    if "integration_heal_rounds" in summary or "qa_heal_rounds" in summary:
        int_repairs = safe_int(summary.get("integration_heal_rounds", 0))
        qa_repairs = safe_int(summary.get("qa_heal_rounds", 0))
        repairs_text: Any = f"{heal_rounds} (integration {int_repairs}/2 · QA {qa_repairs}/1)"
    else:
        repairs_text = heal_rounds
    raw_conflicts = summary.get("merge_conflicts")
    conflict_count = len(raw_conflicts) if isinstance(raw_conflicts, (list, tuple, set, dict)) else 0
    raw_sb = summary.get("sandboxes_used")
    sandboxes_used = raw_sb if isinstance(raw_sb, int) and not isinstance(raw_sb, bool) else elves + 1
    stats_rows: list[list[Any]] = [
        ["Status", status],
        ["Elves", elves],
        ["Sandboxes", sandboxes_used],
        ["Time", f"{duration:.0f}s" if duration is not None else "-"],
        ["Planning", planning_summary(summary) or "-"],
        ["Tests", tests_text],
        ["Merge conflicts", conflict_count],
        ["Repair rounds", repairs_text],
        ["Archil cost (estimate)", describe_cost(cost)],
    ]
    plan_s = safe_float(timings.get("plan_s"))
    if plan_s is not None:
        stats_rows.insert(4, ["Plan", f"{plan_s:.0f}s"])
    if app_url and str(app_url).startswith("http"):
        stats_rows.append(["App URL", app_url])
    lines.extend(["## Stats", ""])
    lines.extend(_table(["Metric", "Value"], stats_rows))
    lines.append("")
    if cost:
        lines.extend([_escape_inline(RATES_NOTE), ""])

    lines.extend(["## Step timings", ""])
    step_bits = [
        f"{_escape_inline(str(key).replace('_s', ''))} {fv:.0f}s"
        for key, value in timings.items()
        if (fv := safe_float(value)) is not None
    ]
    if step_bits:
        lines.append(" · ".join(step_bits))
    else:
        lines.append("no step timings recorded")
    lines.append("")

    repo_rows = repo_summary_rows(data)
    if repo_rows:
        lines.extend(["## Repository", ""])
        lines.extend(_table(["Field", "Value"], [[k, v] for k, v in repo_rows]))
        lines.append("")

    issue_rows = issue_summary_rows(data)
    if issue_rows:
        lines.extend(["## Source issue", ""])
        formatted_issue_rows = [
            [
                k,
                f"[{_escape_inline(v)}]({v})"
                if k == "URL" and _CANONICAL_GITHUB_ISSUE_RE.fullmatch(v)
                else v,
            ]
            for k, v in issue_rows
        ]
        # Avoid double-escaping the Markdown link cell by writing the table cleanly:
        lines.append("| Field | Value |")
        lines.append("| --- | --- |")
        for k, val in formatted_issue_rows:
            if k == "URL" and val.startswith("["):
                lines.append(f"| {_cell(k)} | {val} |")
            else:
                lines.append(f"| {_cell(k)} | {_cell(val)} |")
        lines.append("")

    if brain_rows:
        lines.extend(["## Multi-model team", ""])
        lines.extend(
            _table(
                ["Brain", "Isolation", "Elves", "Tool calls", "Elf time (sum)", "Commits", "Result"],
                [
                    [row["brain"], row["isolation"], row["elves"], row["tool_calls"], row["time"], row["commits"], row["result"]]
                    for row in brain_rows
                ],
            )
        )
        lines.append("")

    lines.extend(["## Board", ""])
    owns = {t.agent: ", ".join(t.owns) for t in plan.tasks} if plan else {}
    if data.board:
        lines.extend(
            _table(
                ["Agent", "Status", "Summary", "Owns"],
                [
                    [_agent_label(entry.agent, brains), entry.status, entry.summary, owns.get(entry.agent, "")]
                    for entry in data.board
                ],
            )
        )
    else:
        lines.append("no board entries")
    lines.append("")

    if meta and meta.sandboxes:
        lines.extend(["## Archil sandboxes", ""])
        lines.extend(
            _table(
                ["Agent", "Sandbox ID", "State", "Spec"],
                [
                    [
                        _agent_label(usage.agent, brains),
                        f"{short_sandbox_id(usage.sandbox_id)} ({'live' if usage.ended_ms is None else 'done'})"
                        if usage.sandbox_id
                        else "-",
                        "live" if usage.ended_ms is None else "done",
                        f"{usage.vcpu} vCPU / {usage.mem_mib} MiB",
                    ]
                    for usage in sorted(meta.sandboxes, key=lambda u: (agent_sort_key(u.agent), u.started_ms))
                ],
            )
        )
        lines.append("")

    raw_ownership = summary.get("ownership_checks") or []
    ownership_rows = [item for item in raw_ownership if isinstance(item, dict)] if isinstance(raw_ownership, list) else []
    if ownership_rows:
        lines.extend(["## Ownership guard", ""])
        guard_rows = []
        for row in ownership_rows:
            raw_touched = row.get("touched")
            raw_violations = row.get("violations")
            touched = [str(p) for p in raw_touched] if isinstance(raw_touched, (list, tuple, set)) else []
            violations = [str(p) for p in raw_violations] if isinstance(raw_violations, (list, tuple, set)) else []
            verdict = (
                f"touched {len(touched)} file(s), all owned"
                if row.get("clean", True)
                else "violations: " + ", ".join(violations)
            )
            guard_rows.append(
                [
                    _agent_label(str(row.get("agent", "elf")), brains),
                    str(row.get("branch", "")),
                    ", ".join(touched) or "-",
                    verdict,
                ]
            )
        lines.extend(_table(["Agent", "Branch", "Touched", "Result"], guard_rows))
        lines.append("")

    merge_graph = str(summary.get("merge_graph") or "").strip()
    if merge_graph:
        lines.extend(["## Git merge graph", "", _fenced_block(merge_graph), ""])

    lines.extend(["## Chat timeline", ""])
    if data.chat:
        lines.extend(
            _table(
                ["Time (UTC)", "Agent", "Message"],
                [
                    [
                        safe_time_hms(message.ts_ms, timezone.utc),
                        _agent_label(message.agent, brains),
                        message.message,
                    ]
                    for message in data.chat
                ],
            )
        )
    else:
        lines.append("no messages")
    lines.append("")

    from .report import job_receipts

    receipts = data.receipts if data.receipts is not None else job_receipts(data)
    receipts_error = getattr(receipts, "error_text", lambda: None)()
    if receipts.total == 0 and receipts_error is not None:
        lines.extend(
            [
                "## Receipts",
                "",
                f"The claims could not be checked ({_escape_inline(receipts_error)}). "
                "No claim here is verified or contradicted.",
                "",
            ]
        )
    if receipts.total > 0:
        lines.extend(["## Receipts", "", receipts.summary_line(), ""])
        lines.extend(
            _table(
                ["Source", "Agent", "Kind", "Claim", "Verdict", "Evidence"],
                [
                    [
                        f"{item.source}#{item.source_index}",
                        _agent_label(item.agent, brains)
                        + (" (orchestrator)" if item.provenance == "orchestrator" else ""),
                        item.kind,
                        item.claim,
                        item.verdict,
                        item.evidence,
                    ]
                    for item in receipts.claims
                ],
            )
        )
        lines.append("")

    lines.extend(["## What each agent did", ""])
    any_activity = False
    for agent in agents:
        events = [e for e in data.tool_logs.get(agent, []) if e.tool in _NOTABLE_MARKDOWN_TOOLS]
        raw_agent_commits = commits_by_agent.get(agent, [])
        agent_commits = list(raw_agent_commits) if isinstance(raw_agent_commits, (list, tuple)) else []
        if not events and not agent_commits:
            continue
        any_activity = True
        lines.extend([f"### {_multiline(_agent_label(agent, brains))}", ""])
        if agent_commits:
            lines.extend(["**Commits**", ""])
            lines.extend(f"- {_multiline(commit)}" for commit in agent_commits)
            lines.append("")
        if events:
            lines.extend(["**Tool calls**", ""])
            lines.extend(
                _table(
                    ["Tool", "What", "ms", "Result"],
                    [
                        [ev.tool, _arg_preview(ev), ev.duration_ms, "ok" if ev.ok else "failed"]
                        for ev in events[:_MAX_TOOL_EVENTS_PER_AGENT]
                    ],
                )
            )
            if len(events) > _MAX_TOOL_EVENTS_PER_AGENT:
                lines.extend(["", f"{len(events) - _MAX_TOOL_EVENTS_PER_AGENT} more notable tool calls not shown"])
            lines.append("")
    if not any_activity:
        lines.extend(["no notable agent activity", ""])

    raw_reviews = summary.get("reviews") or []
    review_rows = [item for item in raw_reviews if isinstance(item, dict)] if isinstance(raw_reviews, list) else []
    if review_rows:
        lines.extend(["## Reviews", ""])
        table_rows = []
        for rev in review_rows:
            raw_f = rev.get("findings")
            findings_list = [f for f in raw_f if isinstance(f, dict)] if isinstance(raw_f, list) else []
            if findings_list:
                findings_cell = "; ".join(
                    f"[{f.get('severity', 'medium')}] {f.get('file', '-')}"
                    + (f":{f['line']}" if f.get("line") else "")
                    + f": {f.get('summary', '')}"
                    for f in findings_list
                )
            elif rev.get("skipped_reason"):
                findings_cell = str(rev["skipped_reason"])
            else:
                findings_cell = "none"
            revised_label, revision_reason = _review_revision_state(rev)
            if revision_reason:
                revised_label = f"{revised_label}: {revision_reason}"
            table_rows.append(
                [
                    _agent_label(str(rev.get("agent", "elf")), brains),
                    f"{rev.get('reviewer', 'reviewer')} ({rev.get('reviewer_brain', '?')})",
                    str(rev.get("branch", "")),
                    str(rev.get("verdict", "skipped")),
                    findings_cell,
                    revised_label,
                ]
            )
        lines.extend(_table(["Author", "Reviewer", "Branch", "Verdict", "Findings", "Revised"], table_rows))
        lines.append("")

    if qa_rounds:
        lines.extend(["## QA findings & repairs", ""])
        qa_rows = []
        for qa in qa_rounds:
            if qa["findings"]:
                findings = "\n".join(
                    ((finding["mention"] + " ") if finding["mention"] else "")
                    + finding["text"]
                    + f" ({finding['repair']})"
                    for finding in qa["findings"]
                )
            else:
                findings = "no findings"
            qa_rows.append([qa["round"], qa["status"], ", ".join(qa["checks"]) if qa["checks"] else "-", findings])
        lines.extend(_table(["Round", "Status", "Checks run", "Findings"], qa_rows))
        lines.append("")

    lines.extend(["## Plan and contract", ""])
    if plan:
        lines.extend([_multiline(plan.summary), ""])
        task_rows = [
            [_agent_label(task.agent, brains), task.title, task.instructions, ", ".join(task.owns)] for task in plan.tasks
        ]
        lines.extend(_table(["Agent", "Task", "Instructions", "Owned files"], task_rows))
        lines.append("")
        integration = plan.integration
        lines.extend(["**Integration**", ""])
        lines.extend(
            _table(
                ["Install", "Test", "Start", "Port"],
                [[integration.install, integration.test, integration.start, integration.port]],
            )
        )
        lines.extend(["", "### CONTRACT.md", "", _fenced_block(plan.contract), ""])
    else:
        lines.extend(["no plan stored", ""])

    if summary.get("error"):
        lines.extend(["## Error", "", _fenced_block(str(summary["error"])), ""])

    return "\n".join(lines).rstrip() + "\n"
