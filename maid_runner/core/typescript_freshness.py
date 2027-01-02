"""Passive TypeScript identity checks. Never resolve paths from saved inventory."""

from pathlib import Path

from .semantic_contract import semantic_contract_digest
from .semantic_expressions import PreparedSemanticContract
from .typescript_evidence import (
    TypeScriptEvidence,
    _VERSION,
    validate_typescript_evidence,
)
from .typescript_program import _node, _snapshot, _sha, _read_json
from .typescript_worker import _WORKER


def _current_inputs(root, path, plan):
    try:
        snapshot = _snapshot(root.resolve(), path, _node())
        extra = ()
        protocol = _VERSION
        if plan.artifact.contract.state:
            from .typescript_transition_evidence import _PROTOCOL as protocol
        elif plan.artifact.contract.strategy == "generated":
            from .typescript_generation import _PROTOCOL, _generator_inputs

            extra = _generator_inputs()
            protocol = _PROTOCOL
        return tuple(
            sorted(
                (
                    *snapshot,
                    *extra,
                    ("@contract", semantic_contract_digest(plan.artifact)),
                    ("@worker", _sha(_WORKER.read_bytes())),
                    ("@protocol", _sha(protocol.encode())),
                )
            )
        )
    except (OSError, RuntimeError, ValueError):
        return None


def typescript_evidence_is_current(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    evidence: TypeScriptEvidence,
) -> bool:
    """Compare current trusted inputs without loading Node or running a target."""
    if (
        type(evidence) is not TypeScriptEvidence
        or file_path != evidence.file_path
        or not evidence.complete
    ):
        return False
    try:
        validate_typescript_evidence(plan, evidence)
    except (ValueError, TypeError, AttributeError):
        return False
    return _execution_matches(project_root, file_path, plan, evidence)


def _execution_matches(project_root, file_path, plan, evidence):
    """Compare the provenance of a validated result, including a failed attempt."""
    try:
        inputs = _current_inputs(project_root, file_path, plan)
        if inputs is None or inputs != evidence.input_digests:
            return False
        # The package version is an independent local fact, even if a saved
        # report has internally consistent execution and envelope digests.
        key = "node_modules/typescript/package.json"
        package = project_root.resolve() / key
        if package.resolve() != package or not package.is_file():
            return False
        raw = package.read_bytes()
        return (
            _sha(raw) == dict(inputs)[key]
            and _read_json(raw).get("version") == evidence.compiler_version
        )
    except (ValueError, TypeError, AttributeError, OSError, RuntimeError, KeyError):
        return False
