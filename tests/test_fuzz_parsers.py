"""Hypothesis property tests for Elves parsers that ingest agent-controlled text and JSON."""

from __future__ import annotations

import json
import math
import time
from typing import Any

import pytest

pytest.importorskip("hypothesis")

from hypothesis import given, strategies as st
from pydantic import ValidationError

from elves.acceptance import Check, CheckSyntaxError, checks_from_markdown, parse_check
from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.report_visuals import format_test_counts, parse_test_counts
from elves.santa import PlanningError, _loads_loose, extract_structured_json, validate_plan
from elves.task_loader import resolve_task
from fuzz_strategies import hostile_text, json_values, run_within


# ----------------------------------------------------------------------------- Santa plan parsing & validation


@given(text=hostile_text())
def test_loads_loose_never_crashes_or_hangs(text: str) -> None:
    def call() -> Any:
        try:
            return _loads_loose(text)
        except PlanningError:
            return None

    run_within(0.5, call)


@given(text=hostile_text())
def test_extract_structured_json_only_returns_dict_or_planning_error(text: str) -> None:
    def call() -> None:
        try:
            out = extract_structured_json(text)
        except PlanningError:
            return
        assert isinstance(out, dict)

    run_within(0.5, call)


@given(payload=json_values())
def test_extract_structured_json_handles_wrong_shape_envelopes(payload: Any) -> None:
    raw = json.dumps(payload, allow_nan=True)

    def call() -> None:
        try:
            out = extract_structured_json(raw)
        except PlanningError:
            return
        assert isinstance(out, dict)

    run_within(0.5, call)


@given(
    summary=hostile_text(4),
    contract=hostile_text(6),
    task_id=hostile_text(3),
    agent=hostile_text(2),
    title=hostile_text(3),
    instructions=hostile_text(4),
    owns=st.lists(hostile_text(3), max_size=5),
    depends_on=st.lists(hostile_text(3), max_size=5),
    provides=hostile_text(3),
    install=hostile_text(3),
    test_cmd=hostile_text(3),
    start_cmd=hostile_text(3),
    port=st.integers(min_value=-1000, max_value=100_000),
    elves_count=st.one_of(st.just("auto"), st.integers(min_value=-5, max_value=25), st.booleans()),
    require_handoff=st.booleans(),
)
def test_validate_plan_never_crashes_on_hostile_fields(
    summary: str,
    contract: str,
    task_id: str,
    agent: str,
    title: str,
    instructions: str,
    owns: list[str],
    depends_on: list[str],
    provides: str,
    install: str,
    test_cmd: str,
    start_cmd: str,
    port: int,
    elves_count: int | str | bool,
    require_handoff: bool,
) -> None:
    plan = WorkshopPlan(
        summary=summary,
        contract=contract,
        tasks=[
            TaskSpec(
                id=task_id,
                agent=agent,
                title=title,
                instructions=instructions,
                owns=owns,
                depends_on=depends_on,
                provides=provides,
            )
        ],
        integration=IntegrationConfig(install=install, test=test_cmd, start=start_cmd, port=port),
    )

    def call() -> None:
        problems = validate_plan(plan, elves_count, require_handoff=require_handoff)
        assert isinstance(problems, list)
        assert all(isinstance(p, str) for p in problems)

    run_within(0.5, call)


@given(payload=json_values())
def test_workshop_plan_model_validate_only_returns_model_or_validation_error(payload: Any) -> None:
    try:
        plan = WorkshopPlan.model_validate(payload)
    except ValidationError:
        return
    assert isinstance(plan, WorkshopPlan)


# ----------------------------------------------------------------------------- Test count parsing (incl. ReDoS check)


@given(text=hostile_text())
def test_parse_test_counts_returns_none_or_clean_counts_fast(text: str) -> None:
    counts = run_within(0.25, lambda: parse_test_counts(text))
    if counts is not None:
        assert set(counts) == {"passed", "failed", "skipped", "total"}
        assert all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in counts.values())


@given(
    passed=st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), hostile_text(2)),
    failed=st.one_of(st.none(), st.booleans(), st.integers(), hostile_text(2)),
    skipped=st.one_of(st.none(), st.integers(), hostile_text(2)),
    extra=json_values(4),
)
def test_format_test_counts_handles_wrong_shape_values(passed: Any, failed: Any, skipped: Any, extra: Any) -> None:
    if isinstance(passed, float) and (math.isnan(passed) or math.isinf(passed)):
        payload: Any = {"passed": passed, "failed": failed, "skipped": skipped, "extra": extra}
    else:
        payload = {"passed": passed, "failed": failed, "skipped": skipped, "extra": extra}
    try:
        out = format_test_counts(payload)
    except (TypeError, ValueError, OverflowError):
        return
    assert isinstance(out, str)


@pytest.mark.parametrize(
    "adversarial",
    [
        "Tests: " + " , " * 4000 + "end",
        "===" + " 1 passed," * 1500 + " in 1.0s ===",
        ("\t" * 5000) + "# pass 1\n" * 200,
        ("ok 1 " + ("# skip " * 2000)) + "\n",
    ],
)
def test_parse_test_counts_no_quadratic_blowup_on_adversarial_lines(adversarial: str) -> None:
    started = time.perf_counter()
    parse_test_counts(adversarial)
    # Generous bound for slow CI runners; a quadratic blowup on these inputs takes far longer.
    assert time.perf_counter() - started < 2.0


# ----------------------------------------------------------------------------- Task loader & acceptance parser


@given(text=hostile_text())
def test_resolve_task_inline_never_crashes(text: str) -> None:
    try:
        out = resolve_task(text, None)
    except ValueError:
        return
    assert out == text.strip() and bool(out)


@given(line=hostile_text())
def test_parse_check_only_returns_check_or_syntax_error_fast(line: str) -> None:
    def call() -> None:
        try:
            check = parse_check(line)
        except CheckSyntaxError:
            return
        assert isinstance(check, Check)

    run_within(0.25, call)


@given(markdown=hostile_text())
def test_checks_from_markdown_only_returns_list_or_syntax_error_fast(markdown: str) -> None:
    def call() -> None:
        try:
            checks = checks_from_markdown(markdown)
        except CheckSyntaxError:
            return
        assert isinstance(checks, list)
        assert all(isinstance(c, Check) for c in checks)

    run_within(0.25, call)
