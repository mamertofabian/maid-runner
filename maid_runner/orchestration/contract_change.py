"""Changes of an approved contract, after a session found it wrong.

Implements "Contract changes after the lock" of
``docs/plans/orchestrated-maid-runs.md``, also for a child that is not locked yet. The
planner changes the contract or says why it stays, a fresh reviewer examines the change,
and the person approves everything that is material.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
    load_approvals,
    plan_from_data,
    plan_to_data,
)
from maid_runner.orchestration.child_contract import (
    ChildContract,
    approved_child,
    changed_child,
    contract_changes,
    contract_differences,
    load_child,
    manifest_changes,
)
from maid_runner.orchestration.child_lock import child_files
from maid_runner.orchestration.contract_change_prompts import (
    CONTRACT_CHANGE_SCHEMA,
    contract_change_message,
    contract_change_prompt,
    contract_review_prompt,
)
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.git_commands import run_git
from maid_runner.orchestration.dropped_files import (
    describe_dropped,
    dropped_files,
    keep_dropped,
    put_back,
)
from maid_runner.orchestration.hardening import (
    for_contract,
    load_hardening,
    save_hardening,
    settle_gaps,
)
from maid_runner.orchestration.implementation import (
    load_implementation,
    return_findings,
)
from maid_runner.orchestration.lock_revision import locked_child
from maid_runner.orchestration.planning import load_planning
from maid_runner.orchestration.planning_prompts import PLAN_REVIEW_SCHEMA
from maid_runner.orchestration.run_model import (
    BlockReason,
    RunEvent,
    RunFacts,
    RunPlan,
    RunPosition,
    RunState,
    advance,
)
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    SessionTask,
    run_command,
    run_session,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStore,
    RunStoreError,
)
from maid_runner.orchestration.session_changes import WriteStep, allowed_changes
from maid_runner.orchestration.workspace import uncommitted_files

_SHOWN = 4000
_NOTHING = (
    "Nothing. A manifest was put back as it was approved, or only its comments or its "
    "format were changed"
)


@dataclass(frozen=True)
class ContractChangeRecord:
    """How far the change of the contract of one child is.

    ``gaps`` are the reported ones that the planner works on, and empty if nothing is
    open. ``needed`` is the answer of the planner, ``reason`` says why, and ``plan`` is
    the plan that goes with it. ``changes`` is what the person must approve, for the
    files and the plan that ``reviewed`` identifies. ``approvals`` counts the approvals
    from before the report, so the later ones belong to it, and ``approved_at`` says when
    the last of them was given. ``edited`` says that the
    reviewed manifests are not as they were ``before``. ``heard`` counts the
    feedback that belongs to earlier gaps, and ``known`` are permitted differences from
    before. ``rounds`` counts reviews since the person last decided, also over several
    gaps, and ``attempts`` failed checks. ``withdrawn`` are the gaps since then after
    which the contract stayed the same.
    ``settled`` has a text for every gap that is settled, for the report.
    ``dropped`` are the files, with their text, that this change put back, and ``kept``
    is the folder of the run that has them. ``outdated`` identifies the locked manifest
    that the last change replaced.
    """

    slug: str
    gaps: tuple[str, ...] = ()
    session: str | None = None
    asked: bool = False
    needed: bool = False
    reason: str = ""
    plan: RunPlan | None = None
    feedback: tuple[str, ...] = ()
    delivered: int = 0
    before: str = ""
    problems: str = ""
    failure: str = ""
    attempts: int = 0
    rounds: int = 0
    reviewed: str = ""
    edited: bool = False
    changes: tuple[str, ...] = ()
    approvals: int = 0
    approved_at: str = ""
    heard: int = 0
    known: tuple[str, ...] = ()
    given_up: BlockReason | None = None
    withdrawn: tuple[str, ...] = ()
    settled: tuple[str, ...] = ()
    remarks: tuple[str, ...] = ()
    dropped: dict[str, str] = field(default_factory=dict)
    kept: str = ""
    outdated: str = ""


def load_contract_change(
    store: RunStore, run_id: str, slug: str
) -> ContractChangeRecord:
    """Return how far a change of the contract is, also before the first one.

    Raises RunStoreError if the record cannot be read.
    """
    name = _file(slug)
    try:
        data = json.loads(store.read_file(run_id, name))
        texts = {
            key: tuple(data[key])
            for key in (
                "gaps",
                "feedback",
                "changes",
                "known",
                "withdrawn",
                "settled",
                "remarks",
            )
        }
        plan = plan_from_data(data["plan"]) if data["plan"] else None
        reason = BlockReason(data["given_up"]) if data["given_up"] else None
        return ContractChangeRecord(
            **{**data, **texts, "plan": plan, "given_up": reason}
        )
    except RunFileMissingError:
        return ContractChangeRecord(slug)
    except (KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error


def open_change(store: RunStore, run_id: str) -> ContractChangeRecord | None:
    """Return the change of a contract that the run works on or waits for.

    Also right after the gap was reported. None if no contract of an approved plan has a
    gap.
    """
    try:
        approval = current_approval(store, run_id)
    except ApprovalInvalidError:
        return None
    for child in approval.plan.children if approval else ():
        if gaps := _open_gaps(store, run_id, child.slug):
            record = load_contract_change(store, run_id, child.slug)
            if record.gaps == gaps:
                return record
            return ContractChangeRecord(child.slug, gaps=gaps)
    return None


def is_reviewed(store: RunStore, run_id: str, top: Path, slug: str) -> bool:
    """Whether the change of a child passed the review and is as it was then.

    ``top`` is the worktree of the run. Not after a rejection, also an interrupted one.
    """
    record = load_contract_change(store, run_id, slug)
    return (
        record.gaps != ()
        and record.delivered == len(record.feedback)
        and record.reviewed == _state(store, run_id, top, slug, record.plan)
    )


def change_contract(context: RunContext, slug: str) -> RunPosition:
    """Let the planner settle the gap that a session reported for a child.

    The position is ``awaiting_approval`` if the change is material. It is ``running``
    if the contract stays, or if the approval already covers the change. Raises
    RunBlockedError and RunStoppedError, and can be called again after them and after a
    rejection.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.DRAFTING:
        raise ValueError(f"a run in state '{position.state.value}' changes no contract")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    child = load_child(context, slug)
    if settle_contract(context, slug) or not (
        gaps := _open_gaps(owner.store, owner.run_id, slug)
    ):
        # An earlier call settled it, but could not store the position.
        return _move(context, position, RunEvent.CHANGE_SETTLED)
    record = load_contract_change(owner.store, owner.run_id, slug)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    if not record.gaps:
        record = _next_gap(context, child, record, gaps)
        # Stored now, or a kill would make what the planner writes look like the start.
        _save(owner, record)
    while True:
        _refuse_other_changes(context, child)
        if (
            not record.asked
            or record.problems
            or record.delivered < len(record.feedback)
        ):
            record = _ask_planner(context, child, record)
        elif record.reviewed != _state_now(context, child.plan.slug, record.plan):
            record = _checked(context, child, record)
        elif _material(context, child, record):
            _save(owner, record)
            return _move(context, position, RunEvent.PLAN_NEEDS_APPROVAL)
        else:
            _save(owner, record)
            _settle(context, child, record)
            return _move(context, position, RunEvent.CHANGE_SETTLED)
        _save(owner, record)


def settle_contract(context: RunContext, slug: str) -> bool:
    """Return the work to its writers if the approval covers the reviewed change.

    False if no change waits for this. ``harden_child``, or ``change_locked_tests`` and
    ``implement_child``, then go on with what the contract says now.
    """
    owner = context.owner
    record = load_contract_change(owner.store, owner.run_id, slug)
    if not record.gaps:
        return False
    child = load_child(context, slug)
    if record.gaps != (gaps := _open_gaps(owner.store, owner.run_id, slug)):
        # An earlier call did it, but could not record that. There may be a new gap.
        _save(owner, _closed(record, _approved_since(context, record)))
        return not gaps
    top = context.workspace.path
    if not is_reviewed(owner.store, owner.run_id, top, slug) or _material(
        context, child, record
    ):
        return False
    _settle(context, child, record)
    return True


def tell_contract_planner(owner: RunOwner, slug: str, feedback: str) -> None:
    """Record what the person says about a change. It grants new attempts and rounds.

    Raises ValueError if no gap of this child is open.
    """
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("the feedback is empty")
    record = load_contract_change(owner.store, owner.run_id, slug)
    if not record.gaps:
        raise ValueError(
            f"no change of the contract of {slug} is open yet. If a gap was just "
            "reported, resume the run without feedback first"
        )
    told = replace(
        record,
        feedback=(*record.feedback, feedback),
        given_up=None,
        withdrawn=(),
        attempts=0,
        rounds=0,
    )
    _save(owner, told)


def lock_is_outdated(context: RunContext, slug: str) -> bool:
    """Whether a settled change of the contract edited the manifest after its lock."""
    owner = context.owner
    record = load_contract_change(owner.store, owner.run_id, slug)
    if not record.outdated:
        return False
    locked = locked_child(context, slug).manifest.encode(errors="surrogateescape")
    return record.outdated == _digest(locked.decode("latin-1"))


def plan_changes(before: RunPlan, after: RunPlan) -> list[str]:
    """Return in plain words, and without leaving anything out, how two plans differ."""
    old, new = plan_to_data(before), plan_to_data(after)
    found = []
    for name in ("goal", "assumptions", "out_of_scope"):
        if old[name] != new[name]:
            found.append(
                f"The plan: {name} was changed from {_text(old[name])} to "
                f"{_text(new[name])}"
            )
    for name, key in (("children", "slug"), ("criteria", "id")):
        olds = {item[key]: item for item in old[name]}
        news = {item[key]: item for item in new[name]}
        found += [
            f"The plan: {item} was changed from {_text(olds.get(item))} to "
            f"{_text(news.get(item))}"
            for item in dict.fromkeys([*olds, *news])
            if olds.get(item) != news.get(item)
        ]
    return found


def approval_before(
    store: RunStore, run_id: str, record: ContractChangeRecord
) -> Approval:
    """Return the approval that applied when the gap of ``record`` was reported.

    Raises ApprovalInvalidError if it is gone, because a changed record of the approvals
    was discarded since. Then nobody can say what the person approved for this gap.
    """
    given = load_approvals(store, run_id)
    if not record.approvals:
        return given[-1]  # Nobody has worked on the gap yet.
    if (
        record.approvals > len(given)
        or given[record.approvals - 1].approved_at != record.approved_at
    ):
        raise ApprovalInvalidError(
            f"the approval from before the change of {record.slug} is gone, so nobody "
            "can say what was approved since. This run cannot go on, but its branch and "
            "worktree are kept"
        )
    return given[record.approvals - 1]


def _approved_since(
    context: RunContext, record: ContractChangeRecord
) -> tuple[str, ...]:
    """Return what the approvals after the report say otherwise than the one before it.

    The approvals themselves say it, whatever happened to the files or to the driver.
    """
    store, run_id = context.owner.store, context.owner.run_id
    try:
        before = approval_before(store, run_id, record)
    except ApprovalInvalidError as error:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, str(error)) from error
    now = _approved(store, run_id)
    earlier = {item.slug: item for item in before.contracts}
    found = plan_changes(before.plan, now.plan)
    for item in now.contracts:
        if item == earlier[item.slug]:
            continue  # As finished children, whose promotion was another one.
        old = approved_child(context, before, item.slug)
        if item.after_promotion and item.promoted_path:
            created = load_hardening(store, run_id, item.slug).created
            changes = contract_differences(old, item.contract, created)
            found += _named(item.promoted_path, changes)
        else:
            found += _named(item.draft_path, contract_differences(old, item.contract))
    if now.epic and before.epic != now.epic:
        found.append(f"{now.epic.draft_path} was changed")
    return tuple(found)


def _open_gaps(store: RunStore, run_id: str, slug: str) -> tuple[str, ...]:
    """Return the gaps that keep the child from going on."""
    tests = load_hardening(store, run_id, slug)
    if tests.created is None:
        return tests.gaps
    return load_implementation(store, run_id, slug).gaps


def _next_gap(
    context: RunContext,
    child: ChildContract,
    record: ContractChangeRecord,
    gaps: tuple[str, ...],
) -> ContractChangeRecord:
    """Start the work on another gap, unless the planner has already answered it."""
    try:
        # For example the tests, which are declared after the approval.
        known = tuple(_in_manifests(context, child, True))
    except ContractError:
        known = ()
    given = load_approvals(context.owner.store, context.owner.run_id)
    record = replace(
        record,
        gaps=gaps,
        heard=len(record.feedback),
        known=known,
        approvals=len(given),
        approved_at=given[-1].approved_at,
        asked=False,
        needed=False,
        reason="",
        plan=None,
        before=_state_now(context, child.plan.slug, None),
        problems="",
        failure="",
        attempts=0,
        reviewed="",
        edited=False,
        changes=(),
    )
    if set(gaps) <= set(record.withdrawn):
        problems = _listed(["the same gap was reported again", *gaps])
        raise _give_up(
            context, replace(record, problems=problems), BlockReason.NO_PROGRESS
        )
    if record.rounds >= context.limits.review_rounds:
        raise _give_up(
            context,
            replace(record, problems=_listed(list(gaps))),
            BlockReason.REVIEW_UNRESOLVED,
        )
    return record


def _ask_planner(
    context: RunContext, child: ChildContract, record: ContractChangeRecord
) -> ContractChangeRecord:
    owner, settings = context.owner, context.agents.roles[AgentRole.PLANNER]
    adapter = context.adapters.get(settings.agent)
    session = record.session
    if session is None:
        # The planner of the run knows the task. An empty text means a new session.
        session = load_planning(owner.store, owner.run_id).session
    resumed = session or None if adapter and adapter.can_resume else None
    manifest = _manifest(owner.store, owner.run_id, child.plan.slug)
    drafts = _later_drafts(owner.store, owner.run_id, child.plan.slug)
    if resumed is None or not record.asked:
        prompt = contract_change_prompt(
            f".{settings.agent}/skills",
            manifest,
            drafts,
            plan_to_data(record.plan or _approval(context).plan),
            record.gaps,
            record.feedback[: record.heard],
            () if record.asked else record.feedback[record.heard :],
        )
        if record.asked:
            prompt += "\n" + contract_change_message(
                record.feedback[record.heard :], record.problems
            )
    else:
        prompt = contract_change_message(
            record.feedback[record.delivered :], record.problems
        )
    task = SessionTask(
        role=AgentRole.PLANNER,
        prompt=prompt,
        result_schema=CONTRACT_CHANGE_SCHEMA,
        allowance=allowed_changes(
            WriteStep.CONTRACT_CHANGE, manifest, run_drafts=drafts
        ),
        resume_session=resumed,
        active_manifest=manifest,
    )
    try:
        done = run_session(context, task)
    except RunBlockedError as error:
        if error.reason is BlockReason.AGENT_UNAVAILABLE:
            # The CLI may not know the session any more. The next one starts afresh.
            _save(owner, replace(record, session=""))
        raise
    answer = dict(done.result)
    needed, reason = answer.pop("change_needed"), answer.pop("reason").strip()
    record = replace(
        record,
        session=done.session_id,
        asked=True,
        needed=needed,
        reason=reason,
        delivered=len(record.feedback),
        problems="",
        reviewed="",
        changes=(),
    )
    if not needed:
        return replace(record, plan=None)
    try:
        return replace(record, plan=plan_from_data(answer))
    except ValueError as error:
        problem = f"the plan is not valid: {error}"
        return _rejected(context, child, record, [problem])


def _checked(
    context: RunContext, child: ChildContract, record: ContractChangeRecord
) -> ContractChangeRecord:
    """Check the answer without a model, and then let a reviewer examine the change."""
    state = _state_now(context, child.plan.slug, record.plan)
    if problems := _problems(context, child, record):
        return _rejected(context, child, record, problems)
    changes = _material(context, child, record)
    same = _state_now(context, child.plan.slug, None) == record.before
    if record.needed and same and not changes:
        nothing = "You say that a change is needed, but nothing was changed"
        return _rejected(context, child, record, [nothing])
    if changes and not record.needed:
        text = "You say that the contract stays, but this is not as approved:"
        return _rejected(context, child, record, [text, *changes])
    if same and not changes:
        if record.withdrawn:
            # The one who reports it and the planner do not agree.
            listed = _listed([*record.gaps, f"the planner: {record.reason}"])
            raise _give_up(
                context, replace(record, problems=listed), BlockReason.NO_PROGRESS
            )
        return replace(record, attempts=0, edited=False, reviewed=state)
    record = replace(record, attempts=0, edited=not same)
    return _reviewed(context, child, record, changes, state)


def _problems(
    context: RunContext, child: ChildContract, record: ContractChangeRecord
) -> list[str]:
    """Return what is wrong with the changed files and the plan."""
    owner = context.owner
    approval, manifest = _approval(context), _manifest(
        owner.store, owner.run_id, child.plan.slug
    )
    problems = [] if record.reason else ["The reason is empty"]
    done = _finished(owner.store, owner.run_id, approval, child.plan.slug)
    problems += _plan_problems(approval, done, record.plan)
    top, changed = context.workspace.path, uncommitted_files(context.workspace.path)
    for path in sorted(
        _editable(owner.store, owner.run_id, child.plan.slug) & {*changed, manifest}
    ):
        # A link could lead to a file that changes after the review unnoticed.
        if (top / path).is_symlink() or not (top / path).is_file():
            problems.append(f"{path} is missing or not a regular file")
            continue
        try:
            contract = read_contract(top / path)
        except ContractError as error:
            problems.append(f"{path}: {error}")
            continue
        command = maid_command(
            context.driver, "validate", path, "--mode", "schema", "--quiet"
        )
        result, output = run_command(context, f"schema check of {path}", command)
        if not result.passed:
            shown = output.strip()[-_SHOWN:]
            problems.append(f"{path}: maid validate failed:\n{shown}")
        elif path == manifest:
            # Tests may be changed as far as the new contract declares it.
            changed_to = changed_child(context, child.plan.slug, contract)
            dropped = dropped_files(context, child.plan.slug, changed_to)
            problems += contract_changes(
                context, replace(child, contract=contract), path, dropped=dropped
            )
    return problems


def _plan_problems(
    approval: Approval, done: list[str], plan: RunPlan | None
) -> list[str]:
    """Return which finished or unknown parts of the plan were changed."""
    if plan is None:
        return []
    before = approval.plan
    if [item.slug for item in plan.children] != [i.slug for i in before.children]:
        return ["The children and their order cannot be changed any more"]
    return [
        f"{slug} is finished, so its part of the plan must stay as it is"
        for slug in done
        if _part(plan, slug) != _part(before, slug)
    ]


def _part(plan: RunPlan, slug: str) -> list[Any]:
    """Return what a plan says about one child."""
    return [
        *(item for item in plan.children if item.slug == slug),
        *(item for item in plan.criteria if item.child == slug),
    ]


def _material(
    context: RunContext, child: ChildContract, record: ContractChangeRecord
) -> tuple[str, ...]:
    """Return everything that differs from the approval and needs a new one."""
    approval, top = _approval(context), context.workspace.path
    found = list(plan_changes(approval.plan, record.plan or approval.plan))
    try:
        found += _in_manifests(context, child, False)
        epic = approval.epic
        if epic and read_contract(top / epic.draft_path) != epic.contract:
            found.append(f"{epic.draft_path} was changed")
    except ContractError as error:
        found.append(str(error))
    return tuple(found)


def _in_manifests(
    context: RunContext, child: ChildContract, permitted: bool
) -> list[str]:
    """Return what this manifest and the later drafts say otherwise than the approval."""
    owner, slug = context.owner, child.plan.slug
    manifest = _manifest(owner.store, owner.run_id, slug)
    created = load_hardening(owner.store, owner.run_id, slug).created
    found = _named(
        manifest, manifest_changes(context, child, manifest, created, permitted)
    )
    for later in _later_slugs(owner.store, owner.run_id, slug):
        other = load_child(context, later)
        draft = other.comparison.draft_path
        found += _named(
            draft, manifest_changes(context, other, draft, permitted=permitted)
        )
    return found


def _reviewed(
    context: RunContext,
    child: ChildContract,
    record: ContractChangeRecord,
    changes: tuple[str, ...],
    state: str,
) -> ContractChangeRecord:
    owner, approval = context.owner, _approval(context)
    agent = context.agents.roles[AgentRole.PLAN_REVIEWER].agent
    free = [
        f"{text} (needs no approval)"
        for text in _in_manifests(context, child, True)
        if text not in record.known
    ]
    done = _approved_since(context, record)
    free += [f"{text} (approved by the person since then)" for text in done]
    shown = [*changes, *free] or [_NOTHING]
    session = run_session(
        context,
        SessionTask(
            role=AgentRole.PLAN_REVIEWER,
            prompt=contract_review_prompt(
                f".{agent}/skills",
                _manifest(owner.store, owner.run_id, child.plan.slug),
                _later_drafts(owner.store, owner.run_id, child.plan.slug),
                plan_to_data(record.plan or approval.plan),
                record.gaps,
                record.reason,
                shown,
                record.feedback[record.heard :],
                record.feedback[: record.heard],
            ),
            result_schema=PLAN_REVIEW_SCHEMA,
        ),
    )
    blocking: list[str] = []
    remarks: list[str] = []
    for finding in session.result["findings"]:
        text = f"{finding['location']}: {finding['problem']} {finding['suggestion']}"
        (blocking if finding["blocking"] else remarks).append(text.strip())
    record = replace(
        record,
        rounds=record.rounds + 1,
        problems=_listed(blocking),
        remarks=tuple(dict.fromkeys((*record.remarks, *remarks))),
    )
    if not blocking:
        return replace(record, reviewed=state, changes=changes)
    if record.rounds >= context.limits.review_rounds:
        raise _give_up(context, record, BlockReason.REVIEW_UNRESOLVED)
    return record


def _settle(
    context: RunContext, child: ChildContract, record: ContractChangeRecord
) -> None:
    """Tell the writers how the gap was settled, and close it."""
    owner, slug = context.owner, child.plan.slug
    tests = load_hardening(owner.store, owner.run_id, slug)
    if dropped := dropped_files(context, slug):
        # Stored first, or a kill in between would lose the work.
        # What an earlier try has stored is the work, and not what was left of it.
        record = replace(record, dropped={**dropped, **record.dropped}, kept="")
        _save(owner, record)
        put_back(context, slug, dropped)
    if record.dropped and not record.kept:
        # The writers get only the beginning of a long text.
        record = replace(record, kept=keep_dropped(owner, slug, record.dropped))
        _save(owner, record)
    approved = _approved_since(context, record)
    text = _outcome(record, approved)
    text = f"{text}\n{describe_dropped(record.dropped, kept=record.kept)}".strip()
    if tests.created is None:
        if text not in tests.problems:
            problems = f"{text}\n{tests.problems}".strip()
            save_hardening(owner, replace(tests, problems=problems))
        settle_gaps(owner, slug)
    else:
        work = load_implementation(owner.store, owner.run_id, slug)
        path = context.workspace.path / child.comparison.promoted_path
        locked = locked_child(context, slug).manifest.encode(errors="surrogateescape")
        claim = work.test_claim
        # Without a change, it is the test author who edited the manifest.
        changed = path.read_bytes() != locked and bool(approved or record.edited)
        if changed:
            record = replace(record, outdated=_digest(locked.decode("latin-1")))
            _save(owner, record)
        # A criterion can change without the manifest.
        same = for_contract(child, tests).basis == tests.basis
        if claim or changed or not same:
            # The lock belongs to the old contract, so the tests are looked at again.
            # The author of an open claim must read the answer in any case.
            claim = f"{claim}\n{text}".strip()
        problems = f"{text}\n{work.problems}".strip()
        return_findings(owner, slug, problems, claim, "")
    _save(owner, _closed(record, approved))


def _outcome(record: ContractChangeRecord, approved: tuple[str, ...]) -> str:
    """Return how the open gap was settled, in words for a writer and the report."""
    if approved:
        what = f"The person approved these changes:\n{_listed(list(approved))}"
    elif record.edited:
        what = "A manifest was changed, in a way that needs no new approval."
    else:
        what = "The contract stays as it is."
    return (
        f"This problem of the contract was reported:\n{_listed(list(record.gaps))}\n"
        f"{what}\nThe planner says why: {record.reason}\n"
        "Read the manifest again, and work with what it says now."
    )


def _names(record: ContractChangeRecord) -> str:
    if not record.dropped:
        return ""
    names = ", ".join(record.dropped)
    return f"\nThese files were put back: {names}\nWhat was in them is in {record.kept}"


def _closed(
    record: ContractChangeRecord, approved: tuple[str, ...]
) -> ContractChangeRecord:
    changed = record.edited or approved
    withdrawn = () if changed else (*record.withdrawn, *record.gaps)
    return replace(
        record,
        gaps=(),
        rounds=0 if approved else record.rounds,
        withdrawn=withdrawn,
        settled=(*record.settled, f"{_outcome(record, approved)}{_names(record)}"),
        dropped={},
        kept="",
    )


def _rejected(
    context: RunContext,
    child: ChildContract,
    record: ContractChangeRecord,
    problems: list[str],
) -> ContractChangeRecord:
    """Return the record with problems for the planner, unless that is useless."""
    said = [record.needed, record.reason]
    failure = _digest([_state_now(context, child.plan.slug, record.plan), said])
    repeated = record.attempts > 0 and record.failure == failure
    record = replace(
        record,
        problems=_listed(problems),
        failure=failure,
        attempts=record.attempts + 1,
    )
    if repeated:
        raise _give_up(context, record, BlockReason.NO_PROGRESS)
    if record.attempts >= context.limits.attempts_per_gate:
        raise _give_up(context, record, BlockReason.ATTEMPTS_EXHAUSTED)
    return record


def _give_up(
    context: RunContext, record: ContractChangeRecord, reason: BlockReason
) -> RunBlockedError:
    """Record that only the person can help, and return the error to raise."""
    _save(context.owner, replace(record, given_up=reason))
    return _limit_reached(record, reason)


def _limit_reached(
    record: ContractChangeRecord, reason: BlockReason
) -> RunBlockedError:
    tried = (
        f"the contract is not settled after {record.rounds} reviews"
        if reason is BlockReason.REVIEW_UNRESOLVED
        else "the gap in the contract is not settled"
    )
    return RunBlockedError(reason, f"{record.slug}: {tried}:\n{record.problems}")


def _refuse_other_changes(context: RunContext, child: ChildContract) -> None:
    owner = context.owner
    files = child_files(child.plan.slug)
    code = allowed_changes(
        WriteStep.IMPLEMENTATION, files.promoted, child.contract
    ).paths
    own = {files.draft, files.promoted, files.lock, *child.test_files, *code}
    # They are put back when the change is settled, and it may still name them again.
    own |= dropped_files(context, child.plan.slug).keys()
    changed = set(uncommitted_files(context.workspace.path))
    if other := sorted(
        changed - own - _editable(owner.store, owner.run_id, child.plan.slug)
    ):
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"these files do not belong to {child.plan.slug}: {', '.join(other[:20])}",
        )


def _approval(context: RunContext) -> Approval:
    return _approved(context.owner.store, context.owner.run_id)


def _approved(store: RunStore, run_id: str) -> Approval:
    try:
        approval = current_approval(store, run_id)
    except ApprovalInvalidError as error:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, str(error)) from error
    # Whoever asks for a child has read it before.
    assert approval is not None
    return approval


def _manifest(store: RunStore, run_id: str, slug: str) -> str:
    """Return the promoted manifest, or the draft before the lock."""
    files = child_files(slug)
    locked = load_hardening(store, run_id, slug).created is not None
    return files.promoted if locked else files.draft


def _finished(store: RunStore, run_id: str, approval: Approval, slug: str) -> list[str]:
    """Return the other children that are finished. Their contracts stay.

    These are the earlier ones, and later ones too if this child was reopened.
    """
    # Not above, because that module needs this one.
    from maid_runner.orchestration.child_commit import child_commits

    slugs = [item.slug for item in approval.plan.children]
    later = slugs[slugs.index(slug) + 1 :]
    done = [item for item in later if child_commits(store, run_id, item)]
    return [*slugs[: slugs.index(slug)], *done]


def _later_slugs(store: RunStore, run_id: str, slug: str) -> list[str]:
    """Return the children after this one that are still drafts."""
    approval = _approved(store, run_id)
    done = _finished(store, run_id, approval, slug)
    slugs = [item.slug for item in approval.plan.children]
    return [item for item in slugs[slugs.index(slug) + 1 :] if item not in done]


def _later_drafts(store: RunStore, run_id: str, slug: str) -> tuple[str, ...]:
    """Return the epic and the drafts of the children after this one."""
    approval = _approved(store, run_id)
    epic = (approval.epic.draft_path,) if approval.epic else ()
    later = _later_slugs(store, run_id, slug)
    return (*epic, *(child_files(name).draft for name in later))


def _editable(store: RunStore, run_id: str, slug: str) -> frozenset[str]:
    drafts = _later_drafts(store, run_id, slug)
    return frozenset((*drafts, _manifest(store, run_id, slug)))


def _state(
    store: RunStore, run_id: str, top: Path, slug: str, plan: RunPlan | None
) -> str:
    """Identify the manifests that the planner may change, and the plan.

    With the last commit, or a change that somebody commits would not be noticed.
    """
    mine = _editable(store, run_id, slug)
    changed = uncommitted_files(top).items()
    files = {path: value for path, value in changed if path in mine}
    head = run_git(top, "rev-parse", "HEAD").decode()
    return _digest([head, files, plan_to_data(plan) if plan else None])


def _state_now(context: RunContext, slug: str, plan: RunPlan | None) -> str:
    owner = context.owner
    return _state(owner.store, owner.run_id, context.workspace.path, slug, plan)


def _move(context: RunContext, position: RunPosition, event: RunEvent) -> RunPosition:
    facts = RunFacts(approval_current=True)
    position = advance(position, event, facts)
    context.owner.save_position(position)
    return position


def _named(path: str, changes: tuple[str, ...]) -> list[str]:
    return [f"{path}: {change}" for change in changes]


def _listed(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _text(value: Any) -> str:
    return "nothing" if value is None else json.dumps(value, ensure_ascii=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _file(slug: str) -> str:
    return f"contract_change/{slug}.json"


def _save(owner: RunOwner, record: ContractChangeRecord) -> None:
    data: Mapping[str, Any] = {
        **asdict(record),
        "plan": plan_to_data(record.plan) if record.plan else None,
    }
    # Escaped, because an answer can hold a file name that is no Unicode.
    owner.save_file(_file(record.slug), json.dumps(data, indent=2).encode())
