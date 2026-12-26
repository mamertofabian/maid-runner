"""The review of the code of one child, after all of its gates passed.

Implements step 9 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. Every review is a fresh session that gets
facts only: the task, what was changed and what the driver ran.
"""

from __future__ import annotations

import json
import platform
import shlex
from dataclasses import asdict, dataclass, replace

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.child_contract import (
    ChildContract,
    approved_drafts,
    files_digest,
    load_child,
)
from maid_runner.orchestration.code_review_prompts import (
    CODE_REVIEW_SCHEMA,
    code_review_prompt,
)
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.hardening import load_hardening
from maid_runner.orchestration.implementation import (
    gates_passed,
    load_implementation,
    return_findings,
    tell_implementer,
)
from maid_runner.orchestration.run_model import BlockReason, RunState
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    SessionTask,
    run_session,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStore,
    RunStoreError,
    StepEventKind,
)
from maid_runner.orchestration.workspace import uncommitted_files


@dataclass(frozen=True)
class CodeReviewRecord:
    """How far the review of the code of one child is.

    ``reviewed`` identifies what passed a review: the files, and how much the person had
    said about them. ``rounds`` counts reviews
    with blocking findings since the person answered them. ``problems`` are the blocking findings of the
    last review, and after ``given_up`` only the person lets the work go on.
    ``remarks`` are all other findings so far, for the report.
    """

    slug: str
    rounds: int = 0
    reviewed: str = ""
    problems: str = ""
    given_up: BlockReason | None = None
    remarks: tuple[str, ...] = ()


def load_code_review(store: RunStore, run_id: str, slug: str) -> CodeReviewRecord:
    """Return how far the review of a child is, also before its start.

    Raises RunStoreError if the record cannot be read.
    """
    name = _file(slug)
    try:
        data = json.loads(store.read_file(run_id, name))
        reason = BlockReason(data["given_up"]) if data["given_up"] else None
        remarks = tuple(data["remarks"])
        return CodeReviewRecord(**{**data, "given_up": reason, "remarks": remarks})
    except RunFileMissingError:
        return CodeReviewRecord(slug)
    except (KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error


def review_code(context: RunContext, slug: str) -> bool:
    """Let a fresh reviewer judge the code, and return whether it passed.

    Every gate must have passed for the files as they are. If the review finds
    something that blocks, the next call of ``implement_child`` goes on with it: with
    the code, a test or the contract. Raises RunBlockedError with review_unresolved at
    the limit of rounds, and RunStoppedError. Can be called again after both.
    """
    owner = context.owner
    if owner.store.load(owner.run_id).position.state is not RunState.RUNNING:
        raise ValueError("a run that is not running has no work")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    record = load_code_review(owner.store, owner.run_id, slug)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    if not gates_passed(context, slug):
        raise ValueError(
            f"the gates of {slug} did not pass for the files as they are, or its "
            "implementer has not read everything yet"
        )
    state = _state(context, slug)
    if record.reviewed == state:
        return True
    child = load_child(context, slug)
    agent = context.agents.roles[AgentRole.IMPLEMENTATION_REVIEWER].agent
    session = run_session(
        context,
        SessionTask(
            role=AgentRole.IMPLEMENTATION_REVIEWER,
            prompt=_prompt(context, child, f".{agent}/skills"),
            result_schema=CODE_REVIEW_SCHEMA,
        ),
    )
    code: list[str] = []
    tests: list[str] = []
    remarks: list[str] = []
    for finding in session.result["findings"]:
        text = f"{finding['location']}: {finding['problem']} {finding['suggestion']}"
        kind = tests if finding["about_tests"] else code
        (kind if finding["blocking"] else remarks).append(text.strip())
    gap = session.result["contract_gap"].strip()
    passed = not (code or tests or gap)
    # A gap goes to the planner, who has a limit of their own.
    unresolved = bool(code or tests) and not gap
    # Stored in this order, because a review that is not counted is better than a lost
    # finding.
    remarks = list(dict.fromkeys((*record.remarks, *remarks)))
    record = replace(record, remarks=tuple(remarks), reviewed="")
    _save(owner, record)
    if not passed:
        return_findings(owner, slug, _listed(code), _listed(tests), gap)
    record = replace(
        record,
        rounds=record.rounds + unresolved,
        reviewed=state if passed else "",
        problems=_listed([*code, *tests]),
    )
    if unresolved and record.rounds >= context.limits.review_rounds:
        record = replace(record, given_up=BlockReason.REVIEW_UNRESOLVED)
    _save(owner, record)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    return passed


def code_reviewed(context: RunContext, slug: str) -> bool:
    """Whether a review passed for exactly the files that are there now.

    It must also have known everything that the person said about the code.

    Not as long as the implementer has something to do, see ``gates_passed``.
    """
    if not gates_passed(context, slug):
        return False
    owner = context.owner
    record = load_code_review(owner.store, owner.run_id, slug)
    return record.reviewed == _state(context, slug)


def answer_code_review(owner: RunOwner, slug: str, feedback: str) -> None:
    """Record what the person says about the findings. It grants new rounds.

    The implementer reads it, and later reviewers do too.
    """
    tell_implementer(owner, slug, feedback)
    record = load_code_review(owner.store, owner.run_id, slug)
    _save(owner, replace(record, rounds=0, given_up=None))


def _state(context: RunContext, slug: str) -> str:
    owner = context.owner
    work = load_implementation(owner.store, owner.run_id, slug)
    return f"{files_digest(context)} {len(work.feedback)}"


def _prompt(context: RunContext, child: ChildContract, skills: str) -> str:
    """Return the packet of a review: facts, and nothing about earlier reviews."""
    owner, slug = context.owner, child.plan.slug
    tests = load_hardening(owner.store, owner.run_id, slug)
    proofs = {
        name: [
            f"{link.path}: {link.test}"
            for link in tests.links
            if link.criterion == name
        ]
        for name in child.criteria
    }
    work = load_implementation(owner.store, owner.run_id, slug)
    return code_review_prompt(
        skills,
        child.comparison.promoted_path,
        [
            f"{name}: {text}\n  {_proof(proofs[name], name in tests.accepted)}"
            for name, text in child.criteria.items()
        ],
        _changes(context, child),
        passed_gates(context),
        _revisions(context, slug),
        platform.platform(),
        work.feedback,
    )


def _proof(tests: list[str], accepted: bool) -> str:
    if tests:
        return f"Proven by {', '.join(tests)}"
    if accepted:
        return "The person accepted that no test proves it"
    return "No test is known to prove it"


def _changes(context: RunContext, child: ChildContract) -> list[str]:
    """Return every changed file and what happened to it."""
    top = context.workspace.path
    known, drafts = child.comparison.base_paths, approved_drafts(context)
    changes = []
    for path in uncommitted_files(top):
        present = (top / path).exists() or (top / path).is_symlink()
        kind = "deleted" if not present else "changed" if path in known else "new"
        if path in drafts:
            kind = "changed with the contract; it needs no other approval"
        changes.append(f"{path} ({kind})")
    return changes


def passed_gates(context: RunContext) -> list[str]:
    """Return the commands that judged the files, from the history of the run.

    They are the last ones of ``implement_child``, so this holds once they passed. The
    installed maid is called ``maid``, because its folder can name the person.
    """
    installed = shlex.join(maid_command(replace(context.driver, maid=("maid",))))
    found: list[str] = []
    latest: list[str] = []
    for event in context.owner.store.events(context.owner.run_id):
        if event.kind is not StepEventKind.INTENT:
            continue
        if event.step == "session":
            latest = []
            continue
        kind, _, command = str(event.data.get("purpose", "")).partition(" ")
        if kind in ("check", "gate"):
            # Where the driver keeps the output is not for the reviewer.
            command = command.partition(" --packet ")[0]
            if command.startswith(f"{installed} "):
                command = f"maid{command.removeprefix(installed)}"
            latest.append(command)
        if kind == "gate":
            # Checks without gates after them judged the tests, not the code.
            found = list(latest)
    return list(dict.fromkeys(found))


def _revisions(context: RunContext, slug: str) -> int:
    """Return how often the locked manifest or tests of the child were changed."""
    return sum(
        event.step == "lock_revision"
        and event.kind is StepEventKind.RESULT
        and event.data.get("child") == slug
        for event in context.owner.store.events(context.owner.run_id)
    )


def _limit_reached(record: CodeReviewRecord, reason: BlockReason) -> RunBlockedError:
    return RunBlockedError(
        reason,
        f"{record.slug}: the code has blocking findings after {record.rounds} reviews:\n"
        f"{record.problems}",
    )


def _listed(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _file(slug: str) -> str:
    return f"code_review/{slug}.json"


def _save(owner: RunOwner, record: CodeReviewRecord) -> None:
    # Escaped, because an answer can hold a file name that is no Unicode.
    owner.save_file(_file(record.slug), json.dumps(asdict(record), indent=2).encode())
