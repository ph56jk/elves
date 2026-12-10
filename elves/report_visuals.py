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

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")

# node --test (TAP "# pass 3" and the spec reporter's "ℹ pass 3"), and tape/TAP summaries.
_NODE_LINE = re.compile(
    r"^[ \t]*(?:#|ℹ)[ \t]*(tests|suites|pass|fail|cancelled|skipped|todo)[ \t]+(\d+)[ \t]*$", re.MULTILINE
)
# pytest: "==== 1 failed, 12 passed, 2 skipped in 0.41s ====", "-q" form "12 passed in 0.41s", "no tests ran in 0.01s".
_PYTEST_LINE = re.compile(
    r"^[ \t]*=*[ \t]*(?P<body>\d+ [a-z]+(?:,[ \t]*\d+ [a-z]+)*|no tests ran)[ \t]+in[ \t]+\d+(?:\.\d+)?s"
    r"(?:[ \t]*\([0-9:.]+\))?[ \t]*=*[ \t]*$",
    re.MULTILINE,
)
_PYTEST_ITEM = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b")
# jest: "Tests:       1 failed, 1 skipped, 2 todo, 5 passed, 9 total".
_JEST_LINE = re.compile(r"^[ \t]*Tests:[ \t]+(?P<body>.*?)(?P<total>\d+) total[ \t]*$", re.MULTILINE)
_JEST_ITEM = re.compile(r"(\d+) (passed|failed|skipped|todo|pending)\b")
# vitest: "      Tests  1 failed | 10 passed | 2 skipped (13)".
_VITEST_LINE = re.compile(r"^[ \t]*Tests[ \t]+(?P<body>\d+ [a-z]+(?:[ \t]*\|[ \t]*\d+ [a-z]+)*)[ \t]*\((?P<total>\d+)\)", re.MULTILINE)
_VITEST_ITEM = re.compile(r"(\d+) (passed|failed|skipped|todo)\b")
# mocha: "  12 passing (34ms)" / "  2 pending" / "  1 failing".
_MOCHA_LINE = re.compile(r"^[ \t]*(\d+) (passing|failing|pending)\b(?:[ \t]*\([^)]*\))?[ \t]*$", re.MULTILINE)
# python -m unittest: "Ran 5 tests in 0.002s" ... "OK (skipped=1)" / "FAILED (failures=1, errors=1)".
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in \d+(?:\.\d+)?s[ \t]*$", re.MULTILINE)
_UNITTEST_RESULT = re.compile(r"^(OK|FAILED|NO TESTS RAN)(?:[ \t]+\(([^)]*)\))?[ \t]*$", re.MULTILINE)
# cargo test: "test result: ok. 5 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out" (one line per binary).
_CARGO_LINE = re.compile(r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;", re.MULTILINE)
# bun test: " 5 pass" / " 1 fail" / " 2 skip" followed by "Ran 8 tests across 2 files."
_BUN_RAN = re.compile(r"^[ \t]*Ran (\d+) tests? across \d+ files?\b", re.MULTILINE)
_BUN_LINE = re.compile(r"^[ \t]*(\d+) (pass|fail|skip|todo)[ \t]*$", re.MULTILINE)
# deno test: "ok | 3 passed | 0 failed (15ms)" / "FAILED | 2 passed | 1 failed | 1 ignored (20ms)".
_DENO_LINE = re.compile(r"^(?:ok|FAILED) \|(?P<body>[^\n]*\d+ passed[^\n]*)$", re.MULTILINE)
_DENO_ITEM = re.compile(r"(\d+) (passed|failed|ignored)\b")
# go test -v: top-level "--- PASS: TestX (0.00s)" lines (indented subtests are not counted twice). Without -v go
# prints only failures, so these lines are trusted only next to the "=== RUN" lines that -v adds.
_GO_LINE = re.compile(r"^--- (PASS|FAIL|SKIP): ", re.MULTILINE)
_GO_RUN = re.compile(r"^=== RUN ", re.MULTILINE)
# Bare TAP: "ok 1 - name", "not ok 2 - name # TODO later", "ok 3 # SKIP no db". The test number is required, so
# a lone "ok" or go's "ok  example.com/pkg 0.01s" is not read as a passing test.
_TAP_LINE = re.compile(r"^(not )?ok[ \t]+\d+\b(?P<rest>[^\n]*)$", re.MULTILINE)
_TAP_DIRECTIVE = re.compile(r"#[ \t]*(skip|todo)\b", re.IGNORECASE)


def _counts(passed: int = 0, failed: int = 0, skipped: int = 0, total: int | None = None) -> dict[str, int]:
    computed = passed + failed + skipped
    return {"passed": passed, "failed": failed, "skipped": skipped, "total": max(computed, total or 0)}


def _node_blocks(text: str) -> list[dict[str, int]]:
    blocks: list[dict[str, int]] = []
    current: dict[str, int] = {}
    for match in _NODE_LINE.finditer(text):
        key, value = match.group(1), int(match.group(2))
        if current and (key == "tests" or key in current):
            blocks.append(current)
            current = {}
        current[key] = value
    if current:
        blocks.append(current)
    out = []
    for block in blocks:
        if not {"tests", "pass", "fail"} & set(block):
            continue
        out.append(
            _counts(
                passed=block.get("pass", 0),
                failed=block.get("fail", 0) + block.get("cancelled", 0),
                skipped=block.get("skipped", 0) + block.get("todo", 0),
                total=block.get("tests"),
            )
        )
    return out


def _pytest_blocks(text: str) -> list[dict[str, int]]:
    out = []
    for match in _PYTEST_LINE.finditer(text):
        body = match.group("body")
        if body == "no tests ran":
            out.append(_counts())
            continue
        items = _PYTEST_ITEM.findall(body)
        if not items:
            continue
        found: dict[str, int] = {}
        for number, word in items:
            key = "errors" if word.startswith("error") else word
            found[key] = found.get(key, 0) + int(number)
        out.append(
            _counts(
                passed=found.get("passed", 0) + found.get("xpassed", 0),
                failed=found.get("failed", 0) + found.get("errors", 0),
                skipped=found.get("skipped", 0) + found.get("xfailed", 0),
            )
        )
    return out


def _jest_blocks(text: str) -> list[dict[str, int]]:
    out = []
    for match in _JEST_LINE.finditer(text):
        found = {word: int(number) for number, word in _JEST_ITEM.findall(match.group("body"))}
        out.append(
            _counts(
                passed=found.get("passed", 0),
                failed=found.get("failed", 0),
                skipped=found.get("skipped", 0) + found.get("todo", 0) + found.get("pending", 0),
                total=int(match.group("total")),
            )
        )
    return out


def _vitest_blocks(text: str) -> list[dict[str, int]]:
    out = []
    for match in _VITEST_LINE.finditer(text):
        found = {word: int(number) for number, word in _VITEST_ITEM.findall(match.group("body"))}
        if not found:
            continue
        out.append(
            _counts(
                passed=found.get("passed", 0),
                failed=found.get("failed", 0),
                skipped=found.get("skipped", 0) + found.get("todo", 0),
                total=int(match.group("total")),
            )
        )
    return out


def _mocha_blocks(text: str) -> list[dict[str, int]]:
    blocks: list[dict[str, int]] = []
    current: dict[str, int] | None = None
    for match in _MOCHA_LINE.finditer(text):
        number, word = int(match.group(1)), match.group(2)
        if word == "passing" or current is None or word in current:
            current = {}
            blocks.append(current)
        current[word] = number
    return [
        _counts(passed=b.get("passing", 0), failed=b.get("failing", 0), skipped=b.get("pending", 0))
        for b in blocks
        if "passing" in b
    ]


def _unittest_blocks(text: str) -> list[dict[str, int]]:
    out = []
    for ran in _UNITTEST_RAN.finditer(text):
        result = _UNITTEST_RESULT.search(text, ran.end())
        if result is None or text.count("\n", ran.end(), result.start()) > 3:
            continue
        details: dict[str, int] = {}
        for part in (result.group(2) or "").split(","):
            name, _, value = part.partition("=")
            if value.strip().isdigit():
                details[name.strip()] = int(value)
        total = int(ran.group(1))
        failed = details.get("failures", 0) + details.get("errors", 0) + details.get("unexpected successes", 0)
        skipped = details.get("skipped", 0) + details.get("expected failures", 0)
        out.append(_counts(passed=max(0, total - failed - skipped), failed=failed, skipped=skipped, total=total))
    return out


def _cargo_blocks(text: str) -> list[dict[str, int]]:
    return [
        _counts(passed=int(p), failed=int(f), skipped=int(s)) for p, f, s in _CARGO_LINE.findall(text)
    ]


def _bun_blocks(text: str) -> list[dict[str, int]]:
    out = []
    start = 0
    for ran in _BUN_RAN.finditer(text):
        found: dict[str, int] = {}
        for match in _BUN_LINE.finditer(text, start, ran.start()):
            found[match.group(2)] = int(match.group(1))
        start = ran.end()
        if found:
            out.append(
                _counts(
                    passed=found.get("pass", 0),
                    failed=found.get("fail", 0),
                    skipped=found.get("skip", 0) + found.get("todo", 0),
                    total=int(ran.group(1)),
                )
            )
    return out


def _deno_blocks(text: str) -> list[dict[str, int]]:
    out = []
    for match in _DENO_LINE.finditer(text):
        found = {word: int(number) for number, word in _DENO_ITEM.findall(match.group("body"))}
        out.append(_counts(passed=found.get("passed", 0), failed=found.get("failed", 0), skipped=found.get("ignored", 0)))
    return out


def _go_blocks(text: str) -> list[dict[str, int]]:
    verdicts = _GO_LINE.findall(text)
    if not verdicts or not _GO_RUN.search(text):
        return []
    return [_counts(passed=verdicts.count("PASS"), failed=verdicts.count("FAIL"), skipped=verdicts.count("SKIP"))]


def _tap_blocks(text: str) -> list[dict[str, int]]:
    passed = failed = skipped = 0
    seen = False
    for match in _TAP_LINE.finditer(text):
        seen = True
        if _TAP_DIRECTIVE.search(match.group("rest")):
            skipped += 1
        elif match.group(1):
            failed += 1
        else:
            passed += 1
    return [_counts(passed, failed, skipped)] if seen else []


_SUMMARY_PARSERS = (
    _node_blocks,
    _pytest_blocks,
    _jest_blocks,
    _vitest_blocks,
    _mocha_blocks,
    _unittest_blocks,
    _cargo_blocks,
    _bun_blocks,
    _deno_blocks,
    _go_blocks,
)


def parse_test_counts(output: str) -> dict[str, int] | None:
    """Pass/fail/skip counts from a test run's output; ``None`` when no known summary is found.

    Understands ``node --test`` (TAP and spec reporters, through ``npm test`` too), tape, pytest, jest, vitest,
    mocha, unittest, cargo, bun, deno and ``go test -v``, and falls back to counting bare TAP ``ok`` lines.
    Summaries are anchored to each runner's own format, so a log line such as ``2 failed attempts`` is never read
    as a result, and the summaries of several runs in one output (``npm run a && npm run b``) are added up.
    ``skipped`` also holds todo, pending and expected-failure tests; ``failed`` also holds errors and cancellations.
    """
    text = _ANSI_RE.sub("", str(output or "")).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return None
    blocks = [block for parser in _SUMMARY_PARSERS for block in parser(text)]
    if not blocks:
        blocks = _tap_blocks(text)
    if not blocks:
        return None
    return {key: sum(block[key] for block in blocks) for key in ("passed", "failed", "skipped", "total")}


def _count_values(counts: Any) -> tuple[int, int, int] | None:
    if not isinstance(counts, dict):
        return None
    values = (counts.get("passed"), counts.get("failed"), counts.get("skipped"))
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in values):
        return None
    return values  # type: ignore[return-value]


def format_test_counts(counts: dict[str, Any] | None) -> str:
    """Format parsed test counts for cards, tables, and summaries ("" when they are missing or malformed)."""
    values = _count_values(counts)
    if values is None:
        return ""
    passed, failed, skipped = values
    if passed == failed == skipped == 0:
        return "no tests ran"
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
