"""Hypothesis property tests for receipts claim extraction and verdicts."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, assume, example, given, settings, strategies as st

from elves.models import BoardEntry, ChatMessage, LogEvent
from elves.receipts import BundleFacts, _extract_test_claims, verify_job_receipts
from elves.report import ReportData, collect_report_data
from elves.snapshot import load_snapshot
from fuzz_strategies import hostile_text, run_within

_HEX = "0123456789abcdef"
_DIGITS = "0123456789"
_BRANCH_FIRST = "abcdefghijklmnopqrstuvwxyz0123456789"
_BRANCH_REST = "abcdefghijklmnopqrstuvwxyz0123456789._-"
_AGENTS = ("elf-1", "elf-2", "elf-7", "santa", "qa-elf")


def sha_tokens() -> st.SearchStrategy[str]:
    """Lowercase hex tokens in the SHA length range receipts recognises."""
    return st.integers(7, 40).flatmap(
        lambda length: st.text(alphabet=_HEX, min_size=length, max_size=length)
    )


def full_sha_tokens() -> st.SearchStrategy[str]:
    """Full 40-character commit SHAs, as ``inspect_bundle_facts`` records them."""
    return st.text(alphabet=_HEX, min_size=40, max_size=40)


def full_sha_and_prefix() -> st.SearchStrategy[tuple[str, str]]:
    """A full bundle SHA and a normal abbreviated spelling of it."""
    return full_sha_tokens().flatmap(
        lambda full: st.integers(7, 20).map(lambda length: (full, full[:length]))
    )


def plausible_sha_tokens() -> st.SearchStrategy[str]:
    """SHA-looking tokens receipts may treat as candidates even before consulting truth."""
    return sha_tokens().filter(lambda token: not token.isdigit() and not (token.isalpha() and len(token) < 8))


def branch_names() -> st.SearchStrategy[str]:
    """Mostly valid lowercase branch names, including nesting and trailing-hyphen edge cases."""
    component = st.builds(
        lambda first, rest, end: first + rest + end,
        st.text(alphabet=_BRANCH_FIRST, min_size=1, max_size=1),
        st.text(alphabet=_BRANCH_REST, max_size=14),
        st.sampled_from(("", "", "", "-")),
    ).filter(lambda tail: ".." not in tail and not tail.endswith((".", ".lock")))
    tails = st.lists(component, min_size=1, max_size=2).map("/".join)
    numbers = st.integers(1, 20)
    slash_branches = st.builds(lambda number, tail: f"elf-{number}/{tail}", numbers, tails)
    flat_branches = st.builds(lambda number, tail: f"elf-{number}-{tail}", numbers, component)
    bare_branches = numbers.map(lambda number: f"elf-{number}")
    return st.one_of(slash_branches, flat_branches, bare_branches)


def branch_owner(branch: str) -> str:
    """Infer the elf slot from any scheduler-supported branch shape."""
    if "/" in branch:
        return branch.split("/", 1)[0]
    parts = branch.split("-")
    return "-".join(parts[:2]) if len(parts) >= 2 else branch


def decimal_strings() -> st.SearchStrategy[str]:
    """Decimal count spellings, including leading zeroes and values larger than machine words."""
    return st.one_of(
        st.integers(0, 1_000_000).map(str),
        st.text(alphabet=_DIGITS, min_size=1, max_size=24),
    )


def huge_decimal_strings() -> st.SearchStrategy[str]:
    """Non-zero decimal strings beyond Python's int-string conversion limit."""
    return st.integers(4301, 4310).flatmap(
        lambda length: st.builds(
            lambda first, rest: first + rest,
            st.text(alphabet="123456789", min_size=1, max_size=1),
            st.text(alphabet=_DIGITS, min_size=length - 1, max_size=length - 1),
        )
    )


def _format_test_phrase(total: str, passed: str, failed: str, kind: int) -> str:
    if kind == 0:
        return f"{total} tests, {passed} passed, {failed} failed"
    if kind == 1:
        return f"passed {passed} tests, failed {failed}"
    if kind == 2:
        return f"{passed} pass, {failed} fail"
    if kind == 3:
        return f"passed all {passed} tests with {failed} failures"
    if kind == 4:
        return f"all {passed} tests passed"
    if kind == 5:
        return f"tests passed {passed}/{total}"
    return "Tests PASSED"


def count_phrases() -> st.SearchStrategy[str]:
    return st.tuples(
        decimal_strings(),
        decimal_strings(),
        decimal_strings(),
        st.integers(0, 6),
    ).map(lambda values: _format_test_phrase(*values))


def _format_sha_fragment(sha: str, agent: str, kind: int) -> str:
    if kind == 0:
        return f"commit {sha}"
    if kind == 1:
        return f"pushed at `{sha}`"
    if kind == 2:
        return f"merged {sha}"
    if kind == 3:
        return f"({sha})"
    if kind == 4:
        return f"READY task {sha}"
    return f"work ready [pushed {agent}@{sha}]"


def sha_fragments() -> st.SearchStrategy[str]:
    return st.tuples(
        sha_tokens(),
        st.sampled_from(("elf-1", "elf-2", "elf-7")),
        st.integers(0, 5),
    ).map(lambda values: _format_sha_fragment(*values))


def _format_branch_fragment(branch: str, kind: int) -> str:
    if kind == 0:
        return f"pushed {branch}"
    if kind == 1:
        return f"branch {branch} ready"
    if kind == 2:
        return f"merged to origin/{branch}"
    return f"done on @{branch}"


def branch_fragments() -> st.SearchStrategy[str]:
    return st.tuples(branch_names(), st.integers(0, 3)).map(lambda values: _format_branch_fragment(*values))


def random_chat_text() -> st.SearchStrategy[str]:
    """Hostile free text interleaved with valid and misleading SHA, branch, and test-count claims."""
    piece = st.one_of(hostile_text(4), sha_fragments(), branch_fragments(), count_phrases())
    return st.lists(piece, max_size=8).map(" ".join)


def _report_counts_are_consistent(report) -> None:
    assert report.total == len(report.claims)
    assert report.verified + report.consistent + report.contradicted + report.unverifiable == report.total
    assert all(item.verdict in {"verified", "consistent", "contradicted", "unverifiable"} for item in report.claims)


def _assert_contradicted_have_evidence(report) -> None:
    for item in report.claims:
        if item.verdict == "contradicted":
            assert item.evidence.strip(), f"contradicted {item.kind} claim has no evidence: {item.claim!r}"


def _sha_is_backed(sha: str, authoritative: set[str] | frozenset[str]) -> bool:
    """A claim is backed when it exactly is, or uniquely abbreviates into, an authoritative SHA string."""
    if sha in authoritative:
        return True
    matches = [full for full in authoritative if len(sha) < len(full) and full.startswith(sha)]
    return len(matches) == 1


@given(
    agent=st.sampled_from(_AGENTS),
    message=random_chat_text(),
    facts_available=st.booleans(),
    known_shas=st.frozensets(full_sha_tokens(), max_size=4),
    known_branches=st.frozensets(branch_names(), max_size=3),
    tests_passed=st.one_of(st.none(), st.booleans()),
    final_passed=st.integers(0, 200),
    include_tool_log=st.booleans(),
    tool_ok=st.booleans(),
    board_done=st.booleans(),
)
def test_verify_job_receipts_never_crashes_and_contradicts_only_with_evidence(
    agent: str,
    message: str,
    facts_available: bool,
    known_shas: frozenset[str],
    known_branches: frozenset[str],
    tests_passed: bool | None,
    final_passed: int,
    include_tool_log: bool,
    tool_ok: bool,
    board_done: bool,
) -> None:
    facts = BundleFacts(
        available=facts_available,
        commit_shas=known_shas if facts_available else frozenset(),
        branches=known_branches if facts_available else frozenset(),
    )
    summary = {"tests_passed": tests_passed, "test_counts": {"passed": final_passed}}
    if facts_available and known_shas:
        truth_mentions = " ".join(f"commit {sha[:7]}" for sha in sorted(known_shas)[:2])
        message = f"{message} {truth_mentions}".strip()
    tool_logs = {}
    if include_tool_log:
        tool_logs = {
            agent: [
                LogEvent(
                    ts_ms=1,
                    agent=agent,
                    tool="bash",
                    args={"command": "npm test"},
                    ok=tool_ok,
                )
            ]
        }
    data = ReportData(
        job_id="job-fuzz-receipts",
        summary=summary,
        chat=[ChatMessage(ts_ms=1, agent=agent, message=message)],
        board=[BoardEntry(agent=agent, status="done" if board_done else "running", summary=message)],
        tool_logs=tool_logs,
    )

    report = run_within(1.0, lambda: verify_job_receipts(data, bundle_facts=facts))

    _report_counts_are_consistent(report)
    _assert_contradicted_have_evidence(report)
    for item in report.claims:
        if item.kind == "commit" and item.verdict == "verified":
            sha = item.claim.removeprefix("commit ")
            assert _sha_is_backed(sha, facts.commit_shas)


@given(agent=st.sampled_from(("elf-1", "elf-2", "elf-7")), sha_pair=full_sha_and_prefix())
def test_canonical_attached_commit_claim_is_extracted_and_verified(
    agent: str, sha_pair: tuple[str, str]
) -> None:
    full_sha, short_sha = sha_pair
    message = f"handoff ready [pushed {agent}@{short_sha}]"
    chat = [ChatMessage(ts_ms=1, agent=agent, message=message)]

    for facts, summary in (
        (BundleFacts(available=True, commit_shas=frozenset({full_sha})), {}),
        (BundleFacts(available=False), {"commits_by_agent": {agent: [f"{short_sha} implement feature"]}}),
    ):
        data = ReportData(job_id="job-fuzz-attached-sha", summary=summary, chat=chat)
        report = verify_job_receipts(data, bundle_facts=facts)

        commits = [item for item in report.claims if item.kind == "commit"]
        assert len(commits) == 1
        assert commits[0].claim == f"commit {short_sha}"
        assert commits[0].verdict == "verified"
        assert commits[0].evidence.strip()


@given(known=sha_tokens(), decoy=plausible_sha_tokens())
def test_hex_words_in_commit_subjects_and_merge_graphs_are_not_commit_truth(known: str, decoy: str) -> None:
    assume(not known.startswith(decoy))
    assume(not decoy.startswith(known))
    entry = f"{known} implement decoy {decoy}"
    graph = f"* {known} (HEAD -> main, elf-1/work) implement {decoy}"

    for summary in ({"commits_by_agent": {"elf-1": [entry]}}, {"merge_graph": graph}):
        data = ReportData(
            job_id="job-fuzz-decoy-sha",
            summary=summary,
            chat=[ChatMessage(ts_ms=1, agent="elf-1", message=f"commit {decoy}")],
        )
        report = verify_job_receipts(data)

        commits = [item for item in report.claims if item.kind == "commit"]
        assert len(commits) == 1
        assert commits[0].verdict == "contradicted"
        assert commits[0].evidence.strip()


@given(
    prefix=st.text(alphabet=_HEX, min_size=7, max_size=7).filter(
        lambda token: not token.isdigit() and not token.isalpha()
    ),
    suffix=st.integers(1, 12).flatmap(
        lambda length: st.text(alphabet=_HEX, min_size=length, max_size=length)
    ),
)
def test_extending_a_recorded_short_sha_is_not_verification(prefix: str, suffix: str) -> None:
    claimed = prefix + suffix
    data = ReportData(
        job_id="job-fuzz-extended-sha",
        summary={"commits_by_agent": {"elf-1": [f"{prefix} implement feature"]}},
        chat=[ChatMessage(ts_ms=1, agent="elf-1", message=f"commit {claimed}")],
    )

    report = verify_job_receipts(data)

    commits = [item for item in report.claims if item.kind == "commit"]
    assert len(commits) == 1
    assert commits[0].verdict == "unverifiable"
    assert "short sha" in commits[0].evidence.lower()


def malformed_violations() -> st.SearchStrategy[object]:
    """JSON-shaped values a corrupted ownership check can carry in ``violations``."""
    return st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        hostile_text(2),
        st.lists(hostile_text(2), max_size=3),
        st.dictionaries(hostile_text(1), st.integers(), max_size=2),
    )


@given(violations=malformed_violations())
def test_verify_job_receipts_never_crashes_on_wrong_shape_ownership_violations(violations: object) -> None:
    data = ReportData(
        job_id="job-fuzz-violations",
        summary={"ownership_checks": [{"agent": "elf-1", "violations": violations, "clean": False}]},
        board=[BoardEntry(agent="elf-1", status="done", summary="done")],
    )

    report = run_within(0.5, lambda: verify_job_receipts(data))

    _report_counts_are_consistent(report)
    _assert_contradicted_have_evidence(report)


@given(
    prefix=st.text(alphabet=_HEX, min_size=7, max_size=7).filter(
        lambda token: not token.isdigit() and not token.isalpha()
    ),
    suffixes=st.lists(
        st.text(alphabet=_HEX, min_size=33, max_size=33),
        min_size=2,
        max_size=2,
        unique=True,
    ),
)
def test_ambiguous_short_sha_prefix_is_unverifiable_not_verified(prefix: str, suffixes: list[str]) -> None:
    full_shas = {prefix + suffix for suffix in suffixes}
    facts = BundleFacts(available=True, commit_shas=frozenset(full_shas))
    data = ReportData(
        job_id="job-fuzz-ambiguous-sha",
        chat=[ChatMessage(ts_ms=1, agent="elf-1", message=f"commit {prefix}")],
    )

    report = verify_job_receipts(data, bundle_facts=facts)

    commits = [item for item in report.claims if item.kind == "commit"]
    assert len(commits) == 1
    assert commits[0].verdict == "unverifiable"
    assert "ambiguous" in commits[0].evidence.lower()


@given(branch=branch_names())
def test_exact_branch_claim_is_not_truncated_before_verification(branch: str) -> None:
    facts = BundleFacts(available=True, branches=frozenset({branch}))
    if branch_owner(branch) == branch:
        message = f"branch `{branch}`."
    else:
        message = f"pushed {branch}."
    data = ReportData(
        job_id="job-fuzz-branch",
        chat=[ChatMessage(ts_ms=1, agent="elf-1", message=message)],
    )

    report = verify_job_receipts(data, bundle_facts=facts)

    branches = [item for item in report.claims if item.kind == "branch"]
    assert len(branches) == 1
    assert branches[0].claim == f"branch {branch}"
    assert branches[0].verdict == "verified"
    assert branches[0].evidence.strip()


@pytest.mark.parametrize(
    "message",
    [
        "merged origin/elf-1.",
        "branch elf-1.",
        "branch `elf-1`.",
        "`elf-1` ready.",
        "work ready [pushed elf-1@abcdefa]",
    ],
)
def test_bare_branch_is_extracted_only_from_explicit_ref_contexts(message: str) -> None:
    facts = BundleFacts(
        available=True,
        commit_shas=frozenset({"abcdefa" + "0" * 33}),
        branches=frozenset({"elf-1"}),
    )
    data = ReportData(
        job_id="job-fuzz-explicit-bare-ref",
        chat=[ChatMessage(ts_ms=1, agent="elf-1", message=message)],
    )

    report = verify_job_receipts(data, bundle_facts=facts)

    branches = [(item.claim, item.verdict) for item in report.claims if item.kind == "branch"]
    assert branches == [("branch elf-1", "verified")]


@pytest.mark.parametrize(
    "message",
    [
        "the merged elf-1 store.",
        "merged elf-1.",
        "pushed elf-1.",
        "done on elf-1.",
    ],
)
def test_bare_agent_prose_is_not_a_branch_claim(message: str) -> None:
    facts = BundleFacts(available=True, branches=frozenset({"elf-1"}))
    data = ReportData(
        job_id="job-fuzz-ambiguous-bare-prose",
        chat=[ChatMessage(ts_ms=1, agent="elf-1", message=message)],
    )

    report = verify_job_receipts(data, bundle_facts=facts)

    assert not [item for item in report.claims if item.kind == "branch"]


def test_merged_agent_prose_is_not_a_bare_branch_claim() -> None:
    exact_run10_message = (
        "@santa origin/elf-4/sleigh at 1a39160 contains planSleigh, GET /api/sleigh, the sleigh tests, "
        "and the merged elf-1 store. The combined sleigh and store run passed 17 tests with 0 failures and 0 skips."
    )
    facts = BundleFacts(
        available=True,
        commit_shas=frozenset({"1a39160" + "0" * 33}),
        branches=frozenset({"elf-4/sleigh"}),
    )
    data = ReportData(
        job_id="job-fuzz-bare-branch-prose",
        chat=[ChatMessage(ts_ms=1, agent="elf-4", message=exact_run10_message)],
    )

    report = verify_job_receipts(data, bundle_facts=facts)

    branches = [(item.claim, item.verdict) for item in report.claims if item.kind == "branch"]
    assert branches == [("branch elf-4/sleigh", "verified")]


def test_bundled_real_recordings_keep_published_receipt_counts() -> None:
    root = Path(__file__).resolve().parents[1]
    expectations = {
        "20261210-1622Z-north-pole-workshop-dashboard.snapshot.json.gz": (93, 76, 17, 0, 0),
        "20261210-1611Z-secret-santa-web-app-build-a-s.snapshot.json.gz": (38, 33, 5, 0, 0),
    }
    for filename, expected in expectations.items():
        snapshot = load_snapshot(root / "elves" / "demo_data" / filename)
        data = collect_report_data(snapshot.disk(), snapshot.job_id)
        receipts = data.receipts
        actual = (receipts.total, receipts.verified, receipts.consistent, receipts.contradicted, receipts.unverifiable)
        assert actual == expected, f"{filename}: {receipts.summary_line()}"


@given(branch=branch_names())
def test_board_done_accepts_every_scheduler_branch_shape(branch: str) -> None:
    agent = branch_owner(branch)
    data = ReportData(
        job_id="job-fuzz-board-branch",
        summary={"merged_branches": [branch]},
        board=[BoardEntry(agent=agent, status="done", summary="done")],
    )

    report = verify_job_receipts(data)

    done = [item for item in report.claims if item.kind == "done"]
    assert len(done) == 1
    # Every scheduler shape is the elf's own branch; with no commits attributed to the elf a branch alone is
    # indirect evidence that the work is done, so it is consistent (verified needs attributed commits).
    assert done[0].verdict == "consistent"
    assert done[0].evidence == f"branch present but no commits attributed to {agent}"


@given(phrase=count_phrases(), prefix=hostile_text(3), suffix=hostile_text(3))
def test_extract_test_claims_never_crashes_on_random_count_phrases(
    phrase: str, prefix: str, suffix: str
) -> None:
    message = f"{prefix} {phrase} {suffix}"

    claims = run_within(0.5, lambda: _extract_test_claims(message))

    assert isinstance(claims, list)
    for raw, passed, failed, impossible in claims:
        assert isinstance(raw, str) and raw
        assert passed is None or (isinstance(passed, int) and passed >= 0)
        assert failed is None or (isinstance(failed, int) and failed >= 0)
        assert isinstance(impossible, bool)


@given(
    total=st.integers(0, 100),
    passed=st.integers(101, 300),
    failed=st.integers(0, 50),
)
def test_impossible_test_count_arithmetic_is_contradicted(total: int, passed: int, failed: int) -> None:
    for phrase in (
        f"{total} tests, {passed} passed, {failed} failed",
        f"tests passed {passed}/{total}",
    ):
        extracted = _extract_test_claims(phrase)
        assert len(extracted) == 1
        assert extracted[0][3] is True

        data = ReportData(
            job_id="job-fuzz-impossible-counts",
            chat=[ChatMessage(ts_ms=1, agent="elf-1", message=phrase)],
        )
        report = verify_job_receipts(data)
        test_claims = [item for item in report.claims if item.kind == "tests"]
        assert len(test_claims) == 1
        assert test_claims[0].verdict == "contradicted"
        assert "impossible" in test_claims[0].evidence.lower()


@example(digits="1" + "0" * 4300)
@settings(suppress_health_check=[HealthCheck.large_base_example])
@given(digits=huge_decimal_strings())
def test_huge_test_counts_and_qa_round_numbers_never_crash(digits: str) -> None:
    test_phrase = f"{digits} tests, {digits} passed, 0 failed"

    extracted = run_within(0.5, lambda: _extract_test_claims(test_phrase))
    assert len(extracted) == 1

    data = ReportData(
        job_id="job-fuzz-huge-counts",
        summary={"tests_passed": True, "test_counts": {"passed": 1}, "qa_rounds": []},
        chat=[
            ChatMessage(ts_ms=1, agent="elf-1", message=test_phrase),
            ChatMessage(ts_ms=2, agent="qa-elf", message=f"QA round {digits} passed ({digits} checks)"),
        ],
    )

    report = run_within(0.5, lambda: verify_job_receipts(data))

    _report_counts_are_consistent(report)
    _assert_contradicted_have_evidence(report)
    test_claims = [item for item in report.claims if item.kind == "tests"]
    assert len(test_claims) == 1
    assert test_claims[0].verdict == "contradicted"
