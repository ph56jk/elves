"""Report visual helpers: inline SVG timeline swimlane and parsed test summary counts (#6)."""

from __future__ import annotations

import html
import re
from typing import Any

from .archil_client import redact_secrets

_TOOL_COLOR_GROUPS = (
    ("bash", "#d9534f", "bash"),
    ("write_file", "#1f8a5b", "write/edit"),
    ("edit_file", "#1f8a5b", "write/edit"),
    ("read_file", "#3b78b5", "read/search"),
    ("list_files", "#3b78b5", "read/search"),
    ("grep", "#3b78b5", "read/search"),
    ("chat_say", "#d48f2a", "chat"),
    ("chat_read", "#d48f2a", "chat"),
    ("board_update", "#7c5cc4", "board"),
)
_TOOL_COLORS = {tool: color for tool, color, _ in _TOOL_COLOR_GROUPS}
_LEGEND_ITEMS = [
    ("bash", "#d9534f"),
    ("write/edit", "#1f8a5b"),
    ("read/search", "#3b78b5"),
    ("chat", "#d48f2a"),
    ("board", "#7c5cc4"),
]

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NODE_TESTS = re.compile(r"^\s*(?:#|\u2139)\s*tests\s+(\d+)\s*$", re.MULTILINE)
_NODE_PASS = re.compile(r"^\s*(?:#|\u2139)\s*pass\s+(\d+)\s*$", re.MULTILINE)
_NODE_FAIL = re.compile(r"^\s*(?:#|\u2139)\s*fail\s+(\d+)\s*$", re.MULTILINE)
_NODE_SKIPPED = re.compile(r"^\s*(?:#|\u2139)\s*skipped\s+(\d+)\s*$", re.MULTILINE)
_NODE_TODO = re.compile(r"^\s*(?:#|\u2139)\s*todo\s+(\d+)\s*$", re.MULTILINE)
_NODE_CANCELLED = re.compile(r"^\s*(?:#|\u2139)\s*cancelled\s+(\d+)\s*$", re.MULTILINE)


def parse_test_counts(output: str) -> dict[str, int] | None:
    """Parse pass/fail/skip counts from ``node --test``, pytest, or TAP output."""
    text = _ANSI_RE.sub("", str(output or ""))
    if not text.strip():
        return None

    passes = _NODE_PASS.findall(text)
    fails = _NODE_FAIL.findall(text)
    tests = _NODE_TESTS.findall(text)
    if passes or fails or tests:
        passed = int(passes[-1]) if passes else 0
        failed = int(fails[-1]) if fails else 0
        skipped_matches = _NODE_SKIPPED.findall(text)
        skipped = int(skipped_matches[-1]) if skipped_matches else 0
        todo_matches = _NODE_TODO.findall(text)
        cancelled_matches = _NODE_CANCELLED.findall(text)
        total = int(tests[-1]) if tests else (
            passed
            + failed
            + skipped
            + (int(todo_matches[-1]) if todo_matches else 0)
            + (int(cancelled_matches[-1]) if cancelled_matches else 0)
        )
        return {"passed": passed, "failed": failed, "skipped": skipped, "total": total}

    for line in reversed(text.splitlines()):
        if "passed" in line or "failed" in line:
            p_m = re.search(r"(\d+)\s+passed\b", line)
            f_m = re.search(r"(\d+)\s+failed\b", line)
            s_m = re.search(r"(\d+)\s+skipped\b", line)
            if p_m or f_m:
                passed = int(p_m.group(1)) if p_m else 0
                failed = int(f_m.group(1)) if f_m else 0
                skipped = int(s_m.group(1)) if s_m else 0
                return {"passed": passed, "failed": failed, "skipped": skipped, "total": passed + failed + skipped}

    ok_lines = [line for line in text.splitlines() if re.match(r"^ok\s+\d+\b", line)]
    not_ok_lines = [line for line in text.splitlines() if re.match(r"^not ok\s+\d+\b", line)]
    if ok_lines or not_ok_lines:
        skipped = sum(1 for line in ok_lines if "# SKIP" in line.upper())
        passed = len(ok_lines) - skipped
        failed = len(not_ok_lines)
        return {"passed": passed, "failed": failed, "skipped": skipped, "total": passed + failed + skipped}

    return None


def format_test_counts(counts: dict[str, Any] | None) -> str:
    """Format parsed test counts for cards, tables, and summaries."""
    if not isinstance(counts, dict):
        return ""
    passed = counts.get("passed")
    failed = counts.get("failed")
    skipped = counts.get("skipped")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (passed, failed, skipped)):
        return ""
    return f"{passed} passed · {failed} failed · {skipped} skipped"


def _fmt_offset(seconds: float) -> str:
    whole = max(0, int(round(seconds)))
    if whole < 60:
        return f"{whole}s"
    mins, secs = divmod(whole, 60)
    return f"{mins}m {secs:02d}s"


def _ordered_agents(tool_logs: dict[str, list[Any]], agents: list[str]) -> list[str]:
    ordered = list(dict.fromkeys([*agents, *sorted(tool_logs)]))
    with_events = [
        agent for agent in ordered if any(getattr(ev, "ts_ms", 0) > 0 for ev in tool_logs.get(agent, []))
    ]
    return sorted(with_events, key=lambda name: (name != "santa", not name.startswith("elf-"), name))


def render_timeline_svg(data: Any, agents: list[str]) -> str:
    """Render a self-contained inline SVG per-agent tool swimlane timeline."""
    tool_logs = getattr(data, "tool_logs", None) or {}
    rows = _ordered_agents(tool_logs, agents)
    if not rows:
        return ""

    all_events = [
        ev for agent in rows for ev in tool_logs.get(agent, []) if getattr(ev, "ts_ms", 0) > 0
    ]
    if not all_events:
        return ""

    min_ms = min(ev.ts_ms for ev in all_events)
    max_ms = max(ev.ts_ms + max(100, int(getattr(ev, "duration_ms", 0) or 0)) for ev in all_events)
    span_ms = max(1000, max_ms - min_ms)

    svg_w = 860
    label_w = 124
    right_pad = 18
    plot_w = svg_w - label_w - right_pad
    top_h = 26
    row_h = 28
    legend_h = 30
    svg_h = top_h + len(rows) * row_h + legend_h

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {svg_w} {svg_h}" '
        'class="swimlane-svg" role="img" aria-label="Per-agent tool timeline">'
    ]

    # Vertical grid lines and axis timestamps
    for step in range(5):
        frac = step / 4
        x = label_w + frac * plot_w
        parts.append(
            f'<line x1="{x:.1f}" y1="{top_h - 4}" x2="{x:.1f}" y2="{top_h + len(rows) * row_h}" '
            'stroke="currentColor" stroke-opacity="0.14" stroke-dasharray="2 3"/>'
        )
        anchor = "start" if step == 0 else "end" if step == 4 else "middle"
        tick = _fmt_offset((span_ms * frac) / 1000.0)
        parts.append(
            f'<text x="{x:.1f}" y="15" text-anchor="{anchor}" font-size="11" '
            f'fill="currentColor" opacity="0.72">{html.escape(tick)}</text>'
        )

    # Rows + bars
    for row_idx, agent in enumerate(rows):
        y = top_h + row_idx * row_h
        if row_idx % 2 == 1:
            parts.append(
                f'<rect x="0" y="{y}" width="{svg_w}" height="{row_h}" fill="currentColor" opacity="0.035"/>'
            )
        safe_agent = html.escape(redact_secrets(agent), quote=True)
        parts.append(
            f'<text x="8" y="{y + 18}" font-size="12" font-weight="600" '
            f'font-family="ui-monospace,monospace" fill="currentColor">{safe_agent}</text>'
        )
        for ev in tool_logs.get(agent, []):
            ts = int(getattr(ev, "ts_ms", 0) or 0)
            if ts <= 0:
                continue
            dur = max(50, int(getattr(ev, "duration_ms", 0) or 0))
            tool = str(getattr(ev, "tool", "") or "tool")
            ok = bool(getattr(ev, "ok", True))
            x = label_w + ((ts - min_ms) / span_ms) * plot_w
            w = max(4.0, (dur / span_ms) * plot_w)
            if x + w > label_w + plot_w:
                w = max(3.0, label_w + plot_w - x)
            color = _TOOL_COLORS.get(tool, "#6b7280")
            stroke = ' stroke="#111" stroke-opacity="0.45" stroke-width="1"' if not ok else ""
            tip = html.escape(redact_secrets(f"{agent} · {tool} · {dur}ms · {'ok' if ok else 'failed'}"), quote=True)
            parts.append(
                f'<rect x="{x:.1f}" y="{y + 6}" width="{w:.1f}" height="{row_h - 12}" rx="3" '
                f'fill="{color}" opacity="0.9"{stroke}><title>{tip}</title></rect>'
            )

    # Bottom legend
    lx = float(label_w)
    ly = top_h + len(rows) * row_h + 10
    for label, color in _LEGEND_ITEMS:
        parts.append(f'<rect x="{lx:.1f}" y="{ly}" width="10" height="10" rx="2" fill="{color}"/>')
        parts.append(
            f'<text x="{lx + 14:.1f}" y="{ly + 9}" font-size="11" fill="currentColor" opacity="0.8">'
            f"{html.escape(label)}</text>"
        )
        lx += 96.0

    parts.append("</svg>")
    return "".join(parts)
