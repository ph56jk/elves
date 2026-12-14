"""``result/report.html``: one self-contained page (inline CSS, no external assets) describing a finished job."""

from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from .archil_ledger import (
    ArchilLedger,
    build_archil_ledger,
    format_operation_counts,
    format_sandbox_breakdown,
    format_storage_counts,
)
from .brains import ADAPTERS
from .cost import (
    RATES_NOTE,
    CostEstimate,
    approx_usd,
    describe_cost,
    estimate_cost,
    hourly_rate_usd,
    sandbox_seconds,
)
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, SandboxUsage, WorkshopPlan
from .qr import render_svg_qr
from .report_styles import ENHANCED_CSS, header_html
from .report_visuals import (
    agent_hue,
    agent_sort_key,
    clock_offset,
    count_bar_html,
    format_test_counts,
    merge_graph_stats,
    public_text,
    redact_url_userinfo,  # noqa: F401  (re-exported: callers import it from elves.report)
    render_merge_graph_html,
    render_timeline_svg,
    report_origin_ms,
    safe_float,
    safe_int,
    sort_agents,
    utc_iso,
)
from .watch_format import short_sandbox_id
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

log = logging.getLogger(__name__)

_MENTION = re.compile(r"@([a-zA-Z0-9_-]+)")
_NOTABLE = {"bash", "write_file", "edit_file", "read_file", "grep", "list_files", "chat_say", "board_update", "chat_read"}
SHARE_SECONDS = 604800
# Share a copy outside jobs/<job_id>/: every sandbox of the job can overwrite objects inside its mounted prefix.
SHARED_REPORTS_PREFIX = "shared-reports"
LONG_CHAT_CHARS = 700  # longer chat messages show a preview and fold the full text into a <details>
CHAT_PREVIEW_CHARS = 360
MAX_TOOL_ROWS = 120
_STATUS_PILLS = {"done": "done", "failed": "failed", "cancelled": "failed", "error": "failed", "blocked": "blocked"}
# Receipts verdict -> pill colour (consistent gets the neutral info colour, not the green of verified).
_RECEIPT_PILL = {"verified": "done", "consistent": "planning", "contradicted": "failed", "unverifiable": "working"}
_RECEIPT_LABEL_ORDER = ("contradicted", "consistent", "verified", "unverifiable")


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
    receipts: Any = None
    ledger: ArchilLedger | None = None


def collect_report_data(disk: Any, job_id: str, *, bundle_facts: Any = None) -> ReportData:
    """Everything a report shows; ``bundle_facts`` reuses an inspection of the job's git bundle instead of a new one."""
    from .receipts import inspect_bundle_facts

    meta = read_job_meta(disk, job_id)
    summary = read_result(disk, job_id) or {}
    tool_logs = read_all_tool_logs(disk, job_id)
    try:
        ledger = build_archil_ledger(disk, job_id, meta=meta, summary=summary, tool_logs=tool_logs)
    except Exception:
        ledger = None  # the report must still render when a damaged disk listing makes the ledger unavailable
    data = ReportData(
        job_id=job_id,
        task=read_task(disk, job_id).removeprefix("# Task\n\n").strip(),
        meta=meta,
        plan=read_plan(disk, job_id),
        summary=summary,
        board=read_board(disk, job_id),
        chat=read_chat(disk, job_id),
        tool_logs=tool_logs,
        ledger=ledger,
    )
    if bundle_facts is None:
        try:
            bundle_facts = inspect_bundle_facts(disk, job_id)
        except Exception:
            bundle_facts = None
    data.receipts = job_receipts(data, bundle_facts=bundle_facts)
    return data


def job_receipts(data: ReportData, *, bundle_facts: Any = None) -> Any:
    """The job's claim receipts; an empty receipts report if checking them fails, so the report still renders."""
    from .receipts import ReceiptsReport, verify_job_receipts

    try:
        return verify_job_receipts(data, bundle_facts=bundle_facts)
    except Exception as exc:  # receipts are a bonus: a bug in them must not take the report or the dashboard down
        error = public_text(f"{type(exc).__name__}: {exc}")  # secret-redacted, like everything the report shows
        log.warning("verifying the claim receipts of %s failed: %s", data.job_id, error)
        return ReceiptsReport(job_id=data.job_id, bundle_inspected=False, error=error)


def planning_summary(summary: dict[str, Any]) -> str | None:
    """Plan duration for the reports, e.g. ``92s; 1 attempt: 88s, 2,345 output tokens, 1 turn``; None if unknown."""
    raw_timings = summary.get("step_timings")
    plan_s = safe_float(raw_timings.get("plan_s")) if isinstance(raw_timings, dict) else None
    raw_attempts = summary.get("plan_attempts")
    attempts = [a for a in raw_attempts if isinstance(a, dict)] if isinstance(raw_attempts, list) else []
    if plan_s is None and not attempts:
        return None
    parts = [f"{plan_s:.0f}s"] if plan_s is not None else []
    if attempts:
        details = []
        for a in attempts:
            sec = safe_float(a.get("seconds"))
            bits = [f"{sec:.0f}s" if sec is not None else "?s"]
            out_tok = a.get("output_tokens")
            if isinstance(out_tok, int) and not isinstance(out_tok, bool):
                bits.append(f"{out_tok:,} output tokens")
            turns = a.get("num_turns")
            if isinstance(turns, int) and not isinstance(turns, bool):
                bits.append(f"{turns} turn{'' if turns == 1 else 's'}")
            if a.get("problems"):
                bits.append("rejected")
            details.append(", ".join(bits))
        parts.append(f"{len(attempts)} attempt{'' if len(attempts) == 1 else 's'}: " + "; ".join(details))
    return "; ".join(parts)


def _esc(value: Any) -> str:
    return html.escape(public_text(str(value)), quote=True)


def _short_task(task: str, limit: int = 110) -> str:
    """Task headline: first non-empty line without Markdown heading marks, collapsed and clipped."""
    text = public_text(str(task))
    first = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^#{1,6}(?:\s|$)", line):
            # Keep the whitespace after the opening hashes so an empty heading's closing hashes are stripped too.
            line = re.sub(r"^#{1,6}(?=\s|$)", "", line)
            line = re.sub(r"\s+#+\s*$", "", line).strip()
        if line:
            first = re.sub(r"\s+", " ", line)
            break
    if len(first) <= limit:
        return first
    cut = first[: limit - 3]
    space = cut.rfind(" ")
    if space >= limit - 30:  # end on a whole word when one ends close to the limit
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "..."


def _created_label(created_at: str) -> str:
    """Compact UTC creation time for the report header; malformed legacy strings stay verbatim."""
    text = public_text(str(created_at)).strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except OverflowError:  # valid ISO near year 1/9999 can leave the datetime range when converted to UTC
        return text


def _string_items(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item)]
    if value is None or isinstance(value, dict):
        return []
    return [str(value)]


def brain_assignments(data: ReportData, *, include_board: bool = True) -> dict[str, str]:
    """Best-effort agent-to-brain mapping from metadata, run results, and optionally board entries."""
    brains: dict[str, str] = {}
    if data.meta:
        for agent, brain in data.meta.team.items():
            if brain:
                brains[str(agent)] = str(brain)
    team = data.summary.get("team")
    if isinstance(team, dict):
        for agent, brain in team.items():
            if brain:
                brains[str(agent)] = str(brain)
    elf_results = data.summary.get("elf_results") or {}
    if isinstance(elf_results, dict):
        for agent, result in elf_results.items():
            if isinstance(result, dict):
                brain = result.get("brain") or result.get("brain_kind")
                if brain and str(agent) not in brains:
                    brains[str(agent)] = str(brain)
    if include_board:
        for entry in data.board:
            if entry.brain and entry.agent not in brains:
                brains[entry.agent] = entry.brain
    if data.meta is not None and data.meta.mode == "mock":
        # a mock run never starts a real brain: every agent is the local mock elf, whatever the team map says
        return {agent: "mock" for agent in brains}
    return brains


def contained_brain_kinds(data: ReportData) -> list[str]:
    """Unique contained brain kinds from metadata and/or the run summary."""
    kinds: list[str] = []
    if data.meta:
        kinds.extend(_string_items(data.meta.contained_brains))
    kinds.extend(_string_items(data.summary.get("contained_brains")))
    return list(dict.fromkeys(kinds))


def brain_summary_rows(data: ReportData) -> list[dict[str, str]]:
    """Aggregate per-brain execution facts for the multi-model report table."""
    brains = brain_assignments(data, include_board=False)
    if not brains:
        return []
    elf_results = data.summary.get("elf_results") or {}
    commits = data.summary.get("commits_by_agent", {}) or {}
    contained = set(contained_brain_kinds(data))
    grouped: dict[str, list[str]] = {}
    for agent, brain in brains.items():
        grouped.setdefault(brain, []).append(agent)

    rows: list[dict[str, str]] = []
    for brain in sorted(grouped):
        agents = sort_agents(grouped[brain])
        tool_calls = 0
        seconds = 0.0
        saw_tool_calls = False
        saw_seconds = False
        states: list[bool] = []
        commit_count = 0
        for agent in agents:
            result = elf_results.get(agent) if isinstance(elf_results, dict) else None
            if isinstance(result, dict):
                calls = safe_float(result.get("tool_calls"))
                if calls is not None:
                    tool_calls += int(calls)
                    saw_tool_calls = True
                duration = safe_float(result.get("seconds"))
                if duration is not None:
                    seconds += duration
                    saw_seconds = True
                if "ok" in result:
                    states.append(bool(result.get("ok")))
            agent_commits = commits.get(agent, []) if isinstance(commits, dict) else []
            if isinstance(agent_commits, (list, tuple)):
                commit_count += len(agent_commits)
        if any(not ok for ok in states):
            outcome = "failed"
        elif states and all(states):
            outcome = "passed"
        else:
            outcome = "unknown"
        adapter = ADAPTERS.get(brain)
        if brain in contained:
            isolation = "contained"
        elif adapter is not None:
            isolation = adapter.isolation
        else:
            isolation = "-"  # no adapter/runner exists to isolate (notably the local mock elf)
        rows.append(
            {
                "brain": brain,
                "isolation": isolation,
                "elves": ", ".join(agents),
                "tool_calls": str(tool_calls) if saw_tool_calls else "-",
                "time": f"{seconds:.0f}s" if saw_seconds else "-",
                "commits": str(commit_count),
                "result": outcome,
            }
        )
    return rows


def repo_summary_rows(data: ReportData) -> list[tuple[str, str]]:
    """Normalized key/value rows for ``--repo`` metadata stored in summary or meta."""
    raw = data.summary.get("repo_info")
    if not isinstance(raw, dict) and data.meta is not None:
        raw = getattr(data.meta, "repo_info", None)
    if not isinstance(raw, dict) or not raw:
        return []
    rows: list[tuple[str, str]] = []
    if raw.get("url"):
        rows.append(("URL", public_text(str(raw["url"]))))
    if raw.get("default_branch"):
        clone_kind = "shallow" if raw.get("shallow") else "full"
        files_n = safe_int(raw.get("file_count", 0))
        rows.append(("Branch", f"{raw['default_branch']} ({clone_kind} clone, {files_n} files)"))
    langs = _string_items(raw.get("languages"))
    pm = str(raw.get("package_manager") or "").strip()
    if langs or pm:
        stack = ", ".join(langs) if langs else "unknown"
        if pm:
            stack += f" (package manager: {pm})"
        rows.append(("Stack", stack))
    if raw.get("monorepo"):
        ws = ", ".join(_string_items(raw.get("workspaces"))) or "multi-package"
        rows.append(("Monorepo", ws))
    cmds = [
        f"{k}: {raw[field]}"
        for k, field in (("install", "install_cmd"), ("test", "test_cmd"), ("start", "start_cmd"))
        if raw.get(field)
    ]
    if cmds:
        rows.append(("Commands", " · ".join(cmds)))
    if "has_tests" in raw:
        rows.append(("Existing tests", "yes" if raw.get("has_tests") else "none detected"))
    notes = _string_items(raw.get("notes"))
    if notes:
        rows.append(("Notes", "; ".join(notes)))
    return rows


_CANONICAL_GITHUB_ISSUE_RE = re.compile(r"^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/issues/[1-9]\d*$")


def issue_summary_rows(data: ReportData) -> list[tuple[str, str]]:
    """Normalized key/value rows for ``--issue`` metadata stored in summary or meta."""
    raw = data.summary.get("source_issue")
    if not isinstance(raw, dict) and data.meta is not None:
        raw = getattr(data.meta, "source_issue", None)
    if not isinstance(raw, dict) or not raw:
        return []
    rows: list[tuple[str, str]] = []
    if raw.get("owner") and raw.get("repo") and raw.get("number") is not None:
        rows.append(("Issue", f"{raw['owner']}/{raw['repo']}#{raw['number']}"))
    elif raw.get("number") is not None:
        rows.append(("Issue", f"#{raw['number']}"))
    if raw.get("title"):
        rows.append(("Title", public_text(str(raw["title"]))))
    if raw.get("url"):
        rows.append(("URL", public_text(str(raw["url"]))))
    labels = _string_items(raw.get("labels"))
    if labels:
        rows.append(("Labels", ", ".join(labels)))
    if "repo_matched" in raw:
        rows.append(("--repo matched", "yes" if raw.get("repo_matched") else "no (or omitted)"))
    if raw.get("truncated"):
        rows.append(("Notes", "issue content was capped before planning"))
    return rows


def normalize_qa_rounds(value: Any) -> list[dict[str, Any]]:
    """Normalize the permissive QA-round result shape used by the orchestrator."""
    if not isinstance(value, list):
        return []
    rounds: list[dict[str, Any]] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            item = {"status": str(item)}
        passed = item.get("passed")
        if item.get("status"):
            status = str(item["status"])
        elif passed is True:
            status = "passed"
        elif passed is False:
            status = "failed"
        else:
            status = "unknown"
        checks = item.get("checks", item.get("checks_run", []))
        if isinstance(checks, dict):
            checks = [f"{name} ({result})" for name, result in checks.items()]
        raw_findings = item.get("findings", [])
        if isinstance(raw_findings, dict):
            raw_findings = [raw_findings]
        findings: list[dict[str, str]] = []
        if isinstance(raw_findings, list):
            for finding in raw_findings:
                if isinstance(finding, dict):
                    mention = finding.get("mention") or finding.get("agent") or finding.get("owner") or ""
                    if not mention and isinstance(finding.get("mentions"), list) and finding["mentions"]:
                        mention = finding["mentions"][0]
                    mention = str(mention)
                    if mention and not mention.startswith("@"):
                        mention = "@" + mention
                    text = (
                        finding.get("text")
                        or finding.get("message")
                        or finding.get("description")
                        or finding.get("title")
                        or finding.get("finding")
                        or finding.get("issue")
                        or finding.get("summary")
                        or ""
                    )
                    repaired = finding.get("repaired")
                    if repaired is None:
                        repaired = finding.get("fixed")
                    if repaired is None:
                        repaired = finding.get("repair_status", finding.get("repaired_status"))
                    repaired_text = str(repaired).lower() if repaired is not None else ""
                    if repaired is True or repaired_text in {"repaired", "fixed", "resolved", "true", "yes"}:
                        repair = "repaired"
                    elif repaired is False or repaired_text in {"not repaired", "unrepaired", "false", "no"}:
                        repair = "not repaired"
                    elif repaired is not None:
                        repair = str(repaired)
                    elif str(finding.get("status", "")).lower() in {"repaired", "fixed", "resolved"}:
                        repair = "repaired"
                    else:
                        repair = "unknown repair status"
                    findings.append({"mention": mention, "text": str(text), "repair": repair})
                else:
                    findings.append({"mention": "", "text": str(finding), "repair": "unknown repair status"})
        rounds.append(
            {
                "round": item.get("round", index),
                "status": status,
                "checks": _string_items(checks),
                "findings": findings,
            }
        )
    return rounds


@lru_cache(maxsize=4096)
def _cached_hue(agent: str, agents_key: tuple[str, ...]) -> int:
    return agent_hue(agent, list(agents_key))


def _hue(agent: str, agents: list[str]) -> int:
    # A large report calls this once per chat row and mention; the hue depends only on the agent set, not the row.
    return _cached_hue(agent, tuple(agents))


def _safe_link(url: str | None, label: str | None = None) -> str:
    """Render a URL as inert text: the public report must not contain external links."""
    return _esc(url or label or "-")


def _mentions(text: str, agents: list[str]) -> str:
    escaped = html.escape(public_text(text), quote=True)
    return _MENTION.sub(
        lambda m: f'<span class="chip" style="--h:{_hue(m.group(1), agents)}">@{m.group(1)}</span>', escaped
    )


def _brain_tag(brain: str | None, contained: bool = False) -> str:
    if not brain:
        return ""
    if contained:
        return f'<span class="brain-tag contained" title="contained mode">{_esc(brain)}</span>'
    return f'<span class="brain-tag">{_esc(brain)}</span>'


def _badge(agent: str, agents: list[str], brain: str | None = None, contained: bool = False) -> str:
    return f'<span class="badge" style="--h:{_hue(agent, agents)}">{_esc(agent)}</span>{_brain_tag(brain, contained)}'


def _arg_preview(ev: LogEvent) -> str:
    for key in ("command", "path", "pattern", "message", "status"):
        if key in ev.args:
            return public_text(str(ev.args[key]).replace("\n", " "))[:110]
    return ""


def _chat_body(message: str, agents: list[str]) -> str:
    """A chat message with @mentions highlighted; very long ones show a preview and fold the rest away."""
    text = public_text(str(message)).strip()  # redact before cutting, so a preview never shows half a secret
    if len(text) <= LONG_CHAT_CHARS:
        return f'<span class="msg-text">{_mentions(text, agents)}</span>'
    preview = text[:CHAT_PREVIEW_CHARS].rstrip() + "…"
    return (
        f'<span class="msg-text">{_mentions(preview, agents)}</span>'
        f'<details class="msg-more"><summary>Show the full message ({len(text):,} characters)</summary>'
        f'<span class="msg-text">{_mentions(text, agents)}</span></details>'
    )


CSS = ENHANCED_CSS


def _isolated_in_this_version(kind: str) -> str | None:
    """The adapter name of a brain kind this version of Elves runs isolated (MCP-only), else None."""
    adapter = ADAPTERS.get(str(kind).strip().lower())
    return adapter.name if adapter is not None and adapter.isolation == "isolated" else None


def contained_notice_notes(data: ReportData) -> list[str]:
    """Return explanatory and post-run empty-dir verification lines for contained brains."""
    kinds = contained_brain_kinds(data)
    isolated_now = list(dict.fromkeys(name for kind in kinds if (name := _isolated_in_this_version(kind))))
    if kinds and all(_isolated_in_this_version(kind) for kind in kinds):
        # A run recorded before these brains were isolated (Runs #8 and #10: codex before 558ff5c): the past tense.
        description = (
            f"In this run, {', '.join(isolated_now)} ran without shell in a read-only sandbox and an empty working "
            "directory (apply_patch stayed visible to the model but was blocked locally), unlike claude (isolated, "
            "MCP-only)."
        )
    else:
        adapter_notes: list[str] = []
        for kind in kinds:
            adapter = ADAPTERS.get(str(kind).strip().lower())
            if adapter is not None and adapter.isolation == "contained" and adapter.containment_note:
                adapter_notes.append(adapter.containment_note)
        description = " ".join(dict.fromkeys(adapter_notes)) or (
            "Contained mode is adapter-specific: the brain CLI may still use local tools inside "
            "its containment boundary."
        )
    if isolated_now:
        names = ", ".join(isolated_now)
        description += (
            f" The run predates {names} isolation: this version of Elves runs {names} isolated (MCP-only), like claude."
        )
    notes = [
        "These brain kinds ran in contained mode rather than strict MCP-only isolation.",
        description,
    ]
    checks = data.summary.get("contained_dir_checks")
    if isinstance(checks, list) and checks:
        dict_checks = [item for item in checks if isinstance(item, dict)]
        if dict_checks and all(item.get("clean") is True for item in dict_checks):
            # What was measured, for any contained brain: the empty folder it ran in, not the rest of the laptop.
            notes.append(
                "Post-run check: the empty working directory of each contained run was still empty afterwards "
                f"({len(dict_checks)} run(s)); only that directory is checked."
            )
        elif dict_checks:
            dirty_parts: list[str] = []
            for item in dict_checks:
                if item.get("clean") is True:
                    continue
                entries = [str(entry) for entry in (item.get("unexpected_entries") or []) if str(entry)]
                agent = str(item.get("agent") or "elf")
                brain = str(item.get("brain") or "contained")
                preview = ", ".join(entries[:5]) + ("..." if len(entries) > 5 else "")
                suffix = f": {preview}" if preview else ""
                dirty_parts.append(f"{agent} [{brain}] ({len(entries)} item(s){suffix})")
            if dirty_parts:
                notes.append(
                    "WARNING: Post-run check found unexpected host files in empty working directory: "
                    + "; ".join(dirty_parts)
                    + "."
                )
    return notes


def job_cost(data: ReportData, now_ms: int | None = None) -> CostEstimate | None:
    """The Archil cost estimate of a job, from the sandbox lifetimes recorded in its metadata."""
    return estimate_cost(data.meta.sandboxes, now_ms=now_ms) if data.meta else None


def cost_note(estimate: CostEstimate) -> str:
    """Plain-text explanation of a cost estimate, shared by the HTML and Markdown reports."""
    return f"Archil cost: {describe_cost(estimate)}. {RATES_NOTE}"


def _santa_usage(data: ReportData) -> SandboxUsage | None:
    if not data.meta:
        return None
    return next((usage for usage in data.meta.sandboxes if usage.agent == "santa"), None)


def app_availability(data: ReportData, now_ms: int | None = None) -> tuple[bool, str]:
    """Whether the demo app can still answer, and one honest sentence about how long it stays up.

    The report is shared for seven days but the app runs in Santa's sandbox: it is gone once that sandbox is
    deleted, right at the end of the run with ``--keep-alive 0`` or after the keep-alive otherwise.
    """
    usage = _santa_usage(data)
    if usage is None or usage.ended_ms is None:
        return True, "Temporary demo: it answers while Santa's sandbox is up."
    if usage.keep_alive_seconds <= 0:
        return False, "Offline now: Santa's sandbox was deleted when the run ended."
    expiry_ms = usage.ended_ms + usage.keep_alive_seconds * 1000
    until = utc_iso(expiry_ms)[11:16]
    minutes = max(1, round(usage.keep_alive_seconds / 60))
    now = int(time.time() * 1000) if now_ms is None else now_ms
    if now >= expiry_ms:
        return False, f"Offline now: Santa's sandbox was due to be deleted about {until} UTC, {minutes} min after the run."
    return True, f"Temporary demo: Santa keeps it up about {minutes} min after the run (until about {until} UTC)."


def _sandbox_origin(agent: str, spawn_mode: str) -> str:
    """Where a recorded sandbox came from, without inferring more than the run summary records."""
    if agent == "santa" or spawn_mode == "create":
        return "created"
    if spawn_mode == "fork":
        return "fork of santa"
    return "-"


def _format_ttl(seconds: int | None) -> str:
    """A compact exact TTL such as ``2h 7m`` or ``53m 9s``."""
    if seconds is None:
        return "-"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def _sandbox_rows(data: ReportData, now_ms: int | None, badge: Any) -> list[str]:
    """Rows of the Archil sandboxes table: origin, TTL, size, measured time, estimated cost and state."""
    if not data.meta or not data.meta.sandboxes:
        return []
    now = int(time.time() * 1000) if now_ms is None else now_ms
    spawn_mode = str(data.summary.get("spawn_mode") or "")
    rows = []
    for usage in sorted(data.meta.sandboxes, key=lambda u: (agent_sort_key(u.agent), u.started_ms)):
        seconds = sandbox_seconds(usage, now)
        usd = hourly_rate_usd(usage.vcpu, usage.mem_mib) * seconds / 3600
        if usage.ended_ms is None:
            state = '<span class="pill working">running</span>'
        elif usage.keep_alive_seconds > 0 and now < usage.ended_ms + usage.keep_alive_seconds * 1000:
            left_ms = usage.ended_ms + usage.keep_alive_seconds * 1000 - now
            state = (
                '<span class="pill planning">serving the demo</span> '
                f'<span class="muted">up to {max(1, round(left_ms / 60_000))} more min</span>'
            )
        else:
            state = '<span class="pill done">deleted</span>'
        rows.append(
            f'<tr><td class="nowrap">{badge(usage.agent)}</td>'
            f"<td><code>{_esc(short_sandbox_id(usage.sandbox_id) or '-')}</code></td>"
            f"<td>{_esc(_sandbox_origin(usage.agent, spawn_mode))}</td>"
            f'<td class="nowrap">{_esc(_format_ttl(usage.max_ttl_seconds))}</td>'
            f'<td class="nowrap">{usage.vcpu} vCPU &middot; {usage.mem_mib / 1024:g} GiB</td>'
            f'<td class="num">{seconds / 60:.1f} min</td>'
            f'<td class="num">{_esc(approx_usd(usd))}</td>'
            f"<td>{state}</td></tr>"
        )
    return rows


def planned_ownership(plan: WorkshopPlan | None) -> dict[str, str]:
    """Every file an agent owns across all of its planned tasks, in plan order and without duplicates."""
    if plan is None:
        return {}
    owned_by_agent: dict[str, list[str]] = {}
    seen_by_agent: dict[str, set[str]] = {}
    for task in plan.tasks:
        owned = owned_by_agent.setdefault(task.agent, [])
        seen = seen_by_agent.setdefault(task.agent, set())
        for path in task.owns:
            if path not in seen:
                seen.add(path)
                owned.append(path)
    return {agent: ", ".join(paths) for agent, paths in owned_by_agent.items() if paths}


def _review_revision_state(review: dict[str, Any]) -> tuple[str, str]:
    """The concise revision outcome and the recorded reason/caveat, when summary.json has one."""
    label = "yes" if review.get("revised") else "cancelled" if review.get("revision_cancelled") else "no"
    return label, str(review.get("revision_reason") or "").strip()


def render_report_html(
    data: ReportData,
    *,
    now_ms: int | None = None,
    extra_head: str = "",
    banner_html: str = "",
    title_prefix: str = "Elves report",
) -> str:
    """Render the self-contained report page.

    ``extra_head`` (trusted markup such as a refresh tag), ``banner_html`` (trusted markup shown above the heading)
    and ``title_prefix`` let the live dashboard reuse exactly the same page; callers must escape any data in them.
    """
    meta, plan, summary = data.meta, data.plan, data.summary
    elf_results = summary.get("elf_results") or {}
    cost = job_cost(data, now_ms)
    agents = sort_agents(
        {b.agent for b in data.board} | {m.agent for m in data.chat} | set(data.tool_logs)
        | (set(elf_results) if isinstance(elf_results, dict) else set())
        | ({t.agent for t in plan.tasks} if plan else set()) | {"santa"}
    )
    tests = summary.get("tests_passed", meta.tests_passed if meta else None)
    test_counts = summary.get("test_counts")
    counts_text = format_test_counts(test_counts)
    tests_html = (
        '<span class="pass">PASS</span>' if tests else '<span class="fail">FAIL</span>' if tests is False else "-"
    )
    if counts_text:
        tests_html += f'<div class="sub">{_esc(counts_text)}</div>' + count_bar_html(test_counts)
    from .review import is_reviewer_identity  # reviewer-<slot>: a reviewer, not a working elf

    elves = len([a for a in agents if a not in {"santa", "qa-elf", "you"} and not is_reviewer_identity(a)])
    duration = safe_float(summary.get("duration_seconds"))
    if duration is None and meta:
        duration = safe_float(meta.duration_seconds)
    raw_app_url = summary.get("app_url") or (meta.app_url if meta else None)
    app_url = public_text(str(raw_app_url)) if raw_app_url else ""
    status = str(summary.get("status") or (meta.status if meta else "unknown"))
    raw_timings = summary.get("step_timings")
    timings = raw_timings if isinstance(raw_timings, dict) else {}
    brains = brain_assignments(data)
    contained = contained_brain_kinds(data)
    contained_set = set(contained)
    brain_rows = brain_summary_rows(data)
    qa_rounds = normalize_qa_rounds(summary.get("qa_rounds"))
    plan_s = safe_float(timings.get("plan_s"))
    planning = planning_summary(summary)
    origin = report_origin_ms(data)

    def badge(agent: str) -> str:
        brain = brains.get(agent)
        return _badge(agent, agents, brain, bool(brain) and brain in contained_set)

    def card(key: str, value: str, extra_class: str = "") -> str:
        extra = f" {extra_class}" if extra_class else ""
        return f'<div class="card{extra}"><div class="k">{_esc(key)}</div><div class="v">{value}</div></div>'

    cost_html = "-"
    if cost:
        minutes = f"{cost.sandbox_minutes:.1f} sandbox-min"
        cost_html = f'{_esc(approx_usd(cost.usd))}<div class="sub">{_esc(minutes)}</div>'
    ledger_html = ""
    ledger_card_css = ""
    if data.ledger is not None:
        # Kept out of ENHANCED_CSS so synthetic ReportData fixtures without a ledger stay byte-stable.
        ledger_card_css = ".card.ledger-card { grid-column: 1 / -1; }"
        ledger_detail = f"{format_operation_counts(data.ledger)} · {format_storage_counts(data.ledger)}"
        ledger_html = (
            _esc(format_sandbox_breakdown(data.ledger))
            + f'<div class="sub">{_esc(ledger_detail)}</div>'
            + '<div class="sub">Recorded bridge minimums; excludes orchestrator setup/merge execs and SDK retries.</div>'
        )
    heal_rounds = safe_int(summary.get("heal_rounds", 0))
    if "integration_heal_rounds" in summary or "qa_heal_rounds" in summary:
        int_repairs = safe_int(summary.get("integration_heal_rounds", 0))
        qa_repairs = safe_int(summary.get("qa_heal_rounds", 0))
        repairs_html = (
            f'{_esc(heal_rounds)}<div class="sub">integration {int_repairs}/2 &middot; QA {qa_repairs}/1</div>'
        )
    else:
        repairs_html = _esc(heal_rounds)
    raw_conflicts = summary.get("merge_conflicts")
    conflict_count = len(raw_conflicts) if isinstance(raw_conflicts, (list, tuple, set, dict)) else 0
    raw_sb = summary.get("sandboxes_used")
    sandboxes_used = raw_sb if isinstance(raw_sb, int) and not isinstance(raw_sb, bool) else elves + 1
    # Order and widths fill whole rows of the 6- and 4-column grids: two wide cards per six slots.
    no_app = "" if app_url else "wide"
    cards = [
        card("Status", f'<span class="pill status {_STATUS_PILLS.get(status, "working")}">{_esc(status)}</span>', no_app),
        card("Tests", tests_html, "wide"),
        card("Time", _esc(f"{duration:.0f}s") if duration is not None else "-"),
        card("Elves", str(elves)),
        card("Sandboxes", _esc(sandboxes_used)),
        card("Planning", _esc(f"{plan_s:.0f}s") if plan_s is not None else "-"),
        card("Merge conflicts", _esc(conflict_count)),
        card("Repair rounds", repairs_html),
        card("Archil cost (est.)", cost_html, no_app),
    ]
    if app_url:
        if app_url.startswith(("http://", "https://")):
            live, availability = app_availability(data, now_ms)
            if live:
                qr_svg = render_svg_qr(app_url)
                app_value = (
                    '<div class="app-main">'
                    f'<a class="app-btn" href="{_esc(app_url)}" target="_blank" rel="noopener noreferrer">'
                    "Open live app &rarr;</a>"
                    f'<span class="app-url">{_esc(app_url)}</span>'
                    f'<span class="app-note">{_esc(availability)}</span>'
                    "</div>"
                    + (f'<div class="app-qr" title="Scan to open the app on a phone">{qr_svg}</div>' if qr_svg else "")
                )
            else:
                app_value = (
                    '<div class="app-main">'
                    f'<span class="app-url">{_esc(app_url)}</span>'
                    f'<span class="app-note offline">{_esc(availability)}</span>'
                    "</div>"
                )
        else:
            app_value = _esc(app_url)
        cards.append(card("App", app_value, "wide app-card"))
    if data.ledger is not None:
        # A full-width row after the exactly balanced stat cards, so adding the ledger never leaves grid holes.
        cards.append(card("Archil ledger", ledger_html, "ledger-card"))

    out: list[str] = []
    full_task = data.task or (meta.task if meta else data.job_id)
    short_task = _short_task(full_task) or data.job_id
    heading_title = _esc(short_task)
    created_label = _created_label(meta.created_at) if meta and meta.created_at else ""
    out.append(
        header_html(heading_title)
        + f'<p class="sub">Job <code>{_esc(data.job_id)}</code>'
        + (f" &middot; mode {_esc(meta.mode)}" if meta else "")
        + (f' &middot; <span class="nowrap">{_esc(created_label)}</span>' if created_label else "")
        + "</p>"
    )
    if contained:
        kinds = ", ".join(contained)
        notes = contained_notice_notes(data)
        notice_body = " ".join(_esc(line) for line in notes[:2])
        for line in notes[2:]:
            verdict = "bad" if line.startswith("WARNING") else "ok"
            notice_body += f' <span class="notice-check {verdict}">{_esc(line)}</span>'
        out.append(
            f'<div class="notice-contained" role="note"><b>Contained mode: {_esc(kinds)}.</b> {notice_body}</div>'
        )
    out.append('<div class="cards">' + "".join(cards) + "</div>")
    step_bits = [
        f"{_esc(str(k).replace('_s', ''))} {fv:.0f}s"
        for k, v in timings.items()
        if (fv := safe_float(v)) is not None
    ]
    if step_bits:
        spawn_note = f" &middot; spawn {_esc(summary['spawn_mode'])}" if summary.get("spawn_mode") else ""
        out.append('<p class="sub">Steps: ' + " &middot; ".join(step_bits) + spawn_note + "</p>")
    if planning:
        out.append(f'<p class="sub">Planning: {_esc(planning)}</p>')
    if cost:
        out.append(f'<p class="sub">{_esc(cost_note(cost))}</p>')

    out.append(f'<h2>Task</h2><details><summary>Full task</summary><p class="full-task">{_esc(full_task)}</p></details>')
    repo_rows = repo_summary_rows(data)
    if repo_rows:
        out.append("<h2>Repository</h2><table>")
        for key, value in repo_rows:
            val_html = f"<code>{_esc(value)}</code>" if key in {"URL", "Commands"} else _esc(value)
            out.append(f"<tr><th>{_esc(key)}</th><td>{val_html}</td></tr>")
        out.append("</table>")
    issue_rows = issue_summary_rows(data)
    if issue_rows:
        out.append("<h2>Source issue</h2><table>")
        for key, value in issue_rows:
            if key == "URL" and _CANONICAL_GITHUB_ISSUE_RE.fullmatch(value):
                val_html = f'<a href="{_esc(value)}" target="_blank" rel="noopener noreferrer">{_esc(value)}</a>'
            elif key == "URL":
                val_html = f"<code>{_esc(value)}</code>"
            else:
                val_html = _esc(value)
            out.append(f"<tr><th>{_esc(key)}</th><td>{val_html}</td></tr>")
        out.append("</table>")
    if brain_rows:
        out.append(
            "<h2>Multi-model team</h2><table><tr><th>Brain</th><th>Isolation</th><th>Elves</th>"
            "<th>Tool calls</th><th>Elf time (sum)</th><th>Commits</th><th>Result</th></tr>"
        )
        for row in brain_rows:
            out.append(
                f"<tr><td>{_esc(row['brain'])}</td><td>{_esc(row['isolation'])}</td><td>{_esc(row['elves'])}</td>"
                f"<td>{_esc(row['tool_calls'])}</td><td>{_esc(row['time'])}</td><td>{_esc(row['commits'])}</td>"
                f"<td>{_esc(row['result'])}</td></tr>"
            )
        out.append("</table>")

    timeline_svg = render_timeline_svg(data, agents, brains)
    if timeline_svg:
        out.append(
            f'<h2>Timeline</h2><figure class="swimlane">{timeline_svg}<figcaption>Each bar is one tool call an agent '
            "made through the Elves MCP bridge into its Archil sandbox (hover a bar for details). "
            "Shaded bands are the run phases.</figcaption></figure>"
        )

    sandbox_by_agent = {u.agent: u for u in meta.sandboxes} if meta and meta.sandboxes else {}
    out.append("<h2>Board</h2><table><tr><th>Agent</th><th>Sandbox</th><th>Status</th><th>Summary</th><th>Owns</th></tr>")
    owns = planned_ownership(plan)
    for b in data.board:
        usage = sandbox_by_agent.get(b.agent)
        borrowed_santa = False
        if b.agent == "qa-elf":
            # The QA brain runs inside Santa's sandbox rather than getting an Archil sandbox of its own.
            santa_usage = sandbox_by_agent.get("santa")
            if santa_usage and santa_usage.sandbox_id:
                usage = santa_usage
                borrowed_santa = True
        owned = owns.get(b.agent, "")
        owned_html = f"<code>{_esc(owned)}</code>" if owned else '<span class="muted">-</span>'
        if usage and usage.sandbox_id:
            state = "santa's" if borrowed_santa else ("live" if usage.ended_ms is None else "done")
            sandbox_html = f"<code>{_esc(short_sandbox_id(usage.sandbox_id))}</code> <span class=\"muted\">({_esc(state)})</span>"
        else:
            sandbox_html = '<span class="muted">-</span>'
        out.append(
            f"<tr><td class=\"nowrap\">{badge(b.agent)}</td><td class=\"nowrap\">{sandbox_html}</td>"
            f"<td><span class=\"pill {_esc(b.status)}\">{_esc(b.status)}</span></td>"
            f"<td>{_esc(b.summary)}</td><td>{owned_html}</td></tr>"
        )
    if not data.board:
        out.append('<tr><td colspan="5" class="muted">no board entries</td></tr>')
    out.append("</table>")

    sandbox_rows = _sandbox_rows(data, now_ms, badge)
    if sandbox_rows and cost:
        out.append(
            '<h2>Archil sandboxes</h2><table><tr><th>Agent</th><th>Sandbox</th><th>Origin</th><th>TTL</th><th>Size</th>'
            '<th class="num">Ran</th><th class="num">Est. cost</th><th>State</th></tr>'
        )
        out.extend(sandbox_rows)
        total = f"{cost.sandboxes} sandbox{'' if cost.sandboxes == 1 else 'es'} &middot; {cost.sandbox_minutes:.1f} sandbox-min"
        keep = (
            f" &middot; keep-alive adds up to {_esc(approx_usd(cost.keep_alive_usd))}" if cost.keep_alive_usd > 0 else ""
        )
        out.append(
            f'<tr class="total"><td colspan="5"><b>Total</b> <span class="muted">{total}{keep}</span></td>'
            f'<td class="num"><b>{cost.sandbox_minutes:.1f} min</b></td><td class="num"><b>{_esc(approx_usd(cost.usd))}</b></td>'
            '<td class="muted">estimate, not a bill</td></tr></table>'
        )

    raw_ownership = summary.get("ownership_checks") or []
    ownership_rows = [item for item in raw_ownership if isinstance(item, dict)] if isinstance(raw_ownership, list) else []
    if ownership_rows:
        out.append("<h2>Ownership guard</h2><table><tr><th>Agent</th><th>Branch</th><th>Touched</th><th>Owned</th><th>Result</th></tr>")
        for row in ownership_rows:
            touched = [str(p) for p in (_string_items(row.get("touched")))]
            owned = [str(p) for p in (_string_items(row.get("owned")))]
            violations = [str(p) for p in (_string_items(row.get("violations")))]
            if row.get("clean", True):
                verdict = f'<span class="pass">touched {len(touched)} file(s), all owned &check;</span>'
            else:
                verdict = f'<span class="fail">out-of-scope: {_esc(", ".join(violations))}</span>'
            out.append(
                f"<tr><td class=\"nowrap\">{badge(str(row.get('agent', 'elf')))}</td>"
                f"<td class=\"nowrap\"><code>{_esc(row.get('branch', ''))}</code></td>"
                f"<td><code>{_esc(', '.join(touched) if touched else '-')}</code></td>"
                f"<td><code>{_esc(', '.join(owned) if owned else '-')}</code></td>"
                f"<td>{verdict}</td></tr>"
            )
        out.append("</table>")

    merge_graph = str(summary.get("merge_graph") or "").strip()
    if merge_graph:
        commits_shown, merges_shown = merge_graph_stats(merge_graph)
        out.append(
            "<h2>Git merge graph</h2>"
            f'<p class="sub">{commits_shown} commit{"" if commits_shown == 1 else "s"} &middot; '
            f'{merges_shown} merge{"" if merges_shown == 1 else "s"} on Santa\'s main after integration, '
            "newest first.</p>"
            + render_merge_graph_html(merge_graph, agents)
        )

    from .receipts import overall_verdict

    receipts = data.receipts if data.receipts is not None else job_receipts(data)
    receipts_by_chat = receipts.by_chat_index()
    receipt_verdicts = {
        index: overall_verdict(item.verdict for item in items) for index, items in receipts_by_chat.items()
    }

    out.append('<h2>Chat</h2><div class="chat">')
    for idx, m in enumerate(data.chat):
        stamp = clock_offset(m.ts_ms, origin)
        iso = utc_iso(m.ts_ms)
        chat_claims = receipts_by_chat.get(idx)
        badge_html = ""
        if chat_claims:
            verdict = receipt_verdicts[idx]
            pill_cls = _RECEIPT_PILL.get(str(verdict), "working")
            counts = {v: sum(1 for item in chat_claims if item.verdict == v) for v in _RECEIPT_LABEL_ORDER}
            label = " · ".join(f"{counts[v]} {v}" for v in _RECEIPT_LABEL_ORDER[:3] if counts[v])
            if not label:
                label = f"{counts['unverifiable']} unverifiable"
            tip = "; ".join(f"{item.claim}: {item.verdict}" for item in chat_claims)
            badge_html = f'<span class="pill {pill_cls} receipt-badge" title="{_esc(tip)}">{_esc(label)}</span>'
        who_html = (
            '<span class="pill planning human-badge">you &middot; operator</span>'
            if m.agent == "you"
            else badge(m.agent)
        )
        human_attr = ' data-human="1"' if m.agent == "you" else ""
        out.append(
            f'<div class="msg"{human_attr}><time class="t" datetime="{iso}" title="{iso} (UTC)">{stamp}</time>'
            f'<span class="who">{who_html}</span>'
            f'<div class="body">{_chat_body(m.message, agents)}{badge_html}</div></div>'
        )
    if not data.chat:
        out.append('<p class="muted">no messages</p>')
    out.append("</div>")
    if data.chat:
        out.append('<p class="sub small">Timestamps are elapsed time since the job started (+M:SS, then +H:MM:SS).</p>')

    if receipts.total > 0:
        count_parts = [
            f'{receipts.total} claim{"" if receipts.total == 1 else "s"} checked',
            f"{receipts.verified} verified",
            f"{receipts.consistent} consistent",
            f"{receipts.contradicted} contradicted",
            f"{receipts.unverifiable} unverifiable",
        ]
        if provenance := receipts.provenance_summary():
            count_parts.append(provenance)
        out.append(
            "<h2>Receipts</h2>"
            f'<p class="sub">{" &middot; ".join(count_parts)}</p>'
            '<p class="sub small">verified: matched exactly against recorded truth &middot; consistent: only indirect '
            "evidence agrees &middot; contradicted: recorded truth disagrees &middot; unverifiable: nothing to check "
            "against.</p>"
            "<table><tr><th>Source</th><th>Agent</th><th>Kind</th><th>Claim</th><th>Verdict</th><th>Evidence</th></tr>"
        )
        for item in receipts.claims:
            pill_cls = _RECEIPT_PILL.get(item.verdict, "working")
            provenance_tag = ' <span class="muted">(orchestrator)</span>' if item.provenance == "orchestrator" else ""
            out.append(
                f'<tr><td class="nowrap"><code>{_esc(f"{item.source}#{item.source_index}")}</code></td>'
                f'<td class="nowrap">{badge(item.agent)}{provenance_tag}</td>'
                f'<td class="nowrap"><code>{_esc(item.kind)}</code></td>'
                f"<td>{_esc(item.claim)}</td>"
                f'<td><span class="pill {pill_cls}">{_esc(item.verdict)}</span></td>'
                f"<td>{_esc(item.evidence)}</td></tr>"
            )
        out.append("</table>")
    elif (receipts_error := getattr(receipts, "error_text", lambda: None)()) is not None:
        out.append(
            "<h2>Receipts</h2>"
            f'<p class="sub"><span class="fail">The claims could not be checked ({_esc(receipts_error)}).</span> '
            "No claim here is verified or contradicted.</p>"
        )

    out.append("<h2>What each agent did</h2>")
    raw_commits = summary.get("commits_by_agent")
    commits = raw_commits if isinstance(raw_commits, dict) else {}
    for agent in agents:
        events = [e for e in data.tool_logs.get(agent, []) if e.tool in _NOTABLE]
        raw_agent_commits = commits.get(agent, [])
        agent_commits = list(raw_agent_commits) if isinstance(raw_agent_commits, (list, tuple)) else []
        if not events and not agent_commits:
            continue
        failed = sum(1 for e in events if not e.ok)
        failed_html = f', <span class="fail">{failed} failed</span>' if failed else ""
        out.append(
            f"<details><summary>{badge(agent)} &nbsp;{len(events)} tool calls{failed_html}, "
            f"{len(agent_commits)} commit(s)</summary>"
        )
        if agent_commits:
            out.append("<p><b>Commits</b></p><ul>" + "".join(f"<li><code>{_esc(c)}</code></li>" for c in agent_commits) + "</ul>")
        if events:
            out.append(
                '<p><b>Tool calls</b></p><table><tr><th>Tool</th><th>What</th><th class="num">ms</th><th></th></tr>'
            )
            for ev in events[:MAX_TOOL_ROWS]:
                verdict = '<span class="pass">ok</span>' if ev.ok else '<span class="fail">failed</span>'
                out.append(
                    f'<tr><td class="nowrap"><code>{_esc(ev.tool)}</code></td><td>{_esc(_arg_preview(ev))}</td>'
                    f'<td class="num">{ev.duration_ms}</td><td class="nowrap">{verdict}</td></tr>'
                )
            if len(events) > MAX_TOOL_ROWS:
                out.append(f'<tr><td colspan="4" class="muted">{len(events) - MAX_TOOL_ROWS} more not shown</td></tr>')
            out.append("</table>")
        out.append("</details>")

    if qa_rounds:
        out.append('<h2>QA findings &amp; repairs</h2><div class="qa-section">')
        out.append("<table><tr><th>Round</th><th>Status</th><th>Checks run</th><th>Findings</th></tr>")
        for qa in qa_rounds:
            status_text = str(qa["status"])
            pill = "done" if status_text == "passed" else "failed" if status_text == "failed" else "working"
            if qa["findings"]:
                findings_html = "<ul>" + "".join(
                    "<li>"
                    + _mentions((finding["mention"] + " " if finding["mention"] else "") + finding["text"], agents)
                    + f" <span class=\"muted\">({_esc(finding['repair'])})</span>"
                    + "</li>"
                    for finding in qa["findings"]
                ) + "</ul>"
            else:
                findings_html = '<span class="muted">no findings</span>'
            out.append(
                f"<tr><td>{_esc(qa['round'])}</td><td><span class=\"pill {pill}\">{_esc(status_text)}</span></td>"
                f"<td>{_esc(', '.join(qa['checks']) if qa['checks'] else '-')}</td><td>{findings_html}</td></tr>"
            )
        out.append("</table></div>")

    raw_reviews = summary.get("reviews") or []
    review_rows = [item for item in raw_reviews if isinstance(item, dict)] if isinstance(raw_reviews, list) else []
    if review_rows:
        out.append("<h2>Reviews</h2><table><tr><th>Author</th><th>Reviewer</th><th>Branch</th><th>Verdict</th><th>Findings</th><th>Revised</th></tr>")
        for rev in review_rows:
            verdict_text = str(rev.get("verdict") or "skipped")
            pill_cls = "done" if verdict_text == "approve" else "failed" if verdict_text == "request_changes" else "working"
            raw_f = rev.get("findings")
            findings_list = [f for f in raw_f if isinstance(f, dict)] if isinstance(raw_f, list) else []
            if findings_list:
                findings_html = "<ul>" + "".join(
                    f"<li><code>{_esc(f.get('severity', 'medium'))}</code> {_esc(f.get('file', '-'))}"
                    + (f":{_esc(f['line'])}" if f.get("line") else "")
                    + f" &mdash; {_esc(f.get('summary', ''))}</li>"
                    for f in findings_list
                ) + "</ul>"
            elif rev.get("skipped_reason"):
                findings_html = f'<span class="muted">{_esc(rev["skipped_reason"])}</span>'
            else:
                findings_html = '<span class="muted">none</span>'
            reviewer_label = f"{rev.get('reviewer', 'reviewer')} [{rev.get('reviewer_brain', '?')}]"
            revised_label, revision_reason = _review_revision_state(rev)
            revised_html = f'<span class="nowrap">{_esc(revised_label)}</span>'
            if revision_reason:
                revised_html += f'<br><span class="muted">{_esc(revision_reason)}</span>'
            out.append(
                f'<tr><td class="nowrap">{badge(str(rev.get("agent", "elf")))}</td>'
                f'<td class="nowrap"><code>{_esc(reviewer_label)}</code></td>'
                f'<td><code>{_esc(rev.get("branch", ""))}</code></td>'
                f'<td><span class="pill {pill_cls}">{_esc(verdict_text)}</span></td>'
                f"<td>{findings_html}</td>"
                f"<td>{revised_html}</td></tr>"
            )
        out.append("</table>")

    raw_commits_section = summary.get("commits_by_agent")
    has_patch_notes = bool(
        (isinstance(raw_commits_section, dict) and any(raw_commits_section.values()))
        or ownership_rows
        or data.board
        or qa_rounds
        or plan
    )
    if has_patch_notes:
        from .patch_notes import render_patch_notes

        out.append(
            '<h2>Patch notes</h2><div class="patch-notes-box"><pre class="patch-notes">'
            f"{_esc(render_patch_notes(data))}</pre></div>"
        )

    out.append("<h2>Plan and contract</h2>")
    if plan:
        out.append(f"<p>{_esc(plan.summary)}</p><table><tr><th>Agent</th><th>Task</th><th>Owns</th></tr>")
        for t in plan.tasks:
            out.append(
                f"<tr><td class=\"nowrap\">{badge(t.agent)}</td><td><b>{_esc(t.title)}</b><br>{_esc(t.instructions)}</td>"
                f"<td><code>{_esc(', '.join(t.owns))}</code></td></tr>"
            )
        out.append("</table>")
        i = plan.integration
        out.append(
            f"<p>Integration: install <code>{_esc(i.install)}</code>, test <code>{_esc(i.test)}</code>, "
            f"start <code>{_esc(i.start)}</code>, port <code>{_esc(i.port)}</code></p>"
        )
        out.append(f"<details><summary>CONTRACT.md</summary><pre>{_esc(plan.contract)}</pre></details>")
    else:
        out.append('<p class="muted">no plan stored</p>')
    if summary.get("error"):
        out.append(f'<h2>Error</h2><pre class="fail">{_esc(summary["error"])}</pre>')

    sandbox_part = "sandboxes + sandbox.fork()" if str(summary.get("spawn_mode") or "") == "fork" else "sandboxes"
    out.append(f"<footer>Built on Archil: {sandbox_part} + shared disk + expose_port + share links</footer>")
    title = _esc(_short_task(full_task, 80) or data.job_id)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        f"{extra_head}<title>{_esc(title_prefix)}: {title}</title><style>{CSS}{ledger_card_css}</style></head>"
        f'<body><div class="wrap">{banner_html}<main>{"".join(out)}</main></div></body></html>'
    )


def publish_report(disk: Any, job_id: str, *, bundle_facts: Any = None) -> str:
    """Render the report from the disk, upload it, create a 7-day share link and remember it.

    ``bundle_facts`` lets a caller that already inspected the job's git bundle (the live dashboard) share it.
    """
    from .patch_notes import write_patch_notes

    data = collect_report_data(disk, job_id, bundle_facts=bundle_facts)
    write_patch_notes(disk, job_id, data)
    key = f"{job_prefix(job_id)}/result/report.html"
    share_key = f"{SHARED_REPORTS_PREFIX}/{job_id}/report.html"
    page = render_report_html(data)
    disk.put_object(key, page, "text/html; charset=utf-8")
    disk.put_object(share_key, page, "text/html; charset=utf-8")
    url = disk.share(share_key, expires_in=SHARE_SECONDS).url
    if data.meta:
        data.meta.report_url = url
        write_job_meta(disk, data.meta)
    summary = dict(data.summary)
    summary["report_url"] = url
    summary["report_generated_at"] = int(time.time())
    write_result(disk, job_id, summary)
    return url
