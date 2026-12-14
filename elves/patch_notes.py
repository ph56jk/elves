"""Deterministic ``PATCH_NOTES.md`` generator built from job metadata, commits, ownership checks, board, and QA."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from .pull import _is_missing_object
from .receipts import qa_round_passed
from .report_visuals import agent_sort_key, format_test_counts, public_text, safe_int
from .workshop import MAX_DOC_BYTES, job_prefix, read_object

if TYPE_CHECKING:
    from .report import ReportData

PATCH_NOTES_FILENAME = "PATCH_NOTES.md"
_MAX_TITLE_CHARS = 100
_MAX_ERROR_CHARS = 240
_MAX_FILE_ITEMS = 100
_BACKTICK_RUN = re.compile(r"`+")


def patch_notes_key(job_id: str) -> str:
    """Shared-disk key for ``result/PATCH_NOTES.md``."""
    return f"{job_prefix(job_id)}/result/{PATCH_NOTES_FILENAME}"


def _single_line(text: Any, limit: int | None = None) -> str:
    cleaned = " ".join(public_text(str(text or "")).split())
    if limit is not None and len(cleaned) > limit:
        return cleaned[: limit - 3].rstrip() + "..."
    return cleaned


def _md_text(text: Any, limit: int | None = None) -> str:
    """Single-line untrusted text escaped with the same inline-Markdown convention as ``report.md``."""
    from .report_md import _escape_inline

    return _escape_inline(_single_line(text, limit))


def _md_code(text: Any, limit: int | None = None) -> str:
    """Inline-code span whose delimiter is longer than every backtick run in the untrusted text."""
    cleaned = _single_line(text, limit)
    longest = max((len(match.group(0)) for match in _BACKTICK_RUN.finditer(cleaned)), default=0)
    ticks = "`" * max(1, longest + 1)
    if cleaned.startswith("`") or cleaned.endswith("`"):
        # The padding stops the content merging into either delimiter; Markdown does not render it as whitespace.
        return f"{ticks} {cleaned} {ticks}"
    return f"{ticks}{cleaned}{ticks}"


def _file_list_text(paths: list[str]) -> str:
    """Render at most ``_MAX_FILE_ITEMS`` inline-code paths while preserving the true total in the caller."""
    shown = paths[:_MAX_FILE_ITEMS]
    text = ", ".join(_md_code(path) for path in shown)
    omitted = len(paths) - len(shown)
    if omitted:
        text += f"; {omitted} more not shown"
    return text


def _string_items(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item) for item in value if item is not None and str(item).strip()]


def _extract_repo_info(data: ReportData) -> dict[str, Any]:
    raw = data.summary.get("repo_info")
    if not isinstance(raw, dict) and data.meta is not None:
        raw = getattr(data.meta, "repo_info", None)
    return dict(raw) if isinstance(raw, dict) and raw else {}


def _short_heading(data: ReportData) -> str:
    task = data.task or (data.meta.task if data.meta else "")
    for line in public_text(str(task)).splitlines():
        collapsed = " ".join(line.lstrip("#").split())
        if collapsed:
            if len(collapsed) > _MAX_TITLE_CHARS:
                return collapsed[: _MAX_TITLE_CHARS - 3].rstrip() + "..."
            return collapsed
    return _single_line(data.job_id) or "Elves job"


def _agent_brains(data: ReportData) -> dict[str, str]:
    from .report import brain_assignments

    return brain_assignments(data, include_board=True)


def _all_rounds_passed(raw_rounds: Any) -> bool:
    """Every recorded QA round passed, read as receipts read them."""
    return isinstance(raw_rounds, list) and bool(raw_rounds) and all(
        isinstance(raw, dict) and qa_round_passed(raw) for raw in raw_rounds
    )


def render_patch_notes(data: ReportData) -> str:
    """Render deterministic Markdown patch notes from collected job state (no LLM calls)."""
    from .report import normalize_qa_rounds

    meta, plan, summary = data.meta, data.plan, data.summary
    status = _single_line(summary.get("status") or (meta.status if meta else "unknown")) or "unknown"
    mode = _single_line(meta.mode) if meta and meta.mode else ""
    brains = _agent_brains(data)
    repo_info = _extract_repo_info(data)

    raw_commits = summary.get("commits_by_agent")
    commits_by_agent: dict[str, list[str]] = (
        {str(k): _string_items(v) for k, v in raw_commits.items()} if isinstance(raw_commits, dict) else {}
    )
    raw_ownership = summary.get("ownership_checks") or []
    ownership_rows = [row for row in raw_ownership if isinstance(row, dict)] if isinstance(raw_ownership, list) else []

    touched_by_agent: dict[str, list[str]] = {}
    violations_by_agent: dict[str, list[str]] = {}
    for row in ownership_rows:
        agent = str(row.get("agent") or "").strip()
        if not agent:
            continue
        touched = touched_by_agent.setdefault(agent, [])
        for path in _string_items(row.get("touched")):
            if path not in touched:
                touched.append(path)
        viol = violations_by_agent.setdefault(agent, [])
        for path in _string_items(row.get("violations")):
            if path not in viol:
                viol.append(path)

    planned_titles: dict[str, list[str]] = {}
    planned_owns: dict[str, list[str]] = {}
    if plan:
        for task in plan.tasks:
            planned_titles.setdefault(task.agent, []).append(_single_line(task.title))
            owns = planned_owns.setdefault(task.agent, [])
            for path in task.owns:
                if path not in owns:
                    owns.append(path)

    board_by_agent = {entry.agent: entry for entry in data.board}

    from .review import is_reviewer_identity  # reviewer-<slot>: a reviewer, not a working elf

    worker_agents = sorted(
        (
            agent
            for agent in (
                set(planned_titles)
                | set(board_by_agent)
                | set(commits_by_agent)
                | set(touched_by_agent)
            )
            - {"santa", "qa-elf", "you"}
            if not is_reviewer_identity(agent)
        ),
        key=agent_sort_key,
    )

    lines: list[str] = [f"# Patch Notes: {_md_text(_short_heading(data))}", ""]
    meta_bits = [f"Job {_md_code(data.job_id)}", f"Status: {_md_code(status)}"]
    if mode:
        meta_bits.append(f"Mode: {_md_code(mode)}")
    if brains:
        team_desc = ", ".join(
            f"{_md_text(agent)} ({_md_text(brains[agent])})" for agent in sorted(brains, key=agent_sort_key)
        )
        meta_bits.append(f"Brains: {team_desc}")
    lines.append(" · ".join(meta_bits))
    if repo_info:
        repo_bits: list[str] = []
        if repo_info.get("url"):
            repo_bits.append(f"Repo: {_md_code(repo_info['url'])}")
        if repo_info.get("default_branch"):
            repo_bits.append(f"Base branch: {_md_code(repo_info['default_branch'])}")
        if repo_bits:
            lines.append(" · ".join(repo_bits))
    lines.append("")

    # ------------------------------------------------------------------------- Changes
    lines.extend(["## Changes", ""])
    pr_bullets: list[str] = []
    any_change_section = False

    for agent in worker_agents:
        agent_commits = commits_by_agent.get(agent, [])
        agent_touched = sorted(touched_by_agent.get(agent, []))
        agent_planned = sorted(planned_owns.get(agent, []))
        board_entry = board_by_agent.get(agent)
        titles = [t for t in planned_titles.get(agent, []) if t]
        if not titles and board_entry and board_entry.title:
            titles = [_single_line(board_entry.title)]
        if not (agent_commits or agent_touched or agent_planned or board_entry):
            continue
        any_change_section = True
        heading = _md_text(agent)
        if agent in brains:
            heading += f" [{_md_text(brains[agent])}]"
        if titles:
            heading += f" — {', '.join(_md_text(title) for title in titles)}"
        lines.extend([f"### {heading}", ""])
        if board_entry:
            b_status = _single_line(board_entry.status)
            b_summary = _single_line(board_entry.summary)
            if b_summary:
                lines.append(f"- Board: {_md_code(b_status)} — {_md_text(b_summary)}")
            else:
                lines.append(f"- Board: {_md_code(b_status)}")
        if agent_commits:
            lines.append("- Commits:")
            for commit in agent_commits:
                lines.append(f"  - {_md_code(commit)}")
        if agent_touched:
            lines.append(f"- Files changed ({len(agent_touched)}): {_file_list_text(agent_touched)}")
        elif agent_planned:
            lines.append(f"- Files planned ({len(agent_planned)}): {_file_list_text(agent_planned)}")
        agent_viol = violations_by_agent.get(agent, [])
        if agent_viol:
            lines.append("- Ownership guard violations: " + _file_list_text(agent_viol))
        lines.append("")

        desc = ", ".join(titles) if titles else (board_entry.summary if board_entry and board_entry.summary else agent)
        file_note = f" ({len(agent_touched)} files)" if agent_touched else ""
        pr_bullets.append(f"- **{_md_text(agent)}**: {_md_text(desc)}{file_note}")

    santa_commits = commits_by_agent.get("santa", [])
    if santa_commits:
        any_change_section = True
        lines.extend(["### santa (integration)", ""])
        for commit in santa_commits:
            lines.append(f"- {_md_code(commit)}")
        lines.append("")

    if not any_change_section:
        lines.extend(["_No agent commits recorded._", ""])

    # ------------------------------------------------------------------------- Tests
    tests_flag = summary.get("tests_passed", meta.tests_passed if meta else None)
    verdict = "PASS" if tests_flag is True else "FAIL" if tests_flag is False else "not run"
    counts_text = format_test_counts(summary.get("test_counts"))
    verdict_line = f"{verdict} ({counts_text})" if counts_text else verdict

    lines.extend(["## Tests", ""])
    lines.append(f"- Result: **{verdict_line}**")
    if plan and plan.integration.test:
        lines.append(f"- Command: {_md_code(plan.integration.test)}")
    raw_conflicts = summary.get("merge_conflicts")
    conflict_count = len(raw_conflicts) if isinstance(raw_conflicts, (list, tuple, set, dict)) else 0
    heal_rounds = safe_int(summary.get("heal_rounds", 0))
    lines.append(f"- Merge conflicts: {conflict_count} · Repair rounds: {heal_rounds}")
    if ownership_rows:
        clean_count = sum(1 for row in ownership_rows if row.get("clean", True))
        lines.append(f"- Ownership guard: {clean_count}/{len(ownership_rows)} branch(es) clean")
    lines.append("")

    # ------------------------------------------------------------------------- Known issues
    qa_rounds = normalize_qa_rounds(summary.get("qa_rounds"))
    error_text = _single_line(summary.get("error"), _MAX_ERROR_CHARS) if summary.get("error") else ""

    lines.extend(["## Known issues", ""])
    issue_lines: list[str] = []
    for qa in qa_rounds:
        if qa["findings"]:
            for finding in qa["findings"]:
                mention = f"{_md_text(finding['mention'])} " if finding.get("mention") else ""
                text = _md_text(finding.get("text"))
                repair = _md_text(finding.get("repair") or qa.get("status"))
                issue_lines.append(f"- QA round {_md_text(qa['round'])}: {mention}{text} ({repair})")
    if qa_rounds and not qa_rounds[-1]["findings"]:
        # Read the recorded last round with the rule receipts use (qa_round_passed), not its display form.
        raw_rounds = summary.get("qa_rounds")
        raw_last = raw_rounds[-1] if isinstance(raw_rounds, list) and raw_rounds else None
        raw_last = raw_last if isinstance(raw_last, dict) else {}
        last_status = _single_line(qa_rounds[-1]["status"])
        last_round = _md_text(qa_rounds[-1]["round"])
        if qa_round_passed(raw_last):
            pass
        elif raw_last.get("passed") is False or str(raw_last.get("status") or "").strip().lower() == "failed":
            issue_lines.append(f"- QA round {last_round} failed without detailed findings.")
        else:
            issue_lines.append(
                f"- QA round {last_round} has no recorded result (status: {_md_text(last_status)}) "
                "and no detailed findings."
            )
    for agent, viol in sorted(violations_by_agent.items(), key=lambda kv: agent_sort_key(kv[0])):
        if viol:
            issue_lines.append(
                f"- Ownership guard ({_md_text(agent)}): outside planned files: {_file_list_text(viol)}"
            )
    if error_text:
        issue_lines.append(f"- Run error: {_md_text(error_text)}")

    if issue_lines:
        lines.extend(issue_lines)
    elif qa_rounds and _all_rounds_passed(summary.get("qa_rounds")):
        last_qa = qa_rounds[-1]
        raw_last = (
            summary.get("qa_rounds", [])[-1]
            if isinstance(summary.get("qa_rounds"), list) and summary.get("qa_rounds")
            else {}
        )
        checks_run = raw_last.get("checks_run") if isinstance(raw_last, dict) else None
        raw_checks = raw_last.get("checks", checks_run) if isinstance(raw_last, dict) else None
        if isinstance(checks_run, int) and not isinstance(checks_run, bool) and checks_run >= 0:
            checks_note = f", {checks_run} check{'s' if checks_run != 1 else ''}"
        elif isinstance(raw_checks, (list, dict)) and raw_checks:  # named checks, not a stringified scalar
            checks_n = len(last_qa.get("checks") or [])
            checks_note = f", {checks_n} check category/categories" if checks_n else ""
        else:
            checks_note = ""
        lines.append(f"- No open QA findings (QA round {_md_text(last_qa['round'])} passed{checks_note}).")
    else:
        lines.append("- None recorded.")
    lines.append("")

    # ------------------------------------------------------------------------- PR description (--repo only)
    if repo_info:
        lines.extend(["## PR description", ""])
        lines.extend(["### Summary", ""])
        lines.append(f"- Task: {_md_text(_short_heading(data))}")
        if repo_info.get("default_branch"):
            lines.append(f"- Base branch: {_md_code(repo_info['default_branch'])}")
        lines.extend(["", "### What changed", ""])
        lines.extend(pr_bullets or ["- See commits listed above."])
        lines.extend(["", "### Testing", ""])
        cmd_suffix = f" via {_md_code(plan.integration.test)}" if plan and plan.integration.test else ""
        lines.append(f"- Integration tests: **{verdict_line}**{cmd_suffix}")
        if qa_rounds:
            qa_summary = "; ".join(
                f"round {_md_text(qa['round'])}: {_md_text(qa['status'])} ({len(qa['findings'])} finding(s))"
                for qa in qa_rounds
            )
            lines.append(f"- Live app QA: {qa_summary}")
        lines.extend(
            [
                "",
                "### Notes",
                "",
                f"- Generated deterministically from job {_md_code(data.job_id)} "
                f"({_md_code(f'elves pull {data.job_id}')}).",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def write_patch_notes(disk: Any, job_id: str, data: ReportData | None = None) -> str:
    """Render ``PATCH_NOTES.md`` and store it under ``jobs/<job_id>/result/PATCH_NOTES.md``."""
    from .report import collect_report_data

    report_data = data if data is not None else collect_report_data(disk, job_id)
    text = render_patch_notes(report_data)
    disk.put_object(patch_notes_key(job_id), text.encode("utf-8"), "text/markdown; charset=utf-8")
    return text


def read_patch_notes(disk: Any, job_id: str) -> str | None:
    """Return stored ``PATCH_NOTES.md`` text for ``job_id``, or ``None`` if absent."""
    try:
        raw = read_object(disk, patch_notes_key(job_id), MAX_DOC_BYTES)
    except Exception as exc:
        if _is_missing_object(exc):
            return None
        raise
    return raw.decode("utf-8", errors="replace")
