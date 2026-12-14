"""Report visuals: test-count parsing, the inline SVG timeline swimlane, and the colored merge graph (#6).

Everything here renders self-contained markup (no external assets, no scripts). Free text is redacted with
``public_text`` and HTML-escaped before it reaches the page. Colors are emitted both as SVG presentation attributes
(so the SVG still reads without the stylesheet) and as classes that ``report_styles`` restyles for dark mode.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from .archil_client import redact_secrets

# --------------------------------------------------------------------------- shared text helpers

_URL_USERINFO = re.compile(r"(https?://)[^/@\s]+@")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_UNSAFE_CATEGORIES = {"Cc", "Cf", "Cs"}  # control, invisible formatting (bidi/zero-width), surrogate


def redact_url_userinfo(text: str) -> str:
    """Remove credentials embedded in HTTP(S) URLs while keeping the scheme and host visible."""
    return _URL_USERINFO.sub(r"\1[REDACTED]@", text)


def public_text(text: str) -> str:
    """Text safe to publish: control/format characters are removed and token shapes redacted.

    Newline and tab stay because several report sections render multi-line text; every other C0/C1 control,
    ANSI escape sequence, Unicode format character (zero-width and bidi controls) and surrogate is removed.
    Ordinary Unicode text and emoji stay intact.
    """
    without_ansi = _ANSI_RE.sub("", str(text))
    cleaned = "".join(
        char for char in without_ansi if char in "\n\t" or unicodedata.category(char) not in _UNSAFE_CATEGORIES
    )
    return redact_secrets(redact_url_userinfo(cleaned))


def safe_int(value: Any, default: int = 0) -> int:
    """Best-effort finite integer conversion from untrusted JSON values."""
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def safe_float(value: Any) -> float | None:
    """Finite float conversion from untrusted JSON values, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _esc(value: Any) -> str:
    return html.escape(public_text(str(value)), quote=True)


# --------------------------------------------------------------------------- agent order and colors

_NUMBER_RUN = re.compile(r"([0-9]+)")
SANTA_HUE = 2
_BASE_HUES = (205, 145, 38, 285, 175, 325, 100, 15)


def _natural(name: str) -> tuple[Any, ...]:
    return tuple(
        int(part) if (part.isascii() and part.isdigit()) else part.lower() for part in _NUMBER_RUN.split(name)
    )


def agent_sort_key(name: str) -> tuple[Any, ...]:
    """Santa first, then elves in numeric order (``elf-2`` before ``elf-10``), then everyone else (QA, ...)."""
    name = str(name)
    group = 0 if name == "santa" else 1 if name.startswith("elf-") else 2
    return (group, _natural(name))


def sort_agents(agents: Any) -> list[str]:
    return sorted({str(agent) for agent in agents}, key=agent_sort_key)


def _extended_hues(count: int) -> list[int]:
    """The curated palette, then golden-angle hues kept as far as possible from every hue already in use."""
    hues = list(_BASE_HUES)
    candidate = float(_BASE_HUES[0])
    min_gap, attempts = 12, 0
    while len(hues) < count:
        candidate = (candidate + 137.508) % 360
        hue = int(round(candidate)) % 360
        attempts += 1
        if attempts > 360:  # the circle is full at this spacing: accept closer hues
            min_gap, attempts = min_gap // 2, 0
        if all(min(abs(hue - used), 360 - abs(hue - used)) >= min_gap for used in [*hues, SANTA_HUE]):
            hues.append(hue)
    return hues


_HUES = _extended_hues(24)


def agent_hue(agent: str, agents: list[str]) -> int:
    """A stable badge hue per agent: Santa is red, every other agent gets a distinct hue in display order."""
    if agent == "santa":
        return SANTA_HUE
    others = sort_agents(a for a in agents if a != "santa")
    if agent not in others:
        return 220
    index = others.index(agent)
    hues = _HUES if index < len(_HUES) else _extended_hues(index + 1)
    return hues[index]


# --------------------------------------------------------------------------- test counts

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
            cleaned = value.strip()
            if cleaned.isascii() and cleaned.isdigit():
                details[name.strip()] = int(cleaned)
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


def count_bar_html(counts: dict[str, Any] | None) -> str:
    """A small stacked bar (passed / failed / skipped) for the Tests card; "" when there is nothing to draw."""
    values = _count_values(counts)
    if values is None or sum(values) == 0:
        return ""
    total = sum(values)
    kinds = [(kind, n) for kind, n in zip(("passed", "failed", "skipped"), values) if n]
    widths = [max(4.0, 100.0 * n / total) for _, n in kinds]  # one failure among hundreds stays visible
    scale = 100.0 / sum(widths)
    segments = "".join(
        f'<span class="tb-{kind}" style="width:{width * scale:.2f}%"></span>' for (kind, _), width in zip(kinds, widths)
    )
    label = ", ".join(f"{n} {kind}" for kind, n in zip(("passed", "failed", "skipped"), values))
    return f'<span class="testbar" role="img" aria-label="Tests: {label}">{segments}</span>'


# --------------------------------------------------------------------------- time origin and phases

_PHASES = ("init_s", "plan_s", "spawn_s", "work_s", "integrate_s", "showtime_s")
_ORIGIN_SLACK_MS = 5_000


def _created_ms(data: Any) -> int | None:
    meta = getattr(data, "meta", None)
    raw = getattr(meta, "created_at", None) if meta is not None else None
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return int(parsed.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        return None


def _event_spans(data: Any) -> list[tuple[str, int, int, Any]]:
    """``(agent, start_ms, end_ms, event)`` per timed tool call. The bridge stamps ``ts_ms`` when a call ends."""
    spans = []
    for agent, events in (getattr(data, "tool_logs", None) or {}).items():
        for ev in events or []:
            end = int(getattr(ev, "ts_ms", 0) or 0)
            if end <= 0:
                continue
            duration = max(0, int(getattr(ev, "duration_ms", 0) or 0))
            spans.append((str(agent), end - duration, end, ev))
    return spans


def report_origin_ms(data: Any) -> int | None:
    """Time zero of the report: the job's creation time, or the first recorded activity when that is unknown.

    ``created_at`` is trusted only when it does not come after the first activity (it has whole-second precision,
    so a few seconds of slack are allowed); otherwise clocks disagree and the first activity is used.
    """
    starts = [start for _, start, _, _ in _event_spans(data)]
    starts += [int(m.ts_ms) for m in (getattr(data, "chat", None) or []) if int(getattr(m, "ts_ms", 0) or 0) > 0]
    first = min(starts) if starts else None
    created = _created_ms(data)
    if created is not None and (first is None or created <= first + _ORIGIN_SLACK_MS):
        return min(created, first) if first is not None else created
    return first


def format_offset(seconds: float) -> str:
    """``42s``, ``3m 05s`` or ``1h 02m``: a compact duration for axis ticks and tooltips."""
    whole = max(0, int(round(seconds)))
    if whole < 60:
        return f"{whole}s"
    minutes, secs = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s" if secs else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def clock_offset(ts_ms: int, origin_ms: int | None) -> str:
    """``+3:05`` (or ``+1:02:03``) since the job started; the same in every time zone."""
    seconds = max(0, (ts_ms - origin_ms) // 1000) if origin_ms is not None else 0
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"+{hours}:{minutes:02d}:{secs:02d}" if hours else f"+{minutes}:{secs:02d}"


def safe_time_hms(ts_ms: int, tz: Any = None) -> str:
    """Format ``ts_ms`` as ``HH:MM:SS``, falling back to the epoch when ``ts_ms`` is out of range."""
    try:
        moment = datetime.fromtimestamp(ts_ms / 1000, tz=tz)
    except (OverflowError, OSError, ValueError):
        moment = datetime.fromtimestamp(0, tz=tz)
    return moment.strftime("%H:%M:%S")


def utc_iso(ts_ms: int) -> str:
    """``2026-12-10T09:01:35Z``; a timestamp no clock can produce falls back to the epoch instead of raising."""
    try:
        moment = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        moment = datetime.fromtimestamp(0, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _phase_spans(data: Any, origin_ms: int) -> list[tuple[str, int, int]]:
    """Run phases from ``step_timings`` laid end to end from ``created_at`` (they are measured back to back)."""
    created = _created_ms(data)
    timings = (getattr(data, "summary", None) or {}).get("step_timings") or {}
    if created is None or created != origin_ms or not isinstance(timings, dict):
        return []
    spans = []
    cursor = created
    for key in _PHASES:
        value = safe_float(timings.get(key))
        if value is None or value < 0:
            continue
        end = cursor + int(value * 1000)
        if end > cursor:
            spans.append((key[:-2], cursor, end))
        cursor = end
    return spans


# --------------------------------------------------------------------------- swimlane

_TOOL_GROUPS = {
    "bash": "bash",
    "write_file": "write",
    "edit_file": "write",
    "read_file": "read",
    "list_files": "read",
    "grep": "read",
    "chat_say": "chat",
    "chat_read": "chat",
    "board_update": "board",
}
_GROUP_STYLE = {  # class suffix: (fallback fill, legend label)
    "bash": ("#b45309", "bash"),
    "write": ("#15803d", "write/edit"),
    "read": ("#2563eb", "read/search"),
    "chat": ("#c026d3", "chat"),
    "board": ("#7c3aed", "board"),
    "other": ("#6b7280", "other"),
}
_FAIL_COLOR = "#dc2626"
_NICE_STEPS = (1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1200, 1800, 3600, 7200)
_SVG_W = 860
_LABEL_W = 136
_RIGHT_PAD = 16
_ROW_H = 26


def _tick_step(span_s: float) -> int:
    for step in _NICE_STEPS:
        if span_s / step <= 8:
            return step
    return int(span_s / 8) + 1


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "…"


def _arg_preview(ev: Any) -> str:
    args = getattr(ev, "args", None) or {}
    for key in ("command", "path", "pattern", "message", "status"):
        if key in args:
            return " ".join(str(args[key]).split())
    return ""


def failed_call_legend(failed_tools: dict[str, int]) -> str:
    """The legend for the red marks, naming the tool when one tool made every failed call.

    Real Run #10 shows marks on all six elves: 15 ``chat_say`` calls refused by one bridge bug. "failed call (15, all
    chat_say)" reads as one cause; "failed call" alone reads as six elves in trouble.
    """
    total = sum(failed_tools.values())
    if len(failed_tools) != 1:
        return f"failed call ({total})"
    tool = _clip(next(iter(failed_tools)), 24)
    return f"failed call ({total}, all {tool})" if total > 1 else f"failed call ({tool})"


def render_timeline_svg(data: Any, agents: list[str], brains: dict[str, str] | None = None) -> str:
    """Render a self-contained inline SVG swimlane: one lane per agent, one bar per tool call, run phases on top."""
    brains = brains or {}
    spans = _event_spans(data)
    if not spans:
        return ""
    lanes = sort_agents(agent for agent, _, _, _ in spans)
    palette_agents = sort_agents([*agents, *lanes])
    origin = report_origin_ms(data)
    if origin is None:  # pragma: no cover - spans exist, so an origin exists
        return ""
    phases = _phase_spans(data, origin)
    end_ms = max([end for _, _, end, _ in spans] + [end for _, _, end in phases])
    span_ms = max(1_000, end_ms - origin)
    plot_w = _SVG_W - _LABEL_W - _RIGHT_PAD
    axis_h = 20
    phase_h = 20 if phases else 0
    top = axis_h + phase_h + 4
    lanes_h = len(lanes) * _ROW_H
    legend_y = top + lanes_h + 14
    svg_h = legend_y + 18

    def x_of(ms: float) -> float:
        return _LABEL_W + (min(max(ms, origin), origin + span_ms) - origin) / span_ms * plot_w

    by_lane: dict[str, list[tuple[int, int, Any]]] = {lane: [] for lane in lanes}
    for agent, start, end, ev in spans:
        by_lane[agent].append((start, end, ev))

    summaries = []
    for lane in lanes:
        events = by_lane[lane]
        failed = sum(1 for _, _, ev in events if not bool(getattr(ev, "ok", True)))
        text = f"{lane}{f' [{brains[lane]}]' if brains.get(lane) else ''}: {len(events)} tool call{'s' if len(events) != 1 else ''}"
        summaries.append(text + (f", {failed} failed" if failed else ""))
    desc = (
        f"Tool calls over {format_offset(span_ms / 1000)} for {len(lanes)} agent{'s' if len(lanes) != 1 else ''}"
        + (" across the phases " + ", ".join(name for name, _, _ in phases) if phases else "")
        + ". "
        + "; ".join(summaries)
        + "."
    )
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_SVG_W} {svg_h}" class="swimlane-svg" '
        f'role="img" aria-labelledby="tl-title tl-desc" font-size="11">'
        '<title id="tl-title">Per-agent tool timeline</title>'
        f'<desc id="tl-desc">{_esc(desc)}</desc>'
    ]

    # Phase bands behind everything, with labels where they fit.
    for index, (name, start, end) in enumerate(phases):
        x1, x2 = x_of(start), x_of(end)
        width = max(0.0, x2 - x1)
        parts.append(
            f'<rect class="tl-phase tl-phase-{index % 2}" x="{x1:.1f}" y="{axis_h}" width="{width:.1f}" '
            f'height="{phase_h + 4 + lanes_h}" fill="currentColor" fill-opacity="{0.035 if index % 2 else 0.07}">'
            f"<title>{_esc(name)}: {_esc(format_offset((end - start) / 1000))}</title></rect>"
        )
        if width >= len(name) * 6.6 + 8:
            parts.append(
                f'<text class="tl-phase-label" x="{x1 + width / 2:.1f}" y="{axis_h + 14}" text-anchor="middle" '
                f'fill="currentColor" fill-opacity="0.75" font-weight="600">{_esc(name)}</text>'
            )

    # Time axis: "nice" ticks (every 30 s, 1 min, 5 min, ...).
    step = _tick_step(span_ms / 1000)
    tick = 0
    while tick * 1000 <= span_ms:
        x = x_of(origin + tick * 1000)
        anchor = "start" if tick == 0 else "end" if x > _LABEL_W + plot_w - 20 else "middle"
        parts.append(
            f'<line class="tl-grid" x1="{x:.1f}" y1="{axis_h - 4}" x2="{x:.1f}" y2="{top + lanes_h}" '
            'stroke="currentColor" stroke-opacity="0.16" stroke-dasharray="2 3"/>'
            f'<text class="tl-axis" x="{x:.1f}" y="13" text-anchor="{anchor}" fill="currentColor" fill-opacity="0.72">'
            f"{_esc(format_offset(tick))}</text>"
        )
        tick += step

    # Lanes.
    seen_groups: list[str] = []
    failed_tools: dict[str, int] = {}
    for row, lane in enumerate(lanes):
        y = top + row * _ROW_H
        if row % 2:
            parts.append(
                f'<rect class="tl-row-alt" x="0" y="{y}" width="{_SVG_W}" height="{_ROW_H}" '
                'fill="currentColor" fill-opacity="0.035"/>'
            )
        brain = brains.get(lane, "")
        label = _clip(lane, 9 if brain else 17)
        hue = agent_hue(lane, palette_agents)
        parts.append(
            f'<text class="tl-label" style="--h:{hue}" x="8" y="{y + 17}" font-size="12" font-weight="700" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace" fill="currentColor">'
            f"<title>{_esc(summaries[row])}</title>{_esc(label)}</text>"
        )
        if brain:
            parts.append(
                f'<text class="tl-brain" x="{_LABEL_W - 8}" y="{y + 17}" text-anchor="end" font-size="10" '
                f'fill="currentColor" fill-opacity="0.66">{_esc(_clip(brain, 9))}</text>'
            )
        for start, end, ev in sorted(by_lane[lane], key=lambda item: item[0]):
            tool = str(getattr(ev, "tool", "") or "tool")
            group = _TOOL_GROUPS.get(tool, "other")
            if group not in seen_groups:
                seen_groups.append(group)
            ok = bool(getattr(ev, "ok", True))
            if not ok:
                failed_tools[tool] = failed_tools.get(tool, 0) + 1
            x1 = x_of(start)
            width = max(3.0, x_of(end) - x1)
            if x1 + width > _LABEL_W + plot_w:
                x1 = _LABEL_W + plot_w - width
            duration = end - start
            preview = _clip(_arg_preview(ev), 90)
            tip = (
                f"{lane} · {tool} · {duration} ms · {'ok' if ok else 'FAILED'} · "
                f"at {format_offset((end - origin) / 1000)}" + (f" · {preview}" if preview else "")
            )
            fail_attrs = f' stroke="{_FAIL_COLOR}" stroke-width="2"' if not ok else ""
            parts.append(
                f'<rect class="tl-bar tl-{group}{" tl-fail" if not ok else ""}" x="{x1:.1f}" y="{y + 6}" '
                f'width="{width:.1f}" height="{_ROW_H - 12}" rx="2.5" fill="{_GROUP_STYLE[group][0]}"{fail_attrs}>'
                f"<title>{_esc(tip)}</title></rect>"
            )
            if not ok:
                cx = x1 + width / 2
                parts.append(
                    f'<path class="tl-fail-mark" d="M{cx - 4:.1f},{y + 4} l4,-4 l4,4 z" fill="{_FAIL_COLOR}"/>'
                )

    # Legend: only the tool groups that occur, in a fixed order, plus "failed".
    legend = [group for group in _GROUP_STYLE if group in seen_groups]
    x = float(_LABEL_W)
    for group in legend:
        fill, label = _GROUP_STYLE[group]
        parts.append(
            f'<rect class="tl-{group}" x="{x:.1f}" y="{legend_y - 9}" width="10" height="10" rx="2" fill="{fill}"/>'
            f'<text class="tl-legend" x="{x + 14:.1f}" y="{legend_y}" fill="currentColor" fill-opacity="0.85">'
            f"{_esc(label)}</text>"
        )
        x += 14 + len(label) * 6.6 + 16
    if failed_tools:
        parts.append(
            f'<path class="tl-fail-mark" d="M{x:.1f},{legend_y} l5,-9 l5,9 z" fill="{_FAIL_COLOR}"/>'
            f'<text class="tl-legend" x="{x + 14:.1f}" y="{legend_y}" fill="currentColor" fill-opacity="0.85">'
            f"{_esc(failed_call_legend(failed_tools))}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


# --------------------------------------------------------------------------- merge graph

_GRAPH_CHARS = set("*|/\\_ .-")
_GRAPH_LINE = re.compile(r"^(?P<graph>[*|/\\_ .\-]*?)(?P<hash>(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z]))(?P<rest>.*)$")
_DECORATION = re.compile(r"^\s*\((?P<refs>[^)]*)\)")


def _graph_prefix_html(prefix: str) -> str:
    out = []
    for column, char in enumerate(prefix):
        if char == " ":
            out.append(" ")
        elif char == "*":
            out.append(f'<span class="gn gl{(column // 2) % 6}">*</span>')
        else:
            out.append(f'<span class="gl{(column // 2) % 6}">{html.escape(char)}</span>')
    return "".join(out)


def _agent_chips(escaped: str, agents: list[str]) -> str:
    names = sorted({a for a in agents if a}, key=len, reverse=True)
    if not names:
        return escaped
    pattern = re.compile(
        r"(?<![\w-])(" + "|".join(re.escape(html.escape(name, quote=True)) for name in names) + r")(?![\w-])"
    )
    lookup = {html.escape(name, quote=True): name for name in names}
    return pattern.sub(
        lambda m: f'<span class="chip" style="--h:{agent_hue(lookup[m.group(1)], agents)}">{m.group(1)}</span>',
        escaped,
    )


def merge_graph_stats(graph: str) -> tuple[int, int]:
    """``(commits, merges)`` shown in a ``git log --graph --oneline`` excerpt."""
    commits = merges = 0
    # git ends a graph line with "\n" only; it keeps \r, \x0b, \x85, \u2028 and the like inside a commit subject, so
    # splitlines() would draw a commit row out of a subject (receipts parse the graph the same way).
    for line in str(graph or "").split("\n"):
        match = _GRAPH_LINE.match(line)
        if not match or not set(match.group("graph")) <= _GRAPH_CHARS:
            continue
        commits += 1
        subject = _DECORATION.sub("", match.group("rest")).strip()
        if subject.startswith("Merge "):
            merges += 1
    return commits, merges


def render_merge_graph_html(graph: str, agents: list[str]) -> str:
    """``git log --graph --oneline --decorate`` with colored lanes, highlighted refs and agent chips.

    The text stays exactly as git printed it (one ``<pre>``, no reflow), so the ASCII lanes still line up.
    """
    lines = []
    for raw in public_text(str(graph or "")).rstrip().split("\n"):
        line = raw.replace("\u2028", " ").replace("\u2029", " ").rstrip()  # no line break inside one row of the <pre>
        match = _GRAPH_LINE.match(line)
        if match and set(match.group("graph")) <= _GRAPH_CHARS:
            rest = match.group("rest")
            refs_html = ""
            decoration = _DECORATION.match(rest)
            if decoration:
                refs = []
                for ref in (r.strip() for r in decoration.group("refs").split(",")):
                    if not ref:
                        continue
                    kind = " head" if ref.startswith("HEAD") else " tag" if ref.startswith("tag:") else ""
                    refs.append(f'<span class="gref{kind}">{html.escape(ref)}</span>')
                refs_html = " (" + ", ".join(refs) + ")"
                rest = rest[decoration.end():]
            subject = _agent_chips(html.escape(rest, quote=True), agents)
            lines.append(
                _graph_prefix_html(match.group("graph"))
                + f'<span class="gh">{html.escape(match.group("hash"))}</span>'
                + refs_html
                + subject
            )
        elif line and set(line) <= _GRAPH_CHARS:
            lines.append(_graph_prefix_html(line))
        else:
            lines.append(html.escape(line, quote=True))
    return '<pre class="merge-graph">' + "\n".join(lines) + "</pre>"
