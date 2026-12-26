"""Lock a changed child again without losing valid evidence.

Implements "Revising a lock safely" of ``docs/plans/orchestrated-maid-runs.md``. A lock
stays changed only if the new one holds the evidence of a failing test.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from maid_runner.orchestration.child_contract import load_child
from maid_runner.orchestration.child_lock import (
    ChildFiles,
    check_red,
    child_files,
    lock_problem,
)
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.dropped_files import require_regular
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.git_commands import run_git
from maid_runner.orchestration.run_model import BlockReason
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    run_command,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunStoreError,
    StepEventKind,
)
from maid_runner.orchestration.session_changes import WriteStep, allowed_changes
from maid_runner.orchestration.workspace import (
    replace_file,
)
from maid_runner.orchestration.workspace import uncommitted_files

_SHOWN = 6000
_STEP = "lock_revision"
# Neither what the tests must prove nor how depends on these parts of a manifest.
_CONTEXT = ("goal", "description", "temptations", "outcome")


class RevisionForm(str, Enum):
    """How the evidence of the new lock comes about."""

    PRESERVE = "preserve"
    STASH = "stash"
    PLAIN = "plain"


@dataclass(frozen=True)
class LockRevision:
    """A revision that was made. ``tolerated`` are changed drafts of later children."""

    form: RevisionForm
    tolerated: tuple[str, ...] = ()


@dataclass(frozen=True)
class LockedChild:
    """What the driver locked last: the lock, and the files that belong to it.

    ``contract`` is the content of ``manifest``. ``tests`` is the text of every declared
    test and test helper by its path.
    """

    lock: str
    manifest: str
    contract: dict[str, Any]
    tests: dict[str, str]


def remember_lock(context: RunContext, slug: str) -> None:
    """Keep the lock of a promoted child, so that a revision knows what it replaces.

    Only for a lock without a ``lock_problem``. The manifest must still match it.
    """
    files, top = child_files(slug), context.workspace.path
    contract = read_contract(top / files.promoted)
    declared = allowed_changes(WriteStep.TEST_GAP, files.promoted, contract).paths
    kept = LockedChild(
        lock=_text(top / files.lock),
        manifest=_text(top / files.promoted),
        contract=contract,
        tests={
            path: _text(top / path)
            for path in sorted(declared - {files.promoted})
            if (top / path).is_file()
        },
    )
    context.owner.save_file(_file(slug), json.dumps(asdict(kept)).encode())


def locked_child(context: RunContext, slug: str) -> LockedChild:
    """Return what the driver locked last for a child.

    Raises RunBlockedError with recovery_ambiguous if it never locked it.
    """
    owner, name = context.owner, _file(slug)
    try:
        return LockedChild(**json.loads(owner.store.read_file(owner.run_id, name)))
    except RunFileMissingError as error:
        problem = f"this run does not know the lock of {slug}"
        raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, problem) from error
    except (TypeError, ValueError) as error:
        problem = f"run '{owner.run_id}': corrupt {name}: {error}"
        raise RunStoreError(problem) from error


def remember_format(context: RunContext, slug: str) -> None:
    """Know a lock that was only written in another format as the last one.

    The tests and the manifest that belong to it stay as they were locked. A lock that
    says something else stays unknown.
    """
    owner, kept = context.owner, locked_child(context, slug)
    path = context.workspace.path / child_files(slug).lock
    try:
        now = _text(path)
        same = json.loads(now) == json.loads(kept.lock)
    except (OSError, ValueError):
        return
    if same and now != kept.lock:
        known = asdict(replace(kept, lock=now))
        owner.save_file(_file(slug), json.dumps(known).encode())


def restore_locked(context: RunContext, slug: str) -> None:
    """Write the manifest and the tests back as they were locked last.

    New test files that this lock does not know are deleted, if the approved contract
    let the test author write them. The lock and the code stay as they are.

    Raises RunBlockedError with recovery_ambiguous before it changes anything, if the
    lock is another one or if a link or a folder is in the place of a file.
    """
    top, files = context.workspace.path, child_files(slug)
    kept, child = locked_child(context, slug), load_child(context, slug)
    _require_last_lock(context, files, kept)
    texts = {files.promoted: kept.manifest, **kept.tests}
    # The draft of a committed child is in no commit any more, but it is no test.
    known = child.comparison.base_paths | kept.tests.keys() | {files.draft}
    new = child.test_files - known
    require_regular(top, texts.keys() | new)
    for path, text in texts.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        replace_file(top / path, text.encode(errors="surrogateescape"))
    for path in new:
        (top / path).unlink(missing_ok=True)


def _require_last_lock(
    context: RunContext, files: ChildFiles, kept: LockedChild
) -> None:
    lock = context.workspace.path / files.lock
    if not lock.is_file() or _text(lock) != kept.lock:
        problem = f"{files.lock} is not the lock that the driver made last"
        raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, problem)


def revise_lock(
    context: RunContext, slug: str, reason: str, run_drafts: Iterable[str] = ()
) -> LockRevision | None:
    """Lock the changed manifest and tests of a promoted child again.

    The caller has compared them with the approved contract. ``run_drafts`` are the
    other drafts and the epic of this run. Returns None if the lock still matches.

    Without valid evidence it raises RunBlockedError with evidence_unavailable, and the
    lock and the manifest are as before the call. If the implementation was put aside
    and is not back as it was, it raises recovery_ambiguous and touches nothing more.
    """
    if not reason.strip():
        raise ValueError("a revision needs a reason")
    files, top = child_files(slug), context.workspace.path
    locked = _locked_contract(context, files, slug)
    status = _status(context, files)
    if status is None:
        # MAID ignores comments and formatting, but a restored test should have them.
        remember_lock(context, slug)
        return None
    before = {name: (top / name).read_bytes() for name in (files.lock, files.promoted)}
    try:
        revision = _choose(context, files, locked, status, set(run_drafts))
        if revision.form is RevisionForm.PLAIN:
            # The plain form would also save the evidence of tests that pass.
            if problems := check_red(context, slug).problems:
                raise _no_evidence(slug, "\n".join(problems))
        data = {
            "child": slug,
            "reason": reason,
            "form": revision.form.value,
            "tolerated": list(revision.tolerated),
        }
        texts = [before[name].decode(errors="surrogateescape") for name in before]
        left = {
            **dict(zip(("lock", "manifest"), texts)),
            "code": _code(context, files),
            "stashes": _stashes(context),
            "events": len(context.owner.store.events(context.owner.run_id)),
            "data": data,
        }
        context.owner.save_file(_open_file(slug), json.dumps(left).encode())
        _revise(context, files, reason, revision)
        # With the code put aside, nobody else has seen the output of the tests.
        checked = revision.form is not RevisionForm.STASH
        if problem := lock_problem(context, slug, checked):
            raise _no_evidence(slug, problem)
    except BaseException as error:
        ambiguous = (
            isinstance(error, RunBlockedError)
            and error.reason is BlockReason.RECOVERY_AMBIGUOUS
        )
        # A command that may still run could write again. Its step stays open.
        pending = context.owner.store.pending_intent(context.owner.run_id)
        if not ambiguous and pending is None:
            for name, content in before.items():
                replace_file(top / name, content)
            # Nothing is open any more, so that nobody settles it later.
            context.owner.save_file(_open_file(slug), b"null")
        if isinstance(error, ContractError):
            raise _no_evidence(slug, str(error)) from error
        raise
    remember_lock(context, slug)
    _record_revision(context, left)
    context.owner.save_file(_open_file(slug), b"null")
    return revision


def settle_revision(context: RunContext, slug: str) -> None:
    """Finish or undo a revision that a dead driver left open.

    The new lock counts only if the driver had already remembered it. Otherwise the lock
    and the manifest are as before, and ``revise_lock`` can start again. Raises
    RunBlockedError with recovery_ambiguous while the implementation is not back.
    """
    owner, top, files = context.owner, context.workspace.path, child_files(slug)
    try:
        left = json.loads(owner.store.read_file(owner.run_id, _open_file(slug)))
    except RunFileMissingError:
        return
    if left is None:
        return
    if left["data"]["form"] == RevisionForm.STASH.value:
        _require_back(context, left["code"], _code(context, files), left["stashes"])
    lock = top / files.lock
    if (
        lock.is_file()
        and _text(lock) == locked_child(context, slug).lock != left["lock"]
    ):
        _record_revision(context, left)
    else:
        for name, text in (
            (files.lock, left["lock"]),
            (files.promoted, left["manifest"]),
        ):
            replace_file(top / name, text.encode(errors="surrogateescape"))
    owner.save_file(_open_file(slug), b"null")


def _record_revision(context: RunContext, left: Mapping[str, Any]) -> None:
    """Add the revision to the history, unless it is there already."""
    owner, data = context.owner, left["data"]
    since = owner.store.events(owner.run_id)[left["events"] :]
    # A step that was interrupted has a result, but not this one.
    if not any(
        event.step == _STEP
        and event.data.get("child")
        and event.kind is StepEventKind.RESULT
        for event in since
    ):
        owner.record_intent(_STEP, data)
        owner.record_result(_STEP, data)


def _open_file(slug: str) -> str:
    return f"open_revisions/{slug}.json"


def _locked_contract(context: RunContext, files: ChildFiles, slug: str) -> Any:
    """Return the contract of the last lock that the driver made."""
    kept = locked_child(context, slug)
    if os.path.lexists(context.workspace.path / files.draft):
        # Then it is unclear which manifest counts.
        problem = f"{files.draft} is there although the child is promoted"
        raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, problem)
    _require_last_lock(context, files, kept)
    if not (context.workspace.path / files.promoted).is_file():
        problem = f"{files.promoted} is missing"
        raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, problem)
    return kept.contract


def _choose(
    context: RunContext,
    files: ChildFiles,
    locked: Mapping[str, Any],
    status: Mapping[str, Any],
    drafts: set[str],
) -> LockRevision:
    contract = read_contract(context.workspace.path / files.promoted)
    tests = status["test_files"]
    # MAID itself only compares the commands before it keeps the evidence.
    same_tests = all(item["match"] for item in tests.values())
    if same_tests and _proven(locked) == _proven(contract):
        return LockRevision(RevisionForm.PRESERVE)
    changed = uncommitted_files(context.workspace.path)
    code = allowed_changes(WriteStep.IMPLEMENTATION, files.promoted, contract).paths
    if not code.intersection(changed):
        return LockRevision(RevisionForm.PLAIN)
    own = {files.draft, files.promoted, files.lock, *tests}
    own |= allowed_changes(WriteStep.TEST_GAP, files.promoted, contract).paths | code
    others = sorted(set(changed) - own)
    if foreign := [path for path in others if path not in drafts]:
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"these changes belong to no child of this run: {', '.join(foreign[:20])}",
        )
    return LockRevision(RevisionForm.STASH, tuple(others))


def _revise(
    context: RunContext, files: ChildFiles, reason: str, revision: LockRevision
) -> None:
    options = {
        RevisionForm.PRESERVE: ["--preserve-red-evidence"],
        RevisionForm.STASH: ["--stash-implementation"],
        RevisionForm.PLAIN: [],
    }[revision.form]
    if revision.tolerated:
        options.append("--allow-sibling-dirty")
    command = maid_command(
        context.driver, "plan", "revise", files.promoted, f"--reason={reason}", *options
    )
    stash = revision.form is RevisionForm.STASH
    before, stashes = _code(context, files), _stashes(context)
    # Ending the command while the code is put aside would leave it there.
    running = replace(context, should_stop=None) if stash else context
    try:
        record, text = run_command(running, f"revise {files.lock}", command)
    finally:
        if stash:
            _require_back(context, before, _code(context, files), stashes)
    if record.exit_code != 0:
        raise _no_evidence(files.promoted, f"maid plan revise failed:\n{text.strip()}")


def _require_back(
    context: RunContext,
    before: Mapping[str, str],
    after: Mapping[str, str],
    stashes: list[str],
) -> None:
    """Raise RunBlockedError unless the implementation is back, and only there."""
    # All worktrees share the stash, and others may use it at the same time.
    mine = f" On {context.workspace.branch}: maid plan revise "
    left = [item for item in _stashes(context) if item not in stashes and mine in item]
    different = sorted(
        path
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path)
    )
    if different or left:
        raise RunBlockedError(
            BlockReason.RECOVERY_AMBIGUOUS,
            "maid plan revise put the implementation aside, and "
            + (
                f"these files are not as they were: {', '.join(different[:20])}. "
                if different
                else "it is back, but also still in the stash. "
            )
            + f"The worktree is {context.workspace.path}. The driver does not touch the "
            f"stash. New entries: {', '.join(left) or 'none'}",
        )


def _status(context: RunContext, files: ChildFiles) -> dict[str, Any] | None:
    """Return the status of the lock, or None if nothing changed since it was made."""
    command = maid_command(context.driver, "plan", "status", files.promoted, "--json")
    record, text = run_command(context, f"plan status of {files.promoted}", command)
    try:
        status = json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        status = None
    if not isinstance(status, dict) or "test_files" not in status:
        raise RunBlockedError(
            BlockReason.ENVIRONMENT, f"maid plan status failed:\n{text.strip()}"
        )
    return status if record.exit_code else None


def _proven(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Return the parts of a contract that its evidence depends on."""
    parts = {key: value for key, value in contract.items() if key not in _CONTEXT}
    if isinstance(files := parts.get("files"), dict):
        parts["files"] = {key: value for key, value in files.items() if key != "read"}
    return parts


def _code(context: RunContext, files: ChildFiles) -> dict[str, str]:
    """Return the fingerprints of every change except the manifest and the lock."""
    own = (files.promoted, files.lock)
    changed = uncommitted_files(context.workspace.path)
    return {path: value for path, value in changed.items() if path not in own}


def _stashes(context: RunContext) -> list[str]:
    output = run_git(context.workspace.path, "stash", "list", "--format=%H %gs")
    return output.decode(errors="replace").splitlines()


def _text(path: Path) -> str:
    # A file that is no Unicode comes back as it was.
    return path.read_bytes().decode(errors="surrogateescape")


def _no_evidence(name: str, problem: str) -> RunBlockedError:
    return RunBlockedError(
        BlockReason.EVIDENCE_UNAVAILABLE, f"{name}: {problem[-_SHOWN:]}"
    )


def _file(slug: str) -> str:
    return f"locks/{slug}.json"
