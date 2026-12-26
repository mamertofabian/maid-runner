"""Sessions and commands of one orchestrated run, with the checks around them.

Implements the comparison after every session in "Roles and sessions", the limits,
and the history of "Storage and recovery" in
``docs/plans/orchestrated-maid-runs.md``. Every phase of a run uses it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from maid_runner.core.command_supervision import CommandOutcome
from maid_runner.orchestration.agent_session import (
    AgentAdapter,
    AgentOutcome,
    AgentRequest,
    AgentRole,
    AgentSession,
    run_agent,
)
from maid_runner.orchestration.driver_commands import (
    CommandRecord,
    DriverSettings,
    run_driver_command,
)
from maid_runner.orchestration.git_commands import GitError
from maid_runner.orchestration.role_settings import AgentSettings
from maid_runner.orchestration.run_model import BlockReason, RunLimits
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStoreError,
    StepEvent,
    StepEventKind,
)
from maid_runner.orchestration.session_changes import (
    Allowance,
    Guarded,
    SessionChanges,
    WorktreeState,
    capture_state,
    session_changes,
)
from maid_runner.orchestration.workspace import (
    RunWorkspace,
    WorkspaceError,
    head_commit,
)

_SESSION = "session"
_COMMAND = "command"


class RunBlockedError(Exception):
    """The run cannot go on. ``detail`` tells the person why."""

    def __init__(self, reason: BlockReason, detail: str) -> None:
        detail = _shown_text(detail)
        super().__init__(f"{reason.value}: {detail}")
        self.reason = reason
        self.detail = detail


class RunStoppedError(Exception):
    """The driver was asked to stop. The run keeps its state."""


@dataclass(frozen=True)
class RunContext:
    """What every step of a run needs. ``adapters`` maps agent names."""

    owner: RunOwner
    workspace: RunWorkspace
    agents: AgentSettings
    adapters: Mapping[str, AgentAdapter]
    driver: DriverSettings
    limits: RunLimits
    should_stop: Callable[[], bool] | None = None


@dataclass(frozen=True)
class SessionTask:
    """One piece of work for an agent, and what it may change."""

    role: AgentRole
    prompt: str
    result_schema: dict[str, Any]
    allowance: Allowance = Allowance()
    resume_session: str | None = None
    active_manifest: str | None = None


def stop_if_asked(context: RunContext) -> None:
    """Raise RunStoppedError if the driver was asked to stop.

    A process that ends before it notices the request keeps its result. Whatever starts
    something new asks here first.
    """
    if context.should_stop is not None and context.should_stop():
        raise RunStoppedError("stopped between two steps")


def run_session(context: RunContext, task: SessionTask) -> AgentSession:
    """Run a session and return it completed, with only allowed changes.

    A result that does not fit and a change that was not allowed each go back to a
    writer once. Raises RunBlockedError for everything else that is wrong, and
    RunStoppedError if the driver was asked to stop. RunStoreError if an earlier step
    is still open; close it only after a look at ``last_session_changes``.
    """
    _refuse_unsolved_violation(context)
    # Whatever a session of a reviewer may change is a mistake of the caller.
    if not task.role.may_write:
        task = replace(task, allowance=Allowance())
    before = _capture(context, BlockReason.ENVIRONMENT)
    corrected: set[str] = set()
    current = task
    while True:
        stop_if_asked(context)
        _check_limits(context)
        session, changes = _run_once(context, current, before)
        kind, problem = _judge(session, changes)
        if problem is None:
            return session
        if kind in corrected or (kind == "change" and not task.role.may_write):
            reason = (
                BlockReason.SCOPE_VIOLATION
                if kind == "change"
                else BlockReason.AGENT_UNAVAILABLE
            )
            raise RunBlockedError(reason, f"{task.role.value}: {problem}")
        corrected.add(kind)
        current = _correction(context, task, session, kind, problem)


def run_command(
    context: RunContext, purpose: str, command: tuple[str, ...]
) -> tuple[CommandRecord, str]:
    """Run a command in the worktree. Return its record and all of its output.

    Raises RunBlockedError if it could not run to its end. If its processes may still
    run, the step stays open as for a session.
    """
    stop_if_asked(context)
    _check_limits(context)
    intent = context.owner.record_intent(
        _COMMAND,
        {"purpose": purpose, "command": list(command), "commit": _head(context)},
    )
    output = context.owner.new_folder(f"gates/{intent.sequence:04}") / "output.txt"
    record = run_driver_command(
        command, context.workspace.path, output, context.driver, context.should_stop
    )
    if record.outcome is CommandOutcome.UNPROVEN:
        shown = " ".join(command)
        raise _still_running(context, f"the command {shown}", record.error)
    context.owner.record_result(
        _COMMAND,
        {
            "outcome": record.outcome.value,
            "exit_code": record.exit_code,
            "duration_seconds": record.duration_seconds,
        },
    )
    if record.outcome is CommandOutcome.STOPPED:
        raise RunStoppedError(f"stopped during {purpose}")
    if record.outcome is not CommandOutcome.COMPLETED:
        detail = f"{' '.join(command)}: {record.error or record.outcome.value}"
        raise RunBlockedError(BlockReason.ENVIRONMENT, detail)
    parts = (output, output.with_name(f"{output.name}.err"))
    try:
        text = "".join(part.read_text(errors="replace") for part in parts)
    except OSError as error:  # The command can remove or lock its own output.
        detail = f"the output of {' '.join(command)} cannot be read: {error}"
        raise RunBlockedError(BlockReason.ENVIRONMENT, detail) from error
    return record, text


def _head(context: RunContext) -> str:
    """Return the commit that a command starts on, or nothing if git cannot say it.

    It is a fact for the report, so it stops nothing.
    """
    try:
        return head_commit(context.workspace)
    except (GitError, WorkspaceError):
        return ""


def last_session_changes(context: RunContext) -> SessionChanges | None:
    """Compare the worktree with its state before the last session, if any.

    For a run that was interrupted, or blocked because of a forbidden change. A session
    that was interrupted before its agent started counts only if the one before it left
    a forbidden change. RunStoreError if the stored state cannot be read.
    """
    owner = context.owner
    sessions = [event for event in _events(context) if event.step == _SESSION]
    while sessions:
        event = sessions.pop()
        if event.kind is StepEventKind.RESULT:
            continue
        name = f"{_folder(event.sequence)}/before.json"
        try:
            content = owner.store.read_file(owner.run_id, name)
        except RunFileMissingError:
            # An older state could make later work of the person look forbidden.
            if sessions and _is_violation(sessions[-1]):
                continue
            return None
        try:
            before, allowance = _state_from_data(json.loads(content))
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise RunStoreError(
                f"run '{owner.run_id}': corrupt {name}: {error}"
            ) from error
        return session_changes(before, _capture(context), allowance)
    return None


def _refuse_unsolved_violation(context: RunContext) -> None:
    """Raise RunBlockedError if a recorded forbidden change is still there.

    Otherwise the next session would start with it, and nothing would report it again.
    """
    results = [
        event
        for event in _events(context)
        if event.step == _SESSION and event.kind is StepEventKind.RESULT
    ]
    if not results or not _is_violation(results[-1]):
        return
    changes = last_session_changes(context)
    if changes and (changes.forbidden or changes.guarded):
        left = (*changes.forbidden, *(item.value for item in changes.guarded))
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"an earlier session changed what it may not change: {_shown(left)}",
        )


def _is_violation(event: StepEvent) -> bool:
    return bool(event.data.get("forbidden") or event.data.get("guarded"))


def _still_running(
    context: RunContext, what: str, error: str | None
) -> RunBlockedError:
    """Return the block for processes that nobody could end.

    The history keeps the open step, so that nothing else starts beside them.
    """
    return RunBlockedError(
        BlockReason.ENVIRONMENT,
        f"processes of {what} may still run in {context.workspace.path}. End them "
        f"before the run goes on. {error or ''}",
    )


def _check_limits(context: RunContext) -> None:
    """Raise RunBlockedError if a limit on sessions, time or cost is reached."""
    limits = context.limits
    sessions, seconds, cost = 0, 0.0, 0.0
    for event in _events(context):
        if event.kind is StepEventKind.INTENT:
            sessions += event.step == _SESSION
        else:
            seconds += event.data.get("duration_seconds") or 0.0
            cost += event.data.get("reported_cost") or 0.0
    for reached, text in (
        (_at(sessions, limits.max_sessions), f"{sessions} sessions"),
        (_at(seconds / 60, limits.max_minutes), f"{seconds / 60:.0f} minutes"),
        (_at(cost, limits.max_reported_cost), f"a reported cost of {cost:.2f}"),
    ):
        if reached:
            raise RunBlockedError(
                BlockReason.BUDGET_EXHAUSTED, f"the run has used {text}"
            )


def _run_once(
    context: RunContext, task: SessionTask, before: WorktreeState
) -> tuple[AgentSession, SessionChanges]:
    settings = context.agents.roles[task.role]
    adapter = context.adapters.get(settings.agent)
    if adapter is None:
        raise RunBlockedError(
            BlockReason.AGENT_UNAVAILABLE, f"unknown agent '{settings.agent}'"
        )
    intent = context.owner.record_intent(
        _SESSION,
        {
            "role": task.role.value,
            "agent": settings.agent,
            "requested_model": settings.model,
            "requested_effort": settings.effort,
            "resumes": task.resume_session,
        },
    )
    folder = _folder(intent.sequence)
    directory = context.owner.new_folder(folder)
    context.owner.save_file(
        f"{folder}/before.json",
        json.dumps(_state_to_data(before, task.allowance)).encode(),
    )
    session = run_agent(
        adapter,
        AgentRequest(
            role=task.role,
            prompt=_shown_text(task.prompt),
            working_directory=context.workspace.path,
            result_schema=task.result_schema,
            timeout_seconds=context.agents.session_minutes * 60,
            model=settings.model,
            effort=settings.effort,
            resume_session=task.resume_session,
            active_manifest=task.active_manifest,
        ),
        directory,
        context.should_stop,
    )
    if session.outcome is AgentOutcome.UNPROVEN:
        raise _still_running(context, f"a {task.role.value} session", session.error)
    session = _with_usable_values(session)
    if session.outcome is AgentOutcome.COMPLETED and not _is_text(session.result):
        session = replace(
            session,
            outcome=AgentOutcome.INVALID_RESULT,
            result=None,
            error="it holds characters that are not valid Unicode",
        )
    changes = session_changes(before, _capture(context), task.allowance)
    context.owner.record_result(
        _SESSION,
        {
            "outcome": session.outcome.value,
            "error": session.error,
            "result": session.result,
            "session_id": session.session_id,
            "reported_model": session.reported_model,
            "turns": session.turns,
            "reported_cost": session.reported_cost,
            "duration_seconds": session.duration_seconds,
            "changed": list(changes.changed),
            "forbidden": list(changes.forbidden),
            "guarded": [item.value for item in changes.guarded],
        },
    )
    return session, changes


def _with_usable_values(session: AgentSession) -> AgentSession:
    """Drop values of the CLI that could not be stored, or not be used later."""
    name, cost = session.session_id, session.reported_cost
    if name is not None and (not name.strip() or name.startswith("-") or "\0" in name):
        name = None
    if cost is not None and not math.isfinite(cost):
        cost = None
    return replace(session, session_id=name, reported_cost=cost)


def _judge(session: AgentSession, changes: SessionChanges) -> tuple[str, str | None]:
    """Return what can be corrected, or no problem. Raises for everything else."""
    role = session.role.value
    if changes.guarded:
        items = ", ".join(item.value for item in changes.guarded)
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION, f"a {role} session changed: {items}"
        )
    correctable = (AgentOutcome.COMPLETED, AgentOutcome.INVALID_RESULT)
    if changes.forbidden:
        problem = f"files were changed that this step may not change: {_shown(changes.forbidden)}"
        if session.outcome not in correctable:
            raise RunBlockedError(BlockReason.SCOPE_VIOLATION, f"{role}: {problem}")
        return "change", problem
    if session.outcome is AgentOutcome.COMPLETED:
        return "", None
    if session.outcome is AgentOutcome.INVALID_RESULT:
        return "result", f"the structured result is not valid: {session.error}"
    if session.outcome is AgentOutcome.STOPPED:
        raise RunStoppedError(f"stopped during a {role} session")
    raise RunBlockedError(
        BlockReason.AGENT_UNAVAILABLE,
        f"{session.agent} ({role}): {session.outcome.value}: {session.error}",
    )


def _correction(
    context: RunContext,
    task: SessionTask,
    session: AgentSession,
    kind: str,
    problem: str,
) -> SessionTask:
    text = f"The driver found a problem with your last step: {problem}.\n"
    if kind == "change":
        text += (
            "Undo every change that was not allowed, without git commands that change "
            "the index or HEAD. Leave the allowed changes in place. "
        )
    text += "Then return the complete structured result again.\n"
    adapter = context.adapters[session.agent]
    resumable = task.role.may_write and adapter.can_resume
    if resumable and session.session_id is not None:
        return replace(task, prompt=text, resume_session=session.session_id)
    # A new session does not know the step, but finds its changes in the files.
    prompt = f"{task.prompt}\nAn earlier session worked on this step already. {text}"
    return replace(task, prompt=prompt, resume_session=None)


def _capture(
    context: RunContext, reason: BlockReason = BlockReason.SCOPE_VIOLATION
) -> WorktreeState:
    """Return the state now. ``reason`` is for a worktree that cannot be read."""
    owner = context.owner
    try:
        approval = owner.store.read_file(owner.run_id, "approval.json")
    except RunFileMissingError:
        approval = None
    try:
        return capture_state(context.workspace, approval)
    except (GitError, OSError) as error:
        detail = f"the worktree cannot be read: {error}"
        raise RunBlockedError(reason, detail) from error


def _state_to_data(state: WorktreeState, allowance: Allowance) -> dict[str, Any]:
    return {
        "files": state.files,
        "guarded": {item.value: value for item, value in state.guarded.items()},
        "tracked_drafts": sorted(state.tracked_drafts),
        "allowed": sorted(allowance.paths),
        "new_drafts": allowance.new_drafts,
    }


def _state_from_data(data: dict[str, Any]) -> tuple[WorktreeState, Allowance]:
    state = WorktreeState(
        files=data["files"],
        guarded={Guarded(item): value for item, value in data["guarded"].items()},
        tracked_drafts=frozenset(data["tracked_drafts"]),
    )
    return state, Allowance(frozenset(data["allowed"]), data["new_drafts"])


def _events(context: RunContext) -> tuple[StepEvent, ...]:
    return context.owner.store.events(context.owner.run_id)


def _folder(sequence: int) -> str:
    return f"sessions/{sequence:04}"


def _shown_text(text: str) -> str:
    """Return text that can be stored and printed. A file name can be no Unicode."""
    return text.encode("utf-8", "backslashreplace").decode()


def _is_text(value: Any) -> bool:
    """Whether every text in a JSON value can be written to a file."""
    try:
        json.dumps(value, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return False
    return True


def _at(used: float, limit: float | None) -> bool:
    return limit is not None and used >= limit


def _shown(paths: tuple[str, ...]) -> str:
    more = f" and {len(paths) - 20} more" if len(paths) > 20 else ""
    return ", ".join(paths[:20]) + more
