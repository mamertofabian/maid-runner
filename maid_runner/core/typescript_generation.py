"""Seeded Python sampling, supervised Node observations and public sample counts."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from ._test_command_execution import _run_test_command
from .generated_evidence import (
    GeneratedEvidence,
    GeneratedProperty,
    _Finished,
    _corner,
    _empty_generated,
    _sampler,
    _version,
)
from .manifest import _artifact_to_dict, _parse_artifact
from .semantic_contract import semantic_contract_digest
from .semantic_execution import _require, SemanticWitness
from .semantic_expressions import PreparedSemanticContract, accepts_semantic_inputs
from .semantic_invocation import _judge_scalar
from .typescript_contract import prepare_typescript_contract
from .typescript_evidence import _check_identity, _fingerprint, _DIGEST
from .typescript_freshness import _execution_matches
from .typescript_program import _sha, _deadline, _remaining, resolve_typescript_program
from .typescript_worker import _WORKER, run_typescript_cases
from .types import GenerationPolicy

_PROTOCOL = "typescript-generated-v1"


@dataclass(frozen=True)
class TypeScriptGeneratedEvidence(GeneratedEvidence):
    execution_digest: str | None
    emit_digest: str | None
    runtime_version: str | None
    compiler_version: str | None
    input_digests: tuple[tuple[str, str], ...]
    protocol_version: str


def _generator_inputs():
    return (("@hypothesis", _sha((_version() or "unavailable").encode())),)


def _binding(path, plan):
    if (
        not isinstance(plan, PreparedSemanticContract)
        or not plan.artifact.contract
        or plan.artifact.contract.strategy != "generated"
        or prepare_typescript_contract(path, plan.artifact) != plan
        or Path(path).as_posix() != path
    ):
        raise ValueError("Invalid generated TypeScript declaration")


def _draw_worker():
    # Invoked by an isolated interpreter in an empty temporary directory.
    request = Path("request")
    data = json.loads(request.read_text())
    plan = prepare_typescript_contract(data["path"], _parse_artifact(data["artifact"]))
    policy = plan.artifact.contract.generation
    try:
        sample = _sampler(plan, policy, request)
        import hypothesis
    except ImportError:
        raise SystemExit(42) from None
    if hypothesis.__version__ != data["version"]:
        raise SystemExit(42)
    distinct = set()
    attempts = 0
    pending = []
    output = Path("draws")
    stop = Path("stop")

    def publish():
        # Backpressure keeps the generator alive at its current random state.
        if not pending or stop.exists():
            return
        temp = Path("next")
        temp.write_text(json.dumps(pending, separators=(",", ":")))
        temp.replace(output)
        pending.clear()
        while output.exists():
            if stop.exists():
                return
            time.sleep(0.002)

    def record(values):
        nonlocal attempts
        attempts += 1
        pending.append(values)
        try:
            if accepts_semantic_inputs(plan, values):
                distinct.add(values)
        except OverflowError:
            raise _Finished from None
        if attempts == policy.max_attempts or len(distinct) == policy.examples:
            raise _Finished
        if attempts == 1 or len(pending) >= 256:
            publish()
            if stop.exists():
                raise _Finished

    try:
        sample(record)
    except _Finished:
        pass
    publish()
    Path("count").write_text(str(attempts))


def _draws(path, plan, version, deadline, limit):
    with tempfile.TemporaryDirectory(prefix="maid-draws-") as tmp:
        root = Path(tmp)
        (root / "request").write_text(
            json.dumps(
                dict(
                    path=path,
                    artifact=_artifact_to_dict(plan.artifact),
                    version=version,
                )
            )
        )
        script = (
            "import sys; sys.path.insert(0,sys.argv[1]); "
            "from maid_runner.core.typescript_generation import _draw_worker; _draw_worker()"
        )
        with ThreadPoolExecutor(max_workers=1) as executor:
            job = executor.submit(
                _run_test_command,
                (
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    script,
                    str(Path(__file__).resolve().parents[2]),
                ),
                cwd=root,
                timeout=_remaining(deadline),
                require_descendant_ownership=True,
                output_limit_bytes=limit,
                environment_removals=(
                    "HYPOTHESIS_PROFILE",
                    "HYPOTHESIS_SEED",
                    "HYPOTHESIS_STORAGE_DIRECTORY",
                ),
            )
            output = root / "draws"
            count = 0
            try:
                while not job.done():
                    _remaining(deadline)
                    if not output.exists():
                        time.sleep(0.002)
                        continue
                    _require(
                        output.is_file()
                        and not output.is_symlink()
                        and output.stat().st_size <= 81920
                    )
                    rows = json.loads(output.read_bytes())
                    _require(type(rows) is list and 0 < len(rows) <= 256)
                    count += len(rows)
                    _require(
                        count <= plan.artifact.contract.generation.max_attempts
                        and all(type(r) is list for r in rows)
                    )
                    yield tuple(tuple(r) for r in rows)
                    output.unlink()
            finally:
                (root / "stop").touch()
                run = job.result()
                if run.exit_code == 42:
                    raise ImportError
                if run.exit_code or run.stdout or run.stderr:
                    raise OSError("Sampling unavailable")
            _require(count > 0 and (root / "count").read_text() == str(count))


def _empty_ts(plan, path, digest, reason):
    raw = _empty_generated(plan, path, digest, reason)
    return TypeScriptGeneratedEvidence(
        **vars(raw),
        execution_digest=None,
        emit_digest=None,
        runtime_version=None,
        compiler_version=None,
        input_digests=(),
        protocol_version=_PROTOCOL,
    )


def _bind_program(plan, base, program):
    inputs = tuple(
        sorted(
            (
                *program.input_digests,
                *_generator_inputs(),
                ("@worker", _sha(_WORKER.read_bytes())),
                ("@protocol", _sha(_PROTOCOL.encode())),
            )
        )
    )
    result = replace(
        base,
        emit_digest=program.emit_digest,
        runtime_version=program.runtime_version,
        compiler_version=program.compiler_version,
        input_digests=inputs,
    )
    return replace(result, execution_digest=_fingerprint(plan, result))


def _validate(plan, e):
    _require(type(e) is TypeScriptGeneratedEvidence and e.protocol_version == _PROTOCOL)
    _binding(e.file_path, plan)
    c = plan.artifact.contract
    _require(
        e.function_name == plan.artifact.name
        and e.contract_digest == semantic_contract_digest(plan.artifact)
    )
    _require(
        type(e.policy) is GenerationPolicy
        and e.policy == c.generation
        and all(type(n) is int for n in vars(e.policy).values())
    )
    _require(e.backend_version == _version())
    _require(
        type(e.properties) is tuple
        and all(
            type(r) is GeneratedProperty and r.original is None and r.minimized is None
            for r in e.properties
        )
    )
    _require([r.property_id for r in e.properties] == sorted(r.id for r in c.ensures))
    _require(
        all(
            type(n) is int and n >= 0
            for n in (e.attempts, e.eligible, e.distinct, e.rejected, e.shrink_attempts)
        )
    )
    _require(
        e.attempts == e.eligible + e.rejected <= e.policy.max_attempts
        and e.shrink_attempts <= e.policy.shrink_steps
        and (
            not e.shrink_attempts or (e.status == "failed" and c.counterexample_inputs)
        )
    )
    _require(
        e.distinct <= min(plan.candidate_count, e.eligible, e.policy.examples)
        and bool(e.distinct) == bool(e.eligible)
    )
    _require(c.requires or not e.rejected)
    if e.execution_digest is None:
        _require(
            e.input_digests == ()
            and e.emit_digest is e.runtime_version is e.compiler_version is None
        )
        _require(
            not e.attempts
            and (e.source_digest == "unavailable" or _DIGEST.fullmatch(e.source_digest))
        )
        _require(
            (e.status, e.diagnostic)
            in (
                ("unsupported", "missing-backend"),
                ("unsupported", "unsupported-target"),
                ("inconclusive", "worker-error"),
                ("inconclusive", "stale"),
            )
        )
    else:
        _require(type(e.backend_version) is str)
        _check_identity(plan, e, _PROTOCOL)
        _require(
            dict(e.input_digests).get("@hypothesis") == _sha(e.backend_version.encode())
        )
        if not e.attempts:
            _require(
                e.status == "inconclusive"
                and e.diagnostic in ("worker-error", "stale")
                and all(p.status == e.status for p in e.properties)
            )
            return
        try:
            first = accepts_semantic_inputs(plan, _corner(plan))
        except OverflowError:
            _require(
                e.diagnostic == "predicate-overflow" and e.attempts == e.rejected == 1
            )
            first = False
        _require(e.eligible > 0 if first else e.rejected > 0)
        if plan.candidate_count == 1:
            _require(e.eligible == (e.attempts if first else 0))
        if e.rejected:
            _require(e.distinct < plan.candidate_count)
        if e.policy.examples == 1:
            _require(e.eligible <= 1 and (not first or e.attempts == 1))
        if e.status == "inconclusive":
            _require(
                e.diagnostic == "predicate-overflow"
                or (
                    e.diagnostic == "search-exhausted"
                    and e.distinct < e.policy.examples
                )
            )
        else:
            _require(e.diagnostic is None and e.status in ("failed", "satisfied"))
            if e.status == "satisfied":
                _require(e.distinct == e.policy.examples)
            else:
                _require(
                    e.distinct > 0 and any(r.status == "failed" for r in e.properties)
                )
    if e.status == "failed" and e.distinct == 1:
        _require(e.eligible == 1 and (not first or e.attempts == 1))
    if e.status == "failed":
        _require(all(r.status in ("failed", "inconclusive") for r in e.properties))
    else:
        _require(all(r.status == e.status for r in e.properties))


def validate_typescript_generated_evidence(
    plan: PreparedSemanticContract, evidence: TypeScriptGeneratedEvidence
) -> None:
    """Validate sampled public observations without importing Hypothesis or Node."""
    try:
        _validate(plan, evidence)
    except (TypeError, AttributeError, IndexError, KeyError, OverflowError) as exc:
        raise ValueError("Malformed generated evidence") from exc


def typescript_generated_evidence_is_current(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    evidence: TypeScriptGeneratedEvidence,
) -> bool:
    """Require locally matching generator, program and toolchain identity."""
    try:
        validate_typescript_generated_evidence(plan, evidence)
    except ValueError:
        return False
    return bool(
        evidence.execution_digest
        and evidence.file_path == file_path
        and _execution_matches(project_root, file_path, plan, evidence)
    )


def _observations(root, program, cases, deadline, limit):
    """A later invalid return cannot erase an earlier failing prefix."""
    try:
        results = run_typescript_cases(
            root, program, cases, _remaining(deadline), limit
        )
    except OSError:
        # Only recover evidence of a failure. Never convert a broken batch
        # into a success even if the problem disappears when split.
        if len(cases) > 1:
            middle = len(cases) // 2
            yield from _observations(root, program, cases[:middle], deadline, limit)
            yield from _observations(root, program, cases[middle:], deadline, limit)
        raise
    _require(type(results) is tuple and len(results) == len(cases))
    yield from results


def _sample(root, plan, program, base, deadline, limit):
    policy = base.policy
    distinct = set()
    attempts = rejected = 0
    failure = None
    diagnostic = "search-exhausted"
    draws = _draws(program.file_path, plan, base.backend_version, deadline, limit)
    try:
        for group in draws:
            cases = []
            for values in group:
                _remaining(deadline)
                attempts += 1
                try:
                    eligible = accepts_semantic_inputs(plan, values)
                except OverflowError:
                    rejected += 1
                    diagnostic = "predicate-overflow"
                    break
                if attempts == 1:
                    _require(values == _corner(plan))
                if eligible:
                    cases.append((values, attempts, rejected))
                else:
                    rejected += 1
            if cases:
                observations = _observations(
                    root, program, tuple(row[0] for row in cases), deadline, limit
                )
                for (values, index, skips), actual in zip(
                    cases, observations, strict=True
                ):
                    _remaining(deadline)
                    distinct.add(values)
                    try:
                        _, reason, failed = _judge_scalar(
                            plan, values, (actual, (), None)
                        )
                    except OverflowError:
                        diagnostic = "predicate-overflow"
                        attempts, rejected = index, skips
                        break
                    if failed:
                        attempts, rejected = index, skips
                        failure = (SemanticWitness(values, actual, reason), failed)
                        break
            if failure or diagnostic == "predicate-overflow":
                break
    finally:
        draws.close()
    status = (
        "failed"
        if failure
        else (
            "satisfied"
            if len(distinct) == policy.examples and diagnostic != "predicate-overflow"
            else "inconclusive"
        )
    )
    props = tuple(
        replace(
            p,
            status=(
                ("failed" if p.property_id in failure[1] else "inconclusive")
                if failure
                else status
            ),
        )
        for p in base.properties
    )
    report = replace(
        base,
        attempts=attempts,
        rejected=rejected,
        eligible=attempts - rejected,
        distinct=len(distinct),
        properties=props,
        status=status,
        diagnostic=diagnostic if status == "inconclusive" else None,
    )

    if failure and plan.artifact.contract.counterexample_inputs:
        from .typescript_counterexamples import _remember

        _remember(plan, report, program, {key: failure[0] for key in failure[1]})
    return report


def run_typescript_generated_check(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TypeScriptGeneratedEvidence:
    """Judge a bounded sample without releasing its private case values."""
    _binding(file_path, plan)
    deadline = _deadline(timeout_seconds, output_limit_bytes)
    root = project_root.resolve()
    path = root / file_path
    digest = "unavailable"
    reason = "worker-error"
    base = None
    try:
        if path.is_file() and path.resolve() == path and path.stat().st_size <= 65536:
            digest = _sha(path.read_bytes())
        if _version() is None:
            raise ImportError
        program = resolve_typescript_program(
            root, file_path, plan, _remaining(deadline), output_limit_bytes
        )
        _require(program.source_digest == digest)
        base = _bind_program(
            plan, _empty_ts(plan, file_path, digest, "unsupported-target"), program
        )
        sample = _sample(root, plan, program, base, deadline, output_limit_bytes)
        if not typescript_generated_evidence_is_current(root, file_path, plan, sample):
            reason = "stale"
        else:
            _remaining(deadline)
            return sample
    except ImportError:
        reason = "missing-backend"
    except RuntimeError:
        reason = "unsupported-target"
    except (ValueError, OSError, TypeError, OverflowError, StopIteration):
        reason = "worker-error"
    if base is not None and reason != "missing-backend":
        return replace(
            base,
            status="inconclusive",
            diagnostic="stale" if reason == "stale" else "worker-error",
            properties=tuple(
                replace(p, status="inconclusive") for p in base.properties
            ),
        )
    return _empty_ts(plan, file_path, digest, reason)
