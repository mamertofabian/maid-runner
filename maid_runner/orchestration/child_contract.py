"""What the person approved for one child, and how the worktree differs from it.

Implements the comparison of "Tests are written after approval" in
``docs/plans/orchestrated-maid-runs.md`` for every step that works on a child.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from os.path import commonprefix
from typing import Any

from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
    load_approvals,
)
from maid_runner.orchestration.child_lock import child_files
from maid_runner.orchestration.contract_comparison import (
    ChildContext,
    ContractError,
    compare_contracts,
    new_test_files,
    read_contract,
    unapproved_test_edits,
)
from maid_runner.orchestration.git_commands import git_paths, run_git
from maid_runner.orchestration.run_model import BlockReason, PlannedChild
from maid_runner.orchestration.run_session import RunBlockedError, RunContext
from maid_runner.orchestration.session_changes import WriteStep, allowed_changes
from maid_runner.orchestration.workspace import uncommitted_files

_LONG = 2000  # Shorter values are shown as they are.
_AROUND = 100


@dataclass(frozen=True)
class ChildContract:
    """The approved contract of a child, with its criteria by ID.

    ``test_files`` are the draft and the tests that may change before the lock.
    """

    plan: PlannedChild
    contract: dict[str, Any]
    criteria: dict[str, str]
    comparison: ChildContext
    test_files: frozenset[str]


def load_child(context: RunContext, slug: str) -> ChildContract:
    """Return what the current approval says about a child.

    Raises RunBlockedError with approval_invalid if there is none, and ValueError if it
    has no such child.
    """
    return approved_child(context, _approval(context), slug)


def earlier_children(context: RunContext, slug: str) -> tuple[ChildContract, ...]:
    """Return what every approval of this run said about a child, the oldest first."""
    _approval(context)
    approvals = load_approvals(context.owner.store, context.owner.run_id)
    return tuple(
        approved_child(context, approval, slug)
        for approval in approvals
        if slug in {item.slug for item in approval.contracts}
    )


def approved_child(context: RunContext, approval: Approval, slug: str) -> ChildContract:
    """Return what one approval, also an earlier one, says about a child."""
    contracts = {item.slug: item.contract for item in approval.contracts}
    if slug not in contracts:
        raise ValueError(f"{slug!r} is no child of this run")
    contract = contracts.pop(slug)
    tracked = run_git(
        context.workspace.path, "ls-tree", "-r", "--name-only", "-z", "HEAD"
    )
    files = child_files(slug)
    comparison = ChildContext(
        draft_path=files.draft,
        promoted_path=files.promoted,
        promoted_created=None,
        base_paths=frozenset(git_paths(tracked)),
        other_child_paths=frozenset(
            path for other in contracts.values() for path in _paths(other)
        ),
        own_paths=_added(context, slug),
    )
    declared = allowed_changes(WriteStep.TESTS, files.draft, contract).paths
    return ChildContract(
        plan=next(item for item in approval.plan.children if item.slug == slug),
        contract=contract,
        criteria={
            item.id: item.text for item in approval.plan.criteria if item.child == slug
        },
        comparison=comparison,
        test_files=declared | new_test_files(contract, comparison),
    )


def _added(context: RunContext, slug: str) -> frozenset[str]:
    """Return the files that the commits of a child added."""
    # Not above, because that module needs this one.
    from maid_runner.orchestration.child_commit import child_commits

    words = "diff-tree --no-commit-id --name-only --no-renames --diff-filter=A -r -z"
    return frozenset(
        path
        for commit in child_commits(context.owner.store, context.owner.run_id, slug)
        for path in git_paths(run_git(context.workspace.path, *words.split(), commit))
    )


def changed_child(
    context: RunContext, slug: str, contract: Mapping[str, Any]
) -> ChildContract:
    """Return a child as a contract describes it that nobody has approved yet."""
    approval = _approval(context)
    contracts = tuple(
        replace(item, contract=dict(contract)) if item.slug == slug else item
        for item in approval.contracts
    )
    return approved_child(context, replace(approval, contracts=contracts), slug)


def contract_differences(
    child: ChildContract,
    current: Mapping[str, Any],
    created: str | None = None,
    permitted: bool = False,
) -> tuple[str, ...]:
    """Return what a contract says otherwise than the approved one, in plain words.

    These are the differences that need a new approval, or with ``permitted`` the other
    ones. ``created`` is what the promotion wrote.
    """
    comparison = replace(child.comparison, promoted_created=created)
    return tuple(
        f"{change.location} was changed from {_differing(change.before, change.after)}"
        for change in compare_contracts(child.contract, current, comparison)
        if change.permitted is permitted
    )


def manifest_changes(
    context: RunContext,
    child: ChildContract,
    path: str,
    created: str | None = None,
    permitted: bool = False,
) -> tuple[str, ...]:
    """Return ``contract_differences`` for the draft or the promoted manifest at ``path``.

    ContractError if it cannot be read.
    """
    current = read_contract(context.workspace.path / path)
    return contract_differences(child, current, created, permitted)


def contract_changes(
    context: RunContext,
    child: ChildContract,
    path: str,
    created: str | None = None,
    dropped: Collection[str] = (),
) -> tuple[str, ...]:
    """Return every change since the approval that needs a new one, in plain words.

    Like ``manifest_changes``, but changed tests count too, except ``dropped`` ones that
    are put back when the change is settled.
    """
    comparison = replace(child.comparison, promoted_created=created)
    changes = manifest_changes(context, child, path, created)
    changed = uncommitted_files(context.workspace.path).keys() - {*dropped}
    tests = [
        f"{name} was changed without an approved declaration"
        for name in unapproved_test_edits(child.contract, changed, comparison)
    ]
    return (*changes, *tests)


def approved_drafts(context: RunContext) -> frozenset[str]:
    """Return the changed drafts of the run, with its epic, that the approval covers.

    A changed contract can change them too, and they are not committed at once. What the
    approval permits in a draft, such as another read entry, is covered too.
    """
    approval, top = _approval(context), context.workspace.path
    changed, found = uncommitted_files(top), set()
    for item in (*approval.contracts, *((approval.epic,) if approval.epic else ())):
        path, place = item.draft_path, top / item.draft_path
        if path not in changed or place.is_symlink():
            continue
        with suppress(ContractError):
            if item is approval.epic:
                covered = read_contract(place) == item.contract
            else:
                child = approved_child(context, approval, item.slug)
                covered = not manifest_changes(context, child, path)
            if covered:
                found.add(path)
    return frozenset(found)


def files_digest(context: RunContext) -> str:
    """Identify all changed files with their content.

    A check or a review counts only as long as this stays the same.
    """
    changed = dict(uncommitted_files(context.workspace.path))
    return hashlib.sha256(json.dumps(changed, sort_keys=True).encode()).hexdigest()


def _approval(context: RunContext) -> Approval:
    owner = context.owner
    try:
        approval = current_approval(owner.store, owner.run_id)
    except ApprovalInvalidError as error:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, str(error)) from error
    if approval is None:
        raise RunBlockedError(BlockReason.APPROVAL_INVALID, "the plan is not approved")
    return approval


def _paths(contract: Mapping[str, Any]) -> list[str]:
    files = contract.get("files")
    sections = files.values() if isinstance(files, dict) else ()
    entries = [
        item for section in sections if isinstance(section, list) for item in section
    ]
    return [
        path
        for item in entries
        if isinstance(path := item.get("path") if isinstance(item, dict) else item, str)
    ]


def _differing(before: Any, after: Any) -> str:
    """Return "one to other" for two values.

    Of long ones it is everything from the first difference to the last, because the
    person approves what is said here.
    """
    old, new = (
        "nothing" if value is None else json.dumps(value, ensure_ascii=False)
        for value in (before, after)
    )
    if max(len(old), len(new)) <= _LONG:
        return f"{old} to {new}"
    start = max(0, len(commonprefix([old, new])) - _AROUND)
    end = len(commonprefix([old[start:][::-1], new[start:][::-1]])) - _AROUND
    first, last = ("…" if start else ""), ("…" if end > 0 else "")
    return " to ".join(
        f"{first}{text[start : len(text) - max(0, end)]}{last}" for text in (old, new)
    )
