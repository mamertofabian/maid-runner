"""Evaluate an immutable requirement plan against independently collected observations."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace

from .result import VerificationResult, VerificationStageResult
from .verification_requirements import VerificationRequirement


@dataclass(frozen=True)
class RequirementVerdict:
    success: bool
    unmet: tuple[VerificationRequirement, ...]


@dataclass(frozen=True)
class _RequirementFailure:
    """Keep the verdict's failing IDs available to all reporting consumers."""

    obligation_id: str
    rule: str
    status: str

    def __str__(self) -> str:
        return f"{self.rule} {self.status} {self.obligation_id}"


def _identity_matches(planned, actual):
    observation = actual.obligation
    return (
        replace(
            actual,
            obligation=replace(
                observation,
                status=planned.obligation.status,
                source=planned.obligation.source,
                diagnostic=planned.obligation.diagnostic,
            ),
        )
        == planned
    )


def evaluate_verification_requirements(
    result: VerificationResult,
) -> RequirementVerdict:
    """Gate the plan, never the subset that happened to return evidence."""
    plans = defaultdict(list)
    observations = defaultdict(list)
    for entry in result.expected_requirements:
        plans[entry.obligation.obligation_id].append(entry)
    for entry in result.requirements:
        observations[entry.obligation.obligation_id].append(entry)
    unmet = []
    for key in sorted(plans.keys() | observations.keys()):
        expected = plans[key]
        seen = observations[key]
        owner = (expected or seen)[0]
        if not seen and len(expected) == 1 and not owner.obligation.required:
            continue
        if (
            len(expected) != 1
            or len(seen) != 1
            or not _identity_matches(owner, seen[0])
        ):
            unmet.append(
                replace(
                    owner,
                    obligation=replace(
                        owner.obligation,
                        status="inconclusive",
                        source="verification",
                        diagnostic="Missing or inconsistent evidence",
                    ),
                )
            )
        elif owner.obligation.required and seen[0].obligation.status != "satisfied":
            unmet.append(seen[0])
    return RequirementVerdict(
        not unmet and all(stage.success for stage in result.stages), tuple(unmet)
    )


def apply_verification_requirements(result: VerificationResult) -> VerificationResult:
    """Publish the same normalized inventory to every stage-based consumer."""
    if not result.expected_requirements and not result.requirements:
        return result
    verdict = evaluate_verification_requirements(result)
    if not verdict.unmet:
        return result

    # A duplicate success must not mask an inconsistent or absent observation.
    inventory = {item.obligation.obligation_id: item for item in result.requirements}
    inventory.update((item.obligation.obligation_id, item) for item in verdict.unmet)
    messages = tuple(
        _RequirementFailure(
            row.obligation.obligation_id, row.obligation.rule, row.obligation.status
        )
        for row in verdict.unmet
    )
    stage = VerificationStageResult("requirements", False, _errors=messages)
    return replace(
        result,
        stages=(*result.stages, stage),
        requirements=tuple(inventory[k] for k in sorted(inventory)),
    )
