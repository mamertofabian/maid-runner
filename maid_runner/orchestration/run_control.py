"""What the person can do with a run, and the work that follows from it.

Implements "States" in ``docs/plans/orchestrated-maid-runs.md``: a run is planned and
approved, its approved drafts are committed, and its children are implemented. Each
action only changes the state. ``continue_run`` then does everything that needs no
person.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from maid_runner.core.command_supervision import (
    CommandOutcome,
    SupervisionUnavailableError,
)
from maid_runner.orchestration.agent_session import SESSION_MARKER, AgentAdapter
from maid_runner.orchestration.approval import (
    Approval,
    ApprovalError,
    ApprovalInvalidError,
    ApprovalReason,
    ApprovedContract,
    current_approval,
    finish_interrupted_approval,
    load_approvals,
    paths_to_acknowledge,
    record_approval,
    withdraw_approval,
)
from maid_runner.orchestration.child_queue import (
    next_child,
    tell_child,
    work_on_child,
)
from maid_runner.orchestration.claude_adapter import ClaudeAdapter
from maid_runner.orchestration.codex_adapter import CodexAdapter
from maid_runner.orchestration.child_commit import (
    CHILD_COMMIT,
    child_commits,
    commit_step,
    permit_commit,
    refuse_commit,
    settle_child_commit,
)
from maid_runner.orchestration.contract_change import (
    ContractChangeRecord,
    approval_before,
    change_contract,
    is_reviewed,
    open_change,
    tell_contract_planner,
)
from maid_runner.orchestration.contract_comparison import (
    ContractError,
    read_contract,
)
from maid_runner.orchestration.driver_commands import (
    DriverSettings,
    load_driver_settings,
)
from maid_runner.orchestration.git_commands import GitError, git_paths, run_git
from maid_runner.orchestration.hardening import decide_unproven, load_hardening
from maid_runner.orchestration.locked_tests import decide_weaker_tests
from maid_runner.orchestration.planning import (
    InputKind,
    PlanningRecord,
    load_planning,
    run_planning,
    start_planning,
    tell_planner,
)
from maid_runner.orchestration.preflight import run_preflight
from maid_runner.orchestration.role_settings import (
    AgentSettings,
    agent_settings_from_data,
    agent_settings_to_data,
    load_agent_settings,
)
from maid_runner.orchestration.run_model import (
    BlockReason,
    InvalidTransitionError,
    ResumeCondition,
    RunEvent,
    RunFacts,
    RunLimits,
    RunPosition,
    RunState,
    StopReason,
    advance,
    resume_condition,
)
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    RunStoppedError,
    last_session_changes,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwnedError,
    RunOwner,
    RunStore,
    RunStoreError,
    StepEventKind,
    find_run_root,
)
from maid_runner.orchestration.whole_run import (
    answer_run_check,
    check_run,
    load_run_check,
    prove_again,
)
from maid_runner.orchestration.workspace import (
    remove_leftovers,
)
from maid_runner.orchestration.workspace import (
    CommitRefusedError,
    RunWorkspace,
    WorkspaceError,
    create_workspace,
    head_commit,
    uncommitted_files,
    uncommitted_paths,
)

_SETUP = "setup.json"
_BLOCK = "block.json"
_PREFLIGHT = "preflight"
_ACCEPTED = "accepted_drafts.txt"
_COMMIT = "drafts_commit"
_CHILD_STOPS = (StopReason.CHILD_COMMIT, StopReason.CRITICAL_CHANGE)
_DRAFTS = "manifests/drafts/"
_FINAL = (RunState.READY, RunState.CANCELLED)

ADAPTERS: dict[str, AgentAdapter] = {
    "claude": ClaudeAdapter(),
    "codex": CodexAdapter(),
}


class RunControlError(Exception):
    """The run does not allow this now. The text says what is needed instead."""


@dataclass(frozen=True)
class RunSetup:
    """How a run works, from its start. ``base_checked`` says preflight passed."""

    workspace: RunWorkspace
    agents: AgentSettings
    driver: DriverSettings
    limits: RunLimits
    base_checked: bool = False


def begin_run(
    project_root: Path,
    task: str,
    limits: RunLimits = RunLimits(),
    adapters: Mapping[str, AgentAdapter] = ADAPTERS,
) -> str:
    """Create a run with its worktree from the current commit, and return its ID.

    Raises RunControlError if the settings or the repository do not allow it.
    """
    _refuse_inside_session()
    if not task.strip():
        raise RunControlError("describe what the run should do")
    try:
        top = Path(
            *git_paths(
                run_git(project_root, "rev-parse", "--show-toplevel").removesuffix(
                    b"\n"
                )
            )
        )
        agents, driver = load_agent_settings(top), load_driver_settings(top)
    except (GitError, ValueError) as error:
        raise RunControlError(str(error)) from error
    if unknown := {role.agent for role in agents.roles.values()} - set(adapters):
        raise RunControlError(
            f"unknown agent {', '.join(sorted(unknown))}; "
            f"known are {', '.join(sorted(adapters))}"
        )
    store = RunStore(find_run_root(top))
    run_id = store.create().run_id
    parent = driver.worktree_directory
    with store.own(run_id) as owner:
        start_planning(owner, task)
        try:
            workspace = create_workspace(
                top,
                run_id,
                branch_prefix=driver.branch_prefix,
                parent=None if parent is None else Path(parent),
            )
        except (GitError, WorkspaceError) as error:
            _move(owner, RunEvent.CANCEL)
            raise RunControlError(str(error)) from error
        _save_setup(owner, RunSetup(workspace, agents, driver, limits))
    return run_id


def continue_run(
    store: RunStore,
    run_id: str,
    adapters: Mapping[str, AgentAdapter] = ADAPTERS,
    should_stop: Callable[[], bool] | None = None,
    start: bool = False,
) -> RunPosition:
    """Do what needs no person, and return where the run is then.

    Plans a drafting run or settles a gap in its contracts, and commits the drafts of
    an approved one. Only with ``start`` it also works on the children, one after
    another, until all are committed. In other states there is nothing to do. A run
    that was asked to stop keeps its state, and one that was asked to cancel is
    cancelled.
    """
    _refuse_inside_session()
    stopping = _with_cancel(store, run_id, should_stop)
    with store.own(run_id) as owner:
        if not stopping():
            _work(owner, adapters, stopping, start)
        return _cancelled_if_asked(owner) or store.load(run_id).position


def answer_questions(store: RunStore, run_id: str, text: str) -> RunPosition:
    """Give the planner the answer to its questions."""
    _refuse_inside_session()
    with store.own(run_id) as owner:
        _require_state(owner, RunState.NEEDS_INPUT)
        _tell(owner, InputKind.ANSWER, text)
        return _move(owner, RunEvent.ANSWER)


def reject_run(store: RunStore, run_id: str, feedback: str) -> RunPosition:
    """Send the plan back to the planner, also instead of committing its drafts.

    For a criterion without a test, the feedback goes to the test author instead. For a
    weaker test, the locked tests come back and the implementer reads the feedback, or
    the test author if the contract had changed. The implementer also reads why the code
    of a child is not committed. Sensitive files that the person does not want to change
    lead to another contract. A changed contract goes back to the planner. The approval
    stays in these cases.
    """
    _refuse_inside_session()
    if not feedback.strip():
        raise RunControlError("the feedback is empty")
    with store.own(run_id) as owner:
        _require_record(store, run_id)
        position = _require_state(
            owner, RunState.AWAITING_APPROVAL, RunState.AWAITING_PERSON
        )
        if position.stop is StopReason.UNPROVEN_CRITERION:
            _settle_decision(owner)
            decide_unproven(owner, feedback)
            prove_again(owner)
            return _move(owner, RunEvent.REJECT)
        if position.stop is StopReason.WEAKER_TEST:
            _settle_decision(owner)
            decide_weaker_tests(owner, feedback)
            return _move(owner, RunEvent.REJECT)
        if position.stop in _CHILD_STOPS:
            _settle_decision(owner)
            _settle_approval(owner)
            try:
                refuse_commit(_context(owner, ADAPTERS, None), feedback)
            except (ApprovalInvalidError, RunBlockedError) as error:
                raise RunControlError(str(error)) from error
            return _move(owner, RunEvent.REJECT)
        _settle_decision(owner)
        # A change is not known while an approval is still open.
        _settle_approval(owner)
        _require_record(store, run_id)
        if change := open_change(store, run_id):
            _restore_approval(owner, change)
            tell_contract_planner(owner, change.slug, feedback)
            return _move(owner, RunEvent.REJECT)
        # First, so that a kill in between leaves nothing that can be accepted.
        _end_approval(owner)
        _tell(owner, InputKind.FEEDBACK, feedback)
        return _move(owner, RunEvent.REJECT)


def propose_approval(
    store: RunStore, run_id: str, *, commits_granted: bool, by: str, terminal: str
) -> Approval:
    """Return what an approval would cover now, for the person to read first.

    It is the whole plan, or the current approval with a changed contract. Raises
    RunControlError if the reviewed drafts were changed since, or if the change of a
    contract should also permit commits.
    """
    _require_record(store, run_id)
    _require(store.load(run_id).position, RunState.AWAITING_APPROVAL)
    pending = store.pending_intent(run_id)
    if pending is not None and pending.step == "approval":
        # A driver died while it recorded an approval.
        with store.own(run_id) as owner:
            _settle_approval(owner)
    now = datetime.now(timezone.utc).isoformat()
    return _proposal(store, run_id, commits_granted, by, terminal, now)


def approve_run(store: RunStore, run_id: str, approval: Approval) -> RunPosition:
    """Record exactly the approval that the person has read and confirmed."""
    _refuse_inside_session()
    with store.own(run_id) as owner:
        _require_record(store, run_id)
        _require_state(owner, RunState.AWAITING_APPROVAL)
        _settle_approval(owner)
        current = _proposal(
            store,
            run_id,
            approval.commits_granted,
            approval.approved_by,
            approval.terminal,
            approval.approved_at,
        )
        if current != approval:
            raise RunControlError("the plan changed while it was read; read it again")
        record_approval(owner, approval)
        return _move(owner, RunEvent.APPROVE)


def accept_run(
    store: RunStore, run_id: str, by: str = "", terminal: str = ""
) -> RunPosition:
    """Permit what the run waits for.

    That is a commit, a criterion that stays without a test, a weaker test than the
    locked one, or a change of sensitive files. The last one amends the approval, and
    ``by`` and ``terminal`` say who did that and where.
    """
    _refuse_inside_session()
    with store.own(run_id) as owner:
        _require_record(store, run_id)
        position = _require_state(owner, RunState.AWAITING_PERSON)
        if position.stop is StopReason.UNPROVEN_CRITERION:
            _settle_decision(owner)
            _record_accept(owner, position, by, terminal)
            decide_unproven(owner)
            return _move(owner, RunEvent.ACCEPT)
        if position.stop is StopReason.WEAKER_TEST:
            _settle_decision(owner)
            _record_accept(owner, position, by, terminal)
            decide_weaker_tests(owner)
            return _move(owner, RunEvent.ACCEPT)
        if position.stop in _CHILD_STOPS:
            _settle_decision(owner)
            _settle_approval(owner)
            _record_accept(owner, position, by, terminal)
            try:
                permit_commit(owner, by, terminal)
            except ApprovalInvalidError as error:
                raise RunControlError(str(error)) from error
            return _move(owner, RunEvent.ACCEPT)
        _settle_approval(owner)
        _settle_decision(owner)
        # A changed record is no reason to refuse; the next step leads to a new one.
        with suppress(ApprovalInvalidError):
            approval = current_approval(store, run_id)
            if approval is None:
                raise RunControlError(
                    "the plan was rejected, but this was interrupted; reject it again"
                )
            _record_accept(owner, position, by, terminal)
            # Names the approval, so that it does not permit the commit of a later one.
            owner.save_file(_ACCEPTED, approval.approved_at.encode())
        return _move(owner, RunEvent.ACCEPT)


def _record_accept(
    owner: RunOwner, position: RunPosition, by: str, terminal: str
) -> None:
    """Record who accepts, for the report. What is accepted is a step of its own."""
    stop = position.stop.value if position.stop else None
    data = {"stop": stop, "by": by, "terminal": terminal}
    owner.record_intent("accept", data)
    owner.record_result("accept", data)


def resume_run(
    store: RunStore,
    run_id: str,
    feedback: str | None = None,
    limits: RunLimits | None = None,
    adapters: Mapping[str, AgentAdapter] = ADAPTERS,
    should_stop: Callable[[], bool] | None = None,
    by: str = "",
    terminal: str = "",
) -> RunPosition:
    """Return a blocked or interrupted run to work once its condition is met.

    Raises RunControlError with what is missing. ``feedback`` grants new attempts and
    goes to the planner, or to whoever works on the child. ``limits`` replace those of
    the run. After the approval they can only be raised, and both become a part of it:
    ``by`` and ``terminal`` say who granted them and where. A plan whose drafts the
    person edited goes back to the checks and the review.
    """
    _refuse_inside_session()
    if feedback is not None and not feedback.strip():
        raise RunControlError("the feedback is empty")
    stopping = _with_cancel(store, run_id, should_stop)
    with store.own(run_id) as owner:
        _require_open(store.load(run_id).position)
        try:
            context = _context(owner, adapters, stopping)
            position = _resume(context, feedback, limits, by, terminal)
        except RunControlError:
            # A cancel during preflight ends in a refusal, but is no refusal.
            if (cancelled := _cancelled_if_asked(owner)) is None:
                raise
            return cancelled
        return _cancelled_if_asked(owner) or position


def cancel_run(store: RunStore, run_id: str, patience: float = 30.0) -> bool:
    """End a run and keep its branch, worktree and records.

    A live driver is asked to stop first. False means that it did not do so within
    ``patience`` seconds. It then cancels the run itself as soon as it stops.
    """
    _refuse_inside_session()
    position = store.load(run_id).position
    if position.state in _FINAL:
        raise RunControlError(f"the run is already {position.state.value}")
    store.request_cancel(run_id)
    deadline = time.monotonic() + patience
    while True:
        try:
            with store.own(run_id) as owner:
                if store.load(run_id).position.state is not RunState.CANCELLED:
                    _move(owner, RunEvent.CANCEL)
                return True
        except RunOwnedError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)


def load_setup(store: RunStore, run_id: str) -> RunSetup:
    """Return how the run works. RunControlError if its start was interrupted."""
    try:
        data = json.loads(store.read_file(run_id, _SETUP))
        place = data["workspace"]
        driver = data["driver"]
        return RunSetup(
            workspace=RunWorkspace(
                Path(place["path"]), place["branch"], place["base_commit"]
            ),
            agents=agent_settings_from_data(data["agents"]),
            driver=DriverSettings(
                **{
                    **driver,
                    "setup": tuple(map(tuple, driver["setup"])),
                    "checks": tuple(map(tuple, driver["checks"])),
                    "maid": tuple(driver["maid"]),
                }
            ),
            limits=RunLimits(**data["limits"]),
            base_checked=data["base_checked"],
        )
    except RunFileMissingError as error:
        raise RunControlError(
            "the start of this run was interrupted; cancel it and start again"
        ) from error
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {_SETUP}: {error}") from error


def block_detail(store: RunStore, run_id: str) -> str | None:
    """Return why a blocked run cannot go on, or None if it is not blocked."""
    if store.load(run_id).position.block is None:
        return None
    try:
        return json.loads(store.read_file(run_id, _BLOCK))["detail"]
    except (RunFileMissingError, KeyError, TypeError, ValueError):
        return "the details were not recorded"


def drafts_commit(store: RunStore, run_id: str) -> str | None:
    """Return the commit of the approved drafts, if it was made."""
    results = [
        event.data.get("commit")
        for event in store.events(run_id)
        if event.step == _COMMIT and event.kind is StepEventKind.RESULT
    ]
    return results[-1] if results else None


def _with_cancel(
    store: RunStore, run_id: str, should_stop: Callable[[], bool] | None
) -> Callable[[], bool]:
    return lambda: (
        store.cancel_requested(run_id) or bool(should_stop and should_stop())
    )


def _cancelled_if_asked(owner: RunOwner) -> RunPosition | None:
    """Cancel the run if somebody asked for it while this driver owned it."""
    if owner.store.load(owner.run_id).position.state in _FINAL:
        return None
    if not owner.store.cancel_requested(owner.run_id):
        return None
    return _move(owner, RunEvent.CANCEL)


def _resume(
    context: RunContext,
    feedback: str | None,
    limits: RunLimits | None,
    by: str,
    terminal: str,
) -> RunPosition:
    owner = context.owner
    store, run_id = owner.store, owner.run_id
    position = store.load(run_id).position
    origin = position.blocked_from or position.state
    if origin not in (RunState.DRAFTING, RunState.RUNNING) and (feedback or limits):
        raise RunControlError(
            "feedback and limits are for the work on a plan or its children, not for a "
            f"run that is {origin.value}"
        )
    _settle_approval(owner)
    _require_record(store, run_id)
    change = open_change(store, run_id)
    begun = drafts_commit(store, run_id) is not None
    if limits and begun and (lower := _lower_limits(context.limits, limits)):
        raise RunControlError(
            f"the limits of an approved plan can only be raised, not {lower}"
        )
    if position.state is RunState.AWAITING_APPROVAL:
        try:
            if change:
                top = context.workspace.path
                same = is_reviewed(store, run_id, top, change.slug)
            else:
                record = load_planning(store, run_id)
                # Not reviewed any more means that a rejection was interrupted.
                same = record.reviewed and _drafts_unchanged(context.workspace, record)
        except (GitError, OSError) as error:
            raise RunControlError(f"the drafts cannot be read: {error}") from error
        if same:
            raise RunControlError(_needed(position))
        if not change:
            _end_approval(owner)
        return _move(owner, RunEvent.DRAFT_EDITED)
    if position.state is RunState.APPROVED:
        return position
    if position.state not in (
        RunState.DRAFTING,
        RunState.RUNNING,
        RunState.BLOCKED,
    ):
        raise RunControlError(_needed(position))
    conditions: set[ResumeCondition] = set()
    if position.block is not None:
        _establish(context, position.block, feedback, limits)
        if needed := resume_condition(position.block):
            conditions.add(needed)
    if limits and begun:
        _close_open_step(context)
    if feedback and begun:
        _tell_worker(context, change, feedback)
        _amend(owner, ApprovalReason.EXTRA_ATTEMPTS, by, terminal)
    elif feedback:
        _tell(owner, InputKind.FEEDBACK, feedback)
    facts = RunFacts(driver_live=False, resume_conditions=frozenset(conditions))
    position = _move(owner, RunEvent.RESUME, facts)
    if limits is not None:
        if begun:
            _amend(owner, ApprovalReason.LIMITS, by, terminal, limits=limits)
        # Last, or the same limits would not count as higher after a kill in between.
        _save_setup(owner, replace(load_setup(store, run_id), limits=limits))
    return position


def _close_open_step(context: RunContext) -> None:
    """Settle what a dead driver left open, because an amendment is a step too."""
    try:
        _settle(context)
    except ApprovalInvalidError:
        return  # The next step notices this and leads to a new approval.
    except (
        GitError,
        OSError,
        RunBlockedError,
        RunStoppedError,
        ValueError,
        WorkspaceError,
    ) as error:
        raise RunControlError(getattr(error, "detail", str(error))) from error


def _tell_worker(
    context: RunContext, change: ContractChangeRecord | None, feedback: str
) -> None:
    """Give feedback to whoever works on an approved plan now."""
    owner = context.owner
    try:
        _settle(context)
        if change:
            tell_contract_planner(owner, change.slug, feedback)
        elif load_run_check(owner.store, owner.run_id).given_up:
            answer_run_check(owner, feedback)
        elif slug := next_child(owner.store, owner.run_id):
            tell_child(context, slug, feedback)
        else:
            answer_run_check(owner, feedback)
    except (GitError, OSError, RunBlockedError, ValueError) as error:
        raise RunControlError(str(error)) from error


def _amend(
    owner: RunOwner, reason: ApprovalReason, by: str, terminal: str, **changes: Any
) -> None:
    """Add to the approval what the person grants for the work that is left."""
    approval = current_approval(owner.store, owner.run_id)
    assert approval is not None  # _require_record looked at it.
    amended = replace(
        approval,
        reason=reason,
        approved_by=by or approval.approved_by,
        terminal=terminal or approval.terminal,
        approved_at=datetime.now(timezone.utc).isoformat(),
        **changes,
    )
    record_approval(owner, amended)


def _lower_limits(now: RunLimits, wanted: RunLimits) -> str:
    """Name the limits that would become lower. None is no limit."""
    before = asdict(now)
    lower = [
        f"{name} {value}"
        for name, value in asdict(wanted).items()
        if value is not None and (before[name] is None or value < before[name])
    ]
    return ", ".join(lower)


def _work(
    owner: RunOwner,
    adapters: Mapping[str, AgentAdapter],
    should_stop: Callable[[], bool],
    start: bool,
) -> None:
    going = True
    while going:
        # Read again, because a repaired base changes how the run works.
        context = _context(owner, adapters, should_stop)
        try:
            going = _work_on(context, start)
        except RunStoppedError:
            return
        except RunBlockedError as error:
            _block(owner, error.reason, error.detail)
            return
        except ApprovalInvalidError as error:
            _block(owner, BlockReason.APPROVAL_INVALID, str(error))
            return
        except (ContractError, GitError, OSError, WorkspaceError) as error:
            state = owner.store.load(owner.run_id).position.state
            committing = state is RunState.APPROVED
            reason = (
                BlockReason.COMMIT_FAILED if committing else BlockReason.ENVIRONMENT
            )
            _block(owner, reason, str(error))
            return


def _work_on(context: RunContext, start: bool) -> bool:
    """Do what the state asks for, and return whether something can be left to do."""
    owner = context.owner
    store, run_id = owner.store, owner.run_id
    state = store.load(run_id).position.state
    if state not in (RunState.DRAFTING, RunState.APPROVED, RunState.RUNNING):
        return False
    _settle(context)
    if drafts_commit(store, run_id) is None:
        if state is RunState.APPROVED:
            _commit_drafts(context)
            return start
        _check_base(context)
        # A repair of the base by the person gives the run another base commit.
        run_planning(_context(owner, context.adapters, context.should_stop))
        return False
    if problem := approval_problem(store, run_id):
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, problem)
    if state is RunState.DRAFTING:
        _change_contract(context)
    elif not start:
        return False
    elif state is RunState.APPROVED:
        facts = RunFacts(approval_current=True, drafts_committed=True)
        _move(owner, RunEvent.DRIVER_STARTED, facts)
    elif slug := next_child(store, run_id):
        work_on_child(context, slug)
    else:
        check_run(context)
    return True


def _change_contract(context: RunContext) -> None:
    """Settle the gap that a session reported after the work on the plan had begun."""
    owner = context.owner
    if change := open_change(owner.store, owner.run_id):
        change_contract(context, change.slug)
    else:
        # An earlier driver settled it, but could not store the position.
        _move(owner, RunEvent.CHANGE_SETTLED, RunFacts(approval_current=True))


def approval_problem(store: RunStore, run_id: str) -> str:
    """Return why a run on which the work has begun cannot go on, or nothing.

    Without its approval nobody knows what may be changed, and planning again would not
    know what is finished or locked already.
    """
    pending = store.pending_intent(run_id)
    if not drafts_commit(store, run_id) or (pending and pending.step == "approval"):
        return ""  # An interrupted approval is settled by the next command.
    with suppress(ApprovalInvalidError):
        if current_approval(store, run_id) is not None:
            return ""
    return (
        "the record of the approval was changed after the work had begun. This run "
        "cannot go on, but its branch and worktree are kept"
    )


def _require_record(store: RunStore, run_id: str) -> None:
    if problem := approval_problem(store, run_id):
        raise RunControlError(problem)


def _context(
    owner: RunOwner,
    adapters: Mapping[str, AgentAdapter],
    should_stop: Callable[[], bool] | None,
) -> RunContext:
    setup = load_setup(owner.store, owner.run_id)
    return RunContext(
        owner=owner,
        workspace=setup.workspace,
        agents=setup.agents,
        adapters=adapters,
        driver=setup.driver,
        limits=setup.limits,
        should_stop=should_stop,
    )


def _settle(context: RunContext) -> None:
    """Close a step that a dead driver left open, or raise RunBlockedError."""
    owner = context.owner
    if context.workspace.path.is_dir():
        remove_leftovers(context.workspace)
    pending = owner.store.pending_intent(owner.run_id)
    if pending is None:
        return
    data: dict[str, Any] = {"outcome": "interrupted"}
    if pending.step == "approval":
        _settle_approval(owner)
        return
    if pending.step == "session":
        _require_reverted(context)
    elif pending.step == CHILD_COMMIT:
        settle_child_commit(context)
        return
    elif pending.step == _COMMIT:
        data = {"commit": _interrupted_commit(context)}
    owner.record_result(pending.step, data)


def _settle_approval(owner: RunOwner) -> None:
    pending = owner.store.pending_intent(owner.run_id)
    if pending is not None and pending.step == "approval":
        finish_interrupted_approval(owner)


def _restore_approval(owner: RunOwner, change: ContractChangeRecord) -> None:
    """Let the contracts from before a change apply again.

    A killed driver can have recorded an approval that the person now takes back.
    """
    now = load_approvals(owner.store, owner.run_id)[-1]
    before = approval_before(owner.store, owner.run_id, change)
    if (now.plan, now.contracts, now.epic) == (
        before.plan,
        before.contracts,
        before.epic,
    ):
        return
    # What the person decided about something else in between stays.
    added = {*paths_to_acknowledge(now.contracts, now.epic)}
    paths = ({*now.acknowledged_paths} - added) | {*before.acknowledged_paths}
    restored = replace(
        now,
        reason=ApprovalReason.CONTRACT_CHANGE,
        plan=before.plan,
        contracts=before.contracts,
        epic=before.epic,
        acknowledged_paths=tuple(sorted(paths)),
    )
    record_approval(owner, restored)


def _settle_decision(owner: RunOwner) -> None:
    """Close a decision that was interrupted. The person decides again now."""
    pending = owner.store.pending_intent(owner.run_id)
    if pending is not None and pending.step in ("decision", "accept"):
        owner.record_result(pending.step, {"outcome": "interrupted"})


def _end_approval(owner: RunOwner) -> None:
    """Withdraw an approval, also one that a killed driver had just recorded."""
    _settle_approval(owner)
    # A record that was changed does not count anyway.
    with suppress(ApprovalInvalidError):
        if current_approval(owner.store, owner.run_id) is not None:
            withdraw_approval(owner)


def _require_reverted(context: RunContext) -> None:
    changes = last_session_changes(context)
    if changes is None:
        return
    wrong = [*changes.forbidden, *(item.value for item in changes.guarded)]
    if wrong:
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"the last session changed what it may not change: {', '.join(wrong[:20])}",
        )


def _require_solved(context: RunContext) -> None:
    """Raise RunBlockedError while what blocked the planning is still there."""
    owner = context.owner
    sessions = [
        event.data
        for event in owner.store.events(owner.run_id)
        if event.step == "session" and event.kind is StepEventKind.RESULT
    ]
    # After a clean session, a difference to its start is the work of the person.
    if sessions and (sessions[-1].get("forbidden") or sessions[-1].get("guarded")):
        _require_reverted(context)
    if drafts_commit(owner.store, owner.run_id):
        return  # The next step knows which files belong to the child.
    changed = uncommitted_paths(context.workspace.path)
    if other := [path for path in changed if not path.startswith(_DRAFTS)]:
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"planning may not change these files: {', '.join(other[:20])}",
        )


def _interrupted_commit(context: RunContext) -> str | None:
    """Return the commit that was made, or None if nothing happened yet."""
    workspace = context.workspace
    head = head_commit(workspace)
    if head == workspace.base_commit and not _staged(workspace):
        return None
    try:
        approval = current_approval(context.owner.store, context.owner.run_id)
    except ApprovalInvalidError:
        approval = None  # Then nothing says what the commit should hold.
    parents = run_git(workspace.path, "rev-list", "--parents", "-1", head).split()
    changed = git_paths(
        run_git(
            workspace.path,
            *("diff", "--name-only", "--no-renames", "-z", workspace.base_commit, head),
        )
    )
    if (
        approval is not None
        and [workspace.base_commit.encode()] == parents[1:]
        and set(changed) == _draft_paths(approval)
        and not uncommitted_paths(workspace.path)
        and not _differing(workspace, approval)
    ):
        return head
    raise RunBlockedError(
        BlockReason.RECOVERY_AMBIGUOUS,
        f"the commit of the drafts was interrupted, and {workspace.path} is neither "
        "as before nor committed. Unstage everything there with git reset, or go back "
        f"to {workspace.base_commit} without losing the drafts.",
    )


def _check_base(context: RunContext) -> None:
    """Run preflight unless it passed before. Raises RunBlockedError."""
    owner = context.owner
    setup = load_setup(owner.store, owner.run_id)
    if setup.base_checked:
        return
    intent = owner.record_intent(_PREFLIGHT)
    start = time.monotonic()
    folder = owner.new_folder(f"preflight/{intent.sequence:04}")
    agents = {role.agent for role in context.agents.roles.values()}
    report = None
    try:
        report = run_preflight(
            context.workspace, context.driver, agents, folder, context.should_stop
        )
        problem = report.problem
    except (GitError, SupervisionUnavailableError, WorkspaceError) as error:
        problem = str(error)
    owner.record_result(
        _PREFLIGHT,
        {
            "problem": problem,
            "commands": (
                [list(item.command) for item in report.commands] if report else []
            ),
            "duration_seconds": time.monotonic() - start,
        },
    )
    if problem is None and report is not None:
        # The person may have repaired the base with a commit.
        workspace = replace(context.workspace, base_commit=report.commit)
        _save_setup(owner, replace(setup, workspace=workspace, base_checked=True))
        return
    if report and report.commands:
        if report.commands[-1].outcome is CommandOutcome.STOPPED:
            raise RunStoppedError("stopped during preflight")
    raise RunBlockedError(
        BlockReason.ENVIRONMENT,
        f"the untouched base in {context.workspace.path} is not usable: {problem}. "
        f"The output is in {folder}.",
    )


def _commit_drafts(context: RunContext) -> None:
    owner, workspace = context.owner, context.workspace
    if drafts_commit(owner.store, owner.run_id) is not None:
        return
    approval = _approved(context)
    if not approval.commits_granted and not _accepted(owner, approval):
        position = owner.store.load(owner.run_id).position
        facts = RunFacts(approval_current=True)
        stop = StopReason.DRAFTS_COMMIT
        owner.save_position(advance(position, RunEvent.PERSON_NEEDED, facts, stop=stop))
        return
    _require_committable(workspace, approval)
    message = (
        f"chore: add approved manifests of run {owner.run_id}\n\n{approval.plan.goal}\n"
    )
    try:
        paths = sorted(_draft_paths(approval))
        commit_step(context, _COMMIT, {"files": paths}, paths, message)
    except CommitRefusedError as error:
        raise RunBlockedError(BlockReason.COMMIT_FAILED, str(error)) from error


def _approved(context: RunContext) -> Approval:
    approval = current_approval(context.owner.store, context.owner.run_id)
    if approval is None:
        raise ApprovalInvalidError("there is no current approval")
    return approval


def _accepted(owner: RunOwner, approval: Approval) -> bool:
    try:
        accepted = owner.store.read_file(owner.run_id, _ACCEPTED)
    except RunFileMissingError:
        return False
    return accepted == approval.approved_at.encode()


def _require_committable(workspace: RunWorkspace, approval: Approval) -> None:
    problem = None
    if head_commit(workspace) != workspace.base_commit:
        problem = "it has commits that the run did not make"
    elif _staged(workspace):
        problem = "something is staged"
    elif wrong := _differing(workspace, approval):
        problem = f"these are not as approved: {', '.join(wrong)}"
    elif other := set(uncommitted_paths(workspace.path)) - _draft_paths(approval):
        problem = f"these changes are not part of the plan: {sorted(other)}"
    if problem:
        raise RunBlockedError(BlockReason.COMMIT_FAILED, f"{workspace.path}: {problem}")


def _establish(
    context: RunContext,
    block: BlockReason,
    feedback: str | None,
    limits: RunLimits | None,
) -> None:
    """Raise RunControlError unless the condition for ``block`` is met."""
    needed = resume_condition(block)
    if needed is ResumeCondition.FEEDBACK_GIVEN and not feedback:
        raise RunControlError("this run needs your feedback to go on")
    if needed is ResumeCondition.HIGHER_LIMIT_CONFIRMED and limits in (
        None,
        context.limits,
    ):
        raise RunControlError("this run needs a higher limit to go on")
    try:
        _settle(context)
        if needed is ResumeCondition.CHANGE_REVERTED:
            _require_solved(context)
        elif needed is ResumeCondition.PREFLIGHT_PASSED:
            _check_base(context)
        elif needed is ResumeCondition.COMMIT_READY:
            # An interrupted commit can turn out to be made.
            if drafts_commit(context.owner.store, context.owner.run_id) is None:
                _require_committable(context.workspace, _approved(context))
            elif _staged(context.workspace):
                raise RunControlError(f"{context.workspace.path}: something is staged")
    except ApprovalInvalidError:
        return  # The next step notices this and leads to a new approval.
    except (
        ContractError,
        GitError,
        RunBlockedError,
        RunStoppedError,
        WorkspaceError,
    ) as error:
        raise RunControlError(getattr(error, "detail", str(error))) from error


def _proposal(
    store: RunStore, run_id: str, commits: bool, by: str, terminal: str, at: str
) -> Approval:
    _require_record(store, run_id)
    if change := open_change(store, run_id):
        return _changed_approval(store, run_id, change, commits, by, terminal, at)
    setup, record = load_setup(store, run_id), load_planning(store, run_id)
    if record.plan is None or not record.reviewed:
        raise RunControlError("there is no reviewed plan")
    top = setup.workspace.path
    try:
        contracts = tuple(
            ApprovedContract(
                slug=child.slug,
                draft_path=(path := f"{_DRAFTS}{child.slug}.manifest.yaml"),
                promoted_path=f"manifests/{child.slug}.manifest.yaml",
                contract=read_contract(top / path),
            )
            for child in record.plan.children
        )
        epic = record.epic and ApprovedContract(
            slug=Path(record.epic).name.removesuffix(".epic.yaml"),
            draft_path=record.epic,
            promoted_path=None,
            contract=read_contract(top / record.epic),
        )
        # After reading, so that an edit in between is noticed.
        if not _drafts_unchanged(setup.workspace, record):
            raise RunControlError(
                "the drafts were changed after the review; resume the run to check them"
            )
        return Approval(
            reason=ApprovalReason.PLAN,
            plan=record.plan,
            contracts=contracts,
            epic=epic or None,
            base_commit=setup.workspace.base_commit,
            limits=setup.limits,
            role_settings=agent_settings_to_data(setup.agents),
            setup_commands=setup.driver.setup,
            check_commands=setup.driver.checks,
            commits_granted=commits,
            acknowledged_paths=paths_to_acknowledge(contracts, epic or None),
            approved_by=by,
            approved_at=at,
            terminal=terminal,
        )
    except (ApprovalError, ContractError, GitError, OSError) as error:
        raise RunControlError(str(error)) from error


def _changed_approval(
    store: RunStore,
    run_id: str,
    change: ContractChangeRecord,
    commits: bool,
    by: str,
    terminal: str,
    at: str,
) -> Approval:
    """Return the current approval with the manifests as they are after a change."""
    current = current_approval(store, run_id)
    assert current is not None  # Otherwise no change is open.
    if commits and not current.commits_granted:
        raise RunControlError(
            "this approval only covers the changed contract, so it cannot permit commits"
        )
    top = load_setup(store, run_id).workspace.path
    slugs = [item.slug for item in current.contracts]
    # What is finished stays as it was approved, also after a reopened child.
    done = set(slugs[: slugs.index(change.slug)])
    done |= {slug for slug in slugs if child_commits(store, run_id, slug)}
    done.discard(change.slug)
    try:
        contracts = tuple(
            item if item.slug in done else _contract_now(store, run_id, top, item)
            for item in current.contracts
        )
        epic = current.epic and replace(
            current.epic, contract=read_contract(top / current.epic.draft_path)
        )
        # After reading, so that an edit in between is noticed.
        if not is_reviewed(store, run_id, top, change.slug):
            raise RunControlError(
                "the manifests were changed after the review, or a rejection was "
                "interrupted; resume the run to check them"
            )
        needed = {*paths_to_acknowledge(contracts, epic)}
        gone = {*paths_to_acknowledge(current.contracts, current.epic)} - needed
        paths = ({*current.acknowledged_paths} - gone) | needed
        return replace(
            current,
            reason=ApprovalReason.CONTRACT_CHANGE,
            plan=change.plan or current.plan,
            contracts=contracts,
            epic=epic,
            acknowledged_paths=tuple(sorted(paths)),
            approved_by=by,
            approved_at=at,
            terminal=terminal,
        )
    except (ApprovalError, ContractError, GitError, OSError) as error:
        raise RunControlError(str(error)) from error


def _contract_now(
    store: RunStore, run_id: str, top: Path, item: ApprovedContract
) -> ApprovedContract:
    promoted = load_hardening(store, run_id, item.slug).created is not None
    path = item.promoted_path if promoted else item.draft_path
    assert path is not None  # Only an epic has none.
    return replace(item, contract=read_contract(top / path), after_promotion=promoted)


def _drafts_unchanged(workspace: RunWorkspace, record: PlanningRecord) -> bool:
    files = uncommitted_files(workspace.path).items()
    return record.drafts == tuple(item for item in files if item[0].startswith(_DRAFTS))


def _draft_paths(approval: Approval) -> set[str]:
    epic = [approval.epic] if approval.epic else []
    return {item.draft_path for item in (*approval.contracts, *epic)}


def _differing(workspace: RunWorkspace, approval: Approval) -> list[str]:
    """Return the drafts that are not what the person approved."""
    wrong = []
    epic = [approval.epic] if approval.epic else []
    for item in (*approval.contracts, *epic):
        try:
            same = read_contract(workspace.path / item.draft_path) == item.contract
        except ContractError:
            same = False
        if not same:
            wrong.append(item.draft_path)
    return wrong


def _staged(workspace: RunWorkspace) -> bool:
    return bool(run_git(workspace.path, "diff", "--cached", "--name-only", "-z"))


def _tell(owner: RunOwner, kind: InputKind, text: str) -> None:
    try:
        tell_planner(owner, kind, text)
    except ValueError as error:
        raise RunControlError(str(error)) from error


def _move(
    owner: RunOwner, event: RunEvent, facts: RunFacts = RunFacts()
) -> RunPosition:
    position = owner.store.load(owner.run_id).position
    try:
        position = advance(position, event, facts)
    except InvalidTransitionError as error:
        raise RunControlError(str(error)) from error
    owner.save_position(position)
    return position


def _block(owner: RunOwner, reason: BlockReason, detail: str) -> RunPosition:
    position = advance(
        owner.store.load(owner.run_id).position,
        RunEvent.BLOCK,
        RunFacts(),
        block=reason,
    )
    owner.save_file(_BLOCK, json.dumps({"detail": detail}).encode())
    owner.save_position(position)
    return position


def _require_state(owner: RunOwner, *states: RunState) -> RunPosition:
    return _require(owner.store.load(owner.run_id).position, *states)


def _require(position: RunPosition, *states: RunState) -> RunPosition:
    if position.state not in states:
        raise RunControlError(_needed(position))
    return position


def _needed(position: RunPosition) -> str:
    needs = {
        RunState.NEEDS_INPUT: "it waits for your answer",
        RunState.AWAITING_APPROVAL: "it waits for you to approve or reject the plan",
        RunState.AWAITING_PERSON: "it waits for you to accept or reject",
        RunState.BLOCKED: "it can only be resumed or cancelled",
        RunState.APPROVED: "its plan is approved",
        RunState.DRAFTING: "it is being planned; resume it if no driver is running",
        RunState.RUNNING: "its children are in work; resume it if no driver is running",
    }
    text = needs.get(position.state, "nothing more can be done with it")
    return f"the run is in state '{position.state.value}': {text}"


def _refuse_inside_session() -> None:
    if os.environ.get(SESSION_MARKER):
        raise RunControlError("an agent session cannot decide anything about a run")


def _require_open(position: RunPosition) -> None:
    if position.state in _FINAL:
        raise RunControlError(_needed(position))


def _save_setup(owner: RunOwner, setup: RunSetup) -> None:
    place = setup.workspace
    data = {
        "workspace": {
            "path": str(place.path),
            "branch": place.branch,
            "base_commit": place.base_commit,
        },
        "agents": agent_settings_to_data(setup.agents),
        "driver": asdict(setup.driver),
        "limits": asdict(setup.limits),
        "base_checked": setup.base_checked,
    }
    owner.save_file(_SETUP, json.dumps(data, indent=2).encode() + b"\n")
