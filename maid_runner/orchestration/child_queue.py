"""Which child of an approved plan is next, and its way from the draft to the commit.

Implements the order in "One child, step by step" of
``docs/plans/orchestrated-maid-runs.md``. Every step knows by itself what is left to do.
This module only decides which one is next, from what the steps have recorded. So a
driver that was stopped or killed goes on at the same place.
"""

from __future__ import annotations

from maid_runner.orchestration.approval import ApprovalInvalidError, current_approval
from maid_runner.orchestration.child_commit import child_commits, finish_child
from maid_runner.orchestration.child_outcome import outcome_verified, take_back_outcome
from maid_runner.orchestration.code_review import code_reviewed, review_code
from maid_runner.orchestration.contract_change import settle_contract
from maid_runner.orchestration.hardening import harden_child, load_hardening
from maid_runner.orchestration.implementation import (
    gates_passed,
    implement_child,
    load_implementation,
)
from maid_runner.orchestration.locked_tests import (
    change_locked_tests,
    load_locked_tests,
)
from maid_runner.orchestration.run_model import RunPosition, RunState
from maid_runner.orchestration.run_session import RunContext, stop_if_asked
from maid_runner.orchestration.run_store import RunStore


def next_child(store: RunStore, run_id: str) -> str | None:
    """Return the first child of the approved plan that has no commit, or None.

    Raises ApprovalInvalidError if no approval is current.
    """
    approval = current_approval(store, run_id)
    if approval is None:
        raise ApprovalInvalidError("there is no current approval")
    for child in approval.plan.children:
        if not child_commits(store, run_id, child.slug):
            return child.slug
    return None


def work_on_child(context: RunContext, slug: str) -> RunPosition:
    """Do every step that is left for a child, and return the position.

    It stays ``running`` once the child is committed. In every other state somebody
    else must do something first: the person, or the planner for a gap in the contract.
    Raises RunBlockedError and RunStoppedError, and goes on after them if it is called
    again. A step that is still open must be closed first.
    """
    owner = context.owner
    while True:
        position = owner.store.load(owner.run_id).position
        if position.state is not RunState.RUNNING:
            return position
        if child_commits(owner.store, owner.run_id, slug):
            return position
        stop_if_asked(context)
        _do_next_step(context, slug)


def _do_next_step(context: RunContext, slug: str) -> None:
    store, run_id = context.owner.store, context.owner.run_id
    if settle_contract(context, slug):
        return
    if load_hardening(store, run_id, slug).created is None:
        harden_child(context, slug)
        return
    if outcome_verified(context, slug):
        finish_child(context, slug)
        return
    # An Outcome that was not verified would make every other step see new files.
    take_back_outcome(context, slug)
    tests = load_locked_tests(store, run_id, slug)
    claim = load_implementation(store, run_id, slug).test_claim
    if claim or tests.refused or tests.closing is not None:
        change_locked_tests(context, slug)
    elif not gates_passed(context, slug):
        implement_child(context, slug)
    elif not code_reviewed(context, slug):
        review_code(context, slug)
    else:
        finish_child(context, slug)
