"""Changes of the locked tests of one child, while its code is written or reviewed.

Implements step 10 of "One child, step by step" and "Changing locked tests" in
``docs/plans/orchestrated-maid-runs.md``. The test author decides whether a claim about
the tests is right. A fresh reviewer classifies every difference from the locked tests,
and only the person can permit a weaker one.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from enum import Enum
from typing import Any

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.child_contract import (
    ChildContract,
    approved_drafts,
    contract_changes,
    load_child,
)
from maid_runner.orchestration.child_lock import check_red, child_files
from maid_runner.orchestration.contract_change import lock_is_outdated
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.hardening import (
    CriterionLink,
    HardeningRecord,
    UnprovenCriterion,
    answer_problems,
    failing_checks,
    for_contract,
    load_hardening,
    lose_proofs,
    save_hardening,
)
from maid_runner.orchestration.implementation import (
    load_implementation,
    return_findings,
    return_to_implementer,
    tell_implementer,
)
from maid_runner.orchestration.lock_revision import (
    locked_child,
    restore_locked,
    revise_lock,
)
from maid_runner.orchestration.locked_tests_prompts import (
    CHANGE_REVIEW_SCHEMA,
    CHANGE_SCHEMA,
    change_message,
    change_prompt,
    change_review_prompt,
)
from maid_runner.orchestration.run_model import (
    BlockReason,
    RunEvent,
    RunFacts,
    RunPosition,
    RunState,
    StopReason,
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
from maid_runner.orchestration.session_changes import (
    Allowance,
    WriteStep,
    allowed_changes,
)
from maid_runner.orchestration.workspace import uncommitted_files

_SHOWN = 6000
_DECISION = "decision"
_WAITING = "weaker_tests.json"
_LEFT_OUT = (
    "Only a new test proves it well enough, says the test author. The committed code "
    "passes that test already, so it cannot be locked."
)
_SILENT = "It lost its test, and no locked test was named for it since."


class ChangeKind(str, Enum):
    """What a difference does to the strength of the locked tests."""

    ADDED = "added"
    TIGHTENED = "tightened"
    EQUIVALENT = "equivalent"
    WEAKENED = "weakened"
    REMOVED = "removed"

    @property
    def is_weaker(self) -> bool:
        """Whether only the person can permit it."""
        return self in (ChangeKind.WEAKENED, ChangeKind.REMOVED)


@dataclass(frozen=True)
class ChangedTest:
    """One difference from the locked tests, or a criterion that lost its test."""

    path: str
    kind: ChangeKind
    reason: str
    difference: str = ""


@dataclass(frozen=True)
class LockedTestsRecord:
    """How far the change of the locked tests of one child is.

    ``wanted`` is the claim that is open, or empty. ``changes`` belong to the files that
    ``reviewed`` identifies, and ``accepted`` identifies the ones whose weaker tests the
    person permitted. An answer of the author ends both, and ``summary`` is what it said.
    ``refused`` says that the locked tests must come back. ``locking`` says that the new
    lock was started. ``closing`` is what the
    implementer is told at the end of the claim. Unless it is None, only that is left to
    do. ``rounds`` counts reviews and claims that were turned down since the last text
    from the person, ``attempts`` failed checks. ``settled`` are all changes of the lock
    so far, for the report, and ``remarks`` the findings that did not block.
    ``started`` identifies the files as the claim found them, and ``relock`` says that
    the contract was another one than that of the lock then. ``untestable`` are changes
    that could not be locked, because the committed code passes them already; the reason
    is the claim. ``left_out`` says that the locked tests must come back for this, and
    names the criteria that lose their proof with it.
    """

    slug: str
    wanted: str = ""
    session: str | None = None
    asked: bool = False
    links: tuple[CriterionLink, ...] = ()
    unproven: tuple[UnprovenCriterion, ...] = ()
    right: str = ""
    summary: str = ""
    feedback: tuple[str, ...] = ()
    delivered: int = 0
    problems: str = ""
    failure: str = ""
    checks_told: bool = False
    attempts: int = 0
    rounds: int = 0
    reviewed: str = ""
    changes: tuple[ChangedTest, ...] = ()
    accepted: str = ""
    locking: bool = False
    closing: str | None = None
    refused: str = ""
    given_up: BlockReason | None = None
    settled: tuple[ChangedTest, ...] = ()
    remarks: tuple[str, ...] = ()
    started: str = ""
    relock: bool = False
    untestable: tuple[ChangedTest, ...] = ()
    left_out: tuple[str, ...] | None = None


def load_locked_tests(store: RunStore, run_id: str, slug: str) -> LockedTestsRecord:
    """Return how far a change of the locked tests is, also before the first one.

    Raises RunStoreError if the record cannot be read.
    """
    try:
        return _read_record(store, run_id, _file(slug))
    except RunFileMissingError:
        return LockedTestsRecord(slug)


def waiting_tests(store: RunStore, run_id: str) -> LockedTestsRecord:
    """Return the child whose weaker tests wait for the person.

    It is the record as it was when the run stopped. Raises ValueError if the run does
    not wait for this.
    """
    if store.load(run_id).position.stop is not StopReason.WEAKER_TEST:
        raise ValueError("no weaker test waits for a decision")
    return _read_record(store, run_id, _WAITING)


def change_locked_tests(context: RunContext, slug: str) -> RunPosition:
    """Settle the claim about a test that ``implement_child`` or a review left open.

    The position stays ``running`` once the claim is settled, with a new lock or because
    the tests are right. Then ``implement_child`` goes on. It is ``awaiting_person`` for
    a weaker test and ``drafting`` if the contract must change. Raises RunBlockedError
    and RunStoppedError, and can be called again after them.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.RUNNING:
        raise ValueError(f"a run in state '{position.state.value}' has no work")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    record = load_locked_tests(owner.store, owner.run_id, slug)
    work = load_implementation(owner.store, owner.run_id, slug)
    if work.gaps:
        return _move(context, position, RunEvent.CONTRACT_CHANGE)
    if record.refused and record.relock:
        record = _correct(record)
        _save(owner, record)
    elif record.refused:
        record = _take_back(context, record, work.problems)
    elif record.closing is not None:
        # An earlier call settled the claim, but could not finish.
        record = _finish(context, record)
    work = load_implementation(owner.store, owner.run_id, slug)
    if not work.test_claim:
        return position
    child = load_child(context, slug)
    reviewed = record.reviewed == _tests_digest(context, child)
    if record.locking and reviewed and not _differs(context, child):
        # A driver died after the new lock was made. Nothing is left to decide.
        _lock_again(context, record, work.problems)
        return position
    if record.wanted != work.test_claim:
        record = _next_claim(context, record, work.test_claim)
        _save(owner, record)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    while True:
        _refuse_other_changes(context, child)
        promoted, hardened = child.comparison.promoted_path, _hardened(context, slug)
        try:
            gaps = contract_changes(context, child, promoted, hardened.created)
        except ContractError:
            gaps = ()  # The checks return this to the author.
        if gaps:
            return_findings(
                owner, slug, work.problems, work.test_claim, "\n".join(gaps)
            )
            return _move(context, position, RunEvent.CONTRACT_CHANGE)
        if (
            not record.asked
            or record.problems
            or record.delivered < len(record.feedback)
        ):
            record, gap = _ask_author(context, child, record)
        elif record.right and not (
            _differs(context, child) or _is_other_contract(context, child)
        ):
            # The answer must be usable if it has to settle a proof that was lost.
            if _open_proofs(context, slug) and (
                wrong := answer_problems(
                    context, child, promoted, (), record.links, record.unproven
                )
            ):
                record, gap = _rejected(context, child, record, wrong), ""
            else:
                _turn_down(context, record, work.problems)
                return position
        elif record.reviewed != _tests_digest(context, child):
            record, gap = _checked(context, child, record)
        elif _weaker(record) and record.accepted != record.reviewed:
            _save(owner, record)
            _save(owner, record, _WAITING)
            return _move(
                context, position, RunEvent.PERSON_NEEDED, StopReason.WEAKER_TEST
            )
        else:
            _lock_again(context, record, work.problems)
            return position
        _save(owner, record)
        if gap:
            return_findings(owner, slug, work.problems, work.test_claim, gap)
            return _move(context, position, RunEvent.CONTRACT_CHANGE)


def tell_locked_tests(owner: RunOwner, slug: str, feedback: str) -> None:
    """Record feedback of the person on a change that is stuck. It grants new rounds."""
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("the feedback is empty")
    if owner.store.load(owner.run_id).position.stop is StopReason.WEAKER_TEST:
        raise ValueError(f"{slug} waits for a decision, which takes feedback itself")
    record = load_locked_tests(owner.store, owner.run_id, slug)
    texts = (*record.feedback, feedback)
    _save(owner, replace(record, feedback=texts, given_up=None, attempts=0, rounds=0))


def decide_weaker_tests(owner: RunOwner, feedback: str | None = None) -> None:
    """Record what the person says about the weaker tests that the run stopped for.

    Without feedback they are permitted, for exactly these files. With it the locked
    tests come back, and the implementer reads why. After a changed contract the tests
    go to their author instead. Raises ValueError if no weaker test waits.
    """
    record = waiting_tests(owner.store, owner.run_id)
    if feedback is None:
        decided = replace(record, accepted=record.reviewed)
    elif not feedback.strip():
        raise ValueError("the feedback is empty")
    else:
        decided = replace(record, refused=feedback)
    data = {
        "stop": StopReason.WEAKER_TEST.value,
        "child": record.slug,
        "changes": [asdict(item) for item in _weaker(record)],
        "accepted": feedback is None,
        "feedback": feedback,
    }
    owner.record_intent(_DECISION, data)
    _save(owner, decided)
    owner.record_result(_DECISION, data)


def _next_claim(
    context: RunContext, record: LockedTestsRecord, claim: str
) -> LockedTestsRecord:
    """Start the work on another claim, unless there were too many without an end."""
    unresolved = record.given_up is BlockReason.REVIEW_UNRESOLVED
    if unresolved or record.rounds >= context.limits.review_rounds:
        listed = f"- {claim}"
        record = replace(record, problems=listed)
        raise _give_up(context, record, BlockReason.REVIEW_UNRESOLVED)
    child = load_child(context, record.slug)
    now = _tests_digest(context, child)
    relock = _is_other_contract(context, child) or lock_is_outdated(
        context, record.slug
    )
    return replace(
        record,
        # What the author did for a claim that this one replaces is not finished.
        started=record.started if record.wanted and not relock else now,
        relock=relock,
        wanted=claim,
        asked=False,
        right="",
        problems="",
        failure="",
        checks_told=False,
        attempts=0,
        reviewed="",
        changes=(),
        accepted="",
        locking=False,
        given_up=None,
    )


def _ask_author(
    context: RunContext, child: ChildContract, record: LockedTestsRecord
) -> tuple[LockedTestsRecord, str]:
    """Return the record with the answer, and the gap that the author reports."""
    settings = context.agents.roles[AgentRole.TEST_AUTHOR]
    adapter = context.adapters.get(settings.agent)
    hardened = _hardened(context, record.slug)
    session = record.session or hardened.session
    resumed = session if adapter and adapter.can_resume else None
    manifest = child.comparison.promoted_path
    files = _writable(child)
    if resumed is None or not record.asked:
        prompt = change_prompt(
            f".{settings.agent}/skills",
            manifest,
            sorted(files),
            child.criteria,
            child.plan.planned_tests,
            {
                "links": [asdict(item) for item in hardened.links],
                "unproven": [asdict(item) for item in hardened.unproven],
                "accepted": list(hardened.accepted),
            },
            record.wanted,
        )
        feedback = (*hardened.feedback, *record.feedback)
        if feedback or record.problems:
            prompt += "\n" + change_message(feedback, record.problems)
    else:
        prompt = change_message(record.feedback[record.delivered :], record.problems)
    task = SessionTask(
        role=AgentRole.TEST_AUTHOR,
        prompt=prompt,
        result_schema=CHANGE_SCHEMA,
        allowance=Allowance(files),
        resume_session=resumed,
        active_manifest=manifest,
    )
    try:
        done = run_session(context, task)
    except RunBlockedError as error:
        if error.reason is BlockReason.AGENT_UNAVAILABLE and resumed is not None:
            # The CLI may not know the session any more. The next one starts afresh.
            stored = load_hardening(
                context.owner.store, context.owner.run_id, record.slug
            )
            save_hardening(context.owner, replace(stored, session=None))
            _save(context.owner, replace(record, session=None))
        raise
    answer = done.result
    asked = replace(
        record,
        session=done.session_id,
        asked=True,
        delivered=len(record.feedback),
        problems="",
        reviewed="",
        changes=(),
        locking=False,
        # The person did not see this answer, even if the files are the same.
        accepted="",
        right=answer["tests_are_right"].strip(),
        summary=answer["summary"].strip(),
        links=tuple(CriterionLink(**item) for item in answer["links"]),
        unproven=tuple(UnprovenCriterion(**item) for item in answer["unproven"]),
    )
    return asked, answer["contract_gap"].strip()


def _checked(
    context: RunContext, child: ChildContract, record: LockedTestsRecord
) -> tuple[LockedTestsRecord, str]:
    """Check the changed tests, cheapest first, and let a reviewer classify them.

    Returns the record, and the gap in the contract that the reviewer reports.
    """
    state, manifest = _tests_digest(context, child), child.comparison.promoted_path
    # A test that the contract does not name any more is as in the last commit again.
    now = _texts(context, child)
    present = [path for path in _changed_tests(context, child) if path in now]
    problems = answer_problems(
        context, child, manifest, present, record.links, record.unproven
    )
    if record.right and state != record.started:
        problems.append("You say that the tests are right, but you changed them")
    elif not record.right and state == record.started:
        problems.append("Nothing was changed, and tests_are_right does not say why")
    if not problems:
        command = maid_command(
            context.driver, "validate", manifest, "--mode", "behavioral", "--quiet"
        )
        result, output = run_command(
            context, f"behavioral check of {manifest}", command
        )
        if not result.passed:
            problems = [f"maid validate failed:\n{output.strip()[-_SHOWN:]}"]
    if problems:
        return _rejected(context, child, record, problems), ""
    failing = failing_checks(context)
    if failing and not record.checks_told:
        # The code can be the cause, and only the implementer may change that.
        told = (
            "A project check fails. Correct what the tests cause, and leave what the "
            f"code causes:\n{failing}"
        )
        return replace(record, checks_told=True, problems=told), ""
    if _tests_digest(context, child) != state:
        changed = "A check changed the tests. Read them again"
        return _rejected(context, child, record, [changed]), ""
    return _reviewed(context, child, replace(record, attempts=0), state, failing)


def _reviewed(
    context: RunContext,
    child: ChildContract,
    record: LockedTestsRecord,
    state: str,
    failing: str,
) -> tuple[LockedTestsRecord, str]:
    agent = context.agents.roles[AgentRole.TEST_REVIEWER].agent
    differences, hardened = _differences(context, child), _hardened(
        context, record.slug
    )
    session = run_session(
        context,
        SessionTask(
            role=AgentRole.TEST_REVIEWER,
            prompt=change_review_prompt(
                f".{agent}/skills",
                child.comparison.promoted_path,
                sorted(_writable(child) - {child.comparison.promoted_path}),
                child.criteria,
                child.plan.planned_tests,
                {
                    "links": [asdict(item) for item in record.links],
                    "unproven": [asdict(item) for item in record.unproven],
                    "links_before": [asdict(item) for item in hardened.links],
                    "accepted": list(hardened.accepted),
                    "feedback": [*hardened.feedback, *record.feedback],
                    "failing_checks": failing,
                },
                [text for _, text in differences],
            ),
            result_schema=CHANGE_REVIEW_SCHEMA,
        ),
    )
    answer = session.result
    blocking: list[str] = []
    remarks: list[str] = []
    for finding in answer["findings"]:
        text = f"{finding['location']}: {finding['problem']} {finding['suggestion']}"
        (blocking if finding["blocking"] else remarks).append(text.strip())
    gap = answer["contract_gap"].strip()
    record = replace(
        record,
        rounds=record.rounds + 1,
        problems=_listed(blocking),
        remarks=tuple(dict.fromkeys((*record.remarks, *remarks))),
    )
    if blocking and not gap and record.rounds >= context.limits.review_rounds:
        raise _give_up(context, record, BlockReason.REVIEW_UNRESOLVED)
    if blocking or gap:
        return record, gap
    changes = _classified(differences, answer["changes"])
    changes += _lost(context, child, record, hardened)
    return replace(record, reviewed=state, changes=tuple(changes)), ""


def _classified(
    differences: list[tuple[str, str]], answers: Iterable[Mapping[str, Any]]
) -> list[ChangedTest]:
    """Join the differences with their classification. The weakest answer counts."""
    order = list(ChangeKind)
    given: dict[int, tuple[ChangeKind, str]] = {}
    for item in answers:
        kind, number = ChangeKind(item["kind"]), item["number"]
        if number not in given or order.index(kind) > order.index(given[number][0]):
            given[number] = (kind, item["reason"].strip())
    nothing = (ChangeKind.WEAKENED, "The reviewer did not classify this difference.")
    return [
        ChangedTest(path, *given.get(number, nothing), text)
        for number, (path, text) in enumerate(differences, 1)
    ]


def _lost(
    context: RunContext,
    child: ChildContract,
    record: LockedTestsRecord,
    old: HardeningRecord,
) -> list[ChangedTest]:
    """Return what is gone, whatever the reviewer says about it.

    These are tests that the locked manifest declares or that prove a criterion, the
    declarations and commands of that manifest, and proofs. Only names count.
    """
    kept, now = locked_child(context, record.slug), _texts(context, child)
    manifest = child.comparison.promoted_path
    declared = _declared_tests(kept.contract)
    names = declared | {(link.path, link.test) for link in old.links}
    lost = [
        ChangedTest(path, ChangeKind.REMOVED, f"The locked test {name} is gone.")
        for path, name in sorted(names)
        if _holds(kept.tests.get(path, ""), name)
        and not _holds(now.get(path, ""), name)
    ]
    contract = read_contract(context.workspace.path / manifest)
    commands = _commands(contract)
    for command in _commands(kept.contract):
        if command not in commands:
            reason = f"The manifest does not run {command!r} any more."
            lost.append(ChangedTest(manifest, ChangeKind.REMOVED, reason))
    for path, name in sorted(declared - _declared_tests(contract)):
        if _holds(now.get(path, ""), name):
            reason = f"The manifest does not declare the test {name} any more."
            lost.append(ChangedTest(manifest, ChangeKind.WEAKENED, reason))
    for item in record.unproven:
        if item.criterion not in old.accepted:
            reason = f"{item.criterion} has no test any more: {item.reason}"
            lost.append(ChangedTest(manifest, ChangeKind.REMOVED, reason))
    return lost


def _declared_tests(contract: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Return the path and the name of every test that a manifest declares."""
    return {
        (entry["path"], item["name"])
        for section in (contract.get("files") or {}).values()
        for entry in (section if isinstance(section, list) else ())
        if isinstance(entry, dict)
        for item in entry.get("artifacts") or ()
        if item.get("kind") == "test_function"
    }


def _commands(contract: Mapping[str, Any]) -> list[str]:
    return [
        item if isinstance(item, str) else shlex.join(item)
        for item in contract.get("validate") or ()
    ]


def _holds(text: str, name: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


def _lock_again(context: RunContext, record: LockedTestsRecord, problems: str) -> None:
    """Lock the reviewed tests, and let the implementer go on."""
    owner, slug = context.owner, record.slug
    kinds = ", ".join(dict.fromkeys(item.kind.value for item in record.changes))
    record = replace(record, locking=True)
    _save(owner, record)
    try:
        what = "contract and tests" if record.relock else "tests"
        reason = f"{what} changed or judged after the lock: {kinds}"
        revise_lock(context, slug, reason, approved_drafts(context))
    except RunBlockedError as error:
        if error.reason is BlockReason.EVIDENCE_UNAVAILABLE:
            if _passes_already(context, record):
                _leave_out(context, record, problems)
                return
            # The lock is as before, and the same tests would fail again.
            record = replace(record, reviewed="", problems=error.detail, locking=False)
            raise _give_up(context, record, error.reason) from error
        raise
    hardened = _hardened(context, slug)
    lost = [item.criterion for item in record.unproven]
    save_hardening(
        owner,
        replace(
            hardened,
            session=record.session,
            links=record.links,
            unproven=record.unproven,
            accepted=tuple(dict.fromkeys((*hardened.accepted, *lost))),
        ),
    )
    settled = (*record.settled, *record.changes)
    record = replace(record, settled=settled, locking=False)
    _close(context, record, problems)


def _passes_already(context: RunContext, record: LockedTestsRecord) -> bool:
    """Whether the changed tests pass on code that is committed.

    Then no failing run is possible, and nothing is wrong with the code. With code that
    is not committed nobody knows what the last commit would do.
    """
    child = load_child(context, record.slug)
    comparison = child.comparison
    code = allowed_changes(
        WriteStep.IMPLEMENTATION, comparison.promoted_path, child.contract
    ).paths
    if record.relock or not comparison.own_paths:
        return False
    if code.intersection(uncommitted_files(context.workspace.path)):
        return False
    return check_red(context, record.slug).passing


def _leave_out(context: RunContext, record: LockedTestsRecord, problems: str) -> None:
    """Bring the locked tests back, and remember what was asked for."""
    child, kept = (
        load_child(context, record.slug),
        locked_child(context, record.slug).tests,
    )
    accepted = _hardened(context, record.slug).accepted
    lost = []
    for name in child.criteria:
        links = [link for link in record.links if link.criterion == name]
        locked = any(_holds(kept.get(link.path, ""), link.test) for link in links)
        if links and not locked and name not in accepted:
            lost.append(name)
    # Tests that prove less got here only because the person permitted them.
    _use_answer(context, record, permitted=True)
    asked = [
        replace(item, reason=record.wanted)
        for item in record.changes
        if item.difference
    ]
    record = replace(
        record,
        locking=False,
        reviewed="",
        untestable=(*record.untestable, *asked),
        left_out=tuple(lost),
    )
    _close(context, record, problems)


def _turn_down(context: RunContext, record: LockedTestsRecord, problems: str) -> None:
    """Tell the implementer that the tests are right."""
    _use_answer(context, record)
    text = f"The tests stay as they are. Their author says why:\n{record.right}"
    record = replace(record, rounds=record.rounds + 1)
    _close(context, record, f"{text}\n{problems}".strip())


def _open_proofs(context: RunContext, slug: str) -> tuple[str, ...]:
    """Return the criteria with neither a locked proof nor the word of the person."""
    known, child = _hardened(context, slug), load_child(context, slug)
    settled = {*known.accepted, *(link.criterion for link in known.links)}
    return tuple(name for name in child.criteria if name not in settled)


def _use_answer(
    context: RunContext, record: LockedTestsRecord, *, permitted: bool = False
) -> None:
    """Take what the author says about criteria that lost their proof.

    The locked tests stay, so only a link to one of them counts. A criterion without a
    test goes to the person, unless they have just ``permitted`` that.
    """
    owner, slug = context.owner, record.slug
    known, kept = _hardened(context, slug), locked_child(context, slug).tests
    names = _open_proofs(context, slug)
    links = [
        link
        for link in record.links
        if link.criterion in names and _holds(kept.get(link.path, ""), link.test)
    ]
    missing = [item for item in record.unproven if item.criterion in names]
    others = [item for item in known.unproven if item not in missing]
    accepted = [item.criterion for item in missing] if permitted else []
    save_hardening(
        owner,
        replace(
            known,
            links=(*known.links, *links),
            unproven=(*others, *missing),
            accepted=(*known.accepted, *accepted),
        ),
    )


def grant_rounds(owner: RunOwner, slug: str) -> None:
    """Let the claims about the tests of a child count from the start again."""
    record = load_locked_tests(owner.store, owner.run_id, slug)
    if record.rounds or record.attempts or record.given_up:
        _save(owner, replace(record, rounds=0, attempts=0, given_up=None))


def _take_back(
    context: RunContext, record: LockedTestsRecord, problems: str
) -> LockedTestsRecord:
    """Restore the locked tests, because the person did not permit weaker ones."""
    restore_locked(context, record.slug)
    tell_implementer(context.owner, record.slug, record.refused)
    text = "The person wants the tests to stay as they were locked. They are back."
    # The next author of a change must know what the person said, too.
    feedback = (*record.feedback, record.refused)
    record = replace(record, refused="", feedback=feedback, rounds=0)
    return _close(context, record, f"{text}\n{problems}".strip())


def _correct(record: LockedTestsRecord) -> LockedTestsRecord:
    """Send weaker tests back to their author after a change of the contract.

    The locked tests belong to the old contract, so they cannot come back.
    """
    return replace(
        record,
        refused="",
        feedback=(*record.feedback, record.refused),
        rounds=0,
    )


def _close(
    context: RunContext, record: LockedTestsRecord, problems: str
) -> LockedTestsRecord:
    """End the claim. The other findings of a review still go to the implementer."""
    # Stored first, so that nothing is lost if the driver dies before the end.
    record = replace(record, changes=(), closing=problems)
    _save(context.owner, record)
    return _finish(context, record)


def _finish(context: RunContext, record: LockedTestsRecord) -> LockedTestsRecord:
    """Give the claim back, unless that is done or another claim has replaced it."""
    owner, slug = context.owner, record.slug
    if record.left_out is not None:
        restore_locked(context, slug)
        lose_proofs(owner, slug, dict.fromkeys(record.left_out, _LEFT_OUT))
    if not _is_other_contract(context, load_child(context, slug)):
        # However the claim ended, the person decides on what is open now.
        known = {item.criterion for item in _hardened(context, slug).unproven}
        silent = [i for i in _open_proofs(context, slug) if i not in known]
        if silent:
            lose_proofs(owner, slug, dict.fromkeys(silent, _SILENT))
    work = load_implementation(owner.store, owner.run_id, slug)
    if work.test_claim == record.wanted:
        return_to_implementer(owner, slug, record.closing or "")
    record = replace(record, wanted="", closing=None, left_out=None)
    _save(owner, record)
    return record


def _rejected(
    context: RunContext,
    child: ChildContract,
    record: LockedTestsRecord,
    problems: list[str],
) -> LockedTestsRecord:
    """Return the record with problems for the author, unless that is useless."""
    answer = asdict(record)
    said = [answer[name] for name in ("links", "unproven", "right")]
    failure = _digest([_tests_digest(context, child), said])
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
    context: RunContext, record: LockedTestsRecord, reason: BlockReason
) -> RunBlockedError:
    """Record that only the person can help, and return the error to raise."""
    _save(context.owner, replace(record, given_up=reason))
    return _limit_reached(record, reason)


def _limit_reached(record: LockedTestsRecord, reason: BlockReason) -> RunBlockedError:
    tried = {
        BlockReason.REVIEW_UNRESOLVED: f"the claims about its tests took {record.rounds} "
        "rounds since the person last said something",
        BlockReason.EVIDENCE_UNAVAILABLE: "the changed tests give no valid evidence",
    }.get(reason, f"the changed tests fail their checks {record.attempts} times")
    return RunBlockedError(reason, f"{record.slug}: {tried}:\n{record.problems}")


def _refuse_other_changes(context: RunContext, child: ChildContract) -> None:
    files = child_files(child.plan.slug)
    code = allowed_changes(
        WriteStep.IMPLEMENTATION, files.promoted, child.contract
    ).paths
    own = _writable(child) | code | {files.draft, files.lock}
    changed = set(uncommitted_files(context.workspace.path))
    if other := sorted(changed - own - approved_drafts(context)):
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"these files do not belong to {child.plan.slug}: {', '.join(other[:20])}",
        )


def _writable(child: ChildContract) -> frozenset[str]:
    """Return the promoted manifest and the tests of the approved contract."""
    comparison = child.comparison
    return child.test_files - {comparison.draft_path} | {comparison.promoted_path}


def _texts(context: RunContext, child: ChildContract) -> dict[str, str]:
    """Return the text of every test that is there now, by path."""
    top = context.workspace.path
    return {
        path: (top / path).read_bytes().decode(errors="surrogateescape")
        for path in sorted(_writable(child) - {child.comparison.promoted_path})
        if (top / path).is_file()
    }


def _changed_tests(context: RunContext, child: ChildContract) -> list[str]:
    """Return the tests that differ from the locked ones."""
    locked, now = locked_child(context, child.plan.slug).tests, _texts(context, child)
    return [
        path
        for path in sorted(locked.keys() | now.keys())
        if locked.get(path) != now.get(path)
    ]


def _differs(context: RunContext, child: ChildContract) -> bool:
    """Whether the tests or the manifest are not as they were locked."""
    return _manifest_differs(context, child) or bool(_changed_tests(context, child))


def _manifest_differs(context: RunContext, child: ChildContract) -> bool:
    manifest = context.workspace.path / child.comparison.promoted_path
    locked = locked_child(context, child.plan.slug).manifest
    return not manifest.is_file() or manifest.read_bytes() != locked.encode(
        errors="surrogateescape"
    )


def _is_other_contract(context: RunContext, child: ChildContract) -> bool:
    """Whether the approved contract is not the one that the tests were locked for."""
    store, run_id = context.owner.store, context.owner.run_id
    stored = load_hardening(store, run_id, child.plan.slug)
    return for_contract(child, stored).basis != stored.basis


def _differences(context: RunContext, child: ChildContract) -> list[tuple[str, str]]:
    """Return every separate difference from the locked tests, with its file.

    Then come the ones of the manifest, which declares the tests and the commands.
    """
    kept, manifest = (
        locked_child(context, child.plan.slug),
        child.comparison.promoted_path,
    )
    text = (context.workspace.path / manifest).read_bytes()
    locked = {**kept.tests, manifest: kept.manifest}
    now = {**_texts(context, child), manifest: text.decode(errors="surrogateescape")}
    found = []
    changed = [manifest] if locked[manifest] != now[manifest] else []
    for path in (*_changed_tests(context, child), *changed):
        lines = list(
            difflib.unified_diff(
                locked.get(path, "").splitlines(),
                now.get(path, "").splitlines(),
                "locked" if path in locked else "no file",
                "now" if path in now else "no file",
                lineterm="",
            )
        )
        starts = [i for i, line in enumerate(lines) if line.startswith("@@")]
        ends = [*starts[1:], len(lines)]
        parts = ["\n".join(lines[a:b]) for a, b in zip(starts, ends)]
        # For example only the last line break is different.
        found += [(path, part) for part in parts or ["other line breaks or no content"]]
    return [(path, f"{path}\n{part}") for path, part in found]


def _tests_digest(context: RunContext, child: ChildContract) -> str:
    """Identify the manifest and the tests as they are now, without lock and code."""
    changed = uncommitted_files(context.workspace.path)
    mine = _writable(child)
    return _digest({path: value for path, value in changed.items() if path in mine})


def _weaker(record: LockedTestsRecord) -> tuple[ChangedTest, ...]:
    return tuple(item for item in record.changes if item.kind.is_weaker)


def _hardened(context: RunContext, slug: str) -> HardeningRecord:
    record = load_hardening(context.owner.store, context.owner.run_id, slug)
    return for_contract(load_child(context, slug), record)


def _move(
    context: RunContext,
    position: RunPosition,
    event: RunEvent,
    stop: StopReason | None = None,
) -> RunPosition:
    position = advance(position, event, RunFacts(), stop=stop)
    context.owner.save_position(position)
    return position


def _listed(problems: list[str]) -> str:
    return "\n".join(f"- {problem}" for problem in problems)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _file(slug: str) -> str:
    return f"locked_tests/{slug}.json"


def _save(owner: RunOwner, record: LockedTestsRecord, name: str = "") -> None:
    # Escaped, because an answer can hold a file name that is no Unicode.
    content = json.dumps(asdict(record), indent=2).encode()
    owner.save_file(name or _file(record.slug), content)


def _read_record(store: RunStore, run_id: str, name: str) -> LockedTestsRecord:
    content = store.read_file(run_id, name)
    try:
        data = json.loads(content)
        changes = {
            key: tuple(
                ChangedTest(**{**item, "kind": ChangeKind(item["kind"])})
                for item in data[key]
            )
            for key in ("changes", "settled", "untestable")
        }
        return LockedTestsRecord(
            **{
                **data,
                **changes,
                "left_out": None if data["left_out"] is None else (*data["left_out"],),
                "remarks": tuple(data["remarks"]),
                "feedback": tuple(data["feedback"]),
                "links": tuple(CriterionLink(**item) for item in data["links"]),
                "unproven": tuple(UnprovenCriterion(**i) for i in data["unproven"]),
                "given_up": BlockReason(data["given_up"]) if data["given_up"] else None,
            }
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error
