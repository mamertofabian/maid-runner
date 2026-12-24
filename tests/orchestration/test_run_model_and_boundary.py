"""Behavioral contract for the pure run model and its package boundary.

The transition tables restate docs/plans/orchestrated-maid-runs.md ("States").
New modules are imported inside each test so that a missing module fails the
test instead of failing collection.
"""

from __future__ import annotations

import ast
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.orchestration.run_model import (
        BlockReason,
        ResumeCondition,
        RunEvent,
        RunState,
        StopReason,
    )
except ModuleNotFoundError:
    pass

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_PACKAGES = ("core", "validators", "graph", "coherence", "daemon")
FORBIDDEN = "maid_runner.orchestration"

ALL_BLOCKS = {
    "attempts_exhausted",
    "no_progress",
    "review_unresolved",
    "budget_exhausted",
    "scope_violation",
    "approval_invalid",
    "commit_failed",
    "evidence_unavailable",
    "environment",
    "agent_unavailable",
    "recovery_ambiguous",
}
ALL_STOPS = {
    "drafts_commit",
    "child_commit",
    "critical_change",
    "weaker_test",
    "unproven_criterion",
}
BLOCKS_BY_STATE = {
    "drafting": ALL_BLOCKS - {"commit_failed"},
    "approved": {"commit_failed", "recovery_ambiguous", "approval_invalid"},
    "running": ALL_BLOCKS,
}
RESUME_CONDITIONS = {
    "attempts_exhausted": "feedback_given",
    "no_progress": "feedback_given",
    "review_unresolved": "feedback_given",
    "evidence_unavailable": "feedback_given",
    "budget_exhausted": "higher_limit_confirmed",
    "scope_violation": "change_reverted",
    "commit_failed": "commit_ready",
    "environment": "preflight_passed",
    "agent_unavailable": "agent_answered",
    "recovery_ambiguous": "step_clarified",
    "approval_invalid": None,
}

# A position is (state, stop, block, blocked_from).
PLAIN_STATES = (
    "drafting",
    "needs_input",
    "awaiting_approval",
    "approved",
    "running",
    "ready",
    "cancelled",
)


def _plain(state):
    return (state, None, None, None)


def _stopped(stop):
    return ("awaiting_person", stop, None, None)


def _blocked(block, origin):
    return ("blocked", None, block, origin)


def _all_positions():
    return (
        [_plain(state) for state in PLAIN_STATES]
        + [_stopped(stop) for stop in sorted(ALL_STOPS)]
        + [
            _blocked(block, origin)
            for origin, blocks in BLOCKS_BY_STATE.items()
            for block in sorted(blocks)
        ]
    )


def _expected_transitions():
    """Every listed transition, given facts that satisfy its condition."""
    table = {
        (_plain("drafting"), "questions_asked", None, None): _plain("needs_input"),
        (_plain("drafting"), "plan_needs_approval", None, None): _plain(
            "awaiting_approval"
        ),
        (_plain("drafting"), "change_settled", None, None): _plain("running"),
        (_plain("drafting"), "resume", None, None): _plain("drafting"),
        (_plain("needs_input"), "answer", None, None): _plain("drafting"),
        (_plain("awaiting_approval"), "approve", None, None): _plain("approved"),
        (_plain("awaiting_approval"), "reject", None, None): _plain("drafting"),
        (_plain("awaiting_approval"), "draft_edited", None, None): _plain("drafting"),
        (_plain("approved"), "driver_started", None, None): _plain("running"),
        (_plain("approved"), "person_needed", "drafts_commit", None): _stopped(
            "drafts_commit"
        ),
        (_plain("running"), "contract_change", None, None): _plain("drafting"),
        (_plain("running"), "delivered", None, None): _plain("ready"),
        (_plain("running"), "resume", None, None): _plain("running"),
    }
    for stop in ALL_STOPS - {"drafts_commit"}:
        table[(_plain("running"), "person_needed", stop, None)] = _stopped(stop)
    for stop in ALL_STOPS:
        accepted = "approved" if stop == "drafts_commit" else "running"
        redrafts = stop in {"drafts_commit", "critical_change"}
        rejected = "drafting" if redrafts else "running"
        table[(_stopped(stop), "accept", None, None)] = _plain(accepted)
        table[(_stopped(stop), "reject", None, None)] = _plain(rejected)
    for origin, blocks in BLOCKS_BY_STATE.items():
        for block in blocks:
            blocked = _blocked(block, origin)
            table[(_plain(origin), "block", None, block)] = blocked
            target = origin
            if block == "approval_invalid" and origin != "drafting":
                target = "awaiting_approval"
            table[(blocked, "resume", None, None)] = _plain(target)
    for position in _all_positions():
        if position[0] not in {"ready", "cancelled"}:
            table[(position, "cancel", None, None)] = _plain("cancelled")
    return table


def _build(position):
    from maid_runner.orchestration.run_model import (
        BlockReason,
        RunPosition,
        RunState,
        StopReason,
    )

    state, stop, block, origin = position
    return RunPosition(
        state=RunState(state),
        stop=StopReason(stop) if stop else None,
        block=BlockReason(block) if block else None,
        blocked_from=RunState(origin) if origin else None,
    )


def _facts_for(event, **overrides):
    """Facts under which every condition of the table is satisfied."""
    from maid_runner.orchestration.run_model import ResumeCondition, RunFacts

    values = {
        "approval_current": True,
        "drafts_committed": event != "person_needed",
        "driver_live": False,
        "delivery_conditions_met": True,
        "resume_conditions": frozenset(ResumeCondition),
    }
    values.update(overrides)
    return RunFacts(**values)


def _advance(position, event, stop=None, block=None, **facts):
    from maid_runner.orchestration.run_model import (
        BlockReason,
        RunEvent,
        StopReason,
        advance,
    )

    return advance(
        _build(position),
        RunEvent(event),
        _facts_for(event, **facts),
        stop=StopReason(stop) if stop else None,
        block=BlockReason(block) if block else None,
    )


# --- State table -----------------------------------------------------------


def test_vocabulary_is_exactly_the_documented_one():
    from maid_runner.orchestration.run_model import (
        BlockReason,
        ResumeCondition,
        RunEvent,
        RunState,
        StopReason,
    )

    assert {s.value for s in RunState} == set(PLAIN_STATES) | {
        "awaiting_person",
        "blocked",
    }
    assert {s.value for s in StopReason} == ALL_STOPS
    assert {b.value for b in BlockReason} == ALL_BLOCKS
    assert {c.value for c in ResumeCondition} == {
        c for c in RESUME_CONDITIONS.values() if c
    }
    listed = {event for (_, event, _, _) in _expected_transitions()}
    assert {e.value for e in RunEvent} == listed


def test_enum_members_have_exactly_the_documented_values():
    import maid_runner.orchestration.run_model  # noqa: F401  (clear red failure)

    assert {m: m.value for m in RunState} == {
        RunState.DRAFTING: "drafting",
        RunState.NEEDS_INPUT: "needs_input",
        RunState.AWAITING_APPROVAL: "awaiting_approval",
        RunState.APPROVED: "approved",
        RunState.RUNNING: "running",
        RunState.AWAITING_PERSON: "awaiting_person",
        RunState.BLOCKED: "blocked",
        RunState.READY: "ready",
        RunState.CANCELLED: "cancelled",
    }
    assert {m: m.value for m in StopReason} == {
        StopReason.DRAFTS_COMMIT: "drafts_commit",
        StopReason.CHILD_COMMIT: "child_commit",
        StopReason.CRITICAL_CHANGE: "critical_change",
        StopReason.WEAKER_TEST: "weaker_test",
        StopReason.UNPROVEN_CRITERION: "unproven_criterion",
    }
    assert {m: m.value for m in BlockReason} == {
        BlockReason.ATTEMPTS_EXHAUSTED: "attempts_exhausted",
        BlockReason.NO_PROGRESS: "no_progress",
        BlockReason.REVIEW_UNRESOLVED: "review_unresolved",
        BlockReason.BUDGET_EXHAUSTED: "budget_exhausted",
        BlockReason.SCOPE_VIOLATION: "scope_violation",
        BlockReason.APPROVAL_INVALID: "approval_invalid",
        BlockReason.COMMIT_FAILED: "commit_failed",
        BlockReason.EVIDENCE_UNAVAILABLE: "evidence_unavailable",
        BlockReason.ENVIRONMENT: "environment",
        BlockReason.AGENT_UNAVAILABLE: "agent_unavailable",
        BlockReason.RECOVERY_AMBIGUOUS: "recovery_ambiguous",
    }
    assert {m: m.value for m in ResumeCondition} == {
        ResumeCondition.FEEDBACK_GIVEN: "feedback_given",
        ResumeCondition.HIGHER_LIMIT_CONFIRMED: "higher_limit_confirmed",
        ResumeCondition.CHANGE_REVERTED: "change_reverted",
        ResumeCondition.COMMIT_READY: "commit_ready",
        ResumeCondition.PREFLIGHT_PASSED: "preflight_passed",
        ResumeCondition.AGENT_ANSWERED: "agent_answered",
        ResumeCondition.STEP_CLARIFIED: "step_clarified",
    }
    assert {m: m.value for m in RunEvent} == {
        RunEvent.QUESTIONS_ASKED: "questions_asked",
        RunEvent.ANSWER: "answer",
        RunEvent.PLAN_NEEDS_APPROVAL: "plan_needs_approval",
        RunEvent.CHANGE_SETTLED: "change_settled",
        RunEvent.APPROVE: "approve",
        RunEvent.REJECT: "reject",
        RunEvent.DRAFT_EDITED: "draft_edited",
        RunEvent.DRIVER_STARTED: "driver_started",
        RunEvent.PERSON_NEEDED: "person_needed",
        RunEvent.CONTRACT_CHANGE: "contract_change",
        RunEvent.BLOCK: "block",
        RunEvent.DELIVERED: "delivered",
        RunEvent.RESUME: "resume",
        RunEvent.ACCEPT: "accept",
        RunEvent.CANCEL: "cancel",
    }


def test_start_run_begins_in_drafting():
    from maid_runner.orchestration.run_model import start_run

    assert start_run() == _build(_plain("drafting"))


def test_every_listed_transition_reaches_its_documented_state():
    for (position, event, stop, block), target in _expected_transitions().items():
        result = _advance(position, event, stop, block)
        assert result == _build(target), (position, event, stop, block)


def test_listed_transition_needs_only_its_documented_facts():
    needed = {
        "change_settled": {"approval_current": True},
        "driver_started": {"approval_current": True, "drafts_committed": True},
        "delivered": {"approval_current": True, "delivery_conditions_met": True},
    }
    for (position, event, stop, block), target in _expected_transitions().items():
        facts = {
            "approval_current": False,
            "drafts_committed": False,
            "driver_live": True,
            "delivery_conditions_met": False,
            "resume_conditions": frozenset(),
        }
        facts.update(needed.get(event, {}))
        if event == "resume":
            if position[0] == "blocked":
                condition = RESUME_CONDITIONS[position[2]]
                if condition:
                    facts["resume_conditions"] = frozenset({ResumeCondition(condition)})
            else:
                facts["driver_live"] = False
        result = _advance(position, event, stop, block, **facts)
        assert result == _build(target), (position, event, stop, block)


def test_every_unlisted_transition_is_rejected_even_with_all_facts_true():
    from maid_runner.orchestration.run_model import InvalidTransitionError, RunEvent

    expected = _expected_transitions()
    checked = 0
    for position in _all_positions():
        for event in [e.value for e in RunEvent]:
            for stop in [None, *sorted(ALL_STOPS)]:
                for block in [None, *sorted(ALL_BLOCKS)]:
                    if (position, event, stop, block) in expected:
                        continue
                    with pytest.raises(InvalidTransitionError):
                        _advance(position, event, stop, block)
                    checked += 1
    assert checked > 1000


def test_rejected_transition_names_state_and_event():
    from maid_runner.orchestration.run_model import InvalidTransitionError

    with pytest.raises(InvalidTransitionError, match="needs_input.*approve"):
        _advance(_plain("needs_input"), "approve")


# --- Conditions ------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "event", "missing"),
    [
        ("drafting", "change_settled", {"approval_current": False}),
        ("approved", "driver_started", {"approval_current": False}),
        ("approved", "driver_started", {"drafts_committed": False}),
        ("running", "delivered", {"approval_current": False}),
        ("running", "delivered", {"delivery_conditions_met": False}),
        ("drafting", "resume", {"driver_live": True}),
        ("running", "resume", {"driver_live": True}),
    ],
)
def test_transition_is_rejected_when_its_condition_is_false(state, event, missing):
    from maid_runner.orchestration.run_model import InvalidTransitionError

    _advance(_plain(state), event)
    with pytest.raises(InvalidTransitionError):
        _advance(_plain(state), event, **missing)


def test_drafts_commit_stop_is_rejected_once_the_drafts_are_committed():
    from maid_runner.orchestration.run_model import InvalidTransitionError

    with pytest.raises(InvalidTransitionError):
        _advance(
            _plain("approved"), "person_needed", "drafts_commit", drafts_committed=True
        )


def test_default_facts_satisfy_no_condition():
    from maid_runner.orchestration.run_model import (
        InvalidTransitionError,
        RunEvent,
        RunFacts,
        advance,
    )

    facts = RunFacts()
    assert facts.approval_current is False
    assert facts.drafts_committed is False
    assert facts.driver_live is True
    assert facts.delivery_conditions_met is False
    assert facts.resume_conditions == frozenset()
    for state, event in [
        ("drafting", "change_settled"),
        ("drafting", "resume"),
        ("approved", "driver_started"),
        ("running", "delivered"),
        ("running", "resume"),
    ]:
        with pytest.raises(InvalidTransitionError):
            advance(_build(_plain(state)), RunEvent(event), facts)


def test_discarded_approval_can_only_return_to_work_through_a_new_approval():
    from maid_runner.orchestration.run_model import InvalidTransitionError

    resumed = _advance(
        _blocked("approval_invalid", "drafting"), "resume", approval_current=False
    )
    assert resumed == _build(_plain("drafting"))
    with pytest.raises(InvalidTransitionError):
        _advance(_plain("drafting"), "change_settled", approval_current=False)
    assert _advance(
        _plain("drafting"), "plan_needs_approval", approval_current=False
    ) == _build(_plain("awaiting_approval"))


@pytest.mark.parametrize("reason", sorted(ALL_BLOCKS))
def test_block_reason_resumes_only_on_its_own_condition(reason):
    from maid_runner.orchestration.run_model import (
        BlockReason,
        InvalidTransitionError,
        ResumeCondition,
        resume_condition,
    )

    needed = resume_condition(BlockReason(reason))
    expected = RESUME_CONDITIONS[reason]
    assert (needed.value if needed else None) == expected
    blocked = _blocked(reason, "running")
    if needed is None:
        _advance(blocked, "resume", resume_conditions=frozenset())
        return
    _advance(blocked, "resume", resume_conditions=frozenset({needed}))
    with pytest.raises(InvalidTransitionError):
        _advance(
            blocked, "resume", resume_conditions=frozenset(ResumeCondition) - {needed}
        )


@pytest.mark.parametrize(
    "position",
    [
        ("awaiting_person", None, None, None),
        ("running", "weaker_test", None, None),
        ("blocked", None, None, "running"),
        ("blocked", None, "no_progress", None),
        ("blocked", None, "no_progress", "needs_input"),
        ("blocked", None, "commit_failed", "drafting"),
        ("blocked", None, "no_progress", "approved"),
        ("running", None, "no_progress", None),
        ("running", None, None, "running"),
        ("blocked", "weaker_test", "no_progress", "running"),
    ],
)
def test_inconsistent_position_cannot_be_built(position):
    _build(_plain("running"))
    with pytest.raises(ValueError):
        _build(position)


def test_position_exposes_its_reason_and_is_immutable():
    position = _build(_blocked("no_progress", "running"))

    assert position.state.value == "blocked"
    assert position.block.value == "no_progress"
    assert position.blocked_from.value == "running"
    assert position.stop is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        position.state = position.blocked_from


# --- Plan and limits -------------------------------------------------------


def _child(slug, depends_on=(), planned_tests=("rejects a bad input",)):
    from maid_runner.orchestration.run_model import PlannedChild

    return PlannedChild(slug=slug, depends_on=depends_on, planned_tests=planned_tests)


def _criterion(criterion_id="AC-1", child="first", text="Bad input is refused"):
    from maid_runner.orchestration.run_model import AcceptanceCriterion

    return AcceptanceCriterion(id=criterion_id, text=text, child=child)


def _plan(**overrides):
    from maid_runner.orchestration.run_model import RunPlan

    values = {
        "goal": "Limit request rates",
        "children": (_child("first"), _child("second", ("first",))),
        "criteria": (_criterion(), _criterion("AC-2", "second")),
        "assumptions": ("One server",),
        "out_of_scope": ("Billing",),
    }
    values.update(overrides)
    return RunPlan(**values)


def test_run_plan_keeps_order_and_content():
    plan = _plan()

    assert plan.goal == "Limit request rates"
    assert [child.slug for child in plan.children] == ["first", "second"]
    assert plan.children[1].depends_on == ("first",)
    assert plan.children[0].planned_tests == ("rejects a bad input",)
    assert [(c.id, c.child) for c in plan.criteria] == [
        ("AC-1", "first"),
        ("AC-2", "second"),
    ]
    assert plan.criteria[0].text == "Bad input is refused"
    assert plan.assumptions == ("One server",)
    assert plan.out_of_scope == ("Billing",)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (lambda: {"goal": "  "}, "goal"),
        (lambda: {"children": ()}, "child"),
        (lambda: {"criteria": ()}, "criteri"),
        (
            lambda: {
                "children": (_child("first"), _child("first")),
                "criteria": (_criterion(),),
            },
            "first",
        ),
        (lambda: {"criteria": (_criterion(), _criterion())}, "AC-1"),
        (lambda: {"criteria": (_criterion(child="absent"),)}, "absent"),
        (lambda: {"criteria": (_criterion(text=" "),)}, "AC-1"),
        (
            lambda: {
                "children": (_child("first", ("later",)), _child("later")),
                "criteria": (_criterion(),),
            },
            "later",
        ),
        (
            lambda: {
                "children": (_child("first", ("first",)),),
                "criteria": (_criterion(),),
            },
            "first",
        ),
        (
            lambda: {
                "children": (_child("first", planned_tests=()),),
                "criteria": (_criterion(),),
            },
            "test",
        ),
        (
            lambda: {
                "children": (_child("first", ("ghost",)),),
                "criteria": (_criterion(),),
            },
            "ghost",
        ),
        (
            lambda: {
                "children": (_child("first", planned_tests=(" ",)),),
                "criteria": (_criterion(),),
            },
            "test",
        ),
        (
            lambda: {
                "children": (_child(" "),),
                "criteria": (_criterion(child=" "),),
            },
            "slug",
        ),
        (lambda: {"criteria": (_criterion(" "),)}, "criteri"),
    ],
)
def test_invalid_run_plan_is_refused_with_the_offending_item(overrides, message):
    _plan()
    with pytest.raises(ValueError, match=message):
        _plan(**overrides())


def test_run_limits_defaults_match_the_design():
    from maid_runner.orchestration.run_model import RunLimits

    limits = RunLimits()
    assert limits.attempts_per_gate == 5
    assert limits.review_rounds == 5
    assert limits.max_sessions is None
    assert limits.max_minutes is None
    assert limits.max_reported_cost is None


@pytest.mark.parametrize(
    "field",
    [
        "attempts_per_gate",
        "review_rounds",
        "max_sessions",
        "max_minutes",
        "max_reported_cost",
    ],
)
def test_run_limits_must_be_positive(field):
    from maid_runner.orchestration.run_model import RunLimits

    assert getattr(RunLimits(**{field: 1}), field) == 1
    for value in (0, -1):
        with pytest.raises(ValueError, match=field):
            RunLimits(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("attempts_per_gate", 1.5),
        ("attempts_per_gate", True),
        ("review_rounds", None),
        ("max_sessions", 1.5),
        ("max_minutes", True),
        ("max_reported_cost", float("inf")),
        ("max_reported_cost", float("nan")),
    ],
)
def test_run_limits_refuse_values_that_cannot_limit(field, value):
    from maid_runner.orchestration.run_model import RunLimits

    with pytest.raises(ValueError, match=field):
        RunLimits(**{field: value})


def test_every_model_value_is_immutable():
    from maid_runner.orchestration.run_model import RunFacts, RunLimits

    for value, field in [
        (RunFacts(), "approval_current"),
        (RunLimits(), "review_rounds"),
        (_criterion(), "child"),
        (_child("first"), "slug"),
        (_plan(), "goal"),
        (_build(_plain("running")), "state"),
    ]:
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field, getattr(value, field))


# --- Package boundary ------------------------------------------------------


def _imported_names(path, package_root):
    """Absolute names a file imports, plus literal module names it mentions.

    Deliberately syntactic: a module name assembled at runtime and a transitive
    import are not detected.
    """
    parts = path.relative_to(package_root.parent).with_suffix("").parts
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = list(parts[: len(parts) - node.level]) if node.level else []
            base = ".".join(prefix + ([node.module] if node.module else []))
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    return names


def _boundary_violations(package_root):
    files = [package_root / "__init__.py"]
    for package in CORE_PACKAGES:
        found = sorted((package_root / package).rglob("*.py"))
        assert found, f"no source files found for {package}"
        files.extend(found)
    return [
        path.relative_to(package_root).as_posix()
        for path in files
        if any(
            name == FORBIDDEN or name.startswith(FORBIDDEN + ".")
            for name in _imported_names(path, package_root)
        )
    ]


def test_validation_core_does_not_import_orchestration():
    import maid_runner.orchestration.run_model as run_model

    package_root = Path(run_model.__file__).resolve().parents[1]
    assert _boundary_violations(package_root) == []


def test_importing_the_core_does_not_load_orchestration():
    import maid_runner.orchestration.run_model  # noqa: F401

    code = (
        "import importlib, sys\n"
        f"for name in {CORE_PACKAGES!r}:\n"
        "    importlib.import_module('maid_runner.' + name)\n"
        f"print(any(m.startswith({FORBIDDEN!r}) for m in sys.modules))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


@pytest.mark.parametrize("package", CORE_PACKAGES)
@pytest.mark.parametrize(
    "statement",
    [
        "import maid_runner.orchestration",
        "from maid_runner import orchestration",
        "from maid_runner.orchestration.run_model import advance",
        "from ..orchestration import run_model",
        "from .. import orchestration",
        "def lazy():\n    from maid_runner.orchestration import run_model",
        "import importlib\nimportlib.import_module('maid_runner.orchestration')",
    ],
)
def test_injected_core_import_is_reported(tmp_path, package, statement):
    root = tmp_path / "maid_runner"
    for name in CORE_PACKAGES:
        (root / name).mkdir(parents=True)
        (root / name / "clean.py").write_text("import json\n", encoding="utf-8")
    (root / "__init__.py").write_text("", encoding="utf-8")
    assert _boundary_violations(root) == []

    (root / package / "bad.py").write_text(statement + "\n", encoding="utf-8")
    assert _boundary_violations(root) == [f"{package}/bad.py"]


def test_run_model_performs_no_io_and_uses_only_pure_modules():
    import maid_runner.orchestration.run_model as run_model

    tree = ast.parse(Path(run_model.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add("." * node.level + (node.module or ""))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "print", "input", "__import__"}
    assert imported <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "enum",
        "math",
        "types",
        "typing",
    }


# --- Documented boundary ---------------------------------------------------


def _doc(path):
    return " ".join((REPO_ROOT / path).read_text(encoding="utf-8").split())


@pytest.mark.parametrize(
    ("path", "present", "absent"),
    [
        (
            "docs/ROADMAP.md",
            ["maid_runner/orchestration/", "no model SDK"],
            [
                "It does not own general AI agent orchestration",
                "- General AI agent orchestration and natural-language product",
                "- End-user product orchestration.",
                "- Long-lived daemon adoption beyond the current `maid serve`",
            ],
        ),
        (
            "docs/maid-philosophy-and-vision.md",
            ["maid_runner/orchestration/"],
            ["- Pure deterministic CLI tool", "- No AI generation capabilities"],
        ),
        (
            "docs/agent-retry-protocol.md",
            ["maid_runner/orchestration/"],
            ["not a new orchestrator product"],
        ),
        (
            "AGENTS.md",
            [
                "Sessions started by `maid run`",
                "recorded `maid run` approval",
                "on that run's own branch",
                "Do not commit or push without explicit approval",
            ],
            [],
        ),
        (
            "docs/draft-manifest-workflow.md",
            [
                "recorded `maid run` approval",
                "on that run's own branch",
                "must not treat one previous approval as permission to commit",
            ],
            [],
        ),
    ],
)
def test_documents_state_the_new_boundary(path, present, absent):
    text = _doc(path)
    for phrase in present:
        assert phrase in text
    for phrase in absent:
        assert phrase not in text


def test_packaged_workflow_document_matches_the_source():
    source = REPO_ROOT / "docs/draft-manifest-workflow.md"
    packaged = REPO_ROOT / "maid_runner/docs/draft-manifest-workflow.md"
    assert "recorded `maid run` approval" in _doc("docs/draft-manifest-workflow.md")
    assert packaged.read_bytes() == source.read_bytes()
