"""Run one agent CLI session and return its checked, structured result.

Implements "Agent processes" of ``docs/plans/orchestrated-maid-runs.md``. An
adapter knows one CLI: how to call it and how to read what it printed. Everything
that must be the same for all of them is here.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import jsonschema

from maid_runner.core.command_supervision import (
    CommandOutcome,
    SupervisedResult,
    SupervisionUnavailableError,
    run_supervised_command,
)

SESSION_MARKER = "MAID_RUN_SESSION"
_ACTIVE_MANIFEST = "MAID_ACTIVE_MANIFEST"


class AgentRole(str, Enum):
    """What a session is for."""

    PLANNER = "planner"
    PLAN_REVIEWER = "plan_reviewer"
    TEST_AUTHOR = "test_author"
    TEST_REVIEWER = "test_reviewer"
    IMPLEMENTER = "implementer"
    IMPLEMENTATION_REVIEWER = "implementation_reviewer"

    @property
    def may_write(self) -> bool:
        """Whether sessions of this role change files. Reviewers never do."""
        return self in (
            AgentRole.PLANNER,
            AgentRole.TEST_AUTHOR,
            AgentRole.IMPLEMENTER,
        )


class AgentOutcome(str, Enum):
    """How a session ended."""

    COMPLETED = "completed"
    INVALID_RESULT = "invalid_result"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"
    USAGE_LIMIT = "usage_limit"
    UNAVAILABLE = "unavailable"
    UNPROVEN = "unproven"
    FAILED = "failed"


@dataclass(frozen=True)
class AgentRequest:
    """One session to run. ``None`` for model and effort means the CLI's default."""

    role: AgentRole
    prompt: str
    working_directory: Path
    result_schema: dict[str, Any]
    timeout_seconds: float
    model: str | None = None
    effort: str | None = None
    resume_session: str | None = None
    active_manifest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.role, AgentRole):
            raise ValueError("role must be an AgentRole")
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("a session needs a prompt")
        for name in ("model", "effort", "resume_session"):
            value = getattr(self, name)
            # A value like "--yolo" would become an option of the CLI.
            if value is not None and (
                not isinstance(value, str)
                or not value.strip()
                or value.startswith("-")
                or "\0" in value
            ):
                raise ValueError(f"{name} {value!r} is not usable")
        if self.resume_session is not None and not self.role.may_write:
            raise ValueError(f"a {self.role.value} always starts a fresh session")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        try:
            jsonschema.Draft202012Validator.check_schema(self.result_schema)
        except jsonschema.SchemaError as error:
            raise ValueError(f"invalid result_schema: {error.message}") from error


@dataclass(frozen=True)
class AgentCommand:
    """How to start one CLI. The prompt is passed on its standard input."""

    arguments: tuple[str, ...]
    environment: dict[str, str] = field(default_factory=dict)
    removed_environment: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentReply:
    """What an adapter found in the output of its CLI. ``None`` means not reported."""

    outcome: AgentOutcome
    result: Any = None
    session_id: str | None = None
    reported_model: str | None = None
    turns: int | None = None
    reported_cost: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class AgentSession:
    """A finished session. ``result`` is set only for COMPLETED."""

    agent: str
    role: AgentRole
    requested_model: str | None
    requested_effort: str | None
    outcome: AgentOutcome
    result: Any
    session_id: str | None
    reported_model: str | None
    turns: int | None
    reported_cost: float | None
    duration_seconds: float
    error: str | None


@runtime_checkable
class AgentAdapter(Protocol):
    """Knowledge about one agent CLI. It starts no process itself."""

    @property
    def name(self) -> str:
        """Name used in settings and records."""

    @property
    def can_resume(self) -> bool:
        """Whether a request may name an earlier session."""

    def command(self, request: AgentRequest, schema_path: Path) -> AgentCommand:
        """Return the call for this request. ``schema_path`` holds its schema."""

    def read_reply(self, exit_code: int | None, stdout: str, stderr: str) -> AgentReply:
        """Read the output. ``exit_code`` is None if the session was ended early."""


def run_agent(
    adapter: AgentAdapter,
    request: AgentRequest,
    record_directory: Path,
    should_stop: Callable[[], bool] | None = None,
) -> AgentSession:
    """Run one session and end all of its processes before returning.

    After UNPROVEN some of them may still run, so nothing else may start in the
    same worktree. Prompt, schema and output are kept in ``record_directory``, which must exist
    and be used once. A result that does not match the schema is never returned.
    """
    if request.resume_session is not None and not adapter.can_resume:
        raise ValueError(f"{adapter.name} cannot resume a session")
    # The CLI runs in another folder, where a relative path would be a different one.
    record_directory = record_directory.absolute()
    schema_path = record_directory / "schema.json"
    _write_new(record_directory / "prompt.md", request.prompt)
    _write_new(schema_path, json.dumps(request.result_schema, indent=2) + "\n")
    command = adapter.command(request, schema_path)
    try:
        run = run_supervised_command(
            command.arguments,
            cwd=request.working_directory,
            environment=_environment(request, command),
            timeout=request.timeout_seconds,
            stdin=request.prompt,
            stdout_path=record_directory / "stdout.txt",
            stderr_path=record_directory / "stderr.txt",
            should_stop=should_stop,
        )
    except SupervisionUnavailableError as reason:
        run = SupervisedResult(
            CommandOutcome.NOT_STARTED, None, "", "", 0.0, str(reason)
        )
    reply = adapter.read_reply(run.exit_code, run.stdout, run.stderr)
    outcome, result, error = _judge(request, run, reply)
    return AgentSession(
        agent=adapter.name,
        role=request.role,
        requested_model=request.model,
        requested_effort=request.effort,
        outcome=outcome,
        result=result,
        session_id=reply.session_id,
        reported_model=reply.reported_model,
        turns=reply.turns,
        reported_cost=reply.reported_cost,
        duration_seconds=run.duration_seconds,
        error=error,
    )


def _judge(
    request: AgentRequest, run: SupervisedResult, reply: AgentReply
) -> tuple[AgentOutcome, Any, str | None]:
    if run.outcome is CommandOutcome.TIMED_OUT:
        return (
            AgentOutcome.TIMED_OUT,
            None,
            f"no answer within {request.timeout_seconds:g} seconds",
        )
    if run.outcome is CommandOutcome.STOPPED:
        return AgentOutcome.STOPPED, None, "the session was stopped"
    if run.outcome is CommandOutcome.NOT_STARTED:
        return AgentOutcome.UNAVAILABLE, None, run.error
    if run.outcome is CommandOutcome.UNPROVEN:
        return AgentOutcome.UNPROVEN, None, run.error
    if reply.outcome is not AgentOutcome.COMPLETED:
        return reply.outcome, None, reply.error or "the agent gave no reason"
    if run.exit_code != 0:
        return AgentOutcome.FAILED, None, f"the agent exited with {run.exit_code}"
    # The CLI's own schema check is not relied on.
    validator = jsonschema.Draft202012Validator(request.result_schema)
    problem = next(iter(validator.iter_errors(reply.result)), None)
    if problem is not None:
        return (
            AgentOutcome.INVALID_RESULT,
            None,
            f"{problem.json_path}: {problem.message}"[:500],
        )
    return AgentOutcome.COMPLETED, reply.result, None


def _environment(request: AgentRequest, command: AgentCommand) -> dict[str, str]:
    # GIT_ variables can redirect git to another repository.
    environment: Mapping[str, str] = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith("GIT_")
        and name != _ACTIVE_MANIFEST
        and name not in command.removed_environment
    }
    environment = {**environment, **command.environment}
    environment[SESSION_MARKER] = request.role.value
    if request.role.may_write and request.active_manifest is not None:
        environment[_ACTIVE_MANIFEST] = request.active_manifest
    return environment


def _write_new(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
