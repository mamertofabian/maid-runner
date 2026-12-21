"""Supervised finite-domain verification for trusted Python projects.

The worker isolates imports and bounds output and lifetime. It is not a sandbox.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.machinery
import importlib.util
import inspect
import itertools
import json
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from ._test_command_execution import _descendant_ownership_supported, _run_test_command
from .manifest import _artifact_to_dict, _parse_artifact
from .semantic_contract import _validate_target, semantic_contract_digest
from .semantic_expressions import (
    PreparedSemanticContract,
    accepts_semantic_inputs,
    failed_postconditions,
    prepare_semantic_contract,
)

_LIMIT = 256 * 1024
_INTERRUPTED = {
    "interrupted",
    "timeout",
    "output-limit",
    "worker-error",
    "predicate-overflow",
    "stale",
    "invalid-evidence",
}
_UNAVAILABLE = {"unsupported-target", "supervision-unavailable"}


@dataclass(frozen=True)
class SemanticWitness:
    inputs: tuple[int | bool, ...]
    actual: int | bool | None
    reason: str


@dataclass(frozen=True)
class PropertyEvidence:
    property_id: str
    violations: int
    first_failure: SemanticWitness | None


@dataclass(frozen=True)
class ExhaustiveEvidence:
    file_path: str
    function_name: str
    contract_digest: str
    source_digest: str
    candidates: int
    eligible: int
    excluded: int
    checked: int
    passed: int
    violating: int
    complete: bool
    status: str
    diagnostic: str | None
    properties: tuple[PropertyEvidence, ...]


def _require(condition):
    if not condition:
        raise ValueError("Invalid exhaustive evidence")


def _domain_values(plan):
    domains = {
        d.parameter: range(d.minimum, d.maximum + 1)
        for d in plan.artifact.contract.domains
    }
    return tuple(domains.get(a.name, (False, True)) for a in plan.artifact.args)


def _witness_failures(plan, witness):
    _require(isinstance(witness, SemanticWitness))
    try:
        _require(accepts_semantic_inputs(plan, witness.inputs))
        if witness.reason == "violation":
            return failed_postconditions(plan, witness.inputs, witness.actual)
        _require(
            witness.actual is None
            and witness.reason
            in ("exception", "wrong-result-type", "result-out-of-range")
        )
        return tuple(p.id for p in plan.artifact.contract.ensures)
    except OverflowError:
        raise ValueError("Overflow in semantic witness") from None


def validate_exhaustive_evidence(
    plan: PreparedSemanticContract, evidence: ExhaustiveEvidence
) -> None:
    """Check structural and witness invariants without importing the target."""
    if (
        plan.artifact.contract.mode != "pure"
        or plan.artifact.contract.strategy != "exhaustive"
    ):
        raise ValueError("Expected exhaustive contract")
    _require(isinstance(evidence, ExhaustiveEvidence))
    _validate_finite(
        plan,
        evidence,
        PropertyEvidence,
        sorted(r.id for r in plan.artifact.contract.ensures),
        _domain_values(plan),
        accepts_semantic_inputs,
        _scalar_observation,
    )


def _scalar_observation(plan, w):
    failures = _witness_failures(plan, w)
    return w.inputs, failures


def _validate_finite(plan, e, property_type, ids, domains, accepts, observe):
    """Check prefix accounting, first-witness order and residual union bounds."""
    _require(type(e.complete) is bool)
    _require(
        _validate_target(e.file_path) == e.file_path
        and e.function_name == plan.artifact.name
    )
    _require(e.contract_digest == semantic_contract_digest(plan.artifact))
    _require(
        isinstance(e.source_digest, str)
        and re.fullmatch("sha256:[0-9a-f]{64}", e.source_digest)
    )
    _require(
        isinstance(e.properties, tuple)
        and all(isinstance(r, property_type) for r in e.properties)
    )
    ids = list(ids)
    _require([r.property_id for r in e.properties] == ids)
    counts = [r.violations for r in e.properties]
    _require(
        all(
            type(n) is int and n >= 0
            for n in (
                e.candidates,
                e.eligible,
                e.excluded,
                e.checked,
                e.passed,
                e.violating,
                *counts,
            )
        )
    )
    _require(
        e.candidates == plan.candidate_count and e.eligible + e.excluded <= e.candidates
    )
    _require(e.checked == e.eligible and e.passed + e.violating == e.checked)
    _require(max(counts) <= e.violating <= sum(counts))
    _require(e.diagnostic is None or isinstance(e.diagnostic, str))
    if e.complete:
        _require(e.eligible + e.excluded == e.candidates)
        if e.eligible:
            _require(
                e.diagnostic is None
                and e.status == ("failed" if e.violating else "satisfied")
            )
        else:
            _require(e.status == "inconclusive" and e.diagnostic == "empty-domain")
    elif e.status == "unsupported":
        _require(e.diagnostic in _UNAVAILABLE and not e.checked and not e.excluded)
    else:
        _require(e.status == "inconclusive" and e.diagnostic in _INTERRUPTED)
    witnesses = {}
    first = {}
    remaining = dict(zip(ids, counts))
    for rule in e.properties:
        w = rule.first_failure
        _require((w is not None) == bool(rule.violations))
        if w is None:
            continue
        inputs, failures = observe(plan, w)
        _require(rule.property_id in failures)
        _require(witnesses.setdefault(inputs, (w, failures)) == (w, failures))
        first[rule.property_id] = inputs

    # Check the classified prefix only. Re-evaluate predicates in the bounded
    # interpreter, never the target. Every known tuple constrains all rules.
    if not plan.artifact.contract.requires and not witnesses:
        _require(not e.excluded)
        return
    prefix = itertools.islice(itertools.product(*domains), e.checked + e.excluded)
    eligible = 0
    observed = set()
    slots = {}
    try:
        for inputs in prefix:
            if not accepts(plan, inputs):
                continue
            eligible += 1
            if inputs not in witnesses:
                continue
            observed.add(inputs)
            for key in witnesses[inputs][1]:
                _require(key in first and first[key] <= inputs)
                remaining[key] -= 1
                if first[key] == inputs:
                    slots[key] = eligible - len(observed)
    except OverflowError:
        raise ValueError("Invalid eligibility prefix") from None
    _require(eligible == e.checked and len(observed) == len(witnesses))
    unknown = eligible - len(observed)
    for key, count in remaining.items():
        _require(0 <= count <= unknown - slots.get(key, 0))
    residual = e.violating - len(observed)
    _require(max(remaining.values()) <= residual <= sum(remaining.values()))
    # At any first witness, only rules already seen can cover earlier
    # unwitnessed slots. Later failures must share the remaining suffix.
    for cut in set(slots.values()):
        earlier = sum(remaining[key] for key, start in slots.items() if start < cut)
        _require(residual <= earlier + (unknown - cut))


def _empty(plan, path, digest, reason):
    return ExhaustiveEvidence(
        path,
        plan.artifact.name,
        semantic_contract_digest(plan.artifact),
        digest,
        plan.candidate_count,
        0,
        0,
        0,
        0,
        0,
        False,
        "unsupported" if reason in _UNAVAILABLE else "inconclusive",
        reason,
        tuple(
            PropertyEvidence(k, 0, None)
            for k in sorted(r.id for r in plan.artifact.contract.ensures)
        ),
    )


def _source_digest(source):
    return "sha256:" + hashlib.sha256(source).hexdigest()


def _load_function(source, path, plan):
    """Require one undecorated direct definition and its actual code object."""
    name = plan.artifact.name
    tree = ast.parse(source, filename=str(path))
    definitions = [
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name
    ]
    if len(definitions) != 1 or definitions[0].decorator_list:
        return None
    code = compile(tree, str(path), "exec", dont_inherit=True)
    # Use the same absolute import root as a project launched from its root.
    # find_spec imports parent packages, which may themselves import the target.
    root = Path.cwd()
    parts = path.relative_to(root).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    module_name = ".".join(parts)
    spec = importlib.util.find_spec(module_name)
    if spec is None or spec.origin != str(path) or module_name in sys.modules:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    # Only trusted project source is run here. Contract expressions are
    # interpreted separately and never interpolated into Python source.
    exec(code, module.__dict__)
    if sys.modules.get(module_name) is not module:
        return None
    if len(parts) > 1:
        setattr(sys.modules[".".join(parts[:-1])], parts[-1], module)
    target = module.__dict__.get(name)
    if (
        not inspect.isfunction(target)
        or not any(target.__code__ is c for c in code.co_consts)
        or target.__code__.co_firstlineno != definitions[0].lineno
    ):
        return None
    if target.__code__.co_flags & (
        inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR
    ):
        return None
    if plan.artifact.contract.state:
        # Signature inspection can evaluate deferred annotations on Python 3.14.
        # The direct function's positional slots also ignore a spoofed __signature__.
        actual = target.__code__
        if (
            actual.co_kwonlyargcount
            or actual.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS)
            or target.__defaults__
            or actual.co_varnames[: actual.co_argcount]
            != tuple(a.name for a in plan.artifact.args)
        ):
            return None
        return target
    params = inspect.signature(target, follow_wrapped=False).parameters
    if list(params) != [a.name for a in plan.artifact.args] or any(
        p.kind not in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        or p.default is not p.empty
        for p in params.values()
    ):
        return None
    return target


def _observe(plan, target, inputs):
    try:
        result = target(*inputs)
    except Exception:
        return None, "exception", None
    try:
        failed = failed_postconditions(plan, inputs, result)
    except ValueError as exc:
        if str(exc) not in ("wrong-result-type", "result-out-of-range"):
            raise
        return None, str(exc), None
    return result, "violation", failed


def _enumerate(plan, target, base, save, transition, fixture=None):

    domains = plan._domains if fixture is not None else _domain_values(plan)
    accepts = transition._accepts if fixture is not None else accepts_semantic_inputs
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
            if fixture is not None:
                witness = transition._observe(plan, target, fixture, inputs)
                failed = witness.failed_ids
            else:
                actual, reason, failed = _observe(plan, target, inputs)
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
                rows[key] = replace(
                    old,
                    violations=old.violations + 1,
                    first_failure=old.first_failure or witness,
                )
                if fixture is not None and old.first_failure is None:
                    rows[key] = replace(
                        rows[key],
                        affected_fields=transition._affected(plan, key, witness),
                    )
            if first or checked % 1024 == 0:
                save(report(False, "interrupted"))
    return report(True, None if checked else "empty-domain")


def _project_imports(startup_modules):
    """Remove worker-only cache entries that would hide project modules."""
    root = str(Path.cwd())
    sys.path.insert(0, root)
    for name in sys.modules.keys() - startup_modules:
        if "." in name:
            continue
        loaded = getattr(sys.modules.get(name), "__spec__", None)
        if loaded and loaded.origin in ("built-in", "frozen"):
            continue
        local = importlib.machinery.PathFinder.find_spec(name, [root])
        if local and local.origin and (not loaded or local.origin != loaded.origin):
            # Cached importers can retain references to a shadowed module even
            # after eviction. Reset the worker-only cache in this child process.
            for cached in sys.modules.keys() - startup_modules:
                del sys.modules[cached]
            break


def _worker(request, response, startup_modules):
    data = json.loads(Path(request).read_bytes())
    from .transition_contract import prepare_transition
    from . import transition_execution as transition

    artifact = _parse_artifact(data["artifact"])
    mutable = artifact.contract.mode == "transition"
    plan = (
        prepare_transition(artifact) if mutable else prepare_semantic_contract(artifact)
    )
    path = Path(data["path"]).absolute()
    _require(path.resolve() == path)
    source = path.read_bytes()
    from . import generated_evidence as generated

    sampled = "inputs" not in data and plan.artifact.contract.strategy == "generated"
    empty = generated._empty_generated if sampled else _empty
    if mutable:
        empty = transition._empty
    base = empty(plan, data["path"], _source_digest(source), "unsupported-target")

    def save(report):
        encoded = json.dumps(asdict(report), separators=(",", ":")).encode()
        if len(encoded) > _LIMIT:
            raise ValueError
        tmp = Path(response).with_suffix(".tmp")
        tmp.write_bytes(encoded)
        tmp.replace(response)

    if base.source_digest != data["digest"]:
        save(replace(base, status="inconclusive", diagnostic="stale"))
        return
    _project_imports(startup_modules)
    if mutable:
        if "inputs" in data:
            inputs = tuple(data["inputs"])
            _require(transition._accepts(plan, inputs))
        target = _load_function(source, path, plan)
        if target is None:
            return save(base)
        try:
            cls = transition._fixture(plan, target)
            if "inputs" in data:
                return save(transition._observe(plan, target, cls, inputs))
            return save(_enumerate(plan, target, base, save, transition, cls))
        except transition._Unsupported:
            return save(base)
    if "inputs" in data:
        inputs = tuple(data["inputs"])
        if not accepts_semantic_inputs(plan, inputs):
            raise ValueError
        target = _load_function(source, path, plan)
        if target is None:
            raise ValueError
        value, reason, failed = _observe(plan, target, inputs)
        save(
            SemanticWitness(
                inputs, value, reason if failed is None or failed else "satisfied"
            )
        )
        return
    if sampled:
        generated._generate(plan, path, source, base, save, request)
        return
    target = _load_function(source, path, plan)
    save(base if target is None else _enumerate(plan, target, base, save, transition))


def _decode_evidence(data):
    if not isinstance(data, dict) or not isinstance(data.get("properties"), list):
        raise ValueError
    rows = []
    for item in data["properties"]:
        if not isinstance(item, dict):
            raise ValueError
        w = item["first_failure"]
        if w is not None:
            if not isinstance(w, dict) or not isinstance(w.get("inputs"), list):
                raise ValueError
            w = SemanticWitness(**dict(w, inputs=tuple(w["inputs"])))
        rows.append(PropertyEvidence(**dict(item, first_failure=w)))
    return ExhaustiveEvidence(**dict(data, properties=tuple(rows)))


def _unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError
    return result


def run_exhaustive_check(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> ExhaustiveEvidence:
    """Run a bounded, fresh interpreter per target with a separate result channel."""
    if plan.artifact.contract.mode != "pure":
        raise ValueError("Expected scalar contract")
    if plan.artifact.contract.strategy != "exhaustive":
        raise ValueError("Expected exhaustive contract")
    return _run_semantic(
        project_root, file_path, plan, timeout_seconds, output_limit_bytes
    )


def _run_semantic(
    project_root, file_path, plan, timeout_seconds, output_limit_bytes, *, inputs=None
):
    from . import generated_evidence as generated

    from . import transition_execution as transition

    mutable = plan.artifact.contract.mode == "transition"
    sampled = inputs is None and plan.artifact.contract.strategy == "generated"
    if (
        type(timeout_seconds) not in (float, int)
        or not 0 < timeout_seconds <= 86400
        or type(output_limit_bytes) is not int
        or not 0 < output_limit_bytes <= 2**31 - 1
    ):
        raise ValueError("Invalid worker budget")
    root = project_root.resolve(strict=True)
    relative = _validate_target(file_path)
    path = root / relative
    if not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError("Invalid semantic source path")
    digest = _source_digest(path.read_bytes())

    def empty(reason):
        if inputs is not None:
            raise ValueError("Scalar verification unavailable")
        if mutable:
            return transition._empty(plan, relative, digest, reason)
        factory = generated._empty_generated if sampled else _empty
        return factory(plan, relative, digest, reason)

    # Following a link can change the package and its relative imports.
    # Check before selecting a backend, including replay and generated cases.
    if path.resolve() != path:
        return empty("unsupported-target")
    if not _descendant_ownership_supported():
        return empty("supervision-unavailable")
    if sampled and generated._version() is None:
        return empty("missing-backend")
    request = dict(
        path=relative, digest=digest, artifact=_artifact_to_dict(plan.artifact)
    )
    if inputs is not None:
        if not (transition._accepts if mutable else accepts_semantic_inputs)(
            plan, inputs
        ):
            raise ValueError("Excluded replay input")
        request["inputs"] = inputs
    encoded = json.dumps(request).encode()
    if len(encoded) > _LIMIT:
        raise ValueError("Oversize semantic request")
    bootstrap = (
        "import sys; startup = set(sys.modules); sys.path.insert(0,sys.argv[1]); "
        "from maid_runner.core.semantic_execution import _worker; "
        "sys.path.remove(sys.argv[1]); _worker(*sys.argv[2:], startup)"
    )
    with tempfile.TemporaryDirectory(prefix="maid-semantic-") as tmp:
        req = Path(tmp) / "request.json"
        response = Path(tmp) / "evidence.json"
        req.write_bytes(encoded)
        run = _run_test_command(
            (
                sys.executable,
                "-I",
                "-B",
                "-u",
                "-c",
                bootstrap,
                str(Path(__file__).resolve().parents[2]),
                str(req),
                str(response),
            ),
            cwd=root,
            timeout=timeout_seconds,
            require_descendant_ownership=True,
            output_limit_bytes=output_limit_bytes,
        )
        reason = {-1: "timeout", -2: "supervision-unavailable", -3: "output-limit"}.get(
            run.exit_code, "worker-error"
        )
        try:
            if path.resolve() != path or _source_digest(path.read_bytes()) != digest:
                return empty("stale")
            if not response.is_file() or response.is_symlink():
                return empty(reason)
            with response.open("rb") as stream:
                payload = stream.read(_LIMIT + 1)
            if len(payload) > _LIMIT:
                return empty("invalid-evidence")
            data = json.loads(payload, object_pairs_hook=_unique)
            if mutable and inputs is not None:
                witness = transition._decode_observation(data)
                _require(
                    not run.exit_code
                    and transition._validate_observation(plan, witness)[0] == inputs
                )
                return witness
            if inputs is not None:
                if (
                    run.exit_code
                    or not isinstance(data, dict)
                    or not isinstance(data.get("inputs"), list)
                ):
                    raise ValueError
                witness = SemanticWitness(**dict(data, inputs=tuple(data["inputs"])))
                _require(
                    witness.inputs == inputs
                    and accepts_semantic_inputs(plan, witness.inputs)
                )
                if witness.reason == "satisfied":
                    _require(not failed_postconditions(plan, inputs, witness.actual))
                else:
                    _require(_witness_failures(plan, witness))
                return witness
            if mutable:
                report = transition._decode(data)
                transition.validate_transition_evidence(plan, report)
            elif sampled:
                report = generated._decode_generated(data)
                generated.validate_generated_evidence(plan, report)
                if report.backend_version != generated._version():
                    return empty("stale")
            else:
                report = _decode_evidence(data)
                validate_exhaustive_evidence(plan, report)
            if report.file_path != relative or report.source_digest != digest:
                return empty("invalid-evidence")
            if run.exit_code:
                if sampled:
                    return report if report.status == "failed" else empty(reason)
                if reason == "supervision-unavailable":
                    return empty(reason)
                return replace(
                    report, status="inconclusive", diagnostic=reason, complete=False
                )
            return report
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return empty("invalid-evidence")
