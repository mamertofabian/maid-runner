"""The commit of one finished child, and what the person decides before it.

Implements step 12 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. Exactly the files that passed the final verify
are committed. Hooks of the project run as usual.
"""

from __future__ import annotations

import difflib
import json
import textwrap
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from maid_runner.core.command_supervision import SupervisionUnavailableError
from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    ApprovalReason,
    current_approval,
    record_approval,
    unacknowledged_paths,
)
from maid_runner.orchestration.child_contract import (
    ChildContract,
    files_digest,
    load_child,
)
from maid_runner.orchestration.child_lock import child_files
from maid_runner.orchestration.child_outcome import (
    record_outcome,
    send_back,
    take_back_outcome,
    verify_format,
)
from maid_runner.orchestration.git_commands import GitError, git_paths, run_git
from maid_runner.orchestration.implementation import (
    return_findings,
    tell_implementer,
)
from maid_runner.orchestration.lock_revision import (
    locked_child,
    remember_format,
    restore_locked,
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
    RunStoppedError,
    stop_if_asked,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStore,
    RunStoreError,
    StepEventKind,
)
from maid_runner.orchestration.workspace import (
    replace_file,
)
from maid_runner.orchestration.workspace import (
    CommitRefusedError,
    WorkspaceError,
    commit_paths,
    fingerprint,
    head_commit,
    uncommitted_files,
)

CHILD_COMMIT = "child_commit"
_DECISION = "decision"
_WAITING = "waiting_commit.json"
_TITLE = 72
_SHOWN = 6000
_KINDS = {"feature": "feat", "fix": "fix", "refactor": "refactor"}


@dataclass(frozen=True)
class CommitRecord:
    """What the person must decide, or decided, before the commit of one child.

    ``critical`` are sensitive paths that the approval does not cover. ``asked``
    identifies the files that the person was asked about, ``paths`` names them, ``new``
    names the ones that git does not know yet, and ``accepted`` identifies the ones that
    may be committed. ``hidden`` is the plan lock if git ignores it, because it is in no
    commit then.
    """

    slug: str
    critical: tuple[str, ...] = ()
    asked: str = ""
    paths: tuple[str, ...] = ()
    new: tuple[str, ...] = ()
    accepted: str = ""
    hidden: str = ""


def load_commit(store: RunStore, run_id: str, slug: str) -> CommitRecord:
    """Return what was decided about the commit of a child, also before that.

    Raises RunStoreError if the record cannot be read.
    """
    try:
        return _read(store, run_id, _file(slug))
    except RunFileMissingError:
        return CommitRecord(slug)


def waiting_commit(store: RunStore, run_id: str) -> CommitRecord:
    """Return the child whose commit or sensitive files wait for the person.

    Raises ValueError if the run does not wait for this.
    """
    if store.load(run_id).position.stop not in (
        StopReason.CHILD_COMMIT,
        StopReason.CRITICAL_CHANGE,
    ):
        raise ValueError("no commit of a child waits for a decision")
    return _read(store, run_id, _WAITING)


def child_commits(store: RunStore, run_id: str, slug: str) -> tuple[str, ...]:
    """Return the commits of a child, the oldest first."""
    return tuple(
        event.data["commit"]
        for event in store.events(run_id)
        if event.step == CHILD_COMMIT
        and event.kind is StepEventKind.RESULT
        and event.data.get("child") == slug
        and event.data.get("commit")
    )


def finish_child(context: RunContext, slug: str) -> RunPosition:
    """Verify a reviewed child with its Outcome, commit it, and return the position.

    It stays ``running``. Then either ``child_commits`` has one more, or the verify or a
    hook found something, and ``implement_child`` or ``change_locked_tests`` goes on. It
    is ``awaiting_person`` for a sensitive file that the approval does not cover, and
    for the commit if the approval does not permit commits. Raises RunBlockedError and
    RunStoppedError, and can be called again after them.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.RUNNING:
        raise ValueError(f"a run in state '{position.state.value}' has no work")
    settle_child_commit(context)
    if child_commits(owner.store, owner.run_id, slug) and not uncommitted_files(
        context.workspace.path
    ):
        return position
    if not record_outcome(context, slug):
        return position
    child = load_child(context, slug)
    record = replace(load_commit(owner.store, owner.run_id, slug), critical=())
    approval = _approval(context)
    files, changed = files_digest(context), uncommitted_files(context.workspace.path)
    if critical := unacknowledged_paths(approval, changed, child.test_files):
        record = replace(record, critical=critical)
        return _ask(context, record, changed, StopReason.CRITICAL_CHANGE)
    if not approval.commits_granted and record.accepted != files:
        return _ask(context, record, changed, StopReason.CHILD_COMMIT)
    _commit(context, child, record)
    return position


def settle_child_commit(context: RunContext) -> None:
    """Close the commit of a child that a dead driver left open.

    Raises RunBlockedError with recovery_ambiguous if it is neither made nor untouched.
    """
    owner, workspace = context.owner, context.workspace
    pending = owner.store.pending_intent(owner.run_id)
    if pending is None or pending.step != CHILD_COMMIT:
        return
    slug, before = pending.data["child"], pending.data["before"]
    files = pending.data["files"]
    head = head_commit(workspace)
    staged = run_git(workspace.path, "diff", "--cached", "--name-only", "-z")
    commit = None
    if staged or head != before:
        parents = run_git(workspace.path, "rev-list", "--parents", "-1", head).split()
        made = git_paths(
            run_git(
                workspace.path,
                *("diff", "--name-only", "--no-renames", "-z", before, head),
            )
        )
        if (
            parents[1:] != [before.encode()]
            or set(made) != files.keys()
            or uncommitted_files(workspace.path)
            # A hook can change what it commits, and nobody has compared it.
            or any(fingerprint(workspace.path / i) != files[i] for i in files)
        ):
            raise RunBlockedError(
                BlockReason.RECOVERY_AMBIGUOUS,
                f"the commit of {slug} was interrupted, and {workspace.path} is neither "
                "as before nor committed with the files as they were verified. This "
                "takes it back and leaves every file as it is: "
                f"git -C {workspace.path} reset {before}",
            )
        commit = head
    owner.record_result(CHILD_COMMIT, {"child": slug, "commit": commit})


def permit_commit(owner: RunOwner, by: str = "", terminal: str = "") -> None:
    """Record that the person accepts what the run waits for.

    That is the commit of exactly the files that they were asked about, or sensitive
    files, which are then part of the approval. ``by`` and ``terminal`` say who accepted
    and where. Raises ValueError if the run waits for neither.
    """
    record = waiting_commit(owner.store, owner.run_id)
    data = _decision(owner, record, None)
    owner.record_intent(_DECISION, data)
    if record.critical:
        owner.record_result(_DECISION, data)
        # An approval is a step of its own.
        _acknowledge(owner, record.critical, by, terminal)
    else:
        _save(owner, replace(record, accepted=record.asked))
        owner.record_result(_DECISION, data)


def refuse_commit(context: RunContext, feedback: str) -> None:
    """Record why the person does not accept what the run waits for.

    The implementer reads it, or for sensitive files the planner, because the contract
    must change then. The Outcome is taken back. Raises ValueError if the run waits for
    neither, or if the feedback is empty.
    """
    owner = context.owner
    record = waiting_commit(owner.store, owner.run_id)
    if not feedback.strip():
        raise ValueError("the feedback is empty")
    if record.critical:
        # A killed driver can have accepted them just before.
        _acknowledge(owner, record.critical, accepted=False)
    data = _decision(owner, record, feedback)
    owner.record_intent(_DECISION, data)
    take_back_outcome(context, record.slug)
    if record.critical:
        gap = (
            "The person does not want these sensitive files to be changed like this: "
            f"{', '.join(record.critical)}. They say:\n{feedback}"
        )
        return_findings(owner, record.slug, "", "", gap)
    else:
        tell_implementer(owner, record.slug, feedback)
    owner.record_result(_DECISION, data)


def commit_step(
    context: RunContext,
    step: str,
    data: Mapping[str, Any],
    paths: Iterable[str],
    message: str,
) -> str:
    """Commit exactly ``paths`` as a recorded step, and return the commit.

    Raises CommitRefusedError if nothing was committed, RunStoppedError, and
    RunBlockedError with recovery_ambiguous. Only then the step stays open.
    """
    owner, workspace = context.owner, context.workspace
    stop_if_asked(context)
    owner.record_intent(step, dict(data))
    try:
        commit = commit_paths(
            workspace,
            paths,
            message,
            timeout=context.driver.command_minutes * 60,
            should_stop=context.should_stop,
        )
    except (CommitRefusedError, SupervisionUnavailableError) as error:
        owner.record_result(step, {**data, "commit": None, "error": str(error)})
        if context.should_stop is not None and context.should_stop():
            raise RunStoppedError("stopped during a commit") from error
        if isinstance(error, CommitRefusedError):
            raise
        raise CommitRefusedError(str(error)) from error
    except (GitError, WorkspaceError) as error:
        # The step stays open, because nobody knows what is left.
        raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, str(error)) from error
    owner.record_result(step, {**data, "commit": commit})
    return commit


def _commit(context: RunContext, child: ChildContract, record: CommitRecord) -> None:
    owner, slug, workspace = context.owner, child.plan.slug, context.workspace
    lock = child_files(slug).lock
    for last in (False, True):
        # A formatted lock was verified by now. Later steps must know it as the last one.
        remember_format(context, slug)
        before = uncommitted_files(workspace.path)
        known = before.keys() | child.comparison.base_paths
        _save(owner, replace(record, hidden="" if lock in known else lock))
        data = {
            "child": slug,
            "before": head_commit(workspace),
            "files": before,
        }
        try:
            commit_step(context, CHILD_COMMIT, data, before, _message(context, child))
            return
        except CommitRefusedError as error:
            if not error.by_hook:
                raise RunBlockedError(BlockReason.COMMIT_FAILED, str(error)) from error
            now = uncommitted_files(workspace.path)
            changed = {path for path, _ in before.items() ^ now.items()}
            own = {child.comparison.promoted_path, lock}
            # A formatter for YAML or JSON does not change what these files say.
            if last or not changed or changed - own or not verify_format(context, slug):
                _hook_refused(context, child, changed, str(error))
                return


def _hook_refused(
    context: RunContext, child: ChildContract, changed: set[str], detail: str
) -> None:
    """Give a child back that a hook did not accept or changed."""
    slug, top = child.plan.slug, context.workspace.path
    kept, lock = locked_child(context, slug), child_files(slug).lock
    if lock in changed and _same_json(kept.lock, top / lock):
        replace_file(top / lock, kept.lock.encode(errors="surrogateescape"))
    tests = sorted(changed & kept.tests.keys())
    if not tests:
        told = f"A commit hook of the project refuses the change:\n{detail[-_SHOWN:]}"
        code = changed - {child.comparison.promoted_path, lock}
        # Without new code, only the implementer can help. Else the gates judge it.
        send_back(context, slug, "" if code else told)
        return
    wanted = "\n".join(_difference(kept.tests[path], top / path) for path in tests)
    claim = (
        "A commit hook of the project changes the tests, so they cannot be committed as "
        f"they are. Write them as the hook wants them:\n{wanted[:_SHOWN]}"
    )
    # Back first, because the author must find the tests as they are locked.
    restore_locked(context, slug)
    send_back(context, slug, "", claim)


def _same_json(text: str, path: Path) -> bool:
    try:
        return json.loads(text) == json.loads(path.read_bytes())
    except (OSError, ValueError):
        return False


def _difference(text: str, path: Path) -> str:
    now = path.read_bytes().decode(errors="replace") if path.is_file() else ""
    lines = difflib.unified_diff(
        text.splitlines(), now.splitlines(), str(path.name), "hook", lineterm=""
    )
    return "\n".join(lines)


def _message(context: RunContext, child: ChildContract) -> str:
    goal = " ".join(str(child.contract.get("goal", child.plan.slug)).split())
    kind = _KINDS.get(str(child.contract.get("type")), "chore")
    title = textwrap.shorten(goal, _TITLE - len(kind) - 2, placeholder=" …")
    body = f"{goal}\n\n" if title != goal else ""
    slug, run_id = child.plan.slug, context.owner.run_id
    return f"{kind}: {title}\n\n{body}Manifest: {slug}\nMAID run: {run_id}\n"


def _approval(context: RunContext) -> Approval:
    owner = context.owner
    try:
        approval = current_approval(owner.store, owner.run_id)
    except ApprovalInvalidError as error:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, str(error)) from error
    if approval is None:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, "the plan is not approved")
    return approval


def _acknowledge(
    owner: RunOwner,
    paths: tuple[str, ...],
    by: str = "",
    terminal: str = "",
    accepted: bool = True,
) -> None:
    """Make sensitive files a part of the approval, or let them be none."""
    approval = current_approval(owner.store, owner.run_id)
    if approval is None:
        raise ApprovalInvalidError("there is no current approval")
    known = {*approval.acknowledged_paths}
    wanted = known | {*paths} if accepted else known - {*paths}
    if wanted == known:
        return
    amended = replace(
        approval,
        reason=ApprovalReason.CRITICAL_PATHS,
        acknowledged_paths=tuple(sorted(wanted)),
        approved_by=by or approval.approved_by,
        terminal=terminal or approval.terminal,
        approved_at=datetime.now(timezone.utc).isoformat(),
    )
    record_approval(owner, amended)


def _decision(
    owner: RunOwner, record: CommitRecord, feedback: str | None
) -> dict[str, Any]:
    stop = owner.store.load(owner.run_id).position.stop
    return {
        "stop": stop.value if stop else None,
        "child": record.slug,
        "critical": list(record.critical),
        "paths": list(record.paths),
        "accepted": feedback is None,
        "feedback": feedback,
    }


def _ask(
    context: RunContext,
    record: CommitRecord,
    changed: Iterable[str],
    stop: StopReason,
) -> RunPosition:
    owner, top = context.owner, context.workspace.path
    new = git_paths(run_git(top, "ls-files", "--others", "--exclude-standard", "-z"))
    record = replace(
        record, asked=files_digest(context), paths=tuple(changed), new=tuple(new)
    )
    _save(owner, record)
    _save(owner, record, _WAITING)
    position = owner.store.load(owner.run_id).position
    position = advance(position, RunEvent.PERSON_NEEDED, RunFacts(), stop=stop)
    owner.save_position(position)
    return position


def _file(slug: str) -> str:
    return f"commit/{slug}.json"


def _save(owner: RunOwner, record: CommitRecord, name: str = "") -> None:
    # Escaped, because a path can be no Unicode.
    content = json.dumps(asdict(record), indent=2).encode()
    owner.save_file(name or _file(record.slug), content)


def _read(store: RunStore, run_id: str, name: str) -> CommitRecord:
    content = store.read_file(run_id, name)
    try:
        data = json.loads(content)
        texts = {key: tuple(data[key]) for key in ("critical", "paths", "new")}
        return CommitRecord(**{**data, **texts})
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {name}: {error}") from error
