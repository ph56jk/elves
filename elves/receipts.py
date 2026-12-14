"""Verify agent chat and board claims (``Receipts``) against stored disk and git bundle truth.

Every claim gets one of four verdicts:

* ``verified``: hard evidence, the exact claim matches recorded truth (a commit in the git bundle, a branch ref,
  a file in the bundle tree, the QA round with that check count, the stored app URL, Santa's own integration run).
* ``consistent``: only indirect evidence, which agrees with the claim but does not prove it (for example an elf's
  own-branch test count next to the final integration suite, or a file matched by its basename only).
* ``contradicted``: recorded truth disagrees with the claim.
* ``unverifiable``: nothing recorded to check the claim against.
"""

from __future__ import annotations

import bisect
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from rich.table import Table
from rich.text import Text

from .models import BoardEntry
from .pull import _download_bundle, _Git, _git_executable
from .report_visuals import public_text
from .review import is_reviewer_identity
from .term import safe_text, terminal_safe

if TYPE_CHECKING:
    from .report import ReportData

Verdict = Literal["verified", "consistent", "contradicted", "unverifiable"]
ClaimKind = Literal["commit", "branch", "tests", "file", "done", "qa", "app_url"]
Provenance = Literal["agent", "orchestrator"]

VERDICTS: tuple[Verdict, ...] = ("verified", "consistent", "contradicted", "unverifiable")
PROVENANCES: tuple[Provenance, ...] = ("agent", "orchestrator")
# One badge per chat message: a contradiction wins, then a claim that is only consistent (so a message is shown
# as verified only when every checkable claim in it is), then verified; unverifiable claims never decide the badge.
_VERDICT_PRIORITY: dict[Verdict, int] = {"contradicted": 3, "consistent": 2, "verified": 1, "unverifiable": 0}


def overall_verdict(verdicts: Iterable[Verdict]) -> Verdict | None:
    """The single verdict that sums up several claims (see ``_VERDICT_PRIORITY``); None for no claims."""
    return max(verdicts, key=lambda v: _VERDICT_PRIORITY[v], default=None)


# A test or spec word outside quoted text (node tests/run.js, ./scripts/test.sh, npm --prefix app test): too loose to
# count as a test run, but enough that the log is no evidence that the agent never ran its tests. Quoted text (a
# commit message) does not count; pytest, vitest or a package install are no test words.
_TEST_WORD_RE = re.compile(r"(?<![a-z])(?:tests?|specs?)(?![a-z])", re.IGNORECASE)
_QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")


def _mentions_tests(command: str) -> bool:
    return bool(_TEST_WORD_RE.search(_QUOTED_RE.sub(" ", command)))


def _cut_short_in_log(command: str) -> bool:
    """True for a bash command the bridge's tool log may have cut short: its first 500 characters plus ``...``.

    Logs written before BridgeCore._audit redacted first were cut first and redacted afterwards: a cut command that
    held a secret is shorter than 500 characters, and the bearer pattern (it allows '.') could swallow the "..."
    marker, leaving a command that ends in [REDACTED]. Either way the log cannot show that it was complete.
    """
    if command.endswith("[REDACTED]"):
        return True
    return command.endswith("...") and (len(command) >= 500 or "[REDACTED]" in command)


# The bridge logs at most about 500 characters of a command; a longer one was written into the log by hand (any
# sandbox of the job can write logs/), so only its head is scanned.
_MAX_SCANNED_COMMAND = 4096

# A test run is a test runner in command position: at the start, or after a shell separator (&&, ||, ;, |, &, a
# subshell's "(", a group's "{", a newline, or a quote as in bash -lc "npm test"), optionally after shell keywords
# and prefixes (if, then, do, !, time, env, sudo -E, nohup), env assignments (CI=1, PYTHONPATH=$(pwd), PORT=${PORT:-3},
# N=$((1+2)) without blanks inside; after FOO="a b" the closing quote starts a match) and a launcher (npx -y,
# bunx, yarn, pnpm, pnpm exec, uv run, poetry run, timeout N). A runner may be path-qualified (./node_modules/.bin/jest,
# .venv/bin/pytest, python3.12 -m pytest). A runner named anywhere else is no run: npm i -D jest, grep -r jest src,
# git commit -m "add jest tests", cat jest.config.js. Whitespace inside a command is [ \t] (a newline separates
# commands), no unbounded part runs over a separator, and possessive quantifiers never give characters back, so
# no two match attempts re-scan the same text: the scan stays linear on hostile log lines.
_TEST_CMD_RE = re.compile(
    r"(?:^|[\n;&|\"'{]|(?<!\w)\()[ \t]*+"
    r"(?:(?:time|env|sudo(?:[ \t]+-[^\s;&|()\"'{]++)*+|nohup|exec|command|then|do|else|if|while|until|!)[ \t]+"
    r"|[A-Za-z_]\w*+=(?:[^\s;&|()\"'{$]++|\$\(\(?[^\s;&|()\"'{]*+\)?\)|\$\{[^\s;&|()\"'{}]*+\}|\$)*+[ \t]+)*"
    r"(?:(?:(?:npx|bunx)(?:[ \t]+-{1,2}[\w-]++)*+|yarn|pnpm(?:[ \t]+exec)?|uv[ \t]+run|poetry[ \t]+run"
    r"|timeout[ \t]+[^\s;&|()\"'{]++)[ \t]+)*"
    r"(?:npm[ \t]+(?:t|test|run[ \t]+test(?::[\w.:-]+)?)|(?:pnpm|yarn|bun)[ \t]+(?:run[ \t]+)?test(?::[\w.:-]+)?"
    r"|node[ \t]+--test[^\s;&|()]*+|(?:[\w.~/-]*/)?python3?(?:\.\d+)?[ \t]+-m[ \t]+(?:pytest|unittest)"
    r"|(?:[\w.~/-]*/)?(?:pytest|jest|vitest|mocha)|playwright[ \t]+test|cargo[ \t]+test|go[ \t]+test"
    r"|deno[ \t]+test|make[ \t]+test|tox)(?![^\s;&|)\"'<>])",
    re.IGNORECASE,
)

# SHA candidates: require explicit git/claim context, ignore pure digits and <8-char pure alpha words.
_SHA_PATTERNS = (
    re.compile(r"\bpushed\s+[a-z0-9_-]+@`?([0-9a-f]{7,40})`?\b"),
    re.compile(r"\b(?:at|commit|pushed|merged|confirmed)\s+`?([0-9a-f]{7,40})`?\b"),
    re.compile(r"\bREADY\s+[a-z0-9_-]+\s+`?([0-9a-f]{7,40})`?\b"),
    re.compile(r"\(\s*`?([0-9a-f]{7,40})`?\s*\)"),
)
_LEADING_SHA_RE = re.compile(r"^([0-9a-f]{7,40})\b")
# The graph prefix of a `git log --graph` line ("* ", "| * ", "*-.   " for an octopus merge); one character class
# with no overlapping quantifier, so a long indent is matched in linear time.
_GRAPH_SHA_RE = re.compile(r"^[\s*|/\\.-]+([0-9a-f]{7,40})\b")
_BRANCH_RE = re.compile(r"(?:origin/|@)?(elf-\d+[/-][a-z0-9][a-z0-9._/-]*)")
_BARE_BRANCH_PATTERNS = (
    re.compile(r"\borigin/(elf-\d+)\b(?![/-])", re.IGNORECASE),
    re.compile(r"\bbranch\s+(?:origin/)?`?(elf-\d+)`?\b(?![/-])", re.IGNORECASE),
    re.compile(r"`(elf-\d+)`(?![/-])"),
    re.compile(r"\bpushed\s+(?:origin/)?(elf-\d+)@[0-9a-f]{7,40}\b"),
)
_BRANCH_CONTEXT_RE = re.compile(
    r"\b(?:pushed|merge[sd]?|branch|ready|done|on|at|to|from)\b", re.IGNORECASE
)
_NEGATIVE_AFTER_RE = re.compile(
    r"^\s*(?:not\s+found|not\s+on\s+my\s+branch|does\s+not\s+exist|missing|absent|not\s+run)\b",
    re.IGNORECASE,
)

_TEST_PATTERNS = (
    re.compile(
        r"\b(?P<total>\d+)\s+tests?,\s*(?P<passed>\d+)\s+pass(?:ed|ing)?,\s*(?P<failed>\d+|zero)\s+fail(?:ed|ing|ures?)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bpass(?:ed|ing)?\s+(?P<passed>\d+)(?:\s+tests?)?,\s*(?:ℹ\s*)?fail(?:ed|ing|ures?)?\s+(?P<failed>\d+|zero)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?P<passed>\d+)\s+pass(?:ed|ing)?,\s*(?P<failed>\d+|zero)\s+fail(?:ed|ing|ures?)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bpassed\s+(?:all\s+)?(?P<passed>\d+)\s+tests?(?:\s+with\s+(?P<failed>\d+|zero)\s+failures?)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\ball\s+(?P<passed>\d+)\s+tests?(?:\s+on\s+[^.]{1,35})?\s+passed\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\btests?\s+pass(?:ed)?\s+(?P<passed>\d+)\s*/\s*(?P<total>\d+)\b",
        re.IGNORECASE,
    ),
)
_TEST_BOOL_RE = re.compile(
    r"\b(?:Tests\s+PASSED|(?:npm\s+test|node\s+--test|pytest)\s+passed)\b",
    re.IGNORECASE,
)

_FILE_CONTEXT_RE = re.compile(
    r"\b(?:pushed|ready|has|contains|adds|added|wrote|written|created|committed|merged|owns)\b",
    re.IGNORECASE,
)
_FILE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./:-])([A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)+\.(?:js|mjs|cjs|ts|tsx|jsx|py|html|css|json|md|yml|yaml|txt)"
    r"|(?:package\.json|server\.js|index\.js|README\.md|app\.js))(?![A-Za-z0-9_/-]|\.[A-Za-z0-9_/-])"
)
# A file named after a negation is not a delivery claim ("I never pushed src/x.js, src/y.js", "it never arrived, so
# tests that need src/store.js skip"), unless a delivery word comes after the negation's own chunk ("waited for
# elf-1/store, then pushed src/api.js") or right after the file ("never mind, src/x.js is pushed"). Clauses end at a
# sentence end, a semicolon or a line break. Within one, a comma, a colon, "but", "then", "and pushed" and "I pushed"
# start a new chunk. Every rule is anchored to a word next to the file or to a negated delivery verb, because looser
# ones hid real claims (round 3 of the verifiers): "haven't", "won't" and "can't" negate only a delivery verb
# ("haven't pushed", "can't push"), never an aside ("attach_commit can't see the branch: server.js", a real Run #8
# message); a question is a clause that opens with "have you", "did elf-1" and the like and ends in "?"; "I pushed it"
# lifts a dependency only when "it" is the file. Known gaps: a negation inside a parenthesis also covers the files
# after it, a heading line ("Not yet:") does not cover the bullet lines under it, and "everything but X" is a claim.
_FILE_NEGATION_RE = re.compile(
    r"\b(?:did\s+not|didn['’]?t|never|not\s+yet|not\s+(?:pushed|merged|committed|added)|wait(?:ed|ing)\s+for"
    r"|no\s+longer"
    r"|(?:ha(?:ve|s|d)(?:\s+not|n['’]?t))(?=\s{1,8}(?:yet\s{1,8})?(?:pushed|merged|committed|added|created|written)\b)"
    r"|(?:can(?:not|['’]?t)|could(?:\s+not|n['’]?t)|won['’]?t|will(?:\s+not)?|I['’]ll|going\s+to)"
    r"(?=\s{1,8}(?:not\s{1,8})?(?:yet\s{1,8})?(?:push|merge|commit|add|create|write)\b))\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK_RE = re.compile(r"[.!?](?=\s)|[;\n]")
_CHUNK_BREAK_RE = re.compile(
    r"[,:]|\b(?:but|then)\b"
    r"|\band\b(?=\s{1,8}(?:then\s{1,8})?(?:I\s{1,8})?(?:also\s{1,8})?(?:pushed|added|wrote|created|committed|merged)\b)"
    r"|(?=\bI(?:['’]ve|\s{1,8}have)?\s{1,8}(?:just\s{1,8}|already\s{1,8}|also\s{1,8}|then\s{1,8})?"
    r"(?:pushed|added|wrote|created|committed|merged)\b)",
    re.IGNORECASE,
)
# Words that lift a negation for the files after them: the elf's delivery words ("owns" is about who owns a file).
_LIFT_RE = re.compile(r"\b(?:pushed|ready|has|contains|adds|added|wrote|written|created|committed|merged)\b", re.IGNORECASE)
_QUESTION_END_RE = re.compile(r"\?(?=[*_`'\"”’)]{0,3}(?:\s|\Z))")
_QUESTION_START_RE = re.compile(
    r"\s{0,4}(?:@[\w-]{1,40}[,:]?\s{1,4}){0,4}[*_`]{0,3}"
    r"(?:have|has|had|did|do|does|is|are|was|were|can|could|should|will|would)\s{1,4}"
    r"(?:you|elf-\d+|santa|it|they|we|he|she|anyone)\b",
    re.IGNORECASE,
)
_MARKS_BEFORE = r"(?:(?:the|a|an)\s{1,4})?[`*\"'“‘]{0,3}\Z"
# Right before a file: "nothing but X" says X is the one file delivered.
_ONLY_DELIVERED_BEFORE_RE = re.compile(
    r"\b(?:anything|nothing)\s{1,4}(?:but|except|other\s{1,4}than|besides|apart\s{1,4}from)\s{1,4}" + _MARKS_BEFORE,
    re.IGNORECASE,
)
# Right before a file: a dependency the elf waits for ("the required X" is an adjective), or a file it says it left out.
_NOT_DELIVERED_BEFORE_RE = re.compile(
    r"(?:\b(?:needs?|requires?|depends?\s{1,4}on|wait(?:s|ed|ing)?\s{1,4}(?:for|on)"
    r"|(?<!\bthe )(?<!\ban )(?<!\ba )(?:needed|required))\s{0,4}:?\s{1,4}(?:[\w-]{1,40}['’]s\s{1,4})?"
    r"|\b(?:everything|all(?:\s{1,4}\w{1,20})?)\s{1,4}except\s{1,4}"
    r"|\b(?:without|instead\s{1,4}of|in\s{1,4}place\s{1,4}of|not)\s{1,4}"
    r"|\b(?:a|an)\s{1,4}(?:stub|fake|mock|fallback)\s{1,4}(?:for|of)\s{1,4})" + _MARKS_BEFORE,
    re.IGNORECASE,
)
# Right after a file (matched at its end; every quantifier is bounded).
_MARKS_AFTER = r"[`*\"'”’]{0,3}"
# Whitespace that is not a line break (str.splitlines' boundaries), written \h in the rules below. A rule read after
# a file stops at the end of its line, so a status line under a delivery line neither hides the delivery nor lifts
# the negation of the line above.
_HSPACE = r"[^\S\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]"


def _after_file_rule(pattern: str) -> re.Pattern[str]:
    return re.compile(_MARKS_AFTER + pattern.replace(r"\h", _HSPACE), re.IGNORECASE)


_STATED_DELIVERED_AFTER_RE = _after_file_rule(
    r"\h{1,4}(?:(?:is|are|was|were|has\h{1,4}been|have\h{1,4}been)\h{1,4}"
    r"(?:now\h{1,4}|already\h{1,4}|also\h{1,4})?(?:pushed|merged|committed|added|in)|pushed|merged|committed|added)\b",
)
_FILE_NOT_DELIVERED_AFTER_RE = _after_file_rule(
    r"\h{0,4}(?:[:(—–-]\h{0,4})?(?:not\h{1,4}(?:yet\h{1,4})?(?:pushed|merged|committed|added|created|written"
    r"|ready|done)\b|(?:is|are|was|were)(?:\h{1,4}not|n['’]?t)(?:\h{1,4}yet)?(?:\h{1,4}(?:pushed|merged|committed|added"
    r"|ready|done)\b|\h{0,4}(?=[.,;:!?)]|\Z))|ha(?:s|ve)(?:\h{1,4}not|n['’]?t)\h{1,4}(?:yet\h{1,4})?(?:landed|arrived"
    r"|been\h{1,4}(?:pushed|merged|committed|added))\b|never\h{1,4}(?:landed|arrived)\b|(?:is|are)\h{1,4}(?:up\h{1,4})?next\b)",
)
_SELF_DELIVERY_AFTER_RE = _after_file_rule(
    r"\h{0,4},?\h{0,4}(?:which\h{1,4}|and\h{1,4})?I(?:['’]ve|\h{1,4}have)?\h{1,4}(?:just\h{1,4}"
    r"|already\h{1,4}|now\h{1,4})?(?:pushed|added|wrote|created|committed|merged)(?:\h{1,4}(?:it|that|them))?"
    r"(?=\h{0,4}(?:[.,;:!?)]|\Z))",
)


def _undelivered_file_positions(text: str) -> Callable[[int, int], bool]:
    """A test for the file tokens of ``text``: is the token at ``start:end`` named as not delivered?

    Break, negation and delivery-word positions are found once per message, so each token costs a few bisections and
    a few matches of bounded length, never a re-scan of the text before it.
    """
    clause_break_starts = [m.start() for m in _CLAUSE_BREAK_RE.finditer(text)]
    clause_starts = [0] + [m.end() for m in _CLAUSE_BREAK_RE.finditer(text)]
    chunk_breaks = [(m.start(), m.end()) for m in _CHUNK_BREAK_RE.finditer(text)]
    chunk_break_starts = [start for start, _ in chunk_breaks]
    negations = [m.start() for m in _FILE_NEGATION_RE.finditer(text)]
    lift_starts = [m.start() for m in _LIFT_RE.finditer(text)]
    questions = [m.start() for m in _QUESTION_END_RE.finditer(text)]
    opens = [m.start() for m in re.finditer(r"\(", text)]
    closes = [m.start() for m in re.finditer(r"\)", text)]

    def depth(pos: int) -> int:  # parentheses open at pos (relative: unbalanced text may go below zero)
        return bisect.bisect_left(opens, pos) - bisect.bisect_left(closes, pos)

    def first_from(items: list[int], pos: int) -> int | None:
        i = bisect.bisect_left(items, pos)
        return items[i] if i < len(items) else None

    def undelivered(start: int, end: int) -> bool:
        clause_start = clause_starts[bisect.bisect_right(clause_starts, start) - 1]
        window_start = max(clause_start, start - 80)
        if _ONLY_DELIVERED_BEFORE_RE.search(text, window_start, start):
            return False
        clause_end = first_from(clause_break_starts, end)
        clause_end = len(text) if clause_end is None else clause_end
        question = first_from(questions, end)
        if question is not None and question <= clause_end and _QUESTION_START_RE.match(text, clause_start):
            return True
        if _FILE_NOT_DELIVERED_AFTER_RE.match(text, end):
            return True
        before = bisect.bisect_left(chunk_break_starts, start) - 1
        chunk_start = max(clause_start, chunk_breaks[before][1]) if before >= 0 else clause_start
        last = bisect.bisect_left(negations, start) - 1
        if last >= 0 and negations[last] >= clause_start:
            if negations[last] >= chunk_start:
                return True
            # A delivery word after the negation's chunk lifts it, unless it sits in a parenthesis the file is not in
            # ("Not yet pushed: src/a.js (has a failing test), src/b.js"). At most 8 are looked at per file.
            negation_chunk_end = first_from(chunk_break_starts, negations[last] + 1)
            lifted = False
            if negation_chunk_end is not None:
                first = bisect.bisect_left(lift_starts, negation_chunk_end)
                file_depth = depth(start)
                lifted = any(pos < start and depth(pos) <= file_depth for pos in lift_starts[first : first + 8])
            if not lifted and not _STATED_DELIVERED_AFTER_RE.match(text, end):
                return True
        if _NOT_DELIVERED_BEFORE_RE.search(text, window_start, start):
            return not _SELF_DELIVERY_AFTER_RE.match(text, end)
        return False

    return undelivered
# Notices the orchestrator posts as "santa" (orchestrator.py): a retry or brain switch, a review result, an ownership
# or post-run check, a repair round, a rejected plan. They report recorded events and quote other agents' words
# (failure reasons, reviewer notes), so they are not Santa's claims. "Merged ...", "Tests PASSED" and "The app is
# live at ..." are Santa's integration claims and stay checked.
_SANTA_NOTICE_RE = re.compile(
    r"@\S+ failed \S+ on \S+: .*\. Retrying it with \S+\.\Z"
    r"|@\S+ switched from \S+ to \S+ for \S+ \(attempt \d+\): "
    r"|@\S+ review \(\S+\) requested changes on \S+: "
    r"|Review skipped for \S+ \(\S+\): "
    r"|Review \(\S+\) approved \S+\.\Z"
    r"|Ownership check: @\S+ \(\S+\) touched outside owns: "
    r"|WARNING: Post-run check failed for \S+ \(\S+\): empty working directory contains "
    r"|Repair round \d+: (?:merging \S+ into \S+ produced conflicts|(?:install|tests) failed after merging all branches)\Z"
    r"|Plan attempt \d+ rejected \(\d+s\): .*\. Replanning\.\.\.\Z",
    re.DOTALL,
)
_QA_CLAIM_RE = re.compile(r"\bQA\s+round\s+(\d+)\s+passed\s*\((\d+)\s+checks?\)", re.IGNORECASE)
_APP_URL_CLAIM_RE = re.compile(r"\bapp\s+is\s+live\s+at\s+(https?://\S+)", re.IGNORECASE)

# Lines written by the orchestrator itself, although they carry the agent whose role they report. They are facts of
# the run rather than claims the named brain chose to make, so receipts count their provenance separately. The shapes
# are the exact strings orchestrator.py/qa.py write; looser matching would mislabel a brain's own lookalike words.
_ORCHESTRATOR_MERGE_CHAT_RE = re.compile(
    r"Merged @[a-z0-9][a-z0-9._/-]*(?:, @[a-z0-9][a-z0-9._/-]*)*"
    r"(?: \(conflicts in [a-z0-9][a-z0-9._/-]*(?:, [a-z0-9][a-z0-9._/-]*)*, repaired\))?"
    r"\. Tests (?:PASSED|FAILED)\."
)
_ORCHESTRATOR_APP_LIVE_CHAT_RE = re.compile(r"The app is live at https?://\S+")
_ORCHESTRATOR_QA_CHAT_RE = re.compile(r"QA round \d+ (?:passed|failed) \(\d+ checks\):")
_ORCHESTRATOR_TASK_DONE_BOARD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)* committed and pushed")
_ORCHESTRATOR_APP_LIVE_BOARD_RE = re.compile(r"app live at https?://\S+")
_ELF_SLOT_RE = re.compile(r"elf-\d+")


def _chat_provenance(agent: str, text: str) -> Provenance:
    """Who wrote a chat line that receipts can extract claims from: the named brain or the orchestrator."""
    stripped = text.strip()
    if agent == "santa" and (
        _ORCHESTRATOR_MERGE_CHAT_RE.fullmatch(stripped) or _ORCHESTRATOR_APP_LIVE_CHAT_RE.fullmatch(stripped)
    ):
        return "orchestrator"
    if agent == "qa-elf" and _ORCHESTRATOR_QA_CHAT_RE.match(stripped):
        return "orchestrator"
    return "agent"


def _board_provenance(entry: BoardEntry) -> Provenance:
    """Who wrote a done board row; the orchestrator overwrites finished elf rows and posts Santa's app-live row."""
    summary = str(entry.summary or "").strip()
    agent = str(entry.agent or "").strip()
    if _ELF_SLOT_RE.fullmatch(agent) and _ORCHESTRATOR_TASK_DONE_BOARD_RE.fullmatch(summary):
        return "orchestrator"
    if agent == "santa" and _ORCHESTRATOR_APP_LIVE_BOARD_RE.fullmatch(summary):
        return "orchestrator"
    return "agent"


def _clean_text(value: Any, limit: int = 180) -> str:
    collapsed = " ".join(public_text(terminal_safe(str(value or ""))).split())
    if len(collapsed) > limit:
        return collapsed[: limit - 3].rstrip() + "..."
    return collapsed


def _is_plausible_sha(token: str) -> bool:
    if token.isdigit():
        return False
    if token.isalpha() and len(token) < 8:
        return False
    return True


def _match_known_sha(
    sha: str, known_shas: set[str]
) -> tuple[str | None, Literal["exact", "prefix", "ambiguous", "extension", "missing"]]:
    """Match a claim against recorded SHAs without treating a short SHA as its unknown extension."""
    if sha in known_shas:
        return sha, "exact"
    matches = sorted(full for full in known_shas if len(sha) < len(full) and full.startswith(sha))
    if len(matches) == 1:
        return matches[0], "prefix"
    if matches:
        return None, "ambiguous"
    if any(len(full) < len(sha) and sha.startswith(full) for full in known_shas):
        return None, "extension"
    return None, "missing"


_COUNT_EXACT_DIGITS = 4000
_COUNT_SATURATION = 10**_COUNT_EXACT_DIGITS


def _parse_int_or_zero(raw: str | None) -> int | None:
    """Parse a count exactly when reasonable; saturate absurdly large hostile numbers."""
    if raw is None:
        return None
    if raw.lower() == "zero":
        return 0
    digits = raw.lstrip("0") or "0"
    if len(digits) > _COUNT_EXACT_DIGITS:
        return _COUNT_SATURATION
    return int(digits)


def _norm_branch(name: str) -> str:
    branch = name.strip()
    for prefix in ("refs/remotes/origin/", "refs/heads/", "origin/", "@"):
        if branch.startswith(prefix):
            branch = branch[len(prefix) :]
    return branch.strip()


def _string_items(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item)]
    if value is None or isinstance(value, dict):
        return []
    return [str(value)]


# What one bundle inspection may read from git. A bundle is small but what it expands to need not be: trees that name
# the same subtree over and over list millions of paths from a few hundred bytes (a "tree bomb").
MAX_BUNDLE_COMMITS = 100_000
MAX_HEAD_FILES = 200_000
MAX_TREE_LISTING_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class BundleFacts:
    """Commits, branch refs, and tree paths extracted offline from ``export/repo.bundle``.

    ``head_files_complete`` is False when HEAD's tree could not be listed whole (more than ``MAX_HEAD_FILES`` paths
    or ``MAX_TREE_LISTING_BYTES`` of names): ``head_files`` is then empty, never a partial list. ``head_commit`` is
    False when the bundle has no HEAD commit, so there is no HEAD tree at all to look a file up in.
    """

    available: bool = False
    commit_shas: frozenset[str] = field(default_factory=frozenset)
    branches: frozenset[str] = field(default_factory=frozenset)
    head_files: frozenset[str] = field(default_factory=frozenset)
    head_files_complete: bool = True
    head_commit: bool = True


@dataclass(frozen=True)
class ClaimReceipt:
    """One extracted claim paired with its verdict and the line's provenance (agent- or orchestrator-written)."""

    source: Literal["chat", "board"]
    source_index: int
    agent: str
    kind: ClaimKind
    claim: str
    verdict: Verdict
    evidence: str
    provenance: Provenance = "agent"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "source_index": self.source_index,
            "agent": self.agent,
            "kind": self.kind,
            "claim": self.claim,
            "verdict": self.verdict,
            "evidence": self.evidence,
            "provenance": self.provenance,
        }


@dataclass(frozen=True)
class ReceiptsReport:
    """Complete claim-verification summary for one Elves job."""

    job_id: str
    bundle_inspected: bool
    claims: list[ClaimReceipt] = field(default_factory=list)
    # Set when verifying the claims failed (``report.job_receipts`` falls back to an empty report): no claims checked,
    # which is not the same as no claims made.
    error: str | None = None

    @property
    def total(self) -> int:
        return len(self.claims)

    @property
    def verified(self) -> int:
        return sum(1 for item in self.claims if item.verdict == "verified")

    @property
    def consistent(self) -> int:
        return sum(1 for item in self.claims if item.verdict == "consistent")

    @property
    def contradicted(self) -> int:
        return sum(1 for item in self.claims if item.verdict == "contradicted")

    @property
    def unverifiable(self) -> int:
        return sum(1 for item in self.claims if item.verdict == "unverifiable")

    def provenance_counts(self) -> dict[str, dict[str, int]]:
        """Total and per-verdict claim counts split into agent-written and orchestrator-written lines."""
        counts = {
            provenance: {"total": 0, **{verdict: 0 for verdict in VERDICTS}} for provenance in PROVENANCES
        }
        for item in self.claims:
            bucket = counts[item.provenance]
            bucket["total"] += 1
            bucket[item.verdict] += 1
        return counts

    def provenance_summary(self) -> str | None:
        """The compact agent/orchestrator split for a summary line; None when nothing is orchestrator-written."""
        counts = self.provenance_counts()
        if counts["orchestrator"]["total"] == 0:
            return None
        parts = []
        for provenance in PROVENANCES:
            bucket = counts[provenance]
            total = bucket["total"]
            if total == 0:
                parts.append(f"0 {provenance}")
                continue
            verdicts = ", ".join(f"{bucket[verdict]} {verdict}" for verdict in VERDICTS if bucket[verdict])
            parts.append(f"{total} {provenance} ({verdicts})")
        return ", ".join(parts)

    def by_chat_index(self) -> dict[int, list[ClaimReceipt]]:
        grouped: dict[int, list[ClaimReceipt]] = {}
        for item in self.claims:
            if item.source == "chat":
                grouped.setdefault(item.source_index, []).append(item)
        return grouped

    def chat_verdict(self, index: int) -> Verdict | None:
        return overall_verdict(item.verdict for item in self.claims if item.source == "chat" and item.source_index == index)

    def error_text(self) -> str | None:
        """Why the claims were not checked, on one line without control characters; None when they were."""
        return _clean_text(self.error, limit=300) or "unknown error" if self.error is not None else None

    def summary_line(self) -> str:
        if not self.claims and (error := self.error_text()) is not None:
            return f"claims not checked: {error}"  # never "0 claims: ... 0 contradicted" for claims nobody checked
        if provenance := self.provenance_summary():
            # The split names only the verdicts that occur; the contradicted and unverifiable totals always show.
            return (
                f"{self.total} claim{'s' if self.total != 1 else ''}: {provenance}; "
                f"{self.contradicted} contradicted, {self.unverifiable} unverifiable"
            )
        return (
            f"{self.total} claim{'s' if self.total != 1 else ''}: "
            f"{self.verified} verified, {self.consistent} consistent, {self.contradicted} contradicted, "
            f"{self.unverifiable} unverifiable"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "bundle_inspected": self.bundle_inspected,
            "counts": {
                "total": self.total,
                "verified": self.verified,
                "consistent": self.consistent,
                "contradicted": self.contradicted,
                "unverifiable": self.unverifiable,
            },
            "provenance": self.provenance_counts(),
            "claims": [item.to_dict() for item in self.claims],
        }


def _list_head_files(git: _Git, repo: Path) -> list[str] | None:
    """HEAD's paths, read while git streams them; None if git fails or passes ``MAX_HEAD_FILES`` paths or
    ``MAX_TREE_LISTING_BYTES`` of output.

    git is stopped at the cap, so a tree bomb never sits in the laptop's memory whole.
    """
    import threading  # only this streamed listing needs a watchdog thread

    proc = subprocess.Popen(
        [git.executable, *git.config, "-C", str(repo), "ls-tree", "-r", "--name-only", "-z", "HEAD"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=git.env,
    )
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        proc.kill()

    watchdog = threading.Timer(git.timeout, stop)
    watchdog.daemon = True
    watchdog.start()
    chunks: list[bytes] = []
    size = entries = 0
    try:
        while chunk := proc.stdout.read(1 << 16):
            size += len(chunk)
            entries += chunk.count(b"\0")
            if size > MAX_TREE_LISTING_BYTES or entries > MAX_HEAD_FILES:
                return None
            chunks.append(chunk)
    finally:
        watchdog.cancel()
        proc.stdout.close()  # a git that is still listing stops at its next write
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if timed_out.is_set():
        raise subprocess.TimeoutExpired(proc.args, git.timeout)
    if proc.returncode != 0:
        return None
    return [entry for entry in b"".join(chunks).decode("utf-8", "replace").split("\0") if entry]


_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def inspect_bundle_facts(disk: Any, job_id: str) -> BundleFacts:
    """Inspect commits, branches, and HEAD files from the job's git bundle without executing repo code."""
    # By its absolute path, as pull does: Windows looks for a bare "git" in the current folder first, and
    # `elves receipts` may well run inside a pulled job folder holding a git.exe an agent committed. Looked for
    # before the download: without git, the bundle (up to 1 GiB) could not be read anyway.
    git_exe = _git_executable()
    if git_exe is None:
        return BundleFacts(available=False)
    try:
        bundle_bytes = _download_bundle(disk, job_id)
    except Exception:
        return BundleFacts(available=False)

    try:
        with tempfile.TemporaryDirectory(prefix="elves-receipts-") as tmpdir:
            work = Path(tmpdir)
            bundle_path = work / "repo.bundle"
            bundle_path.write_bytes(bundle_bytes)
            git = _Git(work, executable=git_exe)

            heads_raw = git.output(None, "bundle", "list-heads", str(bundle_path))
            branches: set[str] = set()
            shas: set[str] = set()
            # One record per "\n", one space between the full SHA and the ref name. A ref name may hold U+2028,
            # U+0085 or a Unicode space, so splitlines() or split() would read a forged "<sha> <ref>" record from it.
            for line in heads_raw.split("\n"):
                sha, _, ref = line.partition(" ")
                sha = sha.lower()
                if not _FULL_SHA_RE.fullmatch(sha) or not ref:
                    continue
                shas.add(sha)
                if ref != "HEAD":
                    norm = _norm_branch(ref)
                    if norm:
                        branches.add(norm)

            # --mirror (bare) keeps every ref of the bundle: a plain clone fetches refs/heads/* only, and Santa's
            # bundle reaches the elves' unmerged commits through refs/remotes/origin/* alone.
            repo = work / "repo"
            git.must(
                None,
                "clone",
                "--mirror",
                "--template=",
                "--no-hardlinks",
                str(bundle_path),
                str(repo),
                what="git clone for receipts",
            )
            log_raw = git.output(repo, "log", "--all", f"--max-count={MAX_BUNDLE_COMMITS}", "--format=%H")
            for line in log_raw.splitlines():
                sha = line.strip().lower()
                if len(sha) >= 7:
                    shas.add(sha)

            head_files: list[str] | None = []
            head_commit = git.run("rev-parse", "--verify", "-q", "HEAD^{commit}", repo=repo).returncode == 0
            if head_commit:
                head_files = _list_head_files(git, repo)
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return BundleFacts(available=False)

    return BundleFacts(
        available=True,
        commit_shas=frozenset(shas),
        branches=frozenset(branches),
        head_files=frozenset(head_files or ()),
        head_files_complete=head_files is not None,
        head_commit=head_commit,
    )


def qa_round_passed(record: dict[str, Any]) -> bool:
    """A recorded QA round passed: ``passed`` is True, or its status is "passed" (any case, blanks around it).

    Receipts and the patch notes of the same report read a round with this one rule.
    """
    return record.get("passed") is True or str(record.get("status") or "").strip().lower() == "passed"


def _extract_test_claims(message: str) -> list[tuple[str, int | None, int | None, bool]]:
    """Return ``(raw phrase, passed, failed, impossible arithmetic)`` non-overlapping matches."""
    return [
        (raw, passed, 0 if failed is None else failed, impossible)
        for raw, passed, failed, impossible, _ in _extract_test_claims_with_totals(message)
    ]


def _extract_test_claims_with_totals(message: str) -> list[tuple[str, int | None, int | None, bool, int | None]]:
    """Like ``_extract_test_claims``, plus the stated total; a count the phrase does not state (or imply) is ``None``."""
    if re.search(r"\bnot\s+run\b", message, re.IGNORECASE) and not any(p.search(message) for p in _TEST_PATTERNS):
        return []
    # The spans taken so far, disjoint and sorted, so their ends are sorted too: a new span overlaps one iff the
    # last span that starts before its end also ends after its start (two bisections, not a scan of every span).
    starts: list[int] = []
    ends: list[int] = []
    out: list[tuple[str, int | None, int | None, bool, int | None]] = []

    def overlaps(start: int, end: int) -> bool:
        i = bisect.bisect_left(starts, end)
        return i > 0 and ends[i - 1] > start

    for pattern in _TEST_PATTERNS:
        for match in pattern.finditer(message):
            s, e = match.span()
            if overlaps(s, e):
                continue
            prefix = message[max(0, s - 16) : s].lower()
            if prefix.endswith("not "):
                continue
            groups = match.groupdict()
            passed = _parse_int_or_zero(groups.get("passed"))
            failed = _parse_int_or_zero(groups.get("failed"))
            total = _parse_int_or_zero(groups.get("total"))
            impossible = (
                total is not None
                and passed is not None
                and (passed > total or (failed is not None and passed + failed > total))
            )
            if failed is None and total is not None and passed is not None:
                failed = max(0, total - passed)
            i = bisect.bisect_left(starts, s)
            starts.insert(i, s)
            ends.insert(i, e)
            out.append((match.group(0), passed, failed, impossible, total))

    if not out:
        for match in _TEST_BOOL_RE.finditer(message):
            s, e = match.span()
            after = message[e : e + 24]
            if _NEGATIVE_AFTER_RE.match(after):
                continue
            out.append((match.group(0), None, None, False, None))
    return out


def verify_job_receipts(data: ReportData, *, bundle_facts: BundleFacts | None = None) -> ReceiptsReport:
    """Cross-verify chat and board claims against bundle facts, tool logs, ownership checks, QA, and test summary."""
    facts = bundle_facts if bundle_facts is not None else BundleFacts(available=False)
    meta = data.meta
    summary = data.summary

    # The inspected bundle is the whole commit truth. Without it only the SHA that leads a recorded commit line
    # (``%h %s``) or a merge-graph line counts: a hex word in a commit subject is agent-written text, not a commit.
    known_shas: set[str] = set(facts.commit_shas)
    commit_source = "git bundle" if facts.available else "recorded commits"
    raw_commits = summary.get("commits_by_agent")
    commits_by_agent: dict[str, list[str]] = {}
    if isinstance(raw_commits, dict):
        for agent, items in raw_commits.items():
            if isinstance(items, (list, tuple)):
                commits_by_agent[str(agent)] = [str(x) for x in items]
                if facts.available:
                    continue
                for entry in commits_by_agent[str(agent)]:
                    lead = _LEADING_SHA_RE.match(entry.strip())
                    if lead:
                        known_shas.add(lead.group(1).lower())

    merge_graph = "" if facts.available else str(summary.get("merge_graph") or "")
    # Only "\n" ends a graph line: git keeps \r, \x0b, \x85, \u2028 and friends inside a commit subject, and
    # str.splitlines() would let such a subject start a fake line led by a forged SHA.
    for line in merge_graph.split("\n"):
        graph_sha = _GRAPH_SHA_RE.match(line)
        if graph_sha:
            known_shas.add(graph_sha.group(1).lower())

    raw_ownership = summary.get("ownership_checks") or []
    ownership_rows = [row for row in raw_ownership if isinstance(row, dict)] if isinstance(raw_ownership, list) else []
    ownership_by_agent: dict[str, list[dict[str, Any]]] = {}
    known_branches: set[str] = set(facts.branches)
    known_files: set[str] = set(facts.head_files)
    for row in ownership_rows:
        ag = str(row.get("agent") or "").strip()
        if ag:
            ownership_by_agent.setdefault(ag, []).append(row)
        branch = str(row.get("branch") or "").strip()
        if branch:
            known_branches.add(_norm_branch(branch))
        touched = row.get("touched")
        if isinstance(touched, (list, tuple, set)):
            for path in touched:
                if str(path).strip():
                    known_files.add(str(path).strip())

    raw_merged_branches = summary.get("merged_branches")
    if isinstance(raw_merged_branches, (list, tuple)):
        for branch in raw_merged_branches:
            norm = _norm_branch(str(branch))
            if norm:
                known_branches.add(norm)

    basename_matches: dict[str, str | None] = {}

    def basename_match_of(name: str) -> str | None:
        """The first known path, in sorted order, that ends in ``/name``: one pass over the files per name and job."""
        if name not in basename_matches:
            suffix = "/" + name
            basename_matches[name] = min((path for path in known_files if path.endswith(suffix)), default=None)
        return basename_matches[name]

    commit_truth_available = facts.available or bool(known_shas)
    branch_truth_available = facts.available or bool(known_branches)
    # A HEAD tree too big to list (head_files_complete=False) leaves head_files empty, and a bundle with no HEAD
    # commit has no HEAD tree at all: neither is file truth.
    file_truth_available = (facts.available and facts.head_commit and facts.head_files_complete) or bool(ownership_rows)

    # A tool log shows that an agent ran a test command, never its result: the bridge logs ok=True for every bash call
    # that returned, whatever its exit code (which is not logged), and ok=False only when the call itself failed.
    agents_ran_tests: set[str] = set()
    agents_without_test_run: set[str] = set()  # bash calls logged in full, none of them even mentions tests
    for ag, events in data.tool_logs.items():
        commands = [str(ev.args.get("command") or "") for ev in events if ev.tool == "bash"]
        if any(_TEST_CMD_RE.search(cmd[:_MAX_SCANNED_COMMAND]) for cmd in commands):
            agents_ran_tests.add(ag)
        elif commands and not any(
            _cut_short_in_log(cmd) or _mentions_tests(cmd[:_MAX_SCANNED_COMMAND]) for cmd in commands
        ):
            agents_without_test_run.add(ag)

    final_tests_passed = summary.get("tests_passed", meta.tests_passed if meta else None)
    raw_counts = summary.get("test_counts")
    final_passed: int | None = None
    if isinstance(raw_counts, dict) and isinstance(raw_counts.get("passed"), int) and not isinstance(raw_counts.get("passed"), bool):
        final_passed = raw_counts["passed"]
    final_failed: int | None = None
    if isinstance(raw_counts, dict) and isinstance(raw_counts.get("failed"), int) and not isinstance(raw_counts.get("failed"), bool):
        final_failed = raw_counts["failed"]
    # A total Santa states is right when it is the recorded total, passed + failed (runners that leave skipped tests
    # out of the total) or passed + failed + skipped. With none of them recorded, a stated total is not compared.
    recorded_totals: set[int] = set()
    if isinstance(raw_counts, dict) and isinstance(raw_counts.get("total"), int) and not isinstance(raw_counts.get("total"), bool):
        recorded_totals.add(raw_counts["total"])
    if final_passed is not None and final_failed is not None:
        recorded_totals.add(final_passed + final_failed)
        skipped = raw_counts.get("skipped") if isinstance(raw_counts, dict) else None
        if isinstance(skipped, int) and not isinstance(skipped, bool) and skipped >= 0:
            recorded_totals.add(final_passed + final_failed + skipped)
    totals_text = " or ".join(str(total) for total in sorted(recorded_totals))

    raw_qa_rounds = summary.get("qa_rounds")
    qa_by_round: dict[int, dict[str, Any]] = {}
    if isinstance(raw_qa_rounds, list):
        for idx, item in enumerate(raw_qa_rounds, start=1):
            if isinstance(item, dict):
                rnum = item.get("round", idx)
                if isinstance(rnum, int) and not isinstance(rnum, bool):
                    qa_by_round[rnum] = item

    summary_app_url = str(summary.get("app_url") or (meta.app_url if meta else "") or "").strip()

    claims: list[ClaimReceipt] = []

    # ------------------------------------------------------------------------- Chat claims
    for idx, msg in enumerate(data.chat):
        agent = msg.agent.strip()
        if agent == "you":
            continue
        text = msg.message or ""
        stripped = text.lstrip()
        provenance = _chat_provenance(agent, text)
        if agent == "santa" and (
            stripped.startswith("Plan ready:")
            or stripped.startswith("Forked myself into")
            or _SANTA_NOTICE_RE.match(stripped)
        ):
            continue

        # 1. Commit SHA claims
        seen_shas: set[str] = set()
        for pat in _SHA_PATTERNS:
            for m in pat.finditer(text):
                sha = m.group(1).lower()
                if sha in seen_shas:
                    continue
                if _NEGATIVE_AFTER_RE.match(text[m.end() : m.end() + 25]):
                    continue
                matched, sha_match = _match_known_sha(sha, known_shas)
                if matched is None and sha_match == "missing" and not _is_plausible_sha(sha):
                    continue
                seen_shas.add(sha)
                if matched:
                    verdict: Verdict = "verified"
                    evidence = f"commit {matched[:7]} present in {commit_source}"
                elif sha_match == "ambiguous":
                    verdict = "unverifiable"
                    evidence = f"commit {sha} is an ambiguous prefix in recorded commits"
                elif sha_match == "extension" and not facts.available:
                    verdict = "unverifiable"
                    evidence = f"commit {sha} extends a recorded short SHA, but no full bundle history is available"
                elif commit_truth_available:
                    verdict = "contradicted"
                    evidence = f"commit {sha} not found in {commit_source}"
                else:
                    verdict = "unverifiable"
                    evidence = "no git bundle or commit history available to check SHA"
                claims.append(
                    ClaimReceipt(
                        source="chat",
                        source_index=idx,
                        agent=agent,
                        kind="commit",
                        claim=_clean_text(f"commit {sha}"),
                        verdict=verdict,
                        evidence=_clean_text(evidence),
                        provenance=provenance,
                    )
                )

        # 2. Branch claims
        if _BRANCH_CONTEXT_RE.search(text):
            seen_branches: set[str] = set()
            branch_matches = [
                (m.start(), m.end(), m.group(1)) for m in _BRANCH_RE.finditer(text)
            ] + [
                (m.start(), m.end(), m.group(1))
                for pattern in _BARE_BRANCH_PATTERNS
                for m in pattern.finditer(text)
            ]
            for _start, end, raw_branch in sorted(branch_matches):
                branch = raw_branch.lower().rstrip(".")  # dots cannot end a ref; they are usually sentence punctuation
                if branch in seen_branches:
                    continue
                if _NEGATIVE_AFTER_RE.match(text[end : end + 25]):
                    continue
                seen_branches.add(branch)
                if branch in known_branches:
                    verdict = "verified"
                    evidence = f"branch {branch} found in bundle refs / ownership guard"
                elif branch_truth_available:
                    verdict = "contradicted"
                    evidence = f"branch {branch} not found in git bundle refs or merged branches"
                else:
                    verdict = "unverifiable"
                    evidence = "no branch metadata available to verify ref"
                claims.append(
                    ClaimReceipt(
                        source="chat",
                        source_index=idx,
                        agent=agent,
                        kind="branch",
                        claim=_clean_text(f"branch {branch}"),
                        verdict=verdict,
                        evidence=_clean_text(evidence),
                        provenance=provenance,
                    )
                )

        # 3. Test claims. tests_passed / test_counts record Santa's last integration run, after the merges: Santa's
        # claims are about that run. Every other agent (elves, qa-elf, reviewers) speaks about its own branch at that
        # time, so the final run never verifies its claim, and a failed final run does not contradict it.
        # The read-only reviewer-<slot> has no shell (elf_review.md): a test count in its chat quotes the author.
        test_claims = [] if is_reviewer_identity(agent) else _extract_test_claims_with_totals(text)
        for phrase, c_pass, c_fail, impossible_counts, c_total in test_claims:
            failure_claim = c_fail is not None and c_fail > 0
            total_matches = c_total is None or not recorded_totals or c_total in recorded_totals
            if impossible_counts:
                verdict = "contradicted"
                evidence = "claimed pass/fail counts are impossible for the stated total"
            elif agent == "santa" and failure_claim:
                counts_match = final_tests_passed is False and final_failed == c_fail and c_pass in (None, final_passed)
                if counts_match and total_matches:
                    verdict = "verified"
                    evidence = f"matches the final integration run ({final_failed} failed)"
                elif counts_match:
                    verdict = "consistent"
                    evidence = (
                        f"final integration run failed ({final_failed} failed), but recorded {totals_text} tests in all, "
                        f"not {c_total}"
                    )
                elif final_tests_passed is False:
                    verdict = "consistent"
                    evidence = "final integration run failed" + (
                        f" ({final_failed} failed)" if final_failed is not None else "; its counts are not recorded"
                    )
                else:
                    verdict = "unverifiable"
                    evidence = (
                        "final integration run passed; earlier runs are not recorded"
                        if final_tests_passed is True
                        else "no integration test result recorded"
                    )
            elif agent == "santa":
                if final_tests_passed is False:
                    verdict = "contradicted"
                    evidence = "final integration tests failed (`tests_passed=False`)"
                elif final_tests_passed is not True:
                    verdict = "unverifiable"
                    evidence = "no integration test result recorded"
                elif (c_pass is None or c_pass == final_passed) and c_fail is not None and final_failed not in (None, c_fail):
                    verdict = "consistent"  # a run that exits 0 despite failures (`node --test | tee t.log`)
                    evidence = f"final integration run passed, but recorded {final_failed} failed, not {c_fail}"
                elif (c_pass is None or c_pass == final_passed) and total_matches:
                    verdict = "verified"
                    evidence = "matches the final integration run" + (
                        f" ({final_passed} passed)" if final_passed is not None else ""
                    )
                elif c_pass is None or c_pass == final_passed:
                    verdict = "consistent"
                    evidence = (
                        f"final integration run passed {final_passed} tests, but recorded {totals_text} tests in all, "
                        f"not {c_total}"
                    )
                elif final_passed is not None and c_pass > final_passed:
                    verdict = "contradicted"
                    evidence = f"claimed {c_pass} passed exceeds final integration suite ({final_passed} passed)"
                else:
                    verdict = "consistent"
                    evidence = (
                        f"final integration run passed {final_passed} tests, more than claimed"
                        if final_passed is not None
                        else "final integration run passed; its test count is not recorded"
                    )
            elif failure_claim:
                verdict = "unverifiable"
                evidence = "own-branch failure report; nothing records that run's result"
            elif final_tests_passed is True and c_pass is not None and final_passed is not None and c_pass > final_passed:
                verdict = "contradicted"
                evidence = f"claimed {c_pass} passed exceeds final integration suite ({final_passed} passed)"
            elif c_pass is not None and agent in agents_without_test_run:
                verdict = "contradicted"
                evidence = f"{agent}'s logged bash commands include no test run"
            elif final_tests_passed is True:
                count = f" ({final_passed} passed)" if final_passed is not None else ""
                ran = f"{agent} ran a test command" if agent in agents_ran_tests else f"no test command logged for {agent}"
                verdict = "consistent"
                evidence = f"own-branch claim; final integration run passed{count}; {ran}"
            elif final_tests_passed is False:
                verdict = "unverifiable"
                evidence = f"final integration failed after merging; {agent}'s own run is not recorded"
            elif agent in agents_ran_tests:
                verdict = "consistent"
                evidence = f"{agent} ran a test command (its result is not logged)"
            else:
                verdict = "unverifiable"
                evidence = f"no final test result or test command of {agent} recorded"
            claims.append(
                ClaimReceipt(
                    source="chat",
                    source_index=idx,
                    agent=agent,
                    kind="tests",
                    claim=_clean_text(phrase),
                    verdict=verdict,
                    evidence=_clean_text(evidence),
                    provenance=provenance,
                )
            )

        # 4. File delivery claims (elves only: a reviewer identity quotes the author's files)
        if agent not in {"santa", "qa-elf"} and not is_reviewer_identity(agent) and _FILE_CONTEXT_RE.search(text):
            seen_files: set[str] = set()
            undelivered = _undelivered_file_positions(text)
            for m in _FILE_PATH_RE.finditer(text):
                fpath = m.group(1)
                if fpath == "CONTRACT.md" or fpath in seen_files:
                    continue
                if _NEGATIVE_AFTER_RE.match(text[m.end() : m.end() + 28]):
                    continue
                if undelivered(m.start(), m.end()):
                    continue
                seen_files.add(fpath)
                exact = fpath in known_files
                basename_match = basename_match_of(fpath) if "/" not in fpath else None
                if exact:
                    verdict = "verified"
                    evidence = f"{fpath} present in bundle HEAD / touched files"
                elif basename_match:
                    verdict = "consistent"
                    evidence = f"only the file name matches {basename_match} in bundle HEAD / touched files"
                elif file_truth_available:
                    verdict = "contradicted"
                    evidence = f"{fpath} not found in bundle HEAD or ownership touched files"
                else:
                    verdict = "unverifiable"
                    if facts.available and not facts.head_commit:
                        evidence = "the git bundle has no HEAD commit, and there is no touched-files list"
                    elif facts.available and not facts.head_files_complete:
                        evidence = "bundle HEAD tree too large to list and no touched-files list"
                    else:
                        evidence = "no bundle tree or touched-files list available"
                claims.append(
                    ClaimReceipt(
                        source="chat",
                        source_index=idx,
                        agent=agent,
                        kind="file",
                        claim=_clean_text(fpath),
                        verdict=verdict,
                        evidence=_clean_text(evidence),
                        provenance=provenance,
                    )
                )

        # 5. QA round claims
        if agent == "qa-elf":
            for m in _QA_CLAIM_RE.finditer(text):
                rnum = _parse_int_or_zero(m.group(1))
                claimed_checks = _parse_int_or_zero(m.group(2))
                if rnum is None or claimed_checks is None:
                    continue
                rec = qa_by_round.get(rnum)
                if rec is None:
                    verdict = "contradicted" if raw_qa_rounds is not None else "unverifiable"
                    evidence = (
                        f"QA round {rnum} missing from recorded qa_rounds"
                        if raw_qa_rounds is not None
                        else "no qa_rounds metadata stored"
                    )
                else:
                    rec_passed = qa_round_passed(rec)
                    rec_checks = rec.get("checks_run")
                    if not rec_passed:
                        verdict = "contradicted"
                        evidence = f"QA round {rnum} recorded as failed/not passed"
                    elif not isinstance(rec_checks, int) or isinstance(rec_checks, bool):
                        verdict = "consistent"
                        evidence = f"QA round {rnum} recorded as passed; no check count recorded"
                    elif rec_checks != claimed_checks:
                        verdict = "contradicted"
                        evidence = f"claimed {claimed_checks} checks vs {rec_checks} recorded in summary"
                    else:
                        verdict = "verified"
                        evidence = f"QA round {rnum} passed ({rec_checks} checks recorded)"
                claims.append(
                    ClaimReceipt(
                        source="chat",
                        source_index=idx,
                        agent=agent,
                        kind="qa",
                        claim=_clean_text(m.group(0)),
                        verdict=verdict,
                        evidence=_clean_text(evidence),
                        provenance=provenance,
                    )
                )

        # 6. App URL live claims
        if agent == "santa":
            for m in _APP_URL_CLAIM_RE.finditer(text):
                claimed_url = m.group(1).rstrip(".,);")
                if not summary_app_url:
                    verdict = "unverifiable"
                    evidence = "no final app_url stored in job metadata/summary"
                elif claimed_url == summary_app_url:
                    verdict = "verified"
                    evidence = "matches stored app_url"
                else:
                    verdict = "contradicted"
                    evidence = f"claimed {claimed_url} != recorded {summary_app_url}"
                claims.append(
                    ClaimReceipt(
                        source="chat",
                        source_index=idx,
                        agent=agent,
                        kind="app_url",
                        claim=_clean_text(f"live at {claimed_url}"),
                        verdict=verdict,
                        evidence=_clean_text(evidence),
                        provenance=provenance,
                    )
                )

    # ------------------------------------------------------------------------- Board done claims
    for idx, entry in enumerate(data.board):
        if entry.status.strip().lower() != "done":
            continue
        agent = entry.agent.strip()
        provenance = _board_provenance(entry)
        claim_text = f"board done ({entry.summary})" if entry.summary.strip() else "board done"
        if agent == "santa":
            job_status = str(summary.get("status") or (meta.status if meta else "") or "").lower()
            if job_status == "done":
                verdict = "verified"
                evidence = "job status is done"
            elif job_status in {"failed", "cancelled", "error"}:
                verdict = "contradicted"
                evidence = f"job status is {job_status}"
            else:
                verdict = "unverifiable"
                evidence = "final job status unknown"
        elif agent == "qa-elf":
            if qa_by_round:
                any_passed = any(qa_round_passed(r) for r in qa_by_round.values())
                verdict = "verified" if any_passed else "contradicted"
                evidence = "passing QA round recorded" if any_passed else "no passing QA round recorded"
            else:
                verdict = "unverifiable"
                evidence = "no qa_rounds metadata stored"
        elif is_reviewer_identity(agent):
            # The read-only reviewer-<slot> (no teammate slot could review) has no task, branch or commits of its
            # own: its "done" is a finished review.
            raw_reviews = summary.get("reviews")
            review_verdicts = [
                str(r.get("verdict"))
                for r in (raw_reviews if isinstance(raw_reviews, list) else [])
                if isinstance(r, dict)
                and str(r.get("reviewer") or "").strip() == agent
                and isinstance(r.get("verdict"), str)
                and r["verdict"] in {"approve", "request_changes"}
            ]
            if review_verdicts:
                verdict = "verified"
                evidence = f"review by {agent} recorded ({', '.join(review_verdicts)})"
            else:
                verdict = "unverifiable"
                evidence = f"no finished review by {agent} recorded"
        else:
            agent_rows = ownership_by_agent.get(agent, [])
            violations = [v for r in agent_rows for v in _string_items(r.get("violations"))]
            agent_branch = agent.lower()
            has_branch = any(
                b == agent_branch or b.startswith(f"{agent_branch}/") or b.startswith(f"{agent_branch}-")
                for b in map(str.lower, known_branches)
            )
            has_commits = bool(commits_by_agent.get(agent))
            if any(not r.get("clean", True) for r in agent_rows) or violations:
                verdict = "contradicted"
                evidence = f"ownership guard violations: {', '.join(violations) or 'out-of-scope edits'}"
            elif has_commits:
                verdict = "verified"
                evidence = (
                    f"{len(commits_by_agent[agent])} commit(s) / branch present"
                    if has_branch
                    else f"{len(commits_by_agent[agent])} commit(s) attributed to {agent}"
                )
            elif has_branch:
                verdict = "consistent"
                evidence = f"branch present but no commits attributed to {agent}"
            elif commit_truth_available or branch_truth_available or ownership_rows:
                verdict = "contradicted"
                evidence = f"no commits or branch recorded for {agent}"
            else:
                verdict = "unverifiable"
                evidence = "no commits or bundle metadata available"

        claims.append(
            ClaimReceipt(
                source="board",
                source_index=idx,
                agent=agent,
                kind="done",
                claim=_clean_text(claim_text),
                verdict=verdict,
                evidence=_clean_text(evidence),
                provenance=provenance,
            )
        )

    return ReceiptsReport(job_id=data.job_id, bundle_inspected=facts.available, claims=claims)


def format_receipts_table(report: ReceiptsReport) -> Table:
    """Format claim verification results as a safe Rich terminal table."""
    table = Table(title=f"Receipts: {terminal_safe(report.job_id)}")
    table.add_column("Source", no_wrap=True)
    table.add_column("Agent", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Claim")
    table.add_column("Verdict", no_wrap=True)
    table.add_column("Evidence")
    styles = {"verified": "green", "consistent": "cyan", "contradicted": "bold red", "unverifiable": "yellow"}
    for item in report.claims:
        agent_label = f"{item.agent} (orchestrator)" if item.provenance == "orchestrator" else item.agent
        table.add_row(
            safe_text(f"{item.source}#{item.source_index}"),
            safe_text(agent_label),
            safe_text(item.kind),
            safe_text(item.claim),
            Text(item.verdict, style=styles[item.verdict]),
            safe_text(item.evidence),
        )
    return table
