"""Passive eligibility checks. Availability is established only by execution."""

from .semantic_contract import _validate_target
from .semantic_expressions import prepare_semantic_contract
from .transition_contract import prepare_transition
from .types import ArtifactKind, ArtifactSpec


def resolve_semantic_backend(
    file_path: str, artifact: ArtifactSpec, evidence_kind: str
) -> str | None:
    """Resolve a declared production callable without inspecting project code."""
    if artifact.kind not in (ArtifactKind.FUNCTION, ArtifactKind.METHOD):
        return None
    try:
        if (
            evidence_kind == "property"
            and isinstance(file_path, str)
            and file_path.endswith(".ts")
        ):
            from .typescript_contract import (
                prepare_typescript_contract,
                prepare_typescript_transition,
            )

            if artifact.contract and artifact.contract.state:
                prepare_typescript_transition(file_path, artifact)
            else:
                prepare_typescript_contract(file_path, artifact)
            return "typescript"
        _validate_target(file_path)
        if evidence_kind in ("runtime", "knockout"):
            return "python"
        if evidence_kind != "property" or artifact.contract is None:
            return None
        if artifact.contract.mode == "transition":
            prepare_transition(artifact)
        else:
            prepare_semantic_contract(artifact)
    except (TypeError, ValueError):
        return None
    return "python"
