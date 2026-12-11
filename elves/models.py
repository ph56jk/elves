"""Shared data models for Elves."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TaskSpec(BaseModel):
    id: str
    agent: str
    title: str
    instructions: str
    owns: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)  # task ids that must complete before this task starts
    provides: str = ""  # what this task hands to the elves that depend on it


class IntegrationConfig(BaseModel):
    install: str = "npm install"
    test: str = "npm test"
    start: str = "npm start"
    port: int = 3000


class WorkshopPlan(BaseModel):
    summary: str
    contract: str
    tasks: list[TaskSpec]
    integration: IntegrationConfig = Field(default_factory=IntegrationConfig)


class ChatMessage(BaseModel):
    ts_ms: int
    agent: str
    message: str
    mentions: list[str] = Field(default_factory=list)


class BoardEntry(BaseModel):
    agent: str
    status: str
    summary: str = ""
    updated_ms: int = 0
    task_id: str | None = None
    title: str | None = None
    brain: str | None = None


class LogEvent(BaseModel):
    ts_ms: int
    agent: str
    tool: str = ""
    duration_ms: int = 0
    ok: bool = True
    args: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    kind: str = "tool"


class SandboxUsage(BaseModel):
    """How long one Archil sandbox ran: the input of the cost estimate in ``elves.cost``.

    ``ended_ms`` is ``None`` while the sandbox is still running. ``keep_alive_seconds`` is extra time the sandbox
    may stay up after the run (Santa's demo keep-alive); it is estimated separately because it has not happened yet.
    """

    agent: str
    sandbox_id: str = ""
    vcpu: int = 2
    mem_mib: int = 4096
    started_ms: int
    ended_ms: int | None = None
    max_ttl_seconds: int | None = None
    keep_alive_seconds: int = 0


class JobMetadata(BaseModel):
    job_id: str
    task: str
    created_at: str
    mode: str = "mock"
    elves_count: int = 2
    status: str = "running"
    app_url: str | None = None
    santa_sandbox_id: str | None = None
    duration_seconds: float | None = None
    tests_passed: bool | None = None
    report_url: str | None = None
    team: dict[str, str] = Field(default_factory=dict)
    contained_brains: list[str] = Field(default_factory=list)
    dashboard_url: str | None = None
    sandboxes: list[SandboxUsage] = Field(default_factory=list)
    wave: int = 0  # the scheduler wave the elves are working on (1-based); 0 before the WORK phase
    task_states: dict[str, str] = Field(default_factory=dict)  # task id -> pending|running|completed|failed|blocked
    repo_info: dict[str, Any] | None = None
    source_issue: dict[str, Any] | None = None
    reviews: list[dict[str, Any]] = Field(default_factory=list)


class RunResult(BaseModel):
    job_id: str
    status: str
    app_url: str | None = None
    santa_sandbox_id: str | None = None
    duration_seconds: float = 0.0
    tests_passed: bool | None = None
    test_output: str = ""
    elf_results: dict[str, Any] = Field(default_factory=dict)
    merged_branches: list[str] = Field(default_factory=list)
    error: str | None = None
    report_url: str | None = None
    step_timings: dict[str, float] = Field(default_factory=dict)
    merge_conflicts: list[str] = Field(default_factory=list)
    heal_rounds: int = 0
    integration_heal_rounds: int = 0
    qa_heal_rounds: int = 0
    sandboxes_used: int = 0
    spawn_mode: str = "create"
    bundle_key: str | None = None
    ownership_checks: list[dict[str, Any]] = Field(default_factory=list)
    commits_by_agent: dict[str, list[str]] = Field(default_factory=dict)
    plan_attempts: list[dict[str, Any]] = Field(default_factory=list)  # one entry per planning call
    dashboard_url: str | None = None
    keep_alive_minutes: int = 0  # how long Santa's sandbox (app + dashboard) stays up after the run; 0 = deleted
    sandbox_usage: list[SandboxUsage] = Field(default_factory=list)
    test_counts: dict[str, int] | None = None
    merge_graph: str = ""
    cost_usd: float | None = None
    keep_alive_cost_usd: float = 0.0
    sandbox_minutes: float = 0.0
    qa_rounds: list[dict[str, Any]] = Field(default_factory=list)  # one entry per QA elf round, as in summary.json
    repo_info: dict[str, Any] | None = None
    source_issue: dict[str, Any] | None = None
    reviews: list[dict[str, Any]] = Field(default_factory=list)
