"""The code of one locked child, and the gates that judge it.

Implements steps 7 and 8 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. The implementer writes the code. Whether it is
finished is decided by commands that the driver runs, never by the agent.
"""

from __future__ import annotations

import json
import secrets
import shlex
from dataclasses import asdict, dataclass, replace

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.child_contract import (
    ChildContract,
    approved_drafts,
    files_digest,
    load_child,
)
from maid_runner.orchestration.child_lock import child_files, lock_problem
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.git_commands import run_git
from maid_runner.orchestration.hardening import load_hardening
from maid_runner.orchestration.implementation_prompts import (
    IMPLEMENTER_SCHEMA,
    implementer_message,
    implementer_prompt,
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
_PACKET = 40000


@dataclass(frozen=True)
class ImplementationRecord:
    """How far the code of one child is.

    ``problems`` are for the implementer, and ``failure`` identifies the last ones with
    the files that caused them. ``attempts`` counts failed gates since they last passed
    or the person gave feedback. After ``given_up`` only feedback lets the work go on.
    ``passed`` identifies the files that passed all gates. ``gaps`` say why the contract
    must change, and ``test_claim`` why a locked test is wrong. ``notes`` are what the
    implementer wants the reader of the change to know.
    """

    slug: str
    session: str | None = None
    asked: bool = False
    feedback: tuple[str, ...] = ()
    delivered: int = 0
    problems: str = ""
    failure: str = ""
    attempts: int = 0
    given_up: BlockReason | None = None
    passed: str = ""
    gaps: tuple[str, ...] = ()
    test_claim: str = ""
    notes: tuple[str, ...] = ()


def load_implementation(
    store: RunStore, run_id: str, slug: str
) -> ImplementationRecord:
    """Return how far the code of a child is, also before its start.

    Raises RunStoreError if the record cannot be read.
    """
    name = _file(slug)
    try:
        data = json.loads(store.read_file(run_id, name))
        texts = {key: tuple(data[key]) for key in ("feedback", "gaps", "notes")}
        reason = BlockReason(data["given_up"]) if data["given_up"] else None
        return ImplementationRecord(**{**data, **texts, "given_up": reason})
    except RunFileMissingError:
        return ImplementationRecord(slug)
    except (KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error


def implement_child(context: RunContext, slug: str) -> RunPosition:
    """Let the implementer work on a locked child until every gate passes.

    Returns the position. It stays ``running`` if the gates passed, see
    ``gates_passed``, or if the implementer claims that a test is wrong, which
    ``test_claim`` of the record then says. It is ``drafting`` if the contract must
    change. The next call works on after ``return_to_implementer``. Raises
    RunBlockedError and RunStoppedError, and can be called again after them. GitError or
    OSError if the worktree cannot be read.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.RUNNING:
        raise ValueError(f"a run in state '{position.state.value}' has no work")
    if load_hardening(owner.store, owner.run_id, slug).created is None:
        raise ValueError(f"{slug} is not locked yet")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    child = load_child(context, slug)
    record = load_implementation(owner.store, owner.run_id, slug)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    while True:
        _check_files(context, child)
        if record.gaps:
            position = advance(position, RunEvent.CONTRACT_CHANGE, RunFacts())
            owner.save_position(position)
            return position
        if record.test_claim:
            return position
        if (
            not record.asked
            or record.problems
            or record.delivered < len(record.feedback)
        ):
            record = _ask_implementer(context, child, record)
        elif record.passed == (files := files_digest(context)):
            return position
        elif failed := _failed_gate(context, child):
            record = _rejected(context, record, files, failed)
        elif files_digest(context) == files:
            record = replace(record, passed=files, attempts=0)
        else:
            # A gate that writes files did not judge what is there now.
            record = _rejected(context, record, files, "")
        _save(owner, record)


def gates_passed(context: RunContext, slug: str) -> bool:
    """Whether every gate passed for exactly the files that are there now.

    Not as long as a gap or a claim about a test is open, or the implementer has not
    read all problems and all feedback.
    """
    owner = context.owner
    record = load_implementation(owner.store, owner.run_id, slug)
    unread = record.problems or record.delivered < len(record.feedback)
    if record.gaps or record.test_claim or unread:
        return False
    return record.passed != "" and record.passed == files_digest(context)


def failed_run_gate(context: RunContext, base: str) -> str | None:
    """Run the gates for everything since ``base``, and return the first failure.

    They judge all manifests, and nothing comes from a cache. Raises RunBlockedError if
    one could not judge, and RunStoppedError.
    """
    everything = (("validate", "--mode", "implementation", "--quiet"),)
    return _first_failure(context, base, everything, "--no-cache")


def verify_afresh(context: RunContext) -> str | None:
    """Run the verify that fits the change again, without any cache.

    Return what the implementer must know if it fails. Raises RunBlockedError if it
    could not judge, and RunStoppedError.
    """
    base = run_git(context.workspace.path, "rev-parse", "HEAD").decode().strip()
    command = (*_recommended(context, base), "--no-cache")
    return _failed_verify(context, command, "final verify")


def tell_implementer(owner: RunOwner, slug: str, feedback: str) -> None:
    """Record feedback of the person. It grants new attempts."""
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("the feedback is empty")
    record = load_implementation(owner.store, owner.run_id, slug)
    texts = (*record.feedback, feedback)
    _save(owner, replace(record, feedback=texts, given_up=None, attempts=0))


def return_to_implementer(owner: RunOwner, slug: str, problems: str = "") -> None:
    """End a gap or a claim, and record what the code needs after it or after a review.

    Without ``problems`` the gates judge the code as it is, before anybody is asked.
    """
    record = load_implementation(owner.store, owner.run_id, slug)
    settled = replace(
        record, problems=problems.strip(), gaps=(), test_claim="", attempts=0
    )
    _save(owner, settled)


def return_findings(
    owner: RunOwner, slug: str, problems: str, test_claim: str, gap: str
) -> None:
    """Record what a review of the code found. Empty texts mean nothing.

    ``implement_child`` then goes on as if the implementer had reported the gap or the
    claim, and only afterwards with the problems of the code. Whoever settles the gap or
    the claim calls this again with the texts that are still open.
    """
    record = load_implementation(owner.store, owner.run_id, slug)
    found = replace(
        record,
        problems=problems,
        test_claim=test_claim,
        gaps=(gap,) if gap else (),
        attempts=0,
    )
    _save(owner, found)


def _ask_implementer(
    context: RunContext, child: ChildContract, record: ImplementationRecord
) -> ImplementationRecord:
    settings = context.agents.roles[AgentRole.IMPLEMENTER]
    adapter = context.adapters.get(settings.agent)
    resumed = record.session if adapter and adapter.can_resume else None
    manifest = child.comparison.promoted_path
    code = _code(child)
    if resumed is None:
        prompt = implementer_prompt(
            f".{settings.agent}/skills", manifest, sorted(code), child.criteria
        )
        if record.feedback or record.problems:
            prompt += "\n" + implementer_message(record.feedback, record.problems)
    else:
        prompt = implementer_message(
            record.feedback[record.delivered :], record.problems
        )
    task = SessionTask(
        role=AgentRole.IMPLEMENTER,
        prompt=prompt,
        result_schema=IMPLEMENTER_SCHEMA,
        allowance=Allowance(code),
        resume_session=resumed,
        active_manifest=manifest,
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
        gaps=(gap,) if gap else (),
        test_claim=answer["test_claim"].strip(),
        notes=tuple(answer["notes"]),
    )


def _failed_gate(context: RunContext, child: ChildContract) -> str | None:
    manifest = child.comparison.promoted_path
    own = (
        ("validate", manifest, "--mode", "implementation", "--quiet"),
        ("test", "--manifest", manifest),
    )
    base = run_git(context.workspace.path, "rev-parse", "HEAD").decode().strip()
    return _first_failure(context, base, own)


def _first_failure(
    context: RunContext, base: str, own: tuple[tuple[str, ...], ...], *options: str
) -> str | None:
    """Run the gates, cheapest first, and return what the first failure printed.

    ``own`` are those before the verify of everything since ``base``, which gets the
    ``options``.
    """
    for command in context.driver.checks:
        name = shlex.join(command)
        result, output = run_command(context, f"check {name}", command)
        if not result.passed:
            return _shown(name, output)
    for arguments in own:
        if failed := _failed_maid(context, maid_command(context.driver, *arguments)):
            return failed
    verify = (*_recommended(context, base), *options)
    if failed := _failed_verify(context, verify):
        return failed
    # Verify runs only the tests of the changed manifests.
    if failed := _failed_maid(context, maid_command(context.driver, "test")):
        return failed
    words = (*_handoff(base), *options)
    installed = maid_command(replace(context.driver, maid=("maid",)), *words)
    if (
        installed != maid_command(context.driver, *words)
        and (context.workspace.path / "maid_runner/__init__.py").is_file()
    ):
        # The gates above ran the version of MAID Runner that is being changed.
        return _failed_verify(context, installed)
    return None


def _recommended(context: RunContext, base: str) -> tuple[str, ...]:
    """Return the verify command that fits the change, or a safe one."""
    command = maid_command(context.driver, "assess", "--since", base, "--json")
    result, output = run_command(context, "assess the change", command)
    try:
        # Something else can follow, because the output ends with that of stderr.
        answer = json.JSONDecoder().raw_decode(output.lstrip())[0]
        words = answer["verify_argv"] if result.passed else []
    except (KeyError, TypeError, ValueError):
        words = []
    if (
        isinstance(words, list)
        and all(isinstance(word, str) for word in words)
        and words[:2] == ["maid", "verify"]
    ):
        return maid_command(context.driver, *words[1:])
    return maid_command(context.driver, *_handoff(base))


def _handoff(base: str) -> tuple[str, ...]:
    return ("verify", "--profile", "handoff", "--since", base)


def _failed_verify(
    context: RunContext, command: tuple[str, ...], kind: str = "gate"
) -> str | None:
    folder = context.owner.new_folder(f"packets/{secrets.token_hex(8)}")
    packet = folder / "packet.json"
    failed = _failed_maid(context, (*command, "--packet", str(packet)), kind)
    if failed is None or not packet.is_file():
        return failed
    text = packet.read_text(encoding="utf-8", errors="replace")
    # Its diagnostics come first, and the long output of tests at the end.
    return f"$ {shlex.join(command)}\n{text[:_PACKET]}"


def _failed_maid(
    context: RunContext, command: tuple[str, ...], kind: str = "gate"
) -> str | None:
    """Return the output of a gate that failed, or None.

    Raises RunBlockedError if it could not judge, because then no change of the code
    helps.
    """
    name = shlex.join(command)
    result, output = run_command(context, f"{kind} {name}", command)
    if result.passed:
        return None
    if result.exit_code != 1:
        raise RunBlockedError(
            BlockReason.ENVIRONMENT, f"the gate did not run:\n{_shown(name, output)}"
        )
    return _shown(name, output)


def _rejected(
    context: RunContext, record: ImplementationRecord, files: str, failed: str
) -> ImplementationRecord:
    """Return the record with the failure for the implementer, unless it is useless."""
    repeated = record.attempts > 0 and record.failure == files
    record = replace(
        record,
        problems=failed,
        failure=files,
        attempts=record.attempts + 1,
        passed="",
    )
    reason = None
    if repeated:
        reason = BlockReason.NO_PROGRESS
    elif record.attempts >= context.limits.attempts_per_gate:
        reason = BlockReason.ATTEMPTS_EXHAUSTED
    if reason is None:
        return record
    _save(context.owner, replace(record, given_up=reason))
    raise _limit_reached(record, reason)


def _limit_reached(
    record: ImplementationRecord, reason: BlockReason
) -> RunBlockedError:
    problems = record.problems or "a gate changes files every time it runs"
    return RunBlockedError(
        reason,
        f"{record.slug}: a gate still fails after {record.attempts} attempts:\n"
        f"{problems}",
    )


def _check_files(context: RunContext, child: ChildContract) -> None:
    """Raise RunBlockedError if anything but the code of the child was changed."""
    slug = child.plan.slug
    files = child_files(slug)
    own = child.test_files | _code(child) | {files.promoted, files.lock}
    own |= approved_drafts(context)
    changed = uncommitted_files(context.workspace.path)
    if other := sorted(set(changed) - own):
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"these files do not belong to {slug}: {', '.join(other[:20])}",
        )
    # The evidence was judged when the lock was made.
    if problem := lock_problem(context, slug, checked=True):
        raise RunBlockedError(BlockReason.SCOPE_VIOLATION, f"{slug}: {problem}")


def _code(child: ChildContract) -> frozenset[str]:
    manifest = child.comparison.promoted_path
    return allowed_changes(WriteStep.IMPLEMENTATION, manifest, child.contract).paths


def _shown(command: str, output: str) -> str:
    return f"$ {command}\n{output.strip()[-_SHOWN:]}"


def _file(slug: str) -> str:
    return f"implementation/{slug}.json"


def _save(owner: RunOwner, record: ImplementationRecord) -> None:
    # Escaped, because an answer can hold a file name that is no Unicode.
    owner.save_file(_file(record.slug), json.dumps(asdict(record), indent=2).encode())
