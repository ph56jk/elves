"""``is_reviewer_identity``: the read-only reviewer of a one-elf team is not a working elf."""

from __future__ import annotations

from elves.review import REVIEWER_IDENTITY_PREFIX, is_reviewer_identity, pick_reviewer


def test_one_elf_team_reviewer_is_a_reviewer_identity():
    reviewer, _brain = pick_reviewer("elf-1", "claude", {"elf-1": "claude"}, ["claude"])
    assert reviewer == f"{REVIEWER_IDENTITY_PREFIX}elf-1"
    assert is_reviewer_identity(reviewer)


def test_cross_brain_reviewer_without_a_matching_slot_is_a_reviewer_identity():
    reviewer, brain = pick_reviewer("elf-1", "claude", {"elf-1": "claude", "elf-2": "claude"}, ["claude", "codex"])
    assert (reviewer, brain) == ("reviewer-elf-1", "codex")
    assert is_reviewer_identity(reviewer)


def test_teammate_reviewers_and_other_agents_are_not_reviewer_identities():
    reviewer, _brain = pick_reviewer("elf-1", "claude", {"elf-1": "claude", "elf-2": "codex"}, ["claude", "codex"])
    assert reviewer == "elf-2"
    for name in ("elf-2", "elf-1", "santa", "qa-elf", "you", "", "elf-reviewer-1"):
        assert not is_reviewer_identity(name)
