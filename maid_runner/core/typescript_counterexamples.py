"""Run-local approval and reproduction of bounded TypeScript failures."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
import time

from .counterexamples import (
    Counterexample,
    _approval,
    _check,
    _ERRORS,
    _identified,
    _project,
)
from .generated_evidence import _reduce as _reduce_generated
from .result import VerificationResult
from .semantic_execution import SemanticWitness
from .transition_execution import TransitionObservation, _validate_observation
from .transition_contract import _flatten
from .semantic_invocation import _judge_transition
from .typescript_worker import _transition_cases
from .semantic_expressions import failed_postconditions
from .typescript_freshness import _execution_matches
from .typescript_program import _remaining, _sha
from .typescript_worker import _probe_session, _decode, _encode, run_typescript_cases


@dataclass(frozen=True)
class TypeScriptCounterexample(Counterexample):
    context_digest: str
    execution_digest: str
    generator_version: str | None
    emit_digest: str


@dataclass
class _Capture:
    target: object
    lock: str
    evidence: object
    program: object
    failures: dict[str, SemanticWitness | TransitionObservation]
    probes: int = 0


_session: ContextVar[list[_Capture] | None] = ContextVar("ts_capture", default=None)
_observer: ContextVar = ContextVar("ts_observer", default=None)


@contextmanager
def _packet_session(explicit):
    pending = [] if explicit else None
    token = _session.set(pending)
    try:
        yield pending
    finally:
        if pending is not None:
            pending.clear()
        _session.reset(token)


def _approved_lock(root, target):
    manifest, digest = _approval(root, target.owner, all_groups=True)
    _check(target.plan.artifact.contract.counterexample_inputs)
    matches = [
        a
        for spec in manifest.all_file_specs
        if not spec.is_absent and spec.path == target.path
        for a in spec.artifacts
        if a == target.plan.artifact
    ]
    _check(len(matches) == 1)
    return digest


@contextmanager
def _observe_target(root, target):
    pending = _session.get()
    binding = None
    if pending is not None and target.plan.artifact.contract.counterexample_inputs:
        try:
            binding = (target, _approved_lock(root, target))
        except _ERRORS:
            pass
    token = _observer.set(binding)
    try:
        yield
    finally:
        _observer.reset(token)


def _remember(plan, evidence, program, failures):
    pending = _session.get()
    binding = _observer.get()
    if binding is None or pending is None or binding[0].plan is not plan:
        return
    pending.append(_Capture(*binding, evidence, program, failures))


def _context_digest(path, inputs, runtime, compiler):
    # Only the single approved source and its derived emit may change on repair.
    context = [(k, v) for k, v in inputs if k != path]
    return _sha(
        json.dumps(
            ["ts-context-v1", path, context, runtime, compiler], separators=(",", ":")
        ).encode()
    )


def _observe_batch(root, entry, cases, deadline, limit):
    values = run_typescript_cases(
        root, entry.program, cases, _remaining(deadline), limit
    )
    _check(type(values) is tuple and len(cases) == len(values))
    result = {}
    for case, actual in zip(cases, values, strict=True):
        _remaining(deadline)
        ids = failed_postconditions(entry.target.plan, case, actual)
        result[case] = (SemanticWitness(case, actual, "violation"), ids)
    return result


def _confirm_transitions(root, entry, candidates, deadline, limit):
    plan = entry.target.plan
    cases = tuple(
        dict.fromkeys(_validate_observation(plan, w)[0] for w in candidates.values())
    )
    if not cases:
        return {}
    values = _transition_cases(root, entry.program, plan, cases, deadline, limit)
    fresh = {
        case: _judge_transition(plan, case, value)
        for case, value in zip(cases, values, strict=True)
    }
    # Both sides have been checked against the same typed slots. Compare
    # the entire observation, including sibling failures and invalid fields.
    return {
        key: w
        for key, w in candidates.items()
        if key in w.failed_ids and fresh[_flatten(plan, w.initial, w.arguments)] == w
    }


def _confirm(root, entry, candidates, deadline, limit):
    if entry.target.plan.artifact.contract.state:
        return _confirm_transitions(root, entry, candidates, deadline, limit)
    cases = tuple(dict.fromkeys(w.inputs for w in candidates.values()))
    if not cases:
        return {}
    observed = _observe_batch(root, entry, cases, deadline, limit)
    confirmed = {}
    for key, witness in candidates.items():
        fresh, ids = observed[witness.inputs]
        # failed_postconditions checked each native input and result type.
        if (
            fresh == witness
            and type(fresh.actual) is type(witness.actual)
            and key in ids
            and ids
            == failed_postconditions(entry.target.plan, witness.inputs, witness.actual)
        ):
            confirmed[key] = witness
    return confirmed


def _reduce(root, entry, originals, deadline, limit):
    plan = entry.target.plan
    policy = plan.artifact.contract.generation
    if not originals or not policy or not policy.shrink_steps:
        return {}
    # All properties share the same deterministic search and charge each
    # logical probe, including repeated and ineligible inputs. Never spend
    # steps on speculative successors of an accepted simplification.
    report = replace(
        entry.evidence,
        properties=tuple(
            replace(row, original=originals.get(row.property_id))
            for row in entry.evidence.properties
        ),
    )
    observations = {}

    def count(probes):
        entry.probes = probes
        _remaining(deadline)

    with _probe_session(root, entry.program, deadline, limit) as probe:

        def invoke(inputs):
            if inputs not in observations:
                observations[inputs] = probe(inputs)
            return observations[inputs], (), None

        report = _reduce_generated(plan, invoke, report, lambda _: None, on_probe=count)
    reduced = {r.property_id: r.minimized for r in report.properties if r.minimized}
    return _confirm(root, entry, reduced, deadline, limit)


def _current(root, entry, deadline):
    t = entry.target
    _remaining(deadline)
    _check(_approved_lock(root, t) == entry.lock)
    _check(_execution_matches(root, t.path, t.plan, entry.evidence))
    _remaining(deadline)


def _records(root, result, entry, deadline, limit):
    t, e = entry.target, entry.evidence
    _check(
        e.status == "failed"
        and any(
            c.evidence is e and c.manifest_path == t.owner
            for c in result.semantic_checks
        )
    )
    failed = {
        r.obligation.obligation_id
        for r in result.requirements
        if r.obligation.required and r.obligation.status == "failed"
    }
    keys = {
        o.property_id: o.obligation_id
        for o in t.obligations
        if o.obligation_id in failed
    }
    candidates = {k: w for k, w in entry.failures.items() if k in keys}
    _current(root, entry, deadline)
    originals = _confirm(root, entry, candidates, deadline, limit)
    _current(root, entry, deadline)
    try:
        # Leave time for the final approval and inventory comparison.
        reduced = _reduce(
            root, entry, originals, deadline - min(1.0, _remaining(deadline) / 4), limit
        )
    except _ERRORS:
        reduced = {}
    _current(root, entry, deadline)
    method = (
        "transition"
        if t.plan.artifact.contract.state
        else t.plan.artifact.contract.strategy
    )
    for key, w in originals.items():
        item = TypeScriptCounterexample(
            "",
            _project(root),
            t.owner,
            entry.lock,
            t.path,
            t.plan.artifact.name,
            keys[key],
            key,
            e.contract_digest,
            e.source_digest,
            method,
            e.protocol_version if method == "generated" else e.backend_version,
            "original",
            w,
            None,
            _context_digest(
                t.path, e.input_digests, e.runtime_version, e.compiler_version
            ),
            e.execution_digest,
            e.backend_version if method == "generated" else None,
            e.emit_digest,
        )
        yield _identified(item)
        if key in reduced:
            yield _identified(replace(item, role="minimized", witness=reduced[key]))


def collect_typescript_counterexamples(
    project_root: Path,
    result: VerificationResult,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> tuple[TypeScriptCounterexample, ...]:
    """Confirm only observations retained by this explicit packet-producing run."""
    pending = _session.get()
    if not pending or not 0 < timeout_seconds <= 30:
        return ()
    root = project_root.resolve()
    deadline = time.monotonic() + timeout_seconds
    groups = []
    for entry in pending:
        try:
            groups.append(
                (
                    entry,
                    tuple(_records(root, result, entry, deadline, output_limit_bytes)),
                )
            )
        except _ERRORS:
            continue
    records: list[TypeScriptCounterexample] = []
    for entry, items in groups:
        try:
            _current(root, entry, deadline)
            records.extend(items)
        except _ERRORS:
            continue
    # Only non-sensitive counts survive until the CLI formats this run.
    for entry in pending:
        entry.failures = {}
    return tuple(
        sorted(
            records,
            key=lambda r: (r.manifest_path, r.obligation_id, r.role != "original"),
        )
    )


def _wire(item):
    data = asdict(item)

    def tagged(value):
        return _encode(value, "boolean" if type(value) is bool else "number")

    if isinstance(item.witness, TransitionObservation):
        w = item.witness

        def slot(v):
            return ["invalid"] if v is None else tagged(v)

        data["witness"] = dict(
            initial=list(map(tagged, w.initial)),
            arguments=list(map(tagged, w.arguments)),
            final=list(map(slot, w.final)),
            result=slot(w.result),
            reason=w.reason,
            failed_ids=list(w.failed_ids),
        )
    elif item.witness:
        data["witness"] = dict(
            inputs=[tagged(v) for v in item.witness.inputs],
            actual=tagged(item.witness.actual),
            reason=item.witness.reason,
        )
    return data


def _parse_transition(w, key, value):
    _check(
        isinstance(w, dict)
        and set(w)
        == {"initial", "arguments", "final", "result", "reason", "failed_ids"}
    )
    _check(
        all(type(w[k]) is list for k in ("initial", "arguments", "final", "failed_ids"))
    )
    _check(
        0 < len(w["initial"]) == len(w["final"])
        and len(w["initial"]) + len(w["arguments"]) <= 16
    )
    ids = tuple(w["failed_ids"])
    _check(
        key in ids
        and len(ids) <= 34
        and all(type(k) is str and re.fullmatch("[a-z][a-z0-9-]{0,63}", k) for k in ids)
        and tuple(sorted(set(ids))) == ids
    )

    def slot(pair):
        return None if pair == ["invalid"] else value(pair)

    obs = TransitionObservation(
        tuple(map(value, w["initial"])),
        tuple(map(value, w["arguments"])),
        tuple(map(slot, w["final"])),
        slot(w["result"]),
        w["reason"],
        ids,
    )
    _check(
        all(
            a is None or type(a) is type(b)
            for a, b in zip(obs.final, obs.initial, strict=True)
        )
    )
    _check(("return-shape" in ids) == (obs.result is None))
    _check(
        ("state-shape" in ids)
        == (obs.reason == "invalid-structure" or None in obs.final)
    )
    if obs.reason == "exception":
        _check(obs.result is None and all(v is None for v in obs.final))
    elif obs.reason != "invalid-structure":
        from .transition_execution import _reason

        _check(obs.reason == _reason(obs.final, obs.result, ids))
    return obs


def _parse_record(data):
    from .typescript_generation import _PROTOCOL
    from .typescript_evidence import _VERSION, _DIGEST

    def value(pair):
        _check(type(pair) is list and len(pair) == 2)
        return _decode(pair, "boolean" if pair[0] == "b" else "number")

    w = data["witness"]
    if data["method"] == "transition":
        witness = _parse_transition(w, data["property_id"], value)
    else:
        _check(
            isinstance(w, dict)
            and set(w) == {"inputs", "actual", "reason"}
            and w["reason"] == "violation"
        )
        _check(type(w["inputs"]) is list and len(w["inputs"]) <= 16)
        witness = SemanticWitness(
            tuple(map(value, w["inputs"])), value(w["actual"]), "violation"
        )
    item = TypeScriptCounterexample(**dict(data, witness=witness))
    _check(
        type(item.file_path) is str
        and item.file_path.endswith(".ts")
        and item.lock_digest
        and item.redaction_reason is None
    )
    for digest in (item.execution_digest, item.context_digest, item.emit_digest):
        _check(_DIGEST.fullmatch(digest))
    if item.method == "transition":
        from .typescript_transition_evidence import _PROTOCOL as transition_version

        _check(
            item.role == "original"
            and item.backend_version == transition_version
            and item.generator_version is None
        )
    elif item.method == "generated":
        _check(
            item.backend_version == _PROTOCOL
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", item.generator_version)
        )
    else:
        _check(
            item.method == "exhaustive"
            and item.backend_version == _VERSION
            and item.generator_version is None
        )
    return item
