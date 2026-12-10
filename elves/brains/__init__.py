"""Brain adapter registry and ``--team`` parsing helpers."""

from __future__ import annotations

from .base import AuthStatus, BrainAdapter, BrainEvent, BrainInvocation, filter_env
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .devin import DevinAdapter
from .pi import PiAdapter

ADAPTERS: dict[str, BrainAdapter] = {
    "claude": ClaudeAdapter(),
    "codex": CodexAdapter(),
    "devin": DevinAdapter(),
    "pi": PiAdapter(),
}


def get_adapter(name: str) -> BrainAdapter:
    """Return one adapter by case-insensitive name, raising a clean error for unknown brains."""
    key = name.strip().lower()
    try:
        return ADAPTERS[key]
    except KeyError as exc:
        known = ", ".join(sorted(ADAPTERS))
        raise ValueError(f"unknown brain {name!r}; expected one of: {known}") from exc


def list_adapters(*, include_disabled: bool = True) -> list[BrainAdapter]:
    """Return registered adapters in registry order, optionally filtering to enabled ones."""
    adapters = list(ADAPTERS.values())
    return adapters if include_disabled else [adapter for adapter in adapters if adapter.enabled]


def list_enabled_adapters() -> list[BrainAdapter]:
    """Return only adapters enabled by project policy."""
    return list_adapters(include_disabled=False)


def _require_enabled_adapter(name: str) -> BrainAdapter:
    adapter = get_adapter(name)
    if not adapter.enabled:
        reason = adapter.disabled_reason or "disabled by policy"
        raise ValueError(f"brain {adapter.name!r} is not enabled: {reason}")
    return adapter


def parse_team_spec(spec: str, *, max_elves: int = 19) -> list[str]:
    """Expand a comma-separated brain team specification such as ``claude:2,codex:2``."""
    if not spec or not spec.strip():
        raise ValueError("team specification cannot be empty")
    if max_elves < 1:
        raise ValueError("max_elves must be positive")
    team: list[str] = []
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError("team specification contains an empty entry")
        name, separator, count_text = part.partition(":")
        name = name.strip().lower()
        _require_enabled_adapter(name)  # validate existence and enabled policy before counting
        if not separator:
            count = 1
        else:
            try:
                count = int(count_text.strip())
            except ValueError as exc:
                raise ValueError(f"invalid count for brain {name!r}: {count_text!r}") from exc
            if count <= 0:
                raise ValueError(f"count for brain {name!r} must be positive")
        team.extend([name] * count)
    if not team:
        raise ValueError("team specification cannot be empty")
    if len(team) > max_elves:
        raise ValueError(f"team specification requests {len(team)} elves, above the maximum of {max_elves}")
    return team


def assign_team_brains(
    elves_count: int,
    team_spec: str | None = None,
    default_brain: str = "claude",
    *,
    max_elves: int = 19,
) -> dict[str, str]:
    """Assign one brain name to every ``elf-N`` in stable order."""
    if elves_count < 1:
        raise ValueError("elves_count must be positive")
    if elves_count > max_elves:
        raise ValueError(f"elves_count {elves_count} exceeds the maximum of {max_elves}")
    if team_spec is not None:
        team = parse_team_spec(team_spec, max_elves=max_elves)
        if len(team) != elves_count:
            raise ValueError(
                f"team specification implies {len(team)} elves but elves_count is {elves_count}"
            )
    else:
        default = default_brain.strip().lower()
        _require_enabled_adapter(default)
        team = [default] * elves_count
    return {f"elf-{index}": brain for index, brain in enumerate(team, start=1)}


__all__ = [
    "ADAPTERS",
    "AuthStatus",
    "BrainAdapter",
    "BrainEvent",
    "BrainInvocation",
    "ClaudeAdapter",
    "CodexAdapter",
    "DevinAdapter",
    "PiAdapter",
    "assign_team_brains",
    "filter_env",
    "get_adapter",
    "list_adapters",
    "list_enabled_adapters",
    "parse_team_spec",
]
