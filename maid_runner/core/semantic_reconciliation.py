"""Validate semantic observations against a separately planned target."""

from dataclasses import replace

from .generated_evidence import GeneratedEvidence, validate_generated_evidence
from .result import SemanticCheck
from .semantic_execution import ExhaustiveEvidence, validate_exhaustive_evidence
from .semantic_expressions import PreparedSemanticContract
from .transition_contract import PreparedTransition, _rule_ids
from .transition_execution import TransitionEvidence, validate_transition_evidence
from .verification_obligation import VerificationObligation


def _method_and_domains(plan):
    if isinstance(plan, PreparedTransition):
        return "transition", tuple(
            (name, domain[0], domain[-1])
            for name, domain in zip(plan.slot_names, plan._domains, strict=True)
        )
    contract = plan.artifact.contract
    bounds = {d.parameter: (d.minimum, d.maximum) for d in contract.domains}
    return contract.strategy, tuple(
        (a.name, *bounds.get(a.name, (False, True))) for a in plan.artifact.args
    )


def _same_domains(expected, observed):
    # Python tuple equality alone treats False/True as integer bounds 0/1.
    return (
        type(observed) is tuple
        and len(expected) == len(observed)
        and all(
            type(row) is tuple
            and len(row) == 3
            and all(
                type(value) is type(want) and value == want
                for value, want in zip(row, reference, strict=True)
            )
            for reference, row in zip(expected, observed, strict=True)
        )
    )


def validate_semantic_check(
    owner: str,
    file_path: str,
    plan: PreparedSemanticContract | PreparedTransition,
    obligations: tuple[VerificationObligation, ...],
    source_digest: str,
    check: SemanticCheck,
) -> None:
    """Reject misattributed or malformed evidence without running project code."""
    artifact = plan.artifact
    method, domains = _method_and_domains(plan)
    if (
        not isinstance(check, SemanticCheck)
        or check.manifest_path != owner
        or check.qualified_name != artifact.qualified_name
        or check.method != method
        or not _same_domains(domains, check.domains)
    ):
        raise ValueError("Invalid semantic target")
    ids = _rule_ids(artifact.contract)
    if type(obligations) is not tuple or len(obligations) != len(ids):
        raise ValueError("Incomplete semantic obligations")
    for prop, row in zip(ids, obligations, strict=True):
        if (
            not isinstance(row, VerificationObligation)
            or not row.required
            or row.scope != "artifact"
            or row.evidence_kind != "property"
            or row.rule != "property"
            or row.manifest_path != owner
            or row.file_path != file_path
            or row.artifact_kind != artifact.kind.value
            or row.qualified_name != artifact.qualified_name
            or row.signature != artifact.signature
            or row.property_id != prop
            or row.obligation_id != replace(row).obligation_id
        ):
            raise ValueError("Invalid semantic obligation identity")
    if check.obligation_ids != tuple(row.obligation_id for row in obligations):
        raise ValueError("Invalid semantic obligation order")

    evidence = check.evidence
    try:
        if file_path.endswith(".ts") and isinstance(plan, PreparedTransition):
            from .typescript_transition_evidence import (
                validate_typescript_transition_evidence,
                TypeScriptTransitionEvidence,
            )

            if type(evidence) is not TypeScriptTransitionEvidence:
                raise ValueError("Expected TypeScript transition evidence")
            validate_typescript_transition_evidence(plan, evidence)
        elif file_path.endswith(".ts") and method == "generated":
            from .typescript_generation import (
                validate_typescript_generated_evidence,
                TypeScriptGeneratedEvidence,
            )

            if (
                not isinstance(plan, PreparedSemanticContract)
                or type(evidence) is not TypeScriptGeneratedEvidence
            ):
                raise ValueError("Expected generated TypeScript evidence")
            validate_typescript_generated_evidence(plan, evidence)
        elif file_path.endswith(".ts"):
            from .typescript_evidence import (
                TypeScriptEvidence,
                validate_typescript_evidence,
            )

            if (
                not isinstance(plan, PreparedSemanticContract)
                or type(evidence) is not TypeScriptEvidence
            ):
                raise ValueError("Expected TypeScript evidence")
            validate_typescript_evidence(plan, evidence)
        elif (
            isinstance(plan, PreparedTransition)
            and type(evidence) is TransitionEvidence
        ):
            validate_transition_evidence(plan, evidence)
        elif (
            isinstance(plan, PreparedSemanticContract)
            and method == "generated"
            and type(evidence) is GeneratedEvidence
        ):
            validate_generated_evidence(plan, evidence)
        elif (
            isinstance(plan, PreparedSemanticContract)
            and method == "exhaustive"
            and type(evidence) is ExhaustiveEvidence
        ):
            validate_exhaustive_evidence(plan, evidence)
        else:
            raise ValueError("Invalid semantic evidence strategy")
    except (AttributeError, IndexError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Malformed semantic evidence") from exc
    if evidence.file_path != file_path or evidence.source_digest != source_digest:
        raise ValueError("Stale semantic source")
