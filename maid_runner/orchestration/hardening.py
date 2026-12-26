"""Tests and lock of one child, before anybody writes its code.

Implements steps 1 to 6 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. The test author writes the tests, checks that
need no model come first, a fresh reviewer examines the tests, and the driver locks.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.child_contract import (
    ChildContract,
    approved_drafts,
    contract_changes,
    files_digest,
    load_child,
)
from maid_runner.orchestration.child_lock import (
    check_red,
    lock_child,
    settle_interrupted_lock,
)
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.hardening_prompts import (
    TEST_AUTHOR_SCHEMA,
    TEST_REVIEW_SCHEMA,
    author_message,
    author_prompt,
    reviewer_prompt,
)
from maid_runner.orchestration.lock_revision import remember_lock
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
_WAITING = "unproven.json"
_SETTLED = (
    "The contract was in question. That is settled now, and the manifest may have "
    "changed. Read it again before you go on. It was about:"
)
_REFUSED = (
    "The person does not accept that these criteria stay without a test. The feedback is "
    "about them:"
)
_CHANGED = (
    "The person approved another contract for this child. Read the manifest again. The "
    "criteria and the planned tests are now:"
)


@dataclass(frozen=True)
class CriterionLink:
    """A test that proves a criterion, and the declared command that runs it."""

    criterion: str
    path: str
    test: str
    command: str


@dataclass(frozen=True)
class UnprovenCriterion:
    """A criterion that no test of the child can prove, and why."""

    criterion: str
    reason: str


@dataclass(frozen=True)
class HardeningRecord:
    """How far the tests and the lock of one child are.

    ``problems`` are for the test author, and ``failure`` identifies the last ones with
    the files that caused them. ``attempts`` counts failed checks in a row and
    ``rounds`` counts reviews, both since the last text from the person. After
    ``given_up`` only such a text lets the work go on. ``reviewed`` identifies the files
    that passed the review. ``gaps`` say why the contract must change. ``accepted`` and
    ``refused`` are criteria that the person decided on. ``basis`` identifies the
    approved contract and criteria that all of this belongs to. ``locking`` says that the
    lock was started. ``created`` is what promotion wrote, and None until the child is
    locked.
    """

    slug: str
    session: str | None = None
    asked: bool = False
    links: tuple[CriterionLink, ...] = ()
    unproven: tuple[UnprovenCriterion, ...] = ()
    feedback: tuple[str, ...] = ()
    delivered: int = 0
    problems: str = ""
    failure: str = ""
    failing_checks: str = ""
    checks_told: bool = False
    attempts: int = 0
    rounds: int = 0
    remarks: tuple[str, ...] = ()
    reviewed: str = ""
    given_up: BlockReason | None = None
    gaps: tuple[str, ...] = ()
    accepted: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    basis: str = ""
    locking: bool = False
    created: str | None = None


def load_hardening(store: RunStore, run_id: str, slug: str) -> HardeningRecord:
    """Return how far a child is, also before its start.

    Raises RunStoreError if the record cannot be read.
    """
    try:
        return _read_record(store, run_id, _file(slug))
    except RunFileMissingError:
        return HardeningRecord(slug)


def _read_record(store: RunStore, run_id: str, name: str) -> HardeningRecord:
    content = store.read_file(run_id, name)
    try:
        return _from_data(json.loads(content))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error


def waiting_child(store: RunStore, run_id: str) -> HardeningRecord:
    """Return the child whose criteria without a test wait for the person.

    It is the record as it was when the run stopped, without anything of a decision
    that was interrupted. Raises ValueError if the run does not wait for this.
    """
    if store.load(run_id).position.stop is not StopReason.UNPROVEN_CRITERION:
        raise ValueError("no criterion waits for a decision")
    return _read_record(store, run_id, _WAITING)


def harden_child(context: RunContext, slug: str) -> RunPosition:
    """Write, check and review the tests of a child, lock it, and return the position.

    It stays ``running`` with ``created`` in the record once the child is locked. It is
    ``awaiting_person`` for a criterion without a test, and ``drafting`` if the contract
    must change; the record then says why in ``gaps``, and the child goes on only after
    ``settle_gaps``. Raises RunBlockedError and
    RunStoppedError, and leaves the position as it is then. Can be called again after
    each of them. RunStoreError if a step is still open, GitError or OSError if the
    worktree cannot be read.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.RUNNING:
        raise ValueError(f"a run in state '{position.state.value}' has no work")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    child = load_child(context, slug)
    record = load_hardening(owner.store, owner.run_id, slug)
    if record.created is not None:
        return position
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    if record.locking:
        created = settle_interrupted_lock(context, slug)
        if created is not None:
            _finish(context, child, record, created)
            return position
        record = replace(record, locking=False)
    record = for_contract(child, record)
    while True:
        _refuse_other_changes(context, child)
        if gaps := record.gaps or _material_changes(context, child):
            _save(owner, replace(record, gaps=gaps))
            return _move(context, position, RunEvent.CONTRACT_CHANGE)
        if (
            not record.asked
            or record.problems
            or record.delivered < len(record.feedback)
        ):
            record = _ask_author(context, child, record)
        elif record.reviewed != files_digest(context):
            record = _checked(context, child, record)
        elif left := _undecided(record):
            if set(left) & set(record.refused):
                raise _give_up(
                    context,
                    replace(record, problems=_reasons(record, left)),
                    BlockReason.EVIDENCE_UNAVAILABLE,
                )
            _save(owner, record)
            _save(owner, record, _WAITING)
            return _move(
                context,
                position,
                RunEvent.PERSON_NEEDED,
                StopReason.UNPROVEN_CRITERION,
            )
        else:
            _lock(context, child, record)
            return position
        _save(owner, record)


def tell_test_author(owner: RunOwner, slug: str, feedback: str) -> None:
    """Record feedback of the person. It grants new attempts and rounds.

    Raises ValueError after the lock, and while the run waits for a decision on a
    criterion, because that decision replaces the record.
    """
    record = load_hardening(owner.store, owner.run_id, slug)
    if owner.store.load(owner.run_id).position.stop is StopReason.UNPROVEN_CRITERION:
        raise ValueError("the run waits for a decision, which takes feedback itself")
    if record.created is not None:
        raise ValueError(f"{slug} is locked already")
    _save(owner, _with_feedback(record, feedback))


def settle_gaps(owner: RunOwner, slug: str) -> None:
    """Record that the contract is settled again, changed or not.

    Until then every call of ``harden_child`` ends with ``drafting``. The test author
    reads the manifest again and gets new attempts and rounds.
    """
    record = load_hardening(owner.store, owner.run_id, slug)
    if not record.gaps:
        return
    settled = f"{_SETTLED}\n{_listed(list(record.gaps))}\n{record.problems}".strip()
    _save(owner, replace(record, gaps=(), problems=settled, attempts=0, rounds=0))


def decide_unproven(owner: RunOwner, feedback: str | None = None) -> None:
    """Record what the person says about the criteria that the run stopped for.

    Without feedback they are accepted as unproven. With it the test author tries
    again, for a locked child with a claim about its tests that the caller opens. Raises
    ValueError if no child waits for this.
    """
    record = waiting_child(owner.store, owner.run_id)
    names = _undecided(record)
    if feedback is None:
        decided = replace(record, accepted=(*record.accepted, *names), refused=())
    elif record.created is not None:
        # The locked tests are not changed here, see ``prove_again`` in whole_run.
        left = tuple(i for i in record.unproven if i.criterion not in names)
        decided = replace(_with_feedback(record, feedback), unproven=left)
    else:
        refused = f"{_REFUSED}\n{_reasons(record, names)}"
        told = _with_feedback(record, feedback)
        decided = replace(told, refused=names, problems=refused)
    data = {
        "stop": StopReason.UNPROVEN_CRITERION.value,
        "child": record.slug,
        "criteria": [asdict(i) for i in record.unproven if i.criterion in names],
        "accepted": feedback is None,
        "feedback": feedback,
    }
    owner.record_intent(_DECISION, data)
    _save(owner, decided)
    owner.record_result(_DECISION, data)


def lose_proofs(owner: RunOwner, slug: str, lost: Mapping[str, str]) -> None:
    """Record that no locked test proves these criteria any more, each with the reason.

    ``ask_about_proofs`` then asks the person. A second call changes nothing.
    """
    record = load_hardening(owner.store, owner.run_id, slug)
    links = tuple(link for link in record.links if link.criterion not in lost)
    others = tuple(item for item in record.unproven if item.criterion not in lost)
    new = tuple(UnprovenCriterion(name, reason) for name, reason in lost.items())
    _save(owner, replace(record, links=links, unproven=(*others, *new)))


def ask_about_proofs(context: RunContext, slug: str) -> RunPosition | None:
    """Let the person decide on criteria that a locked child does not prove any more.

    Returns the new position, or None if there is nothing to decide.
    """
    owner = context.owner
    record = load_hardening(owner.store, owner.run_id, slug)
    if record.created is None or not _undecided(record):
        return None
    _save(owner, record, _WAITING)
    position = owner.store.load(owner.run_id).position
    return _move(
        context, position, RunEvent.PERSON_NEEDED, StopReason.UNPROVEN_CRITERION
    )


def save_hardening(owner: RunOwner, record: HardeningRecord) -> None:
    """Store the record of a child, for example with the proofs of changed tests."""
    _save(owner, record)


def _with_feedback(record: HardeningRecord, feedback: str) -> HardeningRecord:
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("the feedback is empty")
    return replace(
        record,
        feedback=(*record.feedback, feedback),
        given_up=None,
        refused=(),
        attempts=0,
        rounds=0,
    )


def for_contract(child: ChildContract, record: HardeningRecord) -> HardeningRecord:
    """Return the record for the approved contract, which may be a new one.

    Then the person decided on criteria that they may not have read in this form.
    """
    basis = _digest([child.contract, child.criteria, child.plan.planned_tests])
    if not record.basis or record.basis == basis:
        return replace(record, basis=basis)
    texts = [f"{name}: {text}" for name, text in child.criteria.items()]
    changed = f"{_CHANGED}\n{_listed([*texts, *child.plan.planned_tests])}"
    return replace(
        record,
        basis=basis,
        accepted=(),
        refused=(),
        problems=f"{changed}\n{record.problems}".strip(),
    )


def _ask_author(
    context: RunContext, child: ChildContract, record: HardeningRecord
) -> HardeningRecord:
    settings = context.agents.roles[AgentRole.TEST_AUTHOR]
    adapter = context.adapters.get(settings.agent)
    resumed = record.session if adapter and adapter.can_resume else None
    draft = child.comparison.draft_path
    if resumed is None:
        prompt = author_prompt(
            f".{settings.agent}/skills",
            draft,
            sorted(child.test_files),
            child.criteria,
            child.plan.planned_tests,
        )
        if record.feedback or record.problems:
            prompt += "\n" + author_message(record.feedback, record.problems)
    else:
        prompt = author_message(record.feedback[record.delivered :], record.problems)
    task = SessionTask(
        role=AgentRole.TEST_AUTHOR,
        prompt=prompt,
        result_schema=TEST_AUTHOR_SCHEMA,
        allowance=Allowance(child.test_files),
        resume_session=resumed,
        active_manifest=draft,
    )
    try:
        session = run_session(context, task)
    except RunBlockedError as error:
        if error.reason is BlockReason.AGENT_UNAVAILABLE:
            # The CLI may not know the session any more. The next one starts afresh.
            _save(context.owner, replace(record, session=None))
        raise
    answer = session.result
    gap = answer["contract_gap"].strip()
    return replace(
        record,
        session=session.session_id,
        asked=True,
        delivered=len(record.feedback),
        problems="",
        reviewed="",
        links=tuple(CriterionLink(**item) for item in answer["links"]),
        unproven=tuple(UnprovenCriterion(**item) for item in answer["unproven"]),
        gaps=(gap,) if gap else (),
    )


def _checked(
    context: RunContext, child: ChildContract, record: HardeningRecord
) -> HardeningRecord:
    """Check the tests, cheapest first, and let a reviewer examine them."""
    files, draft = files_digest(context), child.comparison.draft_path
    changed = _own_changes(context, child)
    problems = answer_problems(
        context, child, draft, changed, record.links, record.unproven
    )
    if not problems:
        command = maid_command(
            context.driver, "validate", draft, "--mode", "behavioral", "--quiet"
        )
        result, output = run_command(context, f"behavioral check of {draft}", command)
        if not result.passed:
            problems = [f"maid validate failed:\n{output.strip()[-_SHOWN:]}"]
    if problems:
        return _rejected(context, child, record, problems)
    failing = failing_checks(context)
    if failing and not record.checks_told:
        # A type check can fail because the code is missing, so only the author and
        # the reviewer can judge this.
        return replace(
            record,
            checks_told=True,
            problems="A project check fails. Correct what your files cause. Leave what "
            f"fails only because the code does not exist yet, and say so:\n{failing}",
        )
    red = check_red(context, child.plan.slug)
    if red.problems:
        return _rejected(context, child, record, list(red.problems))
    if files_digest(context) != files:
        return _changed_by_checks(context, record)
    record = replace(
        record, attempts=0, failing_checks=failing, checks_told=bool(failing)
    )
    return _reviewed(context, child, record, red.output)


def _changed_by_checks(context: RunContext, record: HardeningRecord) -> HardeningRecord:
    """Return the record for new checks, because these judged other files."""
    record = replace(record, attempts=record.attempts + 1)
    if record.attempts >= context.limits.attempts_per_gate:
        again = "a check changed the tests or the manifest, so it judged other files"
        reason = BlockReason.ATTEMPTS_EXHAUSTED
        raise _give_up(context, replace(record, problems=again), reason)
    return record


def answer_problems(
    context: RunContext,
    child: ChildContract,
    manifest: str,
    changed: Iterable[str],
    links: Iterable[CriterionLink],
    unproven: Iterable[UnprovenCriterion],
) -> list[str]:
    """Return what is wrong with the answer of a test author.

    ``manifest`` is the draft or the promoted manifest, and ``changed`` the tests that
    it must declare.
    """
    links, unproven = tuple(links), tuple(unproven)
    top = context.workspace.path
    try:
        contract = read_contract(top / manifest)
    except ContractError as error:
        return [str(error)]
    tests = _tests(contract, manifest)
    commands = [_shown(item) for item in contract.get("validate") or []]
    problems = [
        f"{path} is not declared in the manifest. Declare it or remove it"
        for path in changed
        if path not in tests
    ]
    missing = {item.criterion for item in unproven}
    named = missing | {link.criterion for link in links}
    for name in sorted(named - child.criteria.keys()):
        problems.append(f"{name!r} is no criterion of this manifest")
    for name in child.criteria.keys() - named:
        problems.append(f"{name} has neither a test nor a reason why it has none")
    for name in missing:
        if any(link.criterion == name for link in links):
            problems.append(f"{name} is linked to a test and also called unproven")
    for item in unproven:
        if not item.reason.strip():
            problems.append(f"{item.criterion} is called unproven without a reason")
    for link in links:
        where = f"the link of {link.criterion}"
        if link.path not in tests or not (top / link.path).is_file():
            problems.append(f"{where}: {link.path!r} is no declared test file")
        elif not link.test.strip() or link.test not in _read(top / link.path):
            problems.append(f"{where}: {link.path} has no test {link.test!r}")
        if link.command not in commands:
            problems.append(f"{where}: {link.command!r} is not under validate")
    return sorted(problems)


def failing_checks(context: RunContext) -> str:
    """Return what the project checks that fail print, or an empty text."""
    failing = []
    for command in context.driver.checks:
        name = shlex.join(command)
        result, output = run_command(context, f"check {name}", command)
        if not result.passed:
            failing.append(f"$ {name}\n{output.strip()[-_SHOWN:]}")
    return "\n\n".join(failing)


def _reviewed(
    context: RunContext, child: ChildContract, record: HardeningRecord, red: str
) -> HardeningRecord:
    files = files_digest(context)
    agent = context.agents.roles[AgentRole.TEST_REVIEWER].agent
    draft = child.comparison.draft_path
    contract = read_contract(context.workspace.path / draft)
    session = run_session(
        context,
        SessionTask(
            role=AgentRole.TEST_REVIEWER,
            prompt=reviewer_prompt(
                f".{agent}/skills",
                draft,
                sorted(_tests(contract, draft)),
                child.criteria,
                child.plan.planned_tests,
                {
                    "links": [asdict(item) for item in record.links],
                    "unproven": [asdict(item) for item in record.unproven],
                    "accepted": list(record.accepted),
                    "feedback": list(record.feedback),
                },
                record.failing_checks,
                red[-4 * _SHOWN :],
            ),
            result_schema=TEST_REVIEW_SCHEMA,
        ),
    )
    blocking: list[str] = []
    remarks: list[str] = []
    for finding in session.result["findings"]:
        text = f"{finding['location']}: {finding['problem']} {finding['suggestion']}"
        (blocking if finding["blocking"] else remarks).append(text.strip())
    record = replace(
        record,
        remarks=tuple(remarks),
        rounds=record.rounds + 1,
        problems=_listed(blocking) if blocking else "",
    )
    if gap := session.result["contract_gap"].strip():
        return replace(record, gaps=(gap,))
    if not blocking:
        return replace(record, reviewed=files)
    if record.rounds >= context.limits.review_rounds:
        raise _give_up(context, record, BlockReason.REVIEW_UNRESOLVED)
    return record


def _rejected(
    context: RunContext,
    child: ChildContract,
    record: HardeningRecord,
    problems: list[str],
) -> HardeningRecord:
    """Return the record with problems for the author, unless that is useless."""
    text = _listed(problems)
    # Without the output, because it holds times and temporary folders.
    failure = _digest([files_digest(context), _answer(record)])
    repeated = record.attempts > 0 and record.failure == failure
    record = replace(
        record, problems=text, failure=failure, attempts=record.attempts + 1
    )
    if repeated:
        raise _give_up(context, record, BlockReason.NO_PROGRESS)
    if record.attempts >= context.limits.attempts_per_gate:
        raise _give_up(context, record, BlockReason.ATTEMPTS_EXHAUSTED)
    return record


def _give_up(
    context: RunContext, record: HardeningRecord, reason: BlockReason
) -> RunBlockedError:
    """Record that only the person can help, and return the error to raise."""
    _save(context.owner, replace(record, given_up=reason))
    return _limit_reached(record, reason)


def _limit_reached(record: HardeningRecord, reason: BlockReason) -> RunBlockedError:
    tried = {
        BlockReason.REVIEW_UNRESOLVED: "the tests have blocking findings after "
        f"{record.rounds} reviews",
        BlockReason.EVIDENCE_UNAVAILABLE: (
            "the test author still finds no test for a criterion that you want proven"
            if _undecided(record)
            else "the lock holds no valid evidence of a failing test"
        ),
    }.get(reason, f"the tests fail their checks after {record.attempts} attempts")
    return RunBlockedError(reason, f"{record.slug}: {tried}:\n{record.problems}")


def _lock(context: RunContext, child: ChildContract, record: HardeningRecord) -> None:
    record = replace(record, locking=True)
    _save(context.owner, record)
    try:
        created = lock_child(context, record.slug)
    except RunBlockedError as error:
        if error.reason is BlockReason.EVIDENCE_UNAVAILABLE:
            # Everything was put back, and the same tests would fail again.
            record = replace(record, locking=False, reviewed="", problems=error.detail)
            raise _give_up(context, record, error.reason) from error
        if context.owner.store.pending_intent(context.owner.run_id) is None:
            # Nothing was started, or it was put back. There is nothing to settle.
            _save(context.owner, replace(record, locking=False))
        raise
    _finish(context, child, record, created)


def _finish(
    context: RunContext, child: ChildContract, record: HardeningRecord, created: str
) -> None:
    """Record the lock, if promotion changed only what it is known to change."""
    promoted = child.comparison.promoted_path
    if found := contract_changes(context, child, promoted, created):
        raise RunBlockedError(
            BlockReason.ENVIRONMENT,
            f"{record.slug}: maid manifest promote changed more than expected. The draft "
            f"as it was is in the run under locks/{record.slug}.manifest.yaml:\n"
            f"{_listed(list(found))}",
        )
    remember_lock(context, record.slug)
    _save(context.owner, replace(record, locking=False, created=created))


def _material_changes(context: RunContext, child: ChildContract) -> tuple[str, ...]:
    """Return every change that needs a new approval. An unreadable draft is none."""
    try:
        return contract_changes(context, child, child.comparison.draft_path)
    except ContractError:
        return ()  # The checks return this to the author.


def _refuse_other_changes(context: RunContext, child: ChildContract) -> None:
    changed = set(uncommitted_files(context.workspace.path))
    if other := sorted(changed - child.test_files - approved_drafts(context)):
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"these files may not change before the lock of {child.plan.slug}: "
            f"{', '.join(other[:20])}",
        )


def _move(
    context: RunContext,
    position: RunPosition,
    event: RunEvent,
    stop: StopReason | None = None,
) -> RunPosition:
    position = advance(position, event, RunFacts(), stop=stop)
    context.owner.save_position(position)
    return position


def _undecided(record: HardeningRecord) -> tuple[str, ...]:
    """Return the criteria without a test that the person did not accept."""
    names = dict.fromkeys(item.criterion for item in record.unproven)
    return tuple(name for name in names if name not in record.accepted)


def _reasons(record: HardeningRecord, names: tuple[str, ...]) -> str:
    return _listed(
        [
            f"{item.criterion} has no test: {item.reason}"
            for item in record.unproven
            if item.criterion in names
        ]
    )


def _own_changes(context: RunContext, child: ChildContract) -> list[str]:
    """Return the changed tests that still exist."""
    top = context.workspace.path
    drafts = {child.comparison.draft_path, *approved_drafts(context)}
    return [
        path
        for path in uncommitted_files(top)
        if path not in drafts and (top / path).exists()
    ]


def _answer(record: HardeningRecord) -> list[Any]:
    return [asdict(record)[name] for name in ("links", "unproven")]


def _tests(contract: Mapping[str, Any], draft: str) -> frozenset[str]:
    """Return the test files that the manifest declares."""
    return allowed_changes(WriteStep.TESTS, draft, contract).paths - {draft}


def _shown(command: Any) -> str:
    return command if isinstance(command, str) else shlex.join(command)


def _read(path: Any) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _listed(problems: list[str]) -> str:
    return "\n".join(f"- {problem}" for problem in problems)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _file(slug: str) -> str:
    return f"hardening/{slug}.json"


def _save(owner: RunOwner, record: HardeningRecord, name: str = "") -> None:
    # Escaped, because an answer can hold a file name that is no Unicode.
    content = json.dumps(asdict(record), indent=2).encode()
    owner.save_file(name or _file(record.slug), content)


def _from_data(data: dict[str, Any]) -> HardeningRecord:
    texts = ("feedback", "remarks", "gaps", "accepted", "refused")
    return HardeningRecord(
        **{
            **data,
            **{name: tuple(data[name]) for name in texts},
            "links": tuple(CriterionLink(**item) for item in data["links"]),
            "unproven": tuple(UnprovenCriterion(**item) for item in data["unproven"]),
            "given_up": BlockReason(data["given_up"]) if data["given_up"] else None,
        }
    )
