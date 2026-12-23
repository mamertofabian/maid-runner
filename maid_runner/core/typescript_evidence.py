"""Private finite judgement and public count-only TypeScript evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace
import itertools
from pathlib import Path
import re

from .transition_contract import PreparedTransition
from . import transition_execution as transition
from .semantic_contract import semantic_contract_digest
from .semantic_execution import (
    ExhaustiveEvidence,
    PropertyEvidence,
    _domain_values,
    _empty,
    _require,
    _validate_exhaustive,
)
from .semantic_expressions import PreparedSemanticContract, accepts_semantic_inputs
from .semantic_invocation import _prepare_cases
from .typescript_contract import prepare_typescript_contract
from .typescript_program import (
    _deadline,
    _remaining,
    _identity,
    _sha,
    resolve_typescript_program,
)
from .typescript_worker import _WORKER, _check_program, run_typescript_cases

_VERSION = "typescript-v1"
_DIGEST = re.compile("sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class TypeScriptEvidence(ExhaustiveEvidence):
    execution_digest: str | None
    emit_digest: str | None
    backend_version: str
    runtime_version: str | None
    compiler_version: str | None
    input_digests: tuple[tuple[str, str], ...]


def _binding(path, plan):
    if (
        not isinstance(plan, PreparedSemanticContract)
        or plan.artifact.contract is None
        or plan.artifact.contract.strategy != "exhaustive"
        or prepare_typescript_contract(path, plan.artifact) != plan
        or Path(path).as_posix() != path
    ):
        raise ValueError("Invalid TypeScript binding")


def _eligible(plan, deadline=None):
    mutable = isinstance(plan, PreparedTransition)
    domains = plan._domains if mutable else _domain_values(plan)
    accepts = transition._accepts if mutable else accepts_semantic_inputs
    for i, case in enumerate(itertools.product(*domains)):
        if deadline is not None and i % 256 == 0:
            _remaining(deadline)
        if accepts(plan, case):
            yield case


def _fingerprint(plan, e):
    art = plan.artifact
    return _identity(
        e.file_path,
        art.name,
        tuple(a.type for a in art.args),
        art.returns,
        e.input_digests,
        e.runtime_version,
        e.compiler_version,
        e.emit_digest,
    )


def _public(plan, raw, program=None, worker=None):
    return _publish(plan, raw, program, worker, TypeScriptEvidence, _VERSION)


def _publish(plan, raw, program, worker, evidence_type, version):
    clean = replace(
        raw, properties=tuple(replace(p, first_failure=None) for p in raw.properties)
    )
    if program is None:
        return evidence_type(
            **vars(clean),
            execution_digest=None,
            emit_digest=None,
            backend_version=version,
            runtime_version=None,
            compiler_version=None,
            input_digests=(),
        )
    e = evidence_type(
        **vars(clean),
        execution_digest=None,
        emit_digest=program.emit_digest,
        backend_version=version,
        runtime_version=program.runtime_version,
        compiler_version=program.compiler_version,
        input_digests=tuple(
            sorted(
                (
                    *program.input_digests,
                    ("@worker", worker),
                    ("@protocol", _sha(version.encode())),
                )
            )
        ),
    )
    return replace(e, execution_digest=_fingerprint(plan, e))


def _check_identity(plan, e, protocol=_VERSION):
    _require(type(e.input_digests) is tuple and 0 < len(e.input_digests) <= 2048)
    for pair in e.input_digests:
        _require(
            type(pair) is tuple
            and len(pair) == 2
            and all(type(v) is str and v for v in pair)
        )
        _require(
            pair[1] == "absent"
            or _DIGEST.fullmatch(pair[1])
            or (pair[0] == "@contract" and pair[1] == e.contract_digest)
        )
    inputs = dict(e.input_digests)
    _require(tuple(sorted(inputs.items())) == e.input_digests)
    _require(
        inputs.get(e.file_path) == e.source_digest
        and _DIGEST.fullmatch(e.source_digest)
    )
    _require(
        inputs.get("@contract") == e.contract_digest
        and inputs.get("@protocol") == _sha(protocol.encode())
    )
    for key in (
        "@worker",
        "@bridge",
        "@node",
        "@location",
        "@path",
        "package.json",
        "tsconfig.json",
        "node_modules/typescript/lib/typescript.js",
        "node_modules/typescript/package.json",
        "node_modules/typescript/bin/tsc",
        "node_modules/typescript/lib/tsc.js",
        "node_modules/typescript/lib/_tsc.js",
    ):
        _require(_DIGEST.fullmatch(inputs.get(key, "")))
    _require(re.fullmatch(r"v(?:22|24|26)\.\d+\.\d+", e.runtime_version or ""))
    _require(re.fullmatch(r"5\.9\.\d+", e.compiler_version or ""))
    _require(
        _DIGEST.fullmatch(e.emit_digest or "")
        and e.execution_digest == _fingerprint(plan, e)
    )


def validate_typescript_evidence(
    plan: PreparedSemanticContract, evidence: TypeScriptEvidence
) -> None:
    """Check shape and arithmetic independently. Historical counts do not prove execution."""
    _validate_public(plan, evidence)


def _validate_public(plan, e, deadline=None):
    _require(type(e) is TypeScriptEvidence and e.backend_version == _VERSION)
    _binding(e.file_path, plan)
    contract = plan.artifact.contract
    if contract is None:
        raise ValueError("Missing semantic contract")
    _require(
        e.function_name == plan.artifact.name
        and e.contract_digest == semantic_contract_digest(plan.artifact)
    )
    _require(type(e.complete) is bool and e.candidates == plan.candidate_count)
    _require(
        type(e.properties) is tuple
        and all(
            type(p) is PropertyEvidence and p.first_failure is None
            for p in e.properties
        )
    )
    _require(
        tuple(p.property_id for p in e.properties)
        == tuple(sorted(p.id for p in contract.ensures))
    )
    _validate_counts(plan, e, deadline, _VERSION)


def _validate_counts(plan, e, deadline, protocol):
    counts = tuple(p.violations for p in e.properties)
    _require(
        all(
            type(x) is int and x >= 0
            for x in (
                e.candidates,
                e.excluded,
                e.eligible,
                e.checked,
                e.passed,
                e.violating,
                *counts,
            )
        )
    )
    _require(
        e.checked == e.eligible == e.passed + e.violating
        and max(counts) <= e.violating <= sum(counts)
    )
    if not e.complete:
        _require(e.checked == e.excluded == 0)
        _require(
            (e.status, e.diagnostic)
            in (
                ("unsupported", "unsupported-target"),
                ("inconclusive", "worker-error"),
                ("inconclusive", "stale"),
                ("inconclusive", "predicate-overflow"),
            )
        )
        # Only compiled programs can reach the predicate interpreter.
        # Profile rejection occurs before a program is available.
        if e.execution_digest is None:
            _require(e.diagnostic != "predicate-overflow")
            _require(
                e.input_digests == ()
                and e.emit_digest is None
                and e.runtime_version is None
                and e.compiler_version is None
            )
            _require(
                e.source_digest == "unavailable"
                or type(e.source_digest) is str
                and _DIGEST.fullmatch(e.source_digest)
            )
            return
    _require(e.status != "unsupported")
    try:
        _check_identity(plan, e, protocol)
    except (TypeError, AttributeError) as exc:
        raise ValueError("Invalid evidence identity") from exc
    if e.complete:
        try:
            eligible = sum(1 for _ in _eligible(plan, deadline))
        except OverflowError:
            raise ValueError("Invalid eligibility") from None
        _require(e.checked == eligible and e.excluded + eligible == e.candidates)
        if eligible:
            _require(
                e.diagnostic is None
                and e.status == ("failed" if e.violating else "satisfied")
            )
        else:
            _require(e.status == "inconclusive" and e.diagnostic == "empty-domain")


def _judge(plan, base, cases, results, deadline):
    _require(type(results) is tuple and len(results) == len(cases))
    position = 0

    def observe(inputs):
        nonlocal position
        if position % 256 == 0:
            _remaining(deadline)
        _require(position < len(cases))
        case = cases[position]
        _require(
            type(case) is tuple
            and len(case) == len(inputs)
            and all(
                type(actual) is type(expected) and actual == expected
                for actual, expected in zip(case, inputs, strict=True)
            )
        )
        result = results[position]
        position += 1
        return result if isinstance(plan, PreparedTransition) else (result, (), None)

    def checkpoint():
        _remaining(deadline)

    evaluate = _prepare_cases(plan, base, checkpoint=checkpoint)
    raw = evaluate(observe, lambda _: None)
    _require(
        type(raw)
        is (
            transition.TransitionEvidence
            if isinstance(plan, PreparedTransition)
            else ExhaustiveEvidence
        )
    )
    if raw.diagnostic == "predicate-overflow":
        raise OverflowError
    _require(raw.complete and position == len(cases))
    if isinstance(plan, PreparedTransition):
        transition._validate_transition(plan, raw, checkpoint=checkpoint)
    else:
        _validate_exhaustive(plan, raw, checkpoint=checkpoint)
    return raw


def run_typescript_check(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TypeScriptEvidence:
    """Run one fresh bounded check. Never publish partial results or input values."""
    deadline = _deadline(timeout_seconds, output_limit_bytes)
    _binding(file_path, plan)
    root = project_root.resolve()
    path = root / file_path
    digest = "unavailable"
    program = None
    worker = None
    reason = "worker-error"
    try:
        if path.resolve() == path and path.is_file() and path.stat().st_size <= 65536:
            digest = _sha(path.read_bytes())
        resolved = resolve_typescript_program(
            root, file_path, plan, _remaining(deadline), output_limit_bytes
        )
        worker = _sha(_WORKER.read_bytes())
        _require(digest == resolved.source_digest)
        program = resolved
        base = _empty(plan, file_path, digest, "unsupported-target")
        cases = tuple(_eligible(plan, deadline))
        results = (
            run_typescript_cases(
                root, program, cases, _remaining(deadline), output_limit_bytes
            )
            if cases
            else ()
        )
        raw = _judge(plan, base, cases, results, deadline)
        evidence = _public(plan, raw, program, worker)
        _validate_public(plan, evidence, deadline)
        _check_program(root, program)
        if worker != _sha(_WORKER.read_bytes()):
            raise OSError("Worker changed")
        _remaining(deadline)
        if (
            raw.status == "failed"
            and plan.artifact.contract is not None
            and plan.artifact.contract.counterexample_inputs
        ):
            from .typescript_counterexamples import _remember

            _remember(
                plan,
                evidence,
                program,
                {
                    p.property_id: p.first_failure
                    for p in raw.properties
                    if p.first_failure
                },
            )
        return evidence
    except RuntimeError:
        reason = "unsupported-target" if program is None else "stale"
    except OverflowError:
        reason = "predicate-overflow"
    except (OSError, ValueError, TypeError):
        reason = "worker-error"
    failed = _public(plan, _empty(plan, file_path, digest, reason), program, worker)
    validate_typescript_evidence(plan, failed)
    return failed
