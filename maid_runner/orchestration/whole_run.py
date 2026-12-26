"""Checks everything that a run made, once its last child is committed.

Implements the check of the whole run after "One child, step by step" and the conditions
of ``ready`` in ``docs/plans/orchestrated-maid-runs.md``. A child whose files have a
blocking finding is reopened. ``child_queue`` then works on it like on any other child.
"""

from __future__ import annotations

import json
import platform
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from maid_runner.core.delivery_attestation import compute_delivery_attestation

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
)
from maid_runner.orchestration.child_commit import (
    CHILD_COMMIT,
    child_commits,
    commit_step,
    settle_child_commit,
)
from maid_runner.orchestration.child_contract import load_child, manifest_changes
from maid_runner.orchestration.child_lock import child_files
from maid_runner.orchestration.child_outcome import (
    grant_ends,
    load_outcome,
    take_back_outcome,
)
from maid_runner.orchestration.code_review import passed_gates
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.git_commands import GitError, git_paths, run_git
from maid_runner.orchestration.hardening import (
    ask_about_proofs,
    for_contract,
    load_hardening,
    lose_proofs,
    waiting_child,
)
from maid_runner.orchestration.implementation import (
    failed_run_gate,
    load_implementation,
    return_findings,
    tell_implementer,
)
from maid_runner.orchestration.locked_tests import (
    grant_rounds,
    load_locked_tests,
)
from maid_runner.orchestration.run_model import (
    BlockReason,
    RunEvent,
    RunFacts,
    RunPosition,
    RunState,
    advance,
)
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
)
from maid_runner.orchestration.whole_run_prompts import RUN_REVIEW_SCHEMA, run_prompt
from maid_runner.orchestration.workspace import (
    replace_file,
)
from maid_runner.orchestration.workspace import (
    CommitRefusedError,
    head_commit,
    uncommitted_files,
)

_ATTESTATION = "attestation.json"
_FILE = "whole_run.json"
_EPIC = b"# manifest-kind: epic"
_CONSUMED = b"# archive-kind: consumed-draft-epic"
_SHOWN = 2000


@dataclass(frozen=True)
class ReopenedChild:
    """A committed child that needs more work, until it has more than ``commits``.

    ``problems`` are for its implementer, ``test_claim`` for its test author and ``gap``
    for the planner. ``told`` says that they have them.
    """

    slug: str
    commits: int
    problems: str = ""
    test_claim: str = ""
    gap: str = ""
    told: bool = False


@dataclass(frozen=True)
class RunCheckRecord:
    """How far the check of the whole run is.

    ``passed`` is the commit that passed every gate, and ``reviewed`` identifies what
    passed the review: a commit, and how much the person had said. ``rounds`` counts
    checks that reopened a child since the person said something, and after ``given_up``
    only that lets the work go on. ``problems`` are the findings of the last one, and
    ``remarks`` all others so far, for the report. ``epic`` says what became of the epic.
    """

    passed: str = ""
    reviewed: str = ""
    rounds: int = 0
    problems: str = ""
    given_up: BlockReason | None = None
    remarks: tuple[str, ...] = ()
    feedback: tuple[str, ...] = ()
    reopened: tuple[ReopenedChild, ...] = ()
    epic: str = ""


def load_run_check(store: RunStore, run_id: str) -> RunCheckRecord:
    """Return how far the check of the whole run is, also before its start.

    Raises RunStoreError if the record cannot be read.
    """
    try:
        data = json.loads(store.read_file(run_id, _FILE))
        reason = BlockReason(data["given_up"]) if data["given_up"] else None
        texts = {key: tuple(data[key]) for key in ("remarks", "feedback")}
        reopened = tuple(ReopenedChild(**item) for item in data["reopened"])
        return RunCheckRecord(
            **{**data, **texts, "given_up": reason, "reopened": reopened}
        )
    except RunFileMissingError:
        return RunCheckRecord()
    except (KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {_FILE}: {error}") from error


def reopened_child(store: RunStore, run_id: str, slug: str) -> ReopenedChild | None:
    """Return why a committed child needs more work, or None."""
    done = len(child_commits(store, run_id, slug))
    for item in load_run_check(store, run_id).reopened:
        if item.slug == slug and done <= item.commits:
            return item
    return None


def reopen_child(context: RunContext, slug: str) -> None:
    """Give the findings about a committed child to whoever must act on them, once.

    Its Outcome is taken back. If its contract was changed since its last lock, the
    committed children that depend on it are reopened too. A second call changes nothing.
    """
    owner = context.owner
    item = reopened_child(owner.store, owner.run_id, slug)
    if item is None:
        return
    if item.told:
        _reopen_dependents(context, slug)
        return
    take_back_outcome(context, slug)
    grant_ends(owner, slug)
    return_findings(owner, slug, item.problems, item.test_claim, item.gap)
    # A kill before this repeats what is above, and nobody has worked yet.
    record = load_run_check(owner.store, owner.run_id)
    told = tuple(replace(i, told=True) if i == item else i for i in record.reopened)
    _save(owner, replace(record, reopened=told))


def _reopen_dependents(context: RunContext, slug: str) -> None:
    """Let the children that build on a changed contract look at their code again.

    The next lock makes the new contract the known one. This runs before every step, so
    also before that lock.
    """
    owner = context.owner
    store, run_id = owner.store, owner.run_id
    tests = load_hardening(store, run_id, slug)
    if for_contract(load_child(context, slug), tests).basis == tests.basis:
        return
    problem = _CHANGED.format(slug=slug, manifest=child_files(slug).promoted)
    record = load_run_check(store, run_id)
    reopened = {item.slug: item for item in record.reopened}
    for child in _approval(context).plan.children:
        done = len(child_commits(store, run_id, child.slug))
        if slug not in child.depends_on or not done:
            continue
        item = reopened_child(store, run_id, child.slug)
        item = item or ReopenedChild(child.slug, done)
        if problem not in item.problems:
            problems = f"{item.problems}\n{problem}".strip()
            item = replace(item, problems=problems, told=False)
        reopened[child.slug] = item
    _save(owner, replace(record, reopened=tuple(reopened.values())))


_CHANGED = (
    "- The contract of {slug}, on which this child depends, was changed after this child "
    "was finished. Read {manifest} and the code that came with it. Change what does not "
    "fit any more. If everything fits, change nothing. If the manifest of this child "
    "does not fit, report that as a gap."
)


def check_run(context: RunContext) -> RunPosition:
    """Judge everything since the base commit of the run, and return the position.

    It is ``ready`` if every condition holds. It stays ``running`` if a child was
    reopened, see ``reopened_child``, and is ``awaiting_person`` for a criterion whose
    test is gone. Raises RunBlockedError and RunStoppedError, and
    can be called again after them. ValueError if a child is not committed yet.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.RUNNING:
        raise ValueError(f"a run in state '{position.state.value}' has no work")
    settle_child_commit(context)
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    record = load_run_check(owner.store, owner.run_id)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    approval = _approval(context)
    slugs = [child.slug for child in approval.plan.children]
    for slug in slugs:
        if _is_open(owner.store, owner.run_id, slug):
            raise ValueError(f"{slug} is not finished yet")
    record = _consume_epic(context, approval, record)
    _require_clean(context)
    head = head_commit(context.workspace)
    if record.passed != head:
        failed = failed_run_gate(context, context.workspace.base_commit)
        _refuse_moved(context, head)
        if failed is not None:
            # Nobody knows whose fault it is. The last child has seen everything.
            found = {slugs[-1]: {"problems": failed}}
            reason = BlockReason.ATTEMPTS_EXHAUSTED
            return _reopen(context, record, found, failed, reason, position)
        record = replace(record, passed=head)
        _save(owner, record)
    if record.reviewed != _state(record, head):
        record, found = _review(context, approval, record, head)
        if found:
            reason = BlockReason.REVIEW_UNRESOLVED
            return _reopen(context, record, found, record.problems, reason, position)
    if unmet := _unmet(context, approval):
        raise RunBlockedError(
            BlockReason.EVIDENCE_UNAVAILABLE,
            "the run cannot be delivered:\n" + _listed(unmet),
        )
    for slug in slugs:
        if lost := _lost_proofs(context, slug):
            lose_proofs(owner, slug, lost)
        if asked := ask_about_proofs(context, slug):
            return asked
    _require_clean(context)
    _attest(context, approval, head)
    facts = RunFacts(approval_current=True, delivery_conditions_met=True)
    position = advance(position, RunEvent.DELIVERED, facts)
    owner.save_position(position)
    return position


def _attest(context: RunContext, approval: Approval, head: str) -> None:
    """Store what ``maid verify --delivered`` needs to check the branch after a merge.

    The locks of the children must say the same as their manifests. If not, the file
    holds the problem instead, and the report names it.
    """
    top = context.workspace.path
    manifests = [
        top / child_files(child.slug).promoted for child in approval.plan.children
    ]
    try:
        data = compute_delivery_attestation(top, manifests, head)
    except Exception as error:  # A damaged lock has no public error of its own.
        data = {"problem": str(error)}
    content = json.dumps(data, indent=2).encode()
    context.owner.save_file(_ATTESTATION, content + b"\n")


def answer_run_check(owner: RunOwner, feedback: str) -> None:
    """Record what the person says about the whole run. It grants new rounds.

    The next reviewer of the run reads it, and the implementer of every reopened child.
    """
    if not feedback.strip():
        raise ValueError("the feedback is empty")
    record = load_run_check(owner.store, owner.run_id)
    texts = (*record.feedback, feedback)
    _save(owner, replace(record, feedback=texts, rounds=0, given_up=None))
    for item in record.reopened:
        if reopened_child(owner.store, owner.run_id, item.slug):
            tell_implementer(owner, item.slug, feedback)


def prove_again(owner: RunOwner) -> None:
    """Open the claim that criteria need a test, because the person refused them.

    For a locked child that the run waits for, and committed ones are reopened for it.
    Before the lock ``harden_child`` goes on by itself. A second call changes nothing.
    """
    store, run_id = owner.store, owner.run_id
    waiting = waiting_child(store, run_id)
    if waiting.created is None:
        return
    slug = waiting.slug
    grant_rounds(owner, slug)
    wanted = [
        f"{item.criterion}: {item.reason}"
        for item in waiting.unproven
        if item.criterion not in waiting.accepted
    ]
    claim = f"The person wants a test for these criteria:\n{_listed(wanted)}"
    record = load_run_check(store, run_id)
    done = len(child_commits(store, run_id, slug))
    item = ReopenedChild(slug, done, test_claim=claim)
    if item in record.reopened:
        return
    if _is_open(store, run_id, slug):
        problems = load_implementation(store, run_id, slug).problems
        return_findings(owner, slug, problems, claim, "")
        return
    others = tuple(other for other in record.reopened if other.slug != slug)
    _save(owner, replace(record, reopened=(*others, item)))


def _is_open(store: RunStore, run_id: str, slug: str) -> bool:
    committed = child_commits(store, run_id, slug)
    return not committed or reopened_child(store, run_id, slug) is not None


def _reopen(
    context: RunContext,
    record: RunCheckRecord,
    found: dict[str, dict[str, str]],
    problems: str,
    reason: BlockReason,
    position: RunPosition,
) -> RunPosition:
    """Store what each child must do. The queue tells them."""
    owner = context.owner
    done = {i: len(child_commits(owner.store, owner.run_id, i)) for i in found}
    record = replace(
        record,
        rounds=record.rounds + 1,
        problems=problems,
        reopened=tuple(
            ReopenedChild(
                slug,
                done[slug],
                problems=texts.get("problems", ""),
                test_claim=texts.get("test_claim", ""),
                gap=texts.get("gap", ""),
            )
            for slug, texts in found.items()
        ),
    )
    if record.rounds >= context.limits.review_rounds:
        record = replace(record, given_up=reason)
    _save(owner, record)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    return position


def _review(
    context: RunContext, approval: Approval, record: RunCheckRecord, head: str
) -> tuple[RunCheckRecord, dict[str, dict[str, str]]]:
    """Let a fresh reviewer judge the whole change, and return what blocks by child."""
    agent = context.agents.roles[AgentRole.IMPLEMENTATION_REVIEWER].agent
    task = SessionTask(
        role=AgentRole.IMPLEMENTATION_REVIEWER,
        prompt=_prompt(context, approval, record, f".{agent}/skills"),
        result_schema=RUN_REVIEW_SCHEMA,
    )
    session = run_session(context, task)
    slugs = [child.slug for child in approval.plan.children]
    found: dict[str, dict[str, list[str]]] = {}
    blocking, remarks = [], []
    for item in session.result["findings"]:
        text = f"{item['location']}: {item['problem']} {item['suggestion']}".strip()
        if not item["blocking"]:
            remarks.append(text)
            continue
        # Some reviewers name the manifest instead of the child.
        slug = Path(item["child"].strip()).name.removesuffix(".manifest.yaml")
        # Somebody must look at it, also if the reviewer did not name a child.
        slug = slug if slug in slugs else slugs[-1]
        kind = _KINDS.get(item["about"], "problems")
        found.setdefault(slug, {}).setdefault(kind, []).append(text)
        blocking.append(f"{slug}: {text}")
    record = replace(
        record,
        remarks=tuple(dict.fromkeys((*record.remarks, *remarks))),
        reviewed="" if found else _state(record, head),
        problems=_listed(blocking),
    )
    _save(context.owner, record)
    return record, {
        slug: {kind: _listed(texts) for kind, texts in found[slug].items()}
        for slug in slugs
        if slug in found
    }


_KINDS = {"test": "test_claim", "contract": "gap"}


def _prompt(
    context: RunContext, approval: Approval, record: RunCheckRecord, skills: str
) -> str:
    owner, plan, base = context.owner, approval.plan, context.workspace.base_commit
    criteria = []
    for item in plan.criteria:
        tests = load_hardening(owner.store, owner.run_id, item.child)
        links = [
            f"{link.path}: {link.test}"
            for link in tests.links
            if link.criterion == item.id
        ]
        unknown = item.id not in tests.accepted
        proof = "No test is known to prove it" if unknown else _NO_PROOF
        if links:
            proof = f"Proven by {', '.join(links)}"
        criteria.append(f"{item.id} ({item.child}): {item.text}\n  {proof}")
    changed = git_paths(
        run_git(
            context.workspace.path,
            *("diff", "--name-status", "--no-renames", "-z", base, "HEAD"),
        )
    )
    return run_prompt(
        skills=skills,
        goal=plan.goal,
        base=base,
        manifests=[child_files(child.slug).promoted for child in plan.children],
        criteria=criteria,
        out_of_scope=plan.out_of_scope,
        # Git answers with the kind and the path in turn.
        changes=[f"{path} ({kind})" for kind, path in zip(changed[::2], changed[1::2])],
        gates=passed_gates(context),
        system=platform.platform(),
        feedback=_feedback(owner, record),
        untestable=dict.fromkeys(
            item.reason
            for child in plan.children
            for item in load_locked_tests(
                owner.store, owner.run_id, child.slug
            ).untestable
        ),
    )


def _feedback(owner: RunOwner, record: RunCheckRecord) -> tuple[str, ...]:
    """Return what the person said about the whole run and to its reopened children."""
    works = [
        load_implementation(owner.store, owner.run_id, item.slug)
        for item in record.reopened
    ]
    said = (text for work in works for text in work.feedback)
    return tuple(dict.fromkeys((*record.feedback, *said)))


_NO_PROOF = "The person accepted that no test proves it"


def _unmet(context: RunContext, approval: Approval) -> list[str]:
    """Return every condition of a delivery that does not hold."""
    owner, top = context.owner, context.workspace.path
    problems = []
    for child in approval.plan.children:
        slug = child.slug
        files, known = child_files(slug), load_child(context, slug)
        tests = load_hardening(owner.store, owner.run_id, slug)
        if (top / files.draft).exists():
            problems.append(f"{files.draft} still exists")
        try:
            contract = read_contract(top / files.promoted)
            outcome = contract.get("outcome")
            if not isinstance(outcome, dict) or outcome.get("status") != "completed":
                problems.append(f"{files.promoted} has no completed Outcome")
            outcome = load_outcome(owner.store, owner.run_id, slug).outcome
            comparison = replace(known.comparison, driver_outcome=outcome)
            known = replace(known, comparison=comparison)
            changes = manifest_changes(context, known, files.promoted, tests.created)
            problems += [f"{files.promoted}: {text}" for text in changes]
        except ContractError as error:
            problems.append(str(error))
    return problems


def _lost_proofs(context: RunContext, slug: str) -> dict[str, str]:
    """Return the criteria of a child that no test proves any more, and why."""
    owner, top = context.owner, context.workspace.path
    tests, lost = load_hardening(owner.store, owner.run_id, slug), {}
    for name in load_child(context, slug).criteria:
        links = [link for link in tests.links if link.criterion == name]
        proven = any(_is_there(top / link.path, link.test) for link in links)
        if not proven and name not in tests.accepted:
            gone = ", ".join(f"{link.path}: {link.test}" for link in links)
            lost[name] = f"Its test is gone: {gone}" if gone else "It has no test."
    return lost


def _is_there(path: Path, test: str) -> bool:
    """Whether a file still names a test. That it passes is what the gates say."""
    name = test.rpartition("::")[2].partition("[")[0]
    try:
        return name in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _consume_epic(
    context: RunContext, approval: Approval, record: RunCheckRecord
) -> RunCheckRecord:
    """Mark the epic as consumed in a commit of its own. It never stops the run."""
    owner, workspace = context.owner, context.workspace
    if approval.epic is None or record.epic:
        return record
    name = approval.epic.draft_path
    path = workspace.path / name
    if not approval.commits_granted:
        problem = "it stays as it is, because commits were not permitted"
        return _epic_done(owner, record, problem)
    try:
        text = run_git(workspace.path, "show", f"HEAD:{name}")
        if text.startswith(_CONSUMED):
            return _epic_done(owner, record, "consumed")
        if not text.startswith(_EPIC):
            return _epic_done(owner, record, "it has no line that marks it as an epic")
        first, rest = text.split(b"\n", 1)
        marked = _CONSUMED + first[len(_EPIC) :] + b"\n" + rest
        if path.read_bytes() not in (text, marked):
            return record  # Somebody changed it, which stops the run.
        replace_file(path, marked)
    except (GitError, OSError, ValueError) as error:
        return _epic_done(owner, record, f"it cannot be marked: {error}")
    message = (
        f"chore: mark the epic of run {owner.run_id} as consumed\n\n"
        f"MAID run: {owner.run_id}\n"
    )
    files = uncommitted_files(workspace.path)
    if files.keys() != {name}:
        replace_file(path, text)
        return record
    data = {"child": name, "before": head_commit(workspace), "files": files}
    try:
        commit_step(context, CHILD_COMMIT, data, [name], message)
    except CommitRefusedError as error:
        replace_file(path, text)
        return _epic_done(owner, record, f"the commit was refused: {error}")
    return _epic_done(owner, record, "consumed")


def _epic_done(owner: RunOwner, record: RunCheckRecord, text: str) -> RunCheckRecord:
    record = replace(record, epic=text[:_SHOWN])
    _save(owner, record)
    return record


def _require_clean(context: RunContext) -> None:
    if changed := sorted(uncommitted_files(context.workspace.path)):
        raise RunBlockedError(
            BlockReason.ENVIRONMENT,
            f"{context.workspace.path} has changes that no child made: "
            f"{', '.join(changed[:20])}",
        )


def _refuse_moved(context: RunContext, head: str) -> None:
    """Refuse what a gate judged if it left something, because nobody would own it."""
    if head_commit(context.workspace) != head:
        detail = f"a gate changed the branch of {context.workspace.path}"
        raise RunBlockedError(BlockReason.ENVIRONMENT, detail)
    _require_clean(context)


def _state(record: RunCheckRecord, head: str) -> str:
    return f"{head} {len(record.feedback)}"


def _approval(context: RunContext) -> Approval:
    owner = context.owner
    try:
        approval = current_approval(owner.store, owner.run_id)
    except ApprovalInvalidError as error:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, str(error)) from error
    if approval is None:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, "the plan is not approved")
    return approval


def _limit_reached(record: RunCheckRecord, reason: BlockReason) -> RunBlockedError:
    return RunBlockedError(
        reason,
        f"the whole run still has problems after {record.rounds} checks:\n"
        f"{record.problems}",
    )


def _listed(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _save(owner: RunOwner, record: RunCheckRecord) -> None:
    # Escaped, because an answer can hold a file name that is no Unicode.
    owner.save_file(_FILE, json.dumps(asdict(record), indent=2).encode())
