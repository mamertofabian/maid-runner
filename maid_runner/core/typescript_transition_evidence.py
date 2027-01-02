"""Finite native object checks with private observations and public counts."""

from dataclasses import dataclass
from pathlib import Path

from .semantic_contract import semantic_contract_digest
from .semantic_execution import _require
from .transition_contract import PreparedTransition, _rule_ids
from .transition_execution import (
    TransitionEvidence,
    TransitionProperty,
    _empty,
    _rule_labels,
)
from .typescript_contract import prepare_typescript_transition
from .typescript_evidence import _eligible, _judge, _publish, _validate_counts
from .typescript_program import (
    _deadline,
    _remaining,
    _sha,
    resolve_typescript_transition_program,
)
from .typescript_worker import _WORKER, _check_program, _transition_cases

_PROTOCOL = "typescript-transition-v1"


@dataclass(frozen=True)
class TypeScriptTransitionEvidence(TransitionEvidence):
    execution_digest: str | None
    emit_digest: str | None
    backend_version: str
    runtime_version: str | None
    compiler_version: str | None
    input_digests: tuple[tuple[str, str], ...]


def _binding(path, plan):
    _require(
        isinstance(plan, PreparedTransition)
        and prepare_typescript_transition(path, plan.artifact) == plan
        and Path(path).as_posix() == path
    )


def _public(plan, raw, program=None, worker=None):
    return _publish(plan, raw, program, worker, TypeScriptTransitionEvidence, _PROTOCOL)


def _validate_lookups(path, inputs):
    """Check statically known NodeNext exclusions without reading any paths."""
    source = Path(path)
    absent = {
        source.with_suffix(s).as_posix()
        for s in (".js", ".mjs", ".cjs", ".jsx", ".d.ts")
    }
    absent.update(
        (folder / name).as_posix()
        for folder in source.parents
        if folder != Path(".")
        for name in ("tsconfig.json", "package.json")
    )
    compiler = "node_modules/typescript"
    libraries = [
        v
        for k, v in inputs.items()
        if Path(k).parent == Path(compiler) / "lib"
        and Path(k).name.startswith("lib")
        and k.endswith(".d.ts")
    ]
    _require(libraries and "absent" not in libraries)
    absent.update(
        compiler + s
        for s in (".js", ".json", ".node", "/bin/package.json", "/lib/package.json")
    )
    present = {
        k for k in inputs if k.startswith("@lookup/") and k != path and k not in absent
    }
    _require(0 < len(present) <= len(inputs) and len(present) % 2 == 0)
    lookups = {
        f"@lookup/{i}/{scope}"
        for i in range(len(present) // 2)
        for scope in ("@typescript/lib-*", "@types/typescript__lib-*")
    }
    _require(
        lookups == present and all(inputs.get(k) == "absent" for k in absent | lookups)
    )
    _require(inputs.get("@bin/tsc") in ("absent", inputs[compiler + "/bin/tsc"]))


def _validate_rules(plan, rows, violating):
    counts = {row.property_id: row.violations for row in rows}
    fields = plan.artifact.contract.state.fields
    paths = plan.slot_names[plan._offset : plan._offset + len(fields)]
    dependencies = {k: set(_rule_labels(plan, k)) for k in counts if k != "state-shape"}
    first_failed_on_throw = set()
    missing = set()
    for row in rows:
        labels = row.affected_fields
        _require(type(labels) is tuple and all(type(s) is str for s in labels))
        if not row.violations:
            _require(not labels)
        elif row.property_id == "state-shape":
            _require(labels == tuple(p for p in paths if p in labels))
            missing.update(labels)
        else:
            expected = _rule_labels(plan, row.property_id)
            if expected and not labels:
                first_failed_on_throw.add(row.property_id)
            else:
                _require(labels == expected)

    # Count mandatory overlaps once. A throw fails every property. A bad
    # return fails every result-dependent check. The first invalid snapshot
    # fails all rules that need any of the unavailable fields.
    upper = sum(counts.values())
    must_throw = bool(first_failed_on_throw)
    if must_throw:
        _require(all(r.violations > int(bool(r.affected_fields)) for r in rows))
        upper -= len(rows) - 1
    returns = {k for k, labels in dependencies.items() if "result" in labels}
    labeled = {r.property_id for r in rows if r.affected_fields}
    if labeled:
        # All labeled first failures precede the first exception, and
        # therefore cannot have failed a rule first broken by that throw.
        for k in first_failed_on_throw:
            _require(counts[k] < violating)
    for k in returns:
        _require(counts[k] >= counts["return-shape"])
        if "return-shape" in labeled:
            _require(k in labeled)
        elif counts["return-shape"] and k in labeled:
            # The first bad return was a throw. A labeled failure of a
            # dependent must precede it, on a separate valid return.
            _require(counts[k] > counts["return-shape"])
    bad_results = counts["return-shape"] - int(must_throw)
    upper -= bad_results * (len(returns) - 1)
    affected = {k for k, labels in dependencies.items() if labels & missing}
    _require(affected <= labeled)
    for k in affected:
        _require(counts[k] > int(must_throw))
    # Several field-dependent failures might already coincide on a bad return.
    if bad_results and affected & returns:
        upper -= 1 + len(affected - returns)
    else:
        upper -= len(affected)
    _require(violating <= upper)


def _validate(plan, e, deadline=None):
    _require(type(e) is TypeScriptTransitionEvidence and e.backend_version == _PROTOCOL)
    _binding(e.file_path, plan)
    _require(
        e.function_name == plan.artifact.name
        and e.contract_digest == semantic_contract_digest(plan.artifact)
    )
    _require(type(e.complete) is bool and e.candidates == plan.candidate_count)
    _require(
        type(e.properties) is tuple
        and all(
            type(row) is TransitionProperty and row.first_failure is None
            for row in e.properties
        )
    )
    _require(
        tuple(r.property_id for r in e.properties) == _rule_ids(plan.artifact.contract)
    )
    _validate_counts(plan, e, deadline, _PROTOCOL)
    _validate_rules(plan, e.properties, e.violating)
    if e.execution_digest is not None:
        _validate_lookups(e.file_path, dict(e.input_digests))


def validate_typescript_transition_evidence(
    plan: PreparedTransition, evidence: TypeScriptTransitionEvidence
) -> None:
    """Validate reported counts and identities without running the target."""
    _validate(plan, evidence)


def run_typescript_transition_check(
    project_root: Path,
    file_path: str,
    plan: PreparedTransition,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TypeScriptTransitionEvidence:
    """Judge every eligible input on a fresh object or withhold incomplete results."""
    deadline = _deadline(timeout_seconds, output_limit_bytes)
    _binding(file_path, plan)
    root = project_root.resolve()
    path = root / file_path
    digest = "unavailable"
    program = worker = None
    try:
        if path.resolve() == path and path.is_file() and path.stat().st_size <= 65536:
            digest = _sha(path.read_bytes())
        resolved = resolve_typescript_transition_program(
            root, file_path, plan, _remaining(deadline), output_limit_bytes
        )
        worker = _sha(_WORKER.read_bytes())
        _require(digest == resolved.source_digest)
        program = resolved
        base = _empty(plan, file_path, digest, "unsupported-target")
        cases = tuple(_eligible(plan, deadline))
        observations = (
            _transition_cases(root, program, plan, cases, deadline, output_limit_bytes)
            if cases
            else ()
        )
        raw = _judge(plan, base, cases, observations, deadline)
        evidence = _public(plan, raw, program, worker)
        _validate(plan, evidence, deadline)
        _check_program(root, program)
        if worker != _sha(_WORKER.read_bytes()):
            raise OSError("Worker changed")
        _remaining(deadline)
        if (
            raw.status == "failed"
            and plan.artifact.contract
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
    except (OSError, TypeError, ValueError):
        reason = "worker-error"
    failed = _public(plan, _empty(plan, file_path, digest, reason), program, worker)
    validate_typescript_transition_evidence(plan, failed)
    return failed


def _observe_selected(root, program, plan, prior, key, deadline, limit):
    """Observe one authorized input and evaluate only the selected current rule."""
    from .transition_execution import TransitionObservation, _reason
    from .transition_contract import _failed_rules, _flatten

    inputs = _flatten(plan, prior.initial, prior.arguments)
    ((result, final, error),) = _transition_cases(
        root, program, plan, (inputs,), deadline, limit
    )
    if error == "exception":
        failures = (key,)
    elif error == "invalid-structure" and key == "state-shape":
        failures = (key,)
    else:
        failures = _failed_rules(
            plan, prior.initial, prior.arguments, final, result, selected=key
        )
    reason = (error or _reason(final, result, failures)) if failures else "satisfied"
    return TransitionObservation(
        prior.initial, prior.arguments, final, result, reason, failures
    )
