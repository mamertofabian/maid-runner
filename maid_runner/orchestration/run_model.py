"""Pure state model for orchestrated MAID runs.

Implements the "States" section of ``docs/plans/orchestrated-maid-runs.md``.
Nothing here performs I/O: the driver establishes facts and passes them in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


class RunState(str, Enum):
    """Where a run is."""

    DRAFTING = "drafting"
    NEEDS_INPUT = "needs_input"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    RUNNING = "running"
    AWAITING_PERSON = "awaiting_person"
    BLOCKED = "blocked"
    READY = "ready"
    CANCELLED = "cancelled"


class StopReason(str, Enum):
    """Why a run waits for the person's accept or reject."""

    DRAFTS_COMMIT = "drafts_commit"
    CHILD_COMMIT = "child_commit"
    CRITICAL_CHANGE = "critical_change"
    WEAKER_TEST = "weaker_test"
    UNPROVEN_CRITERION = "unproven_criterion"


class BlockReason(str, Enum):
    """Why a run cannot continue."""

    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    NO_PROGRESS = "no_progress"
    REVIEW_UNRESOLVED = "review_unresolved"
    BUDGET_EXHAUSTED = "budget_exhausted"
    SCOPE_VIOLATION = "scope_violation"
    APPROVAL_INVALID = "approval_invalid"
    COMMIT_FAILED = "commit_failed"
    EVIDENCE_UNAVAILABLE = "evidence_unavailable"
    ENVIRONMENT = "environment"
    AGENT_UNAVAILABLE = "agent_unavailable"
    RECOVERY_AMBIGUOUS = "recovery_ambiguous"


class ResumeCondition(str, Enum):
    """What the driver must establish before a blocked run resumes."""

    FEEDBACK_GIVEN = "feedback_given"
    HIGHER_LIMIT_CONFIRMED = "higher_limit_confirmed"
    CHANGE_REVERTED = "change_reverted"
    COMMIT_READY = "commit_ready"
    PREFLIGHT_PASSED = "preflight_passed"
    AGENT_ANSWERED = "agent_answered"
    STEP_CLARIFIED = "step_clarified"


class RunEvent(str, Enum):
    """Everything that can move a run."""

    QUESTIONS_ASKED = "questions_asked"
    ANSWER = "answer"
    PLAN_NEEDS_APPROVAL = "plan_needs_approval"
    CHANGE_SETTLED = "change_settled"
    APPROVE = "approve"
    REJECT = "reject"
    DRAFT_EDITED = "draft_edited"
    DRIVER_STARTED = "driver_started"
    PERSON_NEEDED = "person_needed"
    CONTRACT_CHANGE = "contract_change"
    BLOCK = "block"
    DELIVERED = "delivered"
    RESUME = "resume"
    ACCEPT = "accept"
    CANCEL = "cancel"


class InvalidTransitionError(ValueError):
    """The event is not listed for the state, or its condition is not met."""


_BLOCK_REASONS_BY_STATE: dict[RunState, frozenset[BlockReason]] = {
    RunState.DRAFTING: frozenset(BlockReason) - {BlockReason.COMMIT_FAILED},
    RunState.APPROVED: frozenset(
        {
            BlockReason.COMMIT_FAILED,
            BlockReason.RECOVERY_AMBIGUOUS,
            BlockReason.APPROVAL_INVALID,
        }
    ),
    RunState.RUNNING: frozenset(BlockReason),
}

_RESUME_CONDITIONS: dict[BlockReason, ResumeCondition | None] = {
    BlockReason.ATTEMPTS_EXHAUSTED: ResumeCondition.FEEDBACK_GIVEN,
    BlockReason.NO_PROGRESS: ResumeCondition.FEEDBACK_GIVEN,
    BlockReason.REVIEW_UNRESOLVED: ResumeCondition.FEEDBACK_GIVEN,
    BlockReason.BUDGET_EXHAUSTED: ResumeCondition.HIGHER_LIMIT_CONFIRMED,
    BlockReason.SCOPE_VIOLATION: ResumeCondition.CHANGE_REVERTED,
    BlockReason.APPROVAL_INVALID: None,
    BlockReason.COMMIT_FAILED: ResumeCondition.COMMIT_READY,
    BlockReason.EVIDENCE_UNAVAILABLE: ResumeCondition.FEEDBACK_GIVEN,
    BlockReason.ENVIRONMENT: ResumeCondition.PREFLIGHT_PASSED,
    BlockReason.AGENT_UNAVAILABLE: ResumeCondition.AGENT_ANSWERED,
    BlockReason.RECOVERY_AMBIGUOUS: ResumeCondition.STEP_CLARIFIED,
}

# Transitions without a condition or a reason argument.
_SIMPLE_TRANSITIONS: dict[tuple[RunState, RunEvent], RunState] = {
    (RunState.DRAFTING, RunEvent.QUESTIONS_ASKED): RunState.NEEDS_INPUT,
    (RunState.DRAFTING, RunEvent.PLAN_NEEDS_APPROVAL): RunState.AWAITING_APPROVAL,
    (RunState.NEEDS_INPUT, RunEvent.ANSWER): RunState.DRAFTING,
    (RunState.AWAITING_APPROVAL, RunEvent.APPROVE): RunState.APPROVED,
    (RunState.AWAITING_APPROVAL, RunEvent.REJECT): RunState.DRAFTING,
    (RunState.AWAITING_APPROVAL, RunEvent.DRAFT_EDITED): RunState.DRAFTING,
    (RunState.RUNNING, RunEvent.CONTRACT_CHANGE): RunState.DRAFTING,
}


@dataclass(frozen=True)
class RunFacts:
    """Facts established by the driver. The defaults satisfy no condition."""

    approval_current: bool = False
    drafts_committed: bool = False
    driver_live: bool = True
    delivery_conditions_met: bool = False
    resume_conditions: frozenset[ResumeCondition] = frozenset()

    def __post_init__(self) -> None:
        for name in (
            "approval_current",
            "drafts_committed",
            "driver_live",
            "delivery_conditions_met",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be True or False")
        if not isinstance(self.resume_conditions, frozenset) or not all(
            isinstance(condition, ResumeCondition)
            for condition in self.resume_conditions
        ):
            raise ValueError("resume_conditions must be a frozenset of ResumeCondition")


@dataclass(frozen=True)
class RunPosition:
    """A state with the reason that belongs to it."""

    state: RunState
    stop: StopReason | None = None
    block: BlockReason | None = None
    blocked_from: RunState | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.state, RunState):
            raise ValueError("state must be a RunState")
        _require_optional("stop", self.stop, StopReason)
        _require_optional("block", self.block, BlockReason)
        _require_optional("blocked_from", self.blocked_from, RunState)
        if (self.stop is not None) != (self.state is RunState.AWAITING_PERSON):
            raise ValueError(
                f"{self.state.value}: a stop reason belongs to awaiting_person only"
            )
        if self.state is not RunState.BLOCKED:
            if self.block is not None or self.blocked_from is not None:
                raise ValueError(
                    f"{self.state.value}: a block reason belongs to blocked only"
                )
            return
        if self.block is None or self.blocked_from is None:
            raise ValueError("blocked: a reason and an originating state are required")
        if self.block not in _BLOCK_REASONS_BY_STATE.get(
            self.blocked_from, frozenset()
        ):
            raise ValueError(
                f"{self.blocked_from.value} cannot be blocked by {self.block.value}"
            )


@dataclass(frozen=True)
class AcceptanceCriterion:
    """A plain-language criterion and the child that delivers it."""

    id: str
    text: str
    child: str

    def __post_init__(self) -> None:
        _require_text("id", self.id)
        _require_text("text", self.text)
        _require_text("child", self.child)


@dataclass(frozen=True)
class PlannedChild:
    """One child manifest in run order."""

    slug: str
    depends_on: tuple[str, ...]
    planned_tests: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_text("slug", self.slug)
        _require_tuple("depends_on", self.depends_on, str)
        _require_tuple("planned_tests", self.planned_tests, str)


@dataclass(frozen=True)
class RunPlan:
    """What the person approves, besides the manifests themselves."""

    goal: str
    children: tuple[PlannedChild, ...]
    criteria: tuple[AcceptanceCriterion, ...]
    assumptions: tuple[str, ...]
    out_of_scope: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_text("goal", self.goal)
        _require_tuple("children", self.children, PlannedChild)
        _require_tuple("criteria", self.criteria, AcceptanceCriterion)
        _require_tuple("assumptions", self.assumptions, str)
        _require_tuple("out_of_scope", self.out_of_scope, str)
        if not self.goal.strip():
            raise ValueError("a run plan needs a goal")
        if not self.children:
            raise ValueError("a run plan needs at least one child")
        if not self.criteria:
            raise ValueError("a run plan needs at least one acceptance criterion")
        self._check_children()
        self._check_criteria()

    def _check_children(self) -> None:
        earlier: set[str] = set()
        for child in self.children:
            if not child.slug.strip():
                raise ValueError("a child needs a slug")
            if child.slug in earlier:
                raise ValueError(f"duplicate child '{child.slug}'")
            for dependency in child.depends_on:
                if dependency not in earlier:
                    raise ValueError(
                        f"child '{child.slug}' depends on '{dependency}', "
                        "which is not an earlier child"
                    )
            if not child.planned_tests or not all(
                planned.strip() for planned in child.planned_tests
            ):
                raise ValueError(f"child '{child.slug}' needs a planned test")
            earlier.add(child.slug)

    def _check_criteria(self) -> None:
        slugs = {child.slug for child in self.children}
        seen: set[str] = set()
        for criterion in self.criteria:
            if not criterion.id.strip():
                raise ValueError("an acceptance criterion needs an ID")
            if criterion.id in seen:
                raise ValueError(f"duplicate criterion '{criterion.id}'")
            if not criterion.text.strip():
                raise ValueError(f"criterion '{criterion.id}' has no text")
            if criterion.child not in slugs:
                raise ValueError(
                    f"criterion '{criterion.id}' names unknown child "
                    f"'{criterion.child}'"
                )
            seen.add(criterion.id)


@dataclass(frozen=True)
class RunLimits:
    """Limits that block a run when reached. ``None`` means unlimited."""

    attempts_per_gate: int = 5
    review_rounds: int = 5
    max_sessions: int | None = None
    max_minutes: int | None = None
    max_reported_cost: float | None = None

    def __post_init__(self) -> None:
        _require_positive_count("attempts_per_gate", self.attempts_per_gate)
        _require_positive_count("review_rounds", self.review_rounds)
        if self.max_sessions is not None:
            _require_positive_count("max_sessions", self.max_sessions)
        if self.max_minutes is not None:
            _require_positive_count("max_minutes", self.max_minutes)
        cost = self.max_reported_cost
        if cost is not None and (
            isinstance(cost, bool)
            or not isinstance(cost, (int, float))
            or not math.isfinite(cost)
            or cost <= 0
        ):
            raise ValueError("max_reported_cost must be a positive finite number")


def _require_text(name: str, value: object) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")


def _require_tuple(name: str, value: object, item_type: type) -> None:
    if not isinstance(value, tuple) or not all(
        isinstance(item, item_type) for item in value
    ):
        raise ValueError(f"{name} must be a tuple of {item_type.__name__}")


def _require_optional(name: str, value: object, enum_type: type[Enum]) -> None:
    if value is not None and not isinstance(value, enum_type):
        raise ValueError(f"{name} must be a {enum_type.__name__} or None")


def _require_positive_count(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive whole number")


def start_run() -> RunPosition:
    """Return the position of a new run."""
    return RunPosition(RunState.DRAFTING)


def resume_condition(reason: BlockReason) -> ResumeCondition | None:
    """Return the one condition that lets a run blocked by ``reason`` resume.

    ``None`` means that resuming is always possible. That holds only for
    ``approval_invalid``, which leads to a new approval instead of to work.
    """
    return _RESUME_CONDITIONS[reason]


def advance(
    position: RunPosition,
    event: RunEvent,
    facts: RunFacts,
    *,
    stop: StopReason | None = None,
    block: BlockReason | None = None,
) -> RunPosition:
    """Return the position after ``event``.

    Raises InvalidTransitionError for every transition that the design does not
    list, for an unmet condition, and for a reason the event does not take.
    """
    for value, enum_type in (
        (event, RunEvent),
        (stop, StopReason),
        (block, BlockReason),
    ):
        if value is not None and not isinstance(value, enum_type):
            raise InvalidTransitionError(f"{value!r} is not a {enum_type.__name__}")
    if event is None:
        raise InvalidTransitionError("an event is required")
    target = None
    if event is RunEvent.BLOCK:
        if stop is None:
            target = _blocked(position, block)
    elif event is RunEvent.PERSON_NEEDED:
        if block is None:
            target = _stopped(position, stop, facts)
    elif stop is None and block is None:
        target = _moved(position, event, facts)
    if target is None:
        raise InvalidTransitionError(
            f"run in state '{position.state.value}' does not allow '{event.value}'"
            f"{_describe_reason(stop, block)} with the given facts"
        )
    return target


def _describe_reason(stop: StopReason | None, block: BlockReason | None) -> str:
    reasons = [reason.value for reason in (stop, block) if reason is not None]
    return f" ({', '.join(reasons)})" if reasons else ""


def _blocked(position: RunPosition, block: BlockReason | None) -> RunPosition | None:
    if block not in _BLOCK_REASONS_BY_STATE.get(position.state, frozenset()):
        return None
    return RunPosition(RunState.BLOCKED, block=block, blocked_from=position.state)


def _stopped(
    position: RunPosition, stop: StopReason | None, facts: RunFacts
) -> RunPosition | None:
    if stop is StopReason.DRAFTS_COMMIT:
        allowed = position.state is RunState.APPROVED and not facts.drafts_committed
    else:
        allowed = position.state is RunState.RUNNING and stop is not None
    return RunPosition(RunState.AWAITING_PERSON, stop=stop) if allowed else None


def _moved(
    position: RunPosition, event: RunEvent, facts: RunFacts
) -> RunPosition | None:
    state = position.state
    if event is RunEvent.CANCEL:
        final = state in (RunState.READY, RunState.CANCELLED)
        target = None if final else RunState.CANCELLED
    elif event is RunEvent.RESUME:
        target = _resumed_state(position, facts)
    elif state is RunState.AWAITING_PERSON:
        target = _state_after_decision(position.stop, event)
    elif _condition_met(state, event, facts):
        target = _CONDITIONAL_TRANSITIONS[(state, event)]
    else:
        target = _SIMPLE_TRANSITIONS.get((state, event))
    return RunPosition(target) if target is not None else None


_CONDITIONAL_TRANSITIONS: dict[tuple[RunState, RunEvent], RunState] = {
    (RunState.DRAFTING, RunEvent.CHANGE_SETTLED): RunState.RUNNING,
    (RunState.APPROVED, RunEvent.DRIVER_STARTED): RunState.RUNNING,
    (RunState.RUNNING, RunEvent.DELIVERED): RunState.READY,
}


def _condition_met(state: RunState, event: RunEvent, facts: RunFacts) -> bool:
    if (state, event) not in _CONDITIONAL_TRANSITIONS or not facts.approval_current:
        return False
    if event is RunEvent.DRIVER_STARTED:
        return facts.drafts_committed
    if event is RunEvent.DELIVERED:
        return facts.delivery_conditions_met
    return True


def _state_after_decision(stop: StopReason | None, event: RunEvent) -> RunState | None:
    if event is RunEvent.ACCEPT:
        if stop is StopReason.DRAFTS_COMMIT:
            return RunState.APPROVED
        return RunState.RUNNING
    if event is RunEvent.REJECT:
        if stop in (StopReason.DRAFTS_COMMIT, StopReason.CRITICAL_CHANGE):
            return RunState.DRAFTING
        return RunState.RUNNING
    return None


def _resumed_state(position: RunPosition, facts: RunFacts) -> RunState | None:
    if position.state in (RunState.DRAFTING, RunState.RUNNING):
        return None if facts.driver_live else position.state
    if position.block is None:
        return None
    if position.block is BlockReason.APPROVAL_INVALID:
        if position.blocked_from is RunState.DRAFTING:
            return RunState.DRAFTING
        return RunState.AWAITING_APPROVAL
    if resume_condition(position.block) in facts.resume_conditions:
        return position.blocked_from
    return None
