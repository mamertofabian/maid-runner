"""Seeded, bounded sampling. Only the supervised child imports Hypothesis."""

from __future__ import annotations

import importlib.metadata
import os
from dataclasses import dataclass, replace
from pathlib import Path

from .semantic_contract import _validate_target, semantic_contract_digest
from .semantic_execution import (
    SemanticWitness,
    _load_function,
    _python_observer,
    _require,
    _run_semantic,
    _witness_failures,
    _INTERRUPTED,
    _UNAVAILABLE,
)
from .semantic_expressions import PreparedSemanticContract, accepts_semantic_inputs
from .types import GenerationPolicy
from .semantic_invocation import _judge_scalar


@dataclass(frozen=True)
class GeneratedProperty:
    property_id: str
    status: str
    original: SemanticWitness | None
    minimized: SemanticWitness | None


@dataclass(frozen=True)
class GeneratedEvidence:
    file_path: str
    function_name: str
    contract_digest: str
    source_digest: str
    backend_version: str | None
    policy: GenerationPolicy
    attempts: int
    rejected: int
    eligible: int
    distinct: int
    shrink_attempts: int
    status: str
    diagnostic: str | None
    properties: tuple[GeneratedProperty, ...]


def _version():
    try:
        return importlib.metadata.version("hypothesis")
    except importlib.metadata.PackageNotFoundError:
        return None


def _empty_generated(plan, path, digest, reason):
    status = (
        "unsupported"
        if reason in _UNAVAILABLE or reason == "missing-backend"
        else "inconclusive"
    )
    c = plan.artifact.contract
    return GeneratedEvidence(
        path,
        plan.artifact.name,
        semantic_contract_digest(plan.artifact),
        digest,
        _version(),
        c.generation,
        0,
        0,
        0,
        0,
        0,
        status,
        reason,
        tuple(
            GeneratedProperty(k, status, None, None)
            for k in sorted(p.id for p in c.ensures)
        ),
    )


def _simpler(plan, inputs):
    for i, (v, bounds) in enumerate(zip(inputs, plan._domains, strict=True)):
        goal = False if bounds is None else max(bounds[0], min(0, bounds[1]))
        if v == goal:
            continue
        yield inputs[:i] + (goal,) + inputs[i + 1 :]
        if bounds:
            distance = abs(v - goal) // 2
            while distance:
                yield inputs[:i] + (
                    v - distance if v > goal else v + distance,
                ) + inputs[i + 1 :]
                distance //= 2


def _reduce(plan, invoke, report, save, *, on_probe=None):
    rows = list(report.properties)
    probes = 0
    for i, rule in enumerate(rows):
        best = rule.original
        if not best:
            continue
        while probes < report.policy.shrink_steps:
            for inputs in _simpler(plan, best.inputs):
                if probes >= report.policy.shrink_steps:
                    break
                probes += 1
                if on_probe is not None:
                    on_probe(probes)
                try:
                    if not accepts_semantic_inputs(plan, inputs):
                        continue
                    value, reason, failed = _judge_scalar(plan, inputs, invoke(inputs))
                except OverflowError:
                    continue
                if reason == best.reason and (
                    failed is None or rule.property_id in failed
                ):
                    best = SemanticWitness(inputs, value, reason)
                    rows[i] = replace(rule, minimized=best)
                    save(
                        replace(report, shrink_attempts=probes, properties=tuple(rows))
                    )
                    break
            else:
                break
    return replace(report, shrink_attempts=probes, properties=tuple(rows))


class _Finished(BaseException):
    """Stop generation immediately without requesting backend shrinking."""


def _corner(plan):
    return tuple(False if b is None else b[0] for b in plan._domains)


def _sampler(plan, policy, request):
    """Create a seeded draw stream only in the supervised interpreter."""
    os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = str(
        Path(request).parent / "hypothesis"
    )
    os.environ["HYPOTHESIS_NO_PLUGINS"] = "1"
    from hypothesis import (
        given,
        seed,
        settings,
        Phase,
        HealthCheck,
        strategies as st,
    )

    domains = [
        st.booleans() if b is None else st.integers(min_value=b[0], max_value=b[1])
        for b in plan._domains
    ]

    def run(observe):
        @seed(policy.seed)
        @settings(
            max_examples=policy.max_attempts,
            database=None,
            deadline=None,
            phases=(Phase.generate,),
            suppress_health_check=list(HealthCheck),
            report_multiple_bugs=False,
        )
        @given(st.tuples(*domains))
        def generate(inputs):
            observe(inputs)

        observe(_corner(plan))
        generate()

    return run


def _generate(plan, path, source, base, save, request):
    try:
        sample = _sampler(plan, base.policy, request)
    except ImportError:
        save(replace(base, diagnostic="missing-backend"))
        return
    target = _load_function(source, path, plan)
    if target is None:
        save(base)
        return
    invoke = _python_observer(plan, target)
    policy = base.policy
    distinct = set()
    attempts = rejected = 0
    failure = None

    def observe(inputs):
        nonlocal attempts, rejected, failure, diagnostic
        if (
            failure
            or attempts >= policy.max_attempts
            or len(distinct) >= policy.examples
        ):
            raise _Finished
        attempts += 1
        try:
            eligible = accepts_semantic_inputs(plan, inputs)
        except OverflowError:
            rejected += 1
            diagnostic = "predicate-overflow"
            raise _Finished from None
        if not eligible:
            rejected += 1
        else:
            distinct.add(inputs)
            try:
                actual, reason, ids = _judge_scalar(plan, inputs, invoke(inputs))
            except OverflowError:
                diagnostic = "predicate-overflow"
                raise _Finished from None
            if ids is None or ids:
                failure = (SemanticWitness(inputs, actual, reason), ids)
        if (
            failure
            or attempts >= policy.max_attempts
            or len(distinct) >= policy.examples
        ):
            raise _Finished

    diagnostic = "search-exhausted"
    try:
        sample(observe)
    except _Finished:
        pass
    except OverflowError:
        diagnostic = "predicate-overflow"
    status = (
        "failed"
        if failure
        else (
            "satisfied"
            if len(distinct) == policy.examples and diagnostic != "predicate-overflow"
            else "inconclusive"
        )
    )
    rows = []
    for prop in base.properties:
        if failure and (failure[1] is None or prop.property_id in failure[1]):
            rows.append(replace(prop, status="failed", original=failure[0]))
        else:
            rows.append(
                replace(
                    prop,
                    status="satisfied" if status == "satisfied" else "inconclusive",
                )
            )
    report = replace(
        base,
        attempts=attempts,
        rejected=rejected,
        eligible=attempts - rejected,
        distinct=len(distinct),
        properties=tuple(rows),
        status=status,
        diagnostic=diagnostic if status == "inconclusive" else None,
    )
    save(report)
    if failure:
        save(_reduce(plan, invoke, report, save))


def _decode_generated(data):
    def witness(w):
        if w is None:
            return None
        if not isinstance(w, dict) or not isinstance(w.get("inputs"), list):
            raise ValueError
        return SemanticWitness(**dict(w, inputs=tuple(w["inputs"])))

    if not isinstance(data, dict) or not isinstance(data.get("properties"), list):
        raise ValueError
    props = tuple(
        GeneratedProperty(
            **dict(
                r, original=witness(r["original"]), minimized=witness(r["minimized"])
            )
        )
        for r in data["properties"]
    )
    return GeneratedEvidence(
        **dict(data, policy=GenerationPolicy(**data["policy"]), properties=props)
    )


def validate_generated_evidence(
    plan: PreparedSemanticContract, evidence: GeneratedEvidence
) -> None:
    import re

    e = evidence
    c = plan.artifact.contract
    if c is None:
        raise ValueError("Missing generated contract")
    _require(c.strategy == "generated" and isinstance(e, GeneratedEvidence))
    _require(
        isinstance(e.policy, GenerationPolicy)
        and e.policy == c.generation
        and all(type(v) is int for v in vars(e.policy).values())
    )
    _require(
        e.file_path == _validate_target(e.file_path)
        and e.function_name == plan.artifact.name
    )
    _require(
        e.contract_digest == semantic_contract_digest(plan.artifact)
        and isinstance(e.source_digest, str)
        and re.fullmatch("sha256:[0-9a-f]{64}", e.source_digest)
    )
    _require(
        isinstance(e.properties, tuple)
        and all(isinstance(p, GeneratedProperty) for p in e.properties)
    )
    _require([p.property_id for p in e.properties] == sorted(p.id for p in c.ensures))
    _require(
        all(
            type(v) is int and v >= 0
            for v in (e.attempts, e.rejected, e.eligible, e.distinct, e.shrink_attempts)
        )
    )
    _require(e.attempts == e.eligible + e.rejected <= e.policy.max_attempts)
    _require(
        e.distinct <= min(e.eligible, e.policy.examples, plan.candidate_count)
        and bool(e.eligible) == bool(e.distinct)
    )
    _require(e.shrink_attempts <= e.policy.shrink_steps)
    _require(isinstance(e.diagnostic, (str, type(None))))
    _require(
        e.backend_version == _version()
        and (e.backend_version is None or type(e.backend_version) is str)
    )
    _require(c.requires or e.rejected == 0)
    # Sampling always starts with this deterministic point. The remaining
    # search stays opaque, so inspection never runs Hypothesis or target code.
    corner = _corner(plan)
    first_eligible = False
    if e.attempts:
        try:
            first_eligible = accepts_semantic_inputs(plan, corner)
        except OverflowError:
            _require(
                e.diagnostic == "predicate-overflow" and e.attempts == e.rejected == 1
            )
        if first_eligible:
            _require(e.eligible > 0)
            if e.policy.examples == 1:
                _require(e.attempts == 1)
        else:
            _require(e.rejected > 0)
        if e.rejected:
            _require(e.distinct < plan.candidate_count)
        if e.policy.examples == 1:
            _require(e.eligible <= 1)
        if plan.candidate_count == 1:
            _require(e.eligible == (e.attempts if first_eligible else 0))
    if e.diagnostic == "predicate-overflow":
        _require(e.attempts > 0)

    if e.diagnostic == "search-exhausted":
        _require(e.distinct < e.policy.examples and e.attempts > 0)
    if e.status == "unsupported":
        _require(e.diagnostic in _UNAVAILABLE | {"missing-backend"} and not e.attempts)
    else:
        _require(e.status in ("satisfied", "failed", "inconclusive"))
        _require(isinstance(e.backend_version, str))
    if e.status == "inconclusive":
        _require(e.diagnostic in _INTERRUPTED | {"search-exhausted"})
    if e.status == "satisfied":
        _require(e.distinct == e.policy.examples and e.diagnostic is None)
    if e.status != "failed":
        _require(
            not e.shrink_attempts
            and all(
                p.status == e.status and p.original is None and p.minimized is None
                for p in e.properties
            )
        )
        return
    _require(e.distinct and e.diagnostic is None)
    original = next((p.original for p in e.properties if p.original is not None), None)
    if original is None:
        raise ValueError("Missing generated witness")
    failures = _witness_failures(plan, original)
    _require(bool(failures))
    if first_eligible and e.distinct == 1:
        _require(original.inputs == corner)
    if first_eligible and e.distinct > 1:
        _require(original.inputs != corner)

    for prop in e.properties:
        if prop.property_id not in failures:
            _require(
                prop.status == "inconclusive"
                and prop.original is None
                and prop.minimized is None
            )
            continue
        _require(
            prop.status == "failed"
            and prop.original == original
            and prop.property_id in _witness_failures(plan, prop.original)
        )
        w = prop.minimized
        if w is not None:
            _require(
                e.shrink_attempts
                and prop.property_id in _witness_failures(plan, w)
                and w.reason == original.reason
            )
            _require(sum(map(abs, w.inputs)) < sum(map(abs, original.inputs)))


def run_generated_check(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> GeneratedEvidence:
    if plan.artifact.contract is None or plan.artifact.contract.strategy != "generated":
        raise ValueError("Expected generated contract")
    return _run_semantic(
        project_root, file_path, plan, timeout_seconds, output_limit_bytes
    )
