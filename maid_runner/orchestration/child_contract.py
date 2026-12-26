"""What the person approved for one child, and how the worktree differs from it.

Implements the comparison of "Tests are written after approval" in
``docs/plans/orchestrated-maid-runs.md`` for every step that works on a child.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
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
    approval = _approval(context)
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


def contract_changes(
    context: RunContext, child: ChildContract, path: str, created: str | None = None
) -> tuple[str, ...]:
    """Return every change since the approval that needs a new one, in plain words.

    ``path`` is the draft or the promoted manifest, and ``created`` what the promotion
    wrote. Changed tests count too. ContractError if the manifest cannot be read.
    """
    comparison = replace(child.comparison, promoted_created=created)
    current = read_contract(context.workspace.path / path)
    changes = [
        f"{change.location} was changed from {_short(change.before)} to "
        f"{_short(change.after)}"
        for change in compare_contracts(child.contract, current, comparison)
        if not change.permitted
    ]
    changed = uncommitted_files(context.workspace.path)
    tests = [
        f"{name} was changed without an approved declaration"
        for name in unapproved_test_edits(child.contract, changed, comparison)
    ]
    return (*changes, *tests)


def approved_drafts(context: RunContext) -> frozenset[str]:
    """Return the changed drafts of the run, with its epic, that are as approved.

    A changed contract can change them too, and they are not committed at once.
    """
    approval, top = _approval(context), context.workspace.path
    epic = (approval.epic,) if approval.epic else ()
    contracts = {
        item.draft_path: item.contract for item in (*approval.contracts, *epic)
    }
    found = set()
    for path in contracts.keys() & uncommitted_files(top).keys():
        place = top / path
        with suppress(ContractError):
            regular = place.is_file() and not place.is_symlink()
            if regular and read_contract(place) == contracts[path]:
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


def _short(value: Any) -> str:
    text = "nothing" if value is None else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 2000 else f"{text[:2000]}…"
