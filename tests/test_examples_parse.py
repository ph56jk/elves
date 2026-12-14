"""Every ``examples/*.md`` parses with the task-file loader and the acceptance-check parser.

The task files are the product's demo material: a syntax slip in one of them is only visible when a user
runs the example, so these tests parse each file exactly the way ``elves run`` and ``elves bench`` do.
They also check that the suggested work-package tables are well-formed ownership splits (non-overlapping
files, real acyclic dependencies) and that the pomodoro example's acceptance arithmetic is consistent —
all offline, nothing here runs an example app.
"""

from pathlib import Path
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from elves.acceptance import checks_from_markdown
from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.santa import validate_plan
from elves.task_loader import MAX_TASK_FILE_CHARS, resolve_task

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples"
EXAMPLES = sorted(EXAMPLES_DIR.glob("*.md"))

NEW_EXAMPLES = ("markdown-notes.md", "pomodoro-timer.md", "bookmarks-api.md")


def _load(example: Path) -> str:
    return resolve_task(None, example)


# ----------------------------------------------------------------------------- loader and acceptance parser


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_every_example_loads_with_the_task_file_loader(example):
    text = _load(example)

    assert text == example.read_text(encoding="utf-8").strip()
    assert len(text) <= MAX_TASK_FILE_CHARS
    assert text.startswith("# ")


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_every_examples_acceptance_block_parses(example):
    checks = checks_from_markdown(_load(example))

    assert len(checks) >= 8, f"{example.name}: a real acceptance block has more than a handful of checks"
    methods = {check.method for check in checks}
    assert methods - {"GET", "HEAD", "OPTIONS"}, f"{example.name}: the checks never change state"


def test_the_three_new_examples_are_present_and_parse():
    by_name = {p.name: p for p in EXAMPLES}

    for name in NEW_EXAMPLES:
        assert name in by_name, f"{name} is missing from examples/"
        checks = checks_from_markdown(_load(by_name[name]))
        assert len(checks) >= 15, f"{name}: expected a thorough acceptance block"


# ----------------------------------------------------------------------------- suggested work-package tables


def _section(text: str, pattern: str) -> str | None:
    match = re.search(rf"^## {pattern}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return match.group(1) if match else None


def _packages(text: str) -> dict[str, dict]:
    """The rows of a ``## Suggested work packages`` table: ``{id: {"owns": [...], "depends_on": [...]}}``."""
    section = _section(text, r"Suggested work packages[^\n]*")
    if section is None:
        return {}
    packages: dict[str, dict] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 3 or not cells[0].startswith("`"):
            continue
        packages[cells[0].strip("`")] = {
            "owns": re.findall(r"`([^`]+)`", cells[1]),
            "depends_on": [] if cells[2] == "none" else re.findall(r"`([^`]+)`", cells[2]),
        }
    return packages


TABLED = [p for p in EXAMPLES if _packages(resolve_task(None, p))]
TABLED_IDS = [p.name for p in TABLED]


def test_the_examples_with_ownership_tables_include_the_three_new_ones():
    names = set(TABLED_IDS)
    for name in NEW_EXAMPLES:
        assert name in names, f"{name} has no '## Suggested work packages' table"
    # the format already existed: holiday-split and advent-calendar use the same table shape
    assert {"holiday-split.md", "advent-calendar.md"} <= names


@pytest.mark.parametrize("example", TABLED, ids=TABLED_IDS)
def test_work_package_tables_are_well_formed_ownership_splits(example):
    packages = _packages(_load(example))

    assert len(packages) >= 2, f"{example.name}: a split needs at least two packages"
    for package_id, package in packages.items():
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", package_id), f"{example.name}: bad package id {package_id!r}"
        assert package["owns"], f"{example.name}: {package_id} owns no files"
        assert package_id not in package["depends_on"], f"{example.name}: {package_id} depends on itself"
        unknown = set(package["depends_on"]) - set(packages)
        assert not unknown, f"{example.name}: {package_id} depends on unknown {sorted(unknown)}"
        for path in package["owns"]:
            assert not path.startswith("/") and ".." not in path.split("/"), f"{example.name}: bad path {path!r}"


@pytest.mark.parametrize("example", TABLED, ids=TABLED_IDS)
def test_owned_files_never_overlap_and_package_json_has_exactly_one_owner(example):
    packages = _packages(_load(example))
    owned = [(package_id, path) for package_id, package in packages.items() for path in package["owns"]]

    for i, (owner_a, a) in enumerate(owned):
        for owner_b, b in owned[i + 1:]:
            overlap = a == b or a.startswith(b + "/") or b.startswith(a + "/")
            assert not overlap, f"{example.name}: {owner_a} owns {a!r} and {owner_b} owns {b!r}"
    package_json_owners = sorted(owner for owner, path in owned if path == "package.json")
    assert len(package_json_owners) == 1, f"{example.name}: package.json owners are {package_json_owners}"
    for package_id, package in packages.items():
        assert any(path.startswith("tests/") for path in package["owns"]), (
            f"{example.name}: {package_id} owns no test file, but the example asks for tests for every package"
        )


@pytest.mark.parametrize("example", TABLED, ids=TABLED_IDS)
def test_the_suggested_split_is_a_plan_that_passes_santas_validation(example):
    text = _load(example)
    packages = _packages(text)
    section_title = re.search(r"^## Suggested work packages \((\d+) elves\)", text, re.M)
    assert section_title, f"{example.name}: the table header does not name the team size"
    elves = int(section_title.group(1))
    assert len(packages) == elves, f"{example.name}: {len(packages)} packages for {elves} elves"
    tasks = [
        TaskSpec(
            id=package_id,
            agent=f"elf-{number}",
            title=f"the {package_id} package",
            instructions=f"Build the {package_id} package of {example.name}.",
            owns=package["owns"],
            depends_on=list(package["depends_on"]),
        )
        for number, (package_id, package) in enumerate(packages.items(), start=1)
    ]
    plan = WorkshopPlan(
        summary=f"Build {example.name} with the suggested split",
        contract="The API exposes health and JSON routes. The UI uses those endpoints and keeps errors readable.",
        tasks=tasks,
        integration=IntegrationConfig(install="npm install", test="npm test", start="npm start", port=3000),
    )

    assert validate_plan(plan, elves, require_package_json=True) == []


@pytest.mark.parametrize("example", TABLED, ids=TABLED_IDS)
def test_work_package_dependencies_are_acyclic_and_connected(example):
    packages = _packages(_load(example))

    def transitive(package_id: str, seen: tuple[str, ...] = ()) -> set[str]:
        assert package_id not in seen, f"{example.name}: dependency cycle {' -> '.join((*seen, package_id))}"
        found: set[str] = set()
        for dependency in packages[package_id]["depends_on"]:
            found |= {dependency} | transitive(dependency, (*seen, package_id))
        return found

    for package_id in packages:
        transitive(package_id)
    assert any(packages[p]["depends_on"] for p in packages), f"{example.name}: nothing to coordinate"
    # treating dependencies as undirected, the graph is one component: no package is left out of the split
    neighbours: dict[str, set[str]] = {p: set() for p in packages}
    for package_id, package in packages.items():
        for dependency in package["depends_on"]:
            neighbours[package_id].add(dependency)
            neighbours[dependency].add(package_id)
    seen: set[str] = set()
    stack = [next(iter(packages))]
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(neighbours[node])
    assert seen == set(packages), f"{example.name}: {sorted(set(packages) - seen)} disconnected"


# ----------------------------------------------------------------------------- pomodoro acceptance arithmetic


def _iso_seconds(moment: str) -> float:
    return datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _assertion_map(check):
    """``{(target, op): expected}`` for the comparison assertions of one check."""
    return {(a.target, a.op): a.expected for a in check.assertions if a.op and a.subject == "path"}


def test_pomodoro_timer_checks_have_consistent_arithmetic():
    example = EXAMPLES_DIR / "pomodoro-timer.md"
    checks = checks_from_markdown(_load(example))
    phase_lengths = {"work": 1500, "short-break": 300, "long-break": 900}
    state_checks = 0

    for check in checks:
        if check.method != "GET" or not check.path.startswith("/api/timer?"):
            continue
        now = parse_qs(urlsplit(check.path).query)["now"][0]
        assertions = _assertion_map(check)
        remaining = assertions.get((".timer.remainingSeconds", "=="))
        ends_at = assertions.get((".timer.endsAt", "=="))
        phase = assertions.get((".timer.phase", "=="))
        started = assertions.get((".timer.phaseStartedAt", "=="))
        if remaining is not None and isinstance(ends_at, str):
            state_checks += 1
            assert _iso_seconds(ends_at) - _iso_seconds(now) == remaining, (
                f"line {check.line_no}: endsAt - now should be remainingSeconds ({check.line})"
            )
        if isinstance(started, str) and isinstance(ends_at, str) and isinstance(phase, str):
            assert _iso_seconds(ends_at) - _iso_seconds(started) == phase_lengths[phase], (
                f"line {check.line_no}: the {phase} phase must last {phase_lengths[phase]}s ({check.line})"
            )

    assert state_checks >= 5, "the pomodoro example should pin exact countdown arithmetic"


def test_pomodoro_stop_summary_is_consistent_and_the_timer_is_left_stopped():
    example = EXAMPLES_DIR / "pomodoro-timer.md"
    checks = checks_from_markdown(_load(example))

    stops = [c for c in checks if c.method == "POST" and c.path == "/api/timer/stop" and c.status == "200"]
    (stop,) = stops
    assertions = _assertion_map(stop)
    pomodoros = assertions[(".summary.completedPomodoros", "==")]
    minutes = assertions[(".summary.workMinutes", "==")]
    assert minutes == 25 * pomodoros, "workMinutes is 25 times the completed pomodoros"

    # a GET after the stop proves the timer is idle again, so re-running the same checks starts clean
    after = checks[checks.index(stop) + 1:]
    idle = [
        check for check in after
        if check.method == "GET" and check.path.startswith("/api/timer?")
        and _assertion_map(check).get((".timer", "==")) is None
        and any(a.target == ".timer" and a.op == "==" for a in check.assertions)
    ]
    assert idle, "no GET /api/timer check after the stop proves the timer is stopped"
