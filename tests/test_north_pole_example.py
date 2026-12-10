"""examples/north-pole.md: its suggested work packages must form a valid Elves plan with real dependencies."""

from pathlib import Path
import json
import re

import pytest
import typer

from elves.cli import app
from elves.models import IntegrationConfig, TaskSpec, WorkshopPlan
from elves.santa import validate_plan
from elves.task_loader import resolve_task

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "north-pole.md"
TEXT = resolve_task(None, EXAMPLE)


def _section(title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", TEXT, re.S | re.M)
    assert match, f"north-pole.md has no '## {title}' section"
    return match.group(1)


def _packages() -> dict[str, dict]:
    packages: dict[str, dict] = {}
    for line in _section("Work packages").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not cells[0].startswith("`"):
            continue
        package_id = cells[0].strip("`")
        packages[package_id] = {
            "role": cells[1],
            "owns": re.findall(r"`([^`]+)`", cells[2]),
            "depends_on": re.findall(r"`([^`]+)`", cells[3]),
        }
    return packages


PACKAGES = _packages()


def _merge_rules() -> list[tuple[int, str, str]]:
    """``(team size, package to give away, receiving package)`` from the team-size section."""
    rules = re.findall(
        r"^- (\d+) elves: (?:also )?give `([a-z0-9-]+)` to the owner of `([a-z0-9-]+)`\.$",
        _section("Team size and team mix"),
        re.M,
    )
    return [(int(size), given, receiver) for size, given, receiver in rules]


def _plan_for(elves: int) -> WorkshopPlan:
    groups: dict[str, list[str]] = {package_id: [package_id] for package_id in PACKAGES}
    for size, given, receiver in _merge_rules():
        if elves <= size:
            owner = next(lead for lead, members in groups.items() if receiver in members)
            groups[owner] += groups.pop(given)
    tasks = []
    for number, (lead, members) in enumerate(groups.items(), start=1):
        tasks.append(
            TaskSpec(
                id=lead,
                agent=f"elf-{number}",
                title=" + ".join(PACKAGES[m]["role"] for m in members),
                instructions=f"Build the {', '.join(members)} package(s) from north-pole.md.",
                owns=[path for m in members for path in PACKAGES[m]["owns"]],
                depends_on=sorted({d for m in members for d in PACKAGES[m]["depends_on"]} - set(members)),
            )
        )
    return WorkshopPlan(
        summary="North Pole workshop dashboard",
        contract=_section("Module boundaries (CONTRACT.md must spell these out)"),
        tasks=tasks,
        integration=IntegrationConfig(install="npm install", test="npm test", start="npm start", port=3000),
    )


def _transitive_dependencies(package_id: str, seen: tuple[str, ...] = ()) -> set[str]:
    assert package_id not in seen, f"dependency cycle: {' -> '.join((*seen, package_id))}"
    found: set[str] = set()
    for dependency in PACKAGES[package_id]["depends_on"]:
        found |= {dependency} | _transitive_dependencies(dependency, (*seen, package_id))
    return found


def _longest_chain(package_id: str) -> int:
    return max((1 + _longest_chain(d) for d in PACKAGES[package_id]["depends_on"]), default=0)


def test_example_has_eight_packages_with_valid_ids_files_and_dependencies():
    assert len(PACKAGES) == 8
    for package_id, package in PACKAGES.items():
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", package_id)
        assert package["owns"], f"{package_id} owns no files"
        assert package_id not in package["depends_on"]
        assert set(package["depends_on"]) <= set(PACKAGES), f"{package_id} depends on an unknown package"


def test_dependencies_are_real_acyclic_and_rooted_in_the_data_layer():
    assert PACKAGES["store"]["depends_on"] == []
    direct_consumers = [p for p, package in PACKAGES.items() if "store" in package["depends_on"]]
    assert len(direct_consumers) >= 3, "the data layer must be consumed by several packages"
    for package_id in PACKAGES:
        if package_id != "store":
            assert PACKAGES[package_id]["depends_on"], f"{package_id} has no dependency, so nothing to coordinate"
            assert "store" in _transitive_dependencies(package_id)
    assert max(_longest_chain(p) for p in PACKAGES) >= 3, "dependencies should be layered, not flat"


@pytest.mark.parametrize("elves", [8, 7, 6])
def test_every_suggested_team_size_gives_a_plan_that_passes_santas_validation(elves):
    plan = _plan_for(elves)

    assert len(plan.tasks) == elves
    assert validate_plan(plan, elves, require_package_json=True) == []


def test_suggested_team_sizes_cover_six_to_eight_and_are_allowed_by_the_cli():
    sizes = {8} | {size for size, _, _ in _merge_rules()}
    run = typer.main.get_command(app).commands["run"]
    elves_option = next(param for param in run.params if "--elves" in param.opts)

    # Typer 0.29 keeps the range on the option; older click-based Typer keeps it on ``option.type``.
    bounds = elves_option if getattr(elves_option, "max", None) is not None else elves_option.type

    assert sizes == {6, 7, 8}
    assert "--elves 8" in TEXT
    assert bounds.min <= min(sizes) and max(sizes) <= bounds.max


def test_entry_points_are_owned_and_named_in_the_module_boundaries():
    owned = {path for package in PACKAGES.values() for path in package["owns"]}
    boundaries = _section("Module boundaries (CONTRACT.md must spell these out)")

    assert {"package.json", "server.js", "public/index.html", "src/store.js", "tests/e2e.test.js"} <= owned
    for path in sorted(owned):
        if re.fullmatch(r"(src/[^/]+|server)\.js", path) or path == "server.js":
            assert f"`{path}`" in boundaries, f"{path} is owned but its interface is not described"


def test_coordination_protocol_requires_announcing_and_checking_real_code():
    protocol = _section("How the team coordinates")

    for needle in (
        "READY store <commit>",
        "@mention",
        "git fetch origin <branch>",
        "git show origin/<branch>:<path>",
        "@<owner> confirmed <commit>",
        "Never copy, edit or commit a file you do not own",
        "never invent or pre-write messages",
        "must skip themselves when that file is missing",
    ):
        assert needle in protocol


def _example_json(route: str) -> dict:
    match = re.search(rf"`GET {re.escape(route)}` returns `(\{{.*?\}})`", TEXT)
    assert match, f"no example response for {route}"
    return json.loads(match.group(1))


def test_example_responses_are_internally_consistent():
    stats = _example_json("/api/stats")
    gifts = stats["gifts"]
    total = sum(gifts.values())
    assert stats["children"] == stats["nice"] + stats["naughty"]
    assert set(gifts) == {"queued", "building", "wrapped", "loaded"}
    assert stats["readyPercent"] == round(100 * (gifts["wrapped"] + gifts["loaded"]) / total)

    sleigh = _example_json("/api/sleigh?capacityKg=300")
    assert 50 <= sleigh["capacityKg"] <= 1000
    for trip in sleigh["trips"]:
        assert trip["totalKg"] <= sleigh["capacityKg"]
        offsets = [stop["utcOffset"] for stop in trip["stops"]]
        assert offsets == sorted(offsets, reverse=True)
