"""Evaluate approved finite cases against normalized observations only."""

from __future__ import annotations

import itertools
from dataclasses import replace
from functools import partial
from typing import Callable

from . import transition_execution as transition
from .semantic_execution import (
    ExhaustiveEvidence,
    SemanticWitness,
    _domain_values,
    validate_exhaustive_evidence,
)
from .semantic_expressions import (
    PreparedSemanticContract,
    accepts_semantic_inputs,
    failed_postconditions,
)
from .transition_contract import (
    PreparedTransition,
    _rule_ids,
    _scalar,
    failed_transition_rules,
)
from .transition_execution import TransitionEvidence, TransitionObservation


def _unpack(observation):
    if type(observation) is not tuple or len(observation) != 3:
        raise ValueError("Invalid semantic observation")
    value, fields, error = observation
    if type(fields) is not tuple or (error is not None and type(error) is not str):
        raise ValueError("Invalid semantic observation fields")
    return value, fields, error


def _judge_scalar(plan, inputs, observation):
    value, fields, error = _unpack(observation)
    if fields:
        raise ValueError("Unexpected scalar state")
    if error is not None:
        if value is not None or error not in (
            "exception",
            "wrong-result-type",
            "result-out-of-range",
        ):
            raise ValueError("Invalid scalar failure")
        if error == "result-out-of-range" and plan.artifact.returns != "int":
            raise ValueError("Only integer results have a numeric range")
        return None, error, None
    return value, "violation", failed_postconditions(plan, inputs, value)


def _judge_transition(plan, inputs, observation):
    result, final, error = _unpack(observation)
    contract = plan.artifact.contract
    initial, arguments = transition._split(plan, inputs)
    if (
        len(final) != len(initial)
        or any(
            value is not None and _scalar(value, field.type) is None
            for value, field in zip(final, contract.state.fields, strict=True)
        )
        or (result is not None and _scalar(result, plan.artifact.returns) is None)
    ):
        raise ValueError("Invalid transition values")
    if error is not None:
        if (
            error != "exception"
            or result is not None
            or any(v is not None for v in final)
        ):
            raise ValueError("Invalid transition failure")
        ids = _rule_ids(contract)
        reason = error
    else:
        ids = failed_transition_rules(plan, initial, arguments, final, result)
        reason = transition._reason(final, result, ids)
    return TransitionObservation(initial, arguments, final, result, reason, ids)


def evaluate_semantic_cases(
    plan: PreparedSemanticContract | PreparedTransition,
    base: ExhaustiveEvidence | TransitionEvidence,
    observe: Callable[
        [tuple[int | bool, ...]],
        tuple[int | bool | None, tuple[int | bool | None, ...], str | None],
    ],
    save: Callable[[ExhaustiveEvidence | TransitionEvidence], None],
) -> ExhaustiveEvidence | TransitionEvidence:
    """Visit eligible cases in domain order and preserve partial progress."""
    evaluate = _prepare_cases(plan, base)
    return evaluate(observe, save)


def _prepare_cases(
    plan: PreparedSemanticContract | PreparedTransition,
    base: ExhaustiveEvidence | TransitionEvidence,
):
    """Validate and bind the plan before project imports can evict runner modules."""
    if isinstance(plan, PreparedTransition):
        if not isinstance(base, TransitionEvidence):
            raise ValueError("Expected transition evidence")
        transition.validate_transition_evidence(plan, base)
        domains = plan._domains
        accepts = transition._accepts
    else:
        if not isinstance(base, ExhaustiveEvidence):
            raise ValueError("Expected scalar evidence")
        validate_exhaustive_evidence(plan, base)
        domains = _domain_values(plan)
        accepts = accepts_semantic_inputs
    if base.diagnostic != "unsupported-target" or base.checked or base.excluded:
        raise ValueError("Expected initial empty evidence")
    return partial(_evaluate_cases, plan, base, domains, accepts)


def _evaluate_cases(plan, base, domains, accepts, observe, save):
    mutable = isinstance(plan, PreparedTransition)
    excluded = checked = violating = 0
    rows = {r.property_id: r for r in base.properties}

    def report(complete, diagnostic):
        status = (
            "inconclusive" if diagnostic else "failed" if violating else "satisfied"
        )
        return replace(
            base,
            checked=checked,
            eligible=checked,
            excluded=excluded,
            violating=violating,
            passed=checked - violating,
            properties=tuple(rows.values()),
            status=status,
            complete=complete,
            diagnostic=diagnostic,
        )

    for inputs in itertools.product(*domains):
        try:
            if not accepts(plan, inputs):
                excluded += 1
                continue
        except OverflowError:
            return report(False, "predicate-overflow")
        observation = observe(inputs)
        try:
            if mutable:
                witness = _judge_transition(plan, inputs, observation)
                failed = witness.failed_ids
            else:
                actual, reason, failed = _judge_scalar(plan, inputs, observation)
                witness = SemanticWitness(inputs, actual, reason)
        except OverflowError:
            return report(False, "predicate-overflow")
        checked += 1
        if failed is None:
            failed = tuple(rows)
        if failed:
            violating += 1
            first = False
            for key in failed:
                old = rows[key]
                first |= old.first_failure is None
                if isinstance(old, transition.TransitionProperty):
                    if not isinstance(witness, TransitionObservation):
                        raise ValueError("Expected transition witness")
                    rows[key] = replace(
                        old,
                        violations=old.violations + 1,
                        first_failure=old.first_failure or witness,
                        affected_fields=(
                            old.affected_fields
                            if old.first_failure
                            else transition._affected(plan, key, witness)
                        ),
                    )
                else:
                    if not isinstance(witness, SemanticWitness):
                        raise ValueError("Expected scalar witness")
                    rows[key] = replace(
                        old,
                        violations=old.violations + 1,
                        first_failure=old.first_failure or witness,
                    )
            if first or checked % 1024 == 0:
                save(report(False, "interrupted"))
    return report(True, None if checked else "empty-domain")
