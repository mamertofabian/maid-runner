"""The Outcome of one finished child, and the final verify.

Implements step 11 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. The driver writes the Outcome from what it
recorded. No model takes part, so it holds nothing that did not happen.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any

import yaml

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.child_contract import (
    ChildContract,
    load_child,
)
from maid_runner.orchestration.child_lock import child_files
from maid_runner.orchestration.code_review import (
    code_reviewed,
    load_code_review,
    passed_gates,
)
from maid_runner.orchestration.contract_change import load_contract_change
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.dropped_files import put_back
from maid_runner.orchestration.hardening import load_hardening
from maid_runner.orchestration.implementation import (
    load_implementation,
    return_findings,
    verify_afresh,
)
from maid_runner.orchestration.lock_revision import locked_child
from maid_runner.orchestration.locked_tests import load_locked_tests
from maid_runner.orchestration.run_model import BlockReason, RunState
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    run_command,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStore,
    RunStoreError,
)
from maid_runner.orchestration.workspace import (
    replace_file,
)
from maid_runner.orchestration.workspace import uncommitted_files

_INDEX = ".maid/outcomes.json"
_LEFT_OUT = (
    "The tests were changed for this after the commit. The code passes the new ones "
    "already, so they cannot be locked. The locked tests are back:"
)
_SHOWN = 2000


@dataclass(frozen=True)
class OutcomeRecord:
    """How far the end of one child is.

    ``plain`` is the text of the manifest without the Outcome, ``contract`` what it says,
    and ``outcome`` what the driver added to it. ``verified`` identifies the files, and
    how much the person had said, when the final verify passed. ``others`` is the same
    without the manifest and the lock. ``failures`` counts how often the end failed since
    the last ``grant_ends``, and after ``given_up`` only that lets the child end.
    ``index_problem`` says why the index of Outcomes was not refreshed, for the report.
    """

    slug: str
    plain: str = ""
    contract: dict[str, Any] | None = None
    outcome: dict[str, Any] | None = None
    verified: str = ""
    others: str = ""
    failures: int = 0
    given_up: BlockReason | None = None
    problems: str = ""
    index_problem: str = ""


def load_outcome(store: RunStore, run_id: str, slug: str) -> OutcomeRecord:
    """Return how far the end of a child is, also before its start.

    Raises RunStoreError if the record cannot be read.
    """
    name = _file(slug)
    try:
        data = json.loads(store.read_file(run_id, name))
        reason = BlockReason(data["given_up"]) if data["given_up"] else None
        return OutcomeRecord(**{**data, "given_up": reason})
    except RunFileMissingError:
        return OutcomeRecord(slug)
    except (KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error


def record_outcome(context: RunContext, slug: str) -> bool:
    """Write the Outcome of a reviewed child, verify it again, and say whether it holds.

    False means that the final verify failed. The Outcome is gone then, and
    ``implement_child`` goes on with what was found. Raises RunBlockedError at the limit
    of attempts, and RunStoppedError. After a stop or a kill it can be called again, but
    any other step needs ``take_back_outcome`` first. After the limit, and after new
    feedback of the person, ``implement_child`` comes first.
    """
    owner = context.owner
    if owner.store.load(owner.run_id).position.state is not RunState.RUNNING:
        raise ValueError("a run that is not running has no work")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    record = load_outcome(owner.store, owner.run_id, slug)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    if outcome_verified(context, slug):
        return True
    take_back_outcome(context, slug)
    if not code_reviewed(context, slug):
        raise ValueError(f"the code of {slug} was not reviewed as it is now")
    record = _write(context, load_child(context, slug), record)
    files, others = _state(context, slug), _state(context, slug, _own(slug))
    record = replace(record, index_problem=_refresh_index(context, slug))
    failed = verify_afresh(context)
    if failed is None and _state(context, slug) != files:
        failed = "The final verify changed files, or something else did meanwhile."
    if failed is not None:
        send_back(context, slug, failed)
        return False
    _save(owner, replace(record, verified=files, others=others, problems=""))
    return True


def outcome_verified(context: RunContext, slug: str) -> bool:
    """Whether the final verify passed for exactly the files that are there now.

    Not if the person has said something about the code since then.
    """
    owner = context.owner
    record = load_outcome(owner.store, owner.run_id, slug)
    return record.verified == _state(context, slug)


def take_back_outcome(context: RunContext, slug: str) -> None:
    """Take the Outcome out of the manifest again, if the driver wrote one.

    Its gates and its review then count again, unless something else was changed.
    """
    owner = context.owner
    record = load_outcome(owner.store, owner.run_id, slug)
    if record.outcome is None:
        return
    _hide_index(context, slug)  # A driver can die between maid learn and this.
    child = load_child(context, slug)
    path = context.workspace.path / child.comparison.promoted_path
    try:
        now = read_contract(path)
    except ContractError as error:
        raise RunBlockedError(BlockReason.SCOPE_VIOLATION, str(error)) from error
    if now.pop("outcome", None) is not None:
        if now != record.contract:
            # Only the Outcome belongs to the driver.
            detail = f"{path} was changed after its Outcome was written"
            raise RunBlockedError(BlockReason.SCOPE_VIOLATION, detail)
        replace_file(path, record.plain.encode(errors="surrogateescape"))
    _save(owner, _without_outcome(record))


def verify_format(context: RunContext, slug: str) -> bool:
    """Whether the files pass the verify again after the manifest got another format.

    A commit hook can do that, also to the lock. False if one of them says something
    else now, if any other file is not as it was verified, or if the person has said
    something about the code since then.
    """
    owner = context.owner
    record = load_outcome(owner.store, owner.run_id, slug)
    if record.contract is None:
        return False
    expected = {**record.contract, "outcome": record.outcome}
    try:
        now = read_contract(context.workspace.path / child_files(slug).promoted)
    except ContractError:
        return False
    if now != expected or not _lock_says_the_same(context, slug):
        return False
    files = _state(context, slug)
    if record.others != _state(context, slug, _own(slug)):
        return False
    if verify_afresh(context) is not None or _state(context, slug) != files:
        return False
    _save(owner, replace(record, verified=files))
    return True


def send_back(
    context: RunContext, slug: str, problems: str, test_claim: str = ""
) -> None:
    """Return a child whose end failed to its implementer, without its Outcome.

    A ``test_claim`` goes to the test author first. Without both, the gates judge the
    files as they are now. Raises RunBlockedError if that happened too often.
    """
    owner = context.owner
    take_back_outcome(context, slug)
    record = load_outcome(owner.store, owner.run_id, slug)
    said = f"{test_claim}\n{problems}".strip()
    record = replace(record, failures=record.failures + 1, problems=said)
    return_findings(owner, slug, problems, test_claim, "")
    if record.failures >= context.limits.attempts_per_gate:
        record = replace(record, given_up=BlockReason.ATTEMPTS_EXHAUSTED)
    _save(owner, record)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)


def grant_ends(owner: RunOwner, slug: str) -> None:
    """Let a child end again after too many attempts, because the person said so."""
    record = load_outcome(owner.store, owner.run_id, slug)
    _save(owner, replace(record, failures=0, given_up=None))


def _state(context: RunContext, slug: str, without: tuple[str, ...] = ()) -> str:
    """Identify the changed files, and how much the person has said about the code."""
    work = load_implementation(context.owner.store, context.owner.run_id, slug)
    files = uncommitted_files(context.workspace.path)
    for path in without:
        files.pop(path, None)
    said = json.dumps([files, len(work.feedback)], sort_keys=True)
    return hashlib.sha256(said.encode()).hexdigest()


def _own(slug: str) -> tuple[str, ...]:
    """The files that MAID wrote, which a formatter may write in another way."""
    return child_files(slug).promoted, child_files(slug).lock


def _lock_says_the_same(context: RunContext, slug: str) -> bool:
    path = context.workspace.path / child_files(slug).lock
    try:
        now = json.loads(path.read_bytes())
        return bool(now == json.loads(locked_child(context, slug).lock))
    except (OSError, ValueError):
        return False


def _without_outcome(record: OutcomeRecord) -> OutcomeRecord:
    return replace(
        record, plain="", contract=None, outcome=None, verified="", others=""
    )


def _write(
    context: RunContext, child: ChildContract, record: OutcomeRecord
) -> OutcomeRecord:
    """Add the Outcome to the manifest, and return the record that knows it."""
    path = context.workspace.path / child.comparison.promoted_path
    plain = path.read_bytes().decode(errors="surrogateescape")
    contract, outcome = read_contract(path), _outcome(context, child)
    end = "" if plain.endswith("\n") else "\n"
    added = yaml.safe_dump(
        {"outcome": outcome}, sort_keys=False, allow_unicode=True, width=88
    )
    record = replace(
        record, plain=plain, contract=contract, outcome=outcome, verified=""
    )
    # Stored first, so that a kill in between leaves nothing that is unknown.
    _save(context.owner, record)
    replace_file(path, f"{plain}{end}{added}".encode(errors="surrogateescape"))
    try:
        now = read_contract(path)
    except ContractError:
        now = {}
    if now != {**contract, "outcome": outcome}:
        replace_file(path, plain.encode(errors="surrogateescape"))
        _save(context.owner, _without_outcome(record))
        raise RunBlockedError(
            BlockReason.ENVIRONMENT,
            f"an Outcome cannot be added at the end of {path}. Is it plain YAML, and "
            "has it no Outcome yet?",
        )
    return record


def _outcome(context: RunContext, child: ChildContract) -> dict[str, Any]:
    """Return what the run knows about a child, as the ``outcome`` of its manifest."""
    owner, slug = context.owner, child.plan.slug
    store, run_id = owner.store, owner.run_id
    tests = load_hardening(store, run_id, slug)
    changed = load_locked_tests(store, run_id, slug)
    review = load_code_review(store, run_id, slug)
    work = load_implementation(store, run_id, slug)
    settled = load_contract_change(store, run_id, slug)
    lines = [f"Delivered by run {run_id}."]
    for name, text in child.criteria.items():
        proofs = [link.test for link in tests.links if link.criterion == name]
        how = "accepted without a test"
        if proofs:
            how = f"proven by {', '.join(proofs)}"
        elif name not in tests.accepted:
            how = "no test is known to prove it"
        lines.append(f"{name}: {text} ({how})")
    notes = [
        (
            "code review",
            "info",
            "The last review of the code found nothing that blocks.",
        )
    ]
    notes += [("code review", "advisory", text) for text in review.remarks]
    notes += [
        ("test review", "advisory", text)
        for text in dict.fromkeys((*tests.remarks, *changed.remarks))
    ]
    notes += [("contract review", "advisory", text) for text in settled.remarks]
    notes += [("implementer", "info", text) for text in work.notes]
    asked = dict.fromkeys(item.reason for item in changed.untestable)
    notes += [("test author", "advisory", f"{_LEFT_OUT}\n{text}") for text in asked]
    lessons: list[dict[str, Any]] = [
        {"lesson_type": "contract-gap", "summary": text} for text in settled.settled
    ]
    lessons += [
        {
            "lesson_type": f"locked-test-{item.kind.value}",
            # A reviewer can leave it out, but a lesson needs a text.
            "summary": item.reason.strip() or "The reviewer gave no reason.",
            "paths": [item.path],
        }
        for item in changed.settled
    ]
    outcome: dict[str, Any] = {
        "status": "completed",
        "summary": "\n".join(lines),
        "lessons": lessons,
        "review_notes": [
            {"source": source, "severity": severity, "summary": text}
            for source, severity, text in notes
            if text.strip()
        ],
        "validation": [
            {
                "command": shlex.split(command),
                "status": "passed",
                "summary": "Passed for the files of this change",
            }
            for command in passed_gates(context)
        ],
        "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    settings = context.agents.roles[AgentRole.IMPLEMENTER]
    if settings.model:
        outcome["agent"] = {"model": settings.model, "client": settings.agent}
        if settings.effort:
            outcome["agent"]["reasoning_effort"] = settings.effort
    # An answer of an agent can hold characters that no file can, and one line break
    # that YAML does not write as it reads it.
    text = json.dumps(outcome, ensure_ascii=False).replace("\x85", " ")
    return json.loads(text.encode(errors="replace"))


def _refresh_index(context: RunContext, slug: str) -> str:
    """Refresh the index that later sessions search. Return why not, or nothing."""
    command = maid_command(context.driver, "learn", "--quiet")
    try:
        result, output = run_command(context, "refresh the index", command)
    except RunBlockedError as error:
        # An open step says that its processes may still run.
        left = context.owner.store.pending_intent(context.owner.run_id)
        if left or error.reason is not BlockReason.ENVIRONMENT:
            raise
        problem = error.detail
    else:
        problem = (
            "" if result.passed else output.strip()[-_SHOWN:] or "maid learn failed"
        )
    finally:
        # It would be one more file in the commit. A stop can come after it was written.
        seen = _hide_index(context, slug)
    return f"git does not ignore {_INDEX}, so it stays as it was" if seen else problem


def _hide_index(context: RunContext, slug: str) -> bool:
    """Put an index that git does not ignore back, and say whether there was one."""
    if _INDEX not in uncommitted_files(context.workspace.path):
        return False
    put_back(context, slug, [_INDEX])
    return True


def _limit_reached(record: OutcomeRecord, reason: BlockReason) -> RunBlockedError:
    return RunBlockedError(
        reason,
        f"{record.slug}: its end failed {record.failures} times, although the gates and "
        f"the review passed:\n{record.problems}",
    )


def _file(slug: str) -> str:
    return f"outcome/{slug}.json"


def _save(owner: RunOwner, record: OutcomeRecord) -> None:
    # Escaped, because a manifest can hold bytes that are no text.
    owner.save_file(_file(record.slug), json.dumps(asdict(record), indent=2).encode())
