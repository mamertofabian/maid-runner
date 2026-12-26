"""Data-only, explicitly approved failure witnesses for local repair."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import yaml
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .chain import ManifestChain
from .config import load_config
from .plan_lock import (
    PlanLock,
    _PlanLockLoadError,
    default_plan_lock_path,
    enforce_plan_locks,
    manifest_hash_matches,
    _red_evidence_is_valid,
    _manifest_contract,
    _evidence_commands_match,
    _red_evidence_contract_command_groups,
)
from .result import VerificationResult
from .semantic_contract import _MIN, _MAX, _validate_target, semantic_contract_digest
from .semantic_execution import (
    SemanticWitness,
    _witness_failures,
    _run_semantic,
    _source_digest,
)
from .transition_contract import prepare_transition, _flatten
from .transition_execution import (
    TransitionObservation,
    _validate_observation,
    _decode_observation,
)
from .semantic_expressions import prepare_semantic_contract
from .verification_requirements import _effective, resolve_verification_requirements

_LIMIT = 32768
_DENIALS = ("not-approved", "not-reproduced", "budget-exhausted", "unsafe-label")
_ERRORS = (
    _PlanLockLoadError,
    ValueError,
    OSError,
    TypeError,
    KeyError,
    RuntimeError,
    OverflowError,
)


@dataclass(frozen=True)
class Counterexample:
    counterexample_id: str
    project_id: str
    manifest_path: str
    lock_digest: str
    file_path: str
    function_name: str
    obligation_id: str
    property_id: str
    contract_digest: str
    source_digest: str
    method: str
    backend_version: str
    role: str
    witness: SemanticWitness | TransitionObservation | None
    redaction_reason: str | None


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _project(root):
    return _hash(os.fsencode(root.resolve()))


def _identified(item):
    from .typescript_counterexamples import TypeScriptCounterexample

    values = asdict(item)
    del values["counterexample_id"]
    digest = _hash(json.dumps(values, sort_keys=True, separators=(",", ":")).encode())
    return replace(
        item,
        counterexample_id=(
            ("ce4-" if item.method == "transition" else "ce3-")
            if isinstance(item, TypeScriptCounterexample)
            else "ce2-" if item.method == "transition" else "ce1-"
        )
        + digest,
    )


def _check(ok):
    if not ok:
        raise ValueError("Invalid or unauthorized counterexample")


def _local(root, path):
    candidate = root / path
    _check(
        candidate.is_file()
        and candidate.resolve() == candidate
        and candidate.is_relative_to(root)
    )
    return candidate


def _approval(root, manifest_path, *, all_groups=False):
    # Parsers can include private source lines in their diagnostics. A
    # malformed approval must deny export for either language and allow
    # the caller to replace stale packets with the current public failure.
    try:
        return _local_approval(root, manifest_path, all_groups=all_groups)
    except (SyntaxError, AttributeError, RecursionError, yaml.YAMLError):
        raise ValueError("Invalid counterexample approval") from None


def _local_approval(root, manifest_path, *, all_groups):
    """Reconstruct authority exclusively from the caller's active local chain."""

    folder = (root / load_config(root).manifest_dir).resolve()
    _check(folder.is_relative_to(root))
    owner = _local(root, manifest_path)
    _check(owner.is_relative_to(folder))
    chain = ManifestChain(folder, root)
    _check(not chain.load_errors)
    matches = [
        m for m in _effective(chain.active_manifests()) if Path(m.source_path) == owner
    ]
    _check(len(matches) == 1)
    m = matches[0]
    lock_path = _local(root, default_plan_lock_path(root, m.slug))
    raw = lock_path.read_bytes()
    if all_groups:
        from .typescript_program import _read_json

        approval = _read_json(raw)
        _check(isinstance(approval["test_hashes"], dict))
        _check(all(isinstance(v, str) for v in approval["test_hashes"].values()))
        _check(not approval.get("legacy_baseline"))
    lock = PlanLock.load(lock_path)
    _check(
        lock.manifest_path == manifest_path
        and manifest_hash_matches(lock.manifest_hash, owner)
    )
    _check(
        lock.test_hashes
        and _red_evidence_is_valid(lock.red_evidence, root, lock.test_hashes)
    )
    # Legacy locks may lack a command snapshot. Disclosure needs positive
    # proof against every current command and every declared behavioral pin.
    declared = _manifest_contract(m, root)
    _check(set(lock.test_hashes) == set(declared["test_files"]))
    groups = _red_evidence_contract_command_groups(declared, lock.red_evidence)
    if all_groups:
        # A malformed non-Python pin must never select an AST parser.
        from .plan_lock import compute_behavioral_test_hash

        for path, pinned in lock.test_hashes.items():
            try:
                _check(compute_behavioral_test_hash(_local(root, path)) == pinned)
            except SyntaxError:
                raise ValueError("Invalid behavioral test pin") from None
        _check(groups and groups[1] == declared["acceptance_commands"])
        start = 0
        for commands in groups:
            end = start + len(commands)
            if commands:
                _check(
                    any(
                        c["classification"] == "red"
                        for c in lock.red_evidence["commands"][start:end]
                    )
                )
            start = end
    _check(groups and _evidence_commands_match(lock.red_evidence["commands"], *groups))
    _check(
        not enforce_plan_locks(
            chain,
            root,
            True,
            True,
            changed_paths=(manifest_path,),
            plan_lock_scope="task",
        )
    )
    _check(lock_path.read_bytes() == raw)
    return m, _hash(raw)


def _may_disclose(root, target):
    if not target.plan.artifact.contract.counterexample_inputs:
        return False
    try:
        m, _ = _approval(root.resolve(), target.owner)
        return any(
            f.path == target.path and target.plan.artifact in f.artifacts
            for f in m.all_file_specs
            if not f.is_absent
        )
    except _ERRORS:
        return False


def _inputs(plan, w):
    if isinstance(w, TransitionObservation):
        return _flatten(plan, w.initial, w.arguments)
    return w.inputs


def _authorize(root, item):
    from .typescript_counterexamples import TypeScriptCounterexample

    ts = type(item) is TypeScriptCounterexample
    _check(item.project_id == _project(root))
    m, digest = _approval(root, item.manifest_path, all_groups=ts)
    _check(not item.lock_digest or digest == item.lock_digest)
    source = _local(root, item.file_path if ts else _validate_target(item.file_path))
    arts = [
        a
        for f in m.all_file_specs
        if f.path == item.file_path and not f.is_absent
        for a in f.artifacts
        if a.name == item.function_name and a.contract
    ]
    _check(len(arts) == 1)
    art = arts[0]
    _check(
        art.contract.counterexample_inputs
        and ("transition" if art.contract.state else art.contract.strategy)
        == item.method
        and semantic_contract_digest(art) == item.contract_digest
    )
    requirements = resolve_verification_requirements(
        replace(m, source_path=item.manifest_path), ("tests",), None, (), True
    )
    _check(
        any(
            r.obligation.obligation_id == item.obligation_id
            and r.obligation.property_id == item.property_id
            and r.obligation.file_path == item.file_path
            and r.obligation.qualified_name == art.name
            and r.obligation.required
            for r in requirements
        )
    )
    if art.contract.state:
        if ts:
            from .typescript_contract import prepare_typescript_transition

            plan = prepare_typescript_transition(item.file_path, art)
        else:
            plan = prepare_transition(art)
        _check(item.property_id in _validate_observation(plan, item.witness)[1])
        return plan, digest, _source_digest(source.read_bytes())
    if ts:
        from .typescript_contract import prepare_typescript_contract

        plan = prepare_typescript_contract(item.file_path, art)
    else:
        plan = prepare_semantic_contract(art)
    _check(
        item.witness is not None
        and item.property_id in _witness_failures(plan, item.witness)
    )
    return plan, digest, _source_digest(source.read_bytes())


def _candidates(result, project_id):
    unmet = {
        r.obligation.obligation_id: r.obligation
        for r in result.requirements
        if r.obligation.required
        and r.obligation.rule == "property"
        and r.obligation.status == "failed"
    }
    for check in result.semantic_checks:
        evidence = check.evidence
        if evidence.file_path.endswith(".ts") or evidence.status != "failed":
            continue
        generated = check.method == "generated"
        for oid, prop in zip(check.obligation_ids, evidence.properties, strict=True):
            row = unmet.get(oid)
            if not row or (
                row.manifest_path,
                row.file_path,
                row.qualified_name,
                row.property_id,
            ) != (
                check.manifest_path,
                evidence.file_path,
                check.qualified_name,
                prop.property_id,
            ):
                continue
            original = prop.original if generated else prop.first_failure
            if not original and not (check.method == "transition" and prop.violations):
                continue
            item = Counterexample(
                "",
                project_id,
                check.manifest_path,
                "",
                evidence.file_path,
                check.qualified_name,
                oid,
                prop.property_id,
                evidence.contract_digest,
                evidence.source_digest,
                check.method,
                (
                    evidence.backend_version
                    if generated
                    else (
                        "transition-v1"
                        if check.method == "transition"
                        else "exhaustive-v1"
                    )
                ),
                "original",
                original,
                None,
            )
            yield item
            if generated and prop.minimized and prop.minimized != original:
                yield replace(item, role="minimized", witness=prop.minimized)


def collect_counterexamples(
    project_root: Path,
    result: VerificationResult,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> tuple[Counterexample, ...]:
    root = project_root.resolve()
    deadline = time.monotonic() + timeout_seconds
    confirmed = {}
    records = []
    originals = set()
    for item in sorted(
        _candidates(result, _project(root)),
        key=lambda r: (r.manifest_path, r.obligation_id, r.role != "original"),
    ):
        if item.role == "minimized" and item.obligation_id not in originals:
            continue
        reason = "not-approved"
        try:
            _check(time.monotonic() < deadline)
            _check(item.witness is not None)
            plan, digest, current = _authorize(root, item)
            item = replace(item, lock_digest=digest)
            reason = "not-reproduced"
            _check(current == item.source_digest)
            key = (
                item.manifest_path,
                item.file_path,
                item.function_name,
                item.contract_digest,
                item.source_digest,
                _inputs(plan, item.witness),
            )
            if key not in confirmed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = "budget-exhausted"
                    raise ValueError
                confirmed[key] = _run_semantic(
                    root,
                    item.file_path,
                    plan,
                    remaining,
                    output_limit_bytes,
                    inputs=_inputs(plan, item.witness),
                )
            _check(time.monotonic() < deadline)
            _check(
                confirmed[key] == item.witness and _authorize(root, item)[2] == current
            )
            _check(time.monotonic() < deadline)
            if item.role == "original":
                originals.add(item.obligation_id)
        except _ERRORS:
            if time.monotonic() >= deadline:
                reason = "budget-exhausted"
            if item.role == "minimized":
                continue
            item = replace(item, witness=None, redaction_reason=reason)
        records.append(_identified(item))
    if any(c.evidence.file_path.endswith(".ts") for c in result.semantic_checks):
        from .typescript_counterexamples import collect_typescript_counterexamples

        remaining = deadline - time.monotonic()
        if remaining > 0:
            records.extend(
                collect_typescript_counterexamples(
                    root, result, remaining, output_limit_bytes
                )
            )
            records.sort(
                key=lambda r: (r.manifest_path, r.obligation_id, r.role != "original")
            )
    return tuple(records)


def _safe_record(item):
    from .failure_packet import _relative_label

    return (
        _relative_label(item.manifest_path)
        and _relative_label(item.file_path)
        and item.function_name.isidentifier()
        and item.function_name.isascii()
    )


def _section(records):
    from .failure_packet import _packet_bytes

    from .typescript_counterexamples import TypeScriptCounterexample, _wire

    data = dict(
        version=(
            4
            if any(
                isinstance(r, TypeScriptCounterexample) and r.method == "transition"
                for r in records
            )
            else (
                3
                if any(isinstance(r, TypeScriptCounterexample) for r in records)
                else 2 if any(r.method == "transition" for r in records) else 1
            )
        ),
        total=len(records),
        omitted=len(records),
        records=[],
    )
    base = len(_packet_bytes({"base": 0}))
    for item in records:
        if not _safe_record(item):
            continue
        data["records"].append(
            _wire(item) if isinstance(item, TypeScriptCounterexample) else asdict(item)
        )
        data["omitted"] -= 1
        if len(_packet_bytes({"base": 0, "counterexamples": data})) - base > _LIMIT:
            data["records"].pop()
            data["omitted"] += 1
            break
    return data


def _parse_section(section):
    from .failure_packet import _packet_bytes

    _check(
        isinstance(section, dict)
        and set(section) == {"version", "total", "omitted", "records"}
        and type(section["version"]) is int
        and section["version"] in (1, 2, 3, 4)
    )
    _check(
        len(_packet_bytes({"base": 0, "counterexamples": section}))
        - len(_packet_bytes({"base": 0}))
        <= _LIMIT
    )
    raw = section["records"]
    _check(
        isinstance(raw, list)
        and type(section["total"]) is int
        and type(section["omitted"]) is int
        and section["total"] == len(raw) + section["omitted"]
        and section["omitted"] >= 0
    )
    records = []
    originals = {}
    for data in raw:
        _check(isinstance(data, dict))
        w = data["witness"]
        ts = (
            data["counterexample_id"].startswith(("ce3-", "ce4-"))
            if isinstance(data.get("counterexample_id"), str)
            else False
        )
        if ts:
            from .typescript_counterexamples import _parse_record

            _check(
                section["version"] in (3, 4)
                and (data["method"] != "transition" or section["version"] == 4)
            )
            item = _parse_record(data)
            w = item.witness
        elif data["method"] == "transition":
            _check(
                section["version"] in (2, 3, 4)
                and data["role"] == "original"
                and data["backend_version"] == "transition-v1"
            )
            if w is not None:
                _check(isinstance(w, dict))
                w = _decode_observation(
                    {k: list(v) if isinstance(v, tuple) else v for k, v in w.items()}
                )
                _check(
                    0 < len(w.initial) == len(w.final)
                    and len(w.initial) + len(w.arguments) <= 16
                )
                _check(
                    all(
                        type(v) in (int, bool) and _MIN <= v <= _MAX
                        for v in w.initial + w.arguments
                    )
                )
                _check(
                    all(
                        v is None or type(v) in (int, bool) and _MIN <= v <= _MAX
                        for v in (*w.final, w.result)
                    )
                )
                _check(
                    w.reason
                    in ("violation", "invalid-return", "invalid-state", "exception")
                    and data["property_id"] in w.failed_ids
                )
                _check(
                    len(w.failed_ids) <= 34
                    and all(
                        isinstance(k, str) and re.fullmatch("[a-z][a-z0-9-]{0,63}", k)
                        for k in w.failed_ids
                    )
                    and tuple(sorted(set(w.failed_ids))) == w.failed_ids
                )
        elif w is not None:
            _check(
                isinstance(w, dict)
                and isinstance(w["inputs"], (tuple, list))
                and len(w["inputs"]) <= 16
            )
            w = SemanticWitness(**dict(w, inputs=tuple(w["inputs"])))
            _check(all(type(v) in (int, bool) and _MIN <= v <= _MAX for v in w.inputs))
            _check(
                (
                    w.reason == "violation"
                    and type(w.actual) in (int, bool)
                    and _MIN <= w.actual <= _MAX
                )
                or (
                    w.reason
                    in ("exception", "wrong-result-type", "result-out-of-range")
                    and w.actual is None
                )
            )
        if not ts:
            item = Counterexample(**dict(data, witness=w))
        _check(
            all(
                type(v) is str
                for k, v in data.items()
                if k not in ("witness", "redaction_reason")
                and not (ts and k == "generator_version")
            )
        )
        _check(_safe_record(item) and _identified(item) == item)
        _check(re.fullmatch("[a-z][a-z0-9-]{0,63}", item.property_id))
        _check(
            re.fullmatch("[0-9a-f]{64}", item.project_id)
            and (not item.lock_digest or re.fullmatch("[0-9a-f]{64}", item.lock_digest))
        )
        _check(re.fullmatch("sha256:[0-9a-f]{64}", item.source_digest))
        _check(
            all(
                re.fullmatch("v1:[0-9a-f]{64}", s)
                for s in (item.obligation_id, item.contract_digest)
            )
        )
        _check(
            ts
            or (
                item.method == "generated"
                and re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", item.backend_version)
            )
            or item.method == "transition"
            or (item.method == "exhaustive" and item.backend_version == "exhaustive-v1")
        )
        _check(
            (w is None and item.redaction_reason in _DENIALS)
            or (w is not None and item.lock_digest and item.redaction_reason is None)
        )
        if item.role == "original":
            _check(item.obligation_id not in originals)
            originals[item.obligation_id] = item
        else:
            _check(
                item.role == "minimized"
                and item.method == "generated"
                and w
                and records
                and records[-1].role == "original"
            )
            prior = originals[item.obligation_id]
            _check(
                prior.witness
                and prior.witness.reason == w.reason
                and replace(
                    item,
                    counterexample_id=prior.counterexample_id,
                    role="original",
                    witness=prior.witness,
                )
                == prior
            )
            if ts:
                _check(
                    tuple(map(type, w.inputs)) == tuple(map(type, prior.witness.inputs))
                    and type(w.actual) is type(prior.witness.actual)
                )
            _check(sum(map(abs, w.inputs)) < sum(map(abs, prior.witness.inputs)))
        records.append(item)
    _check(
        records
        == sorted(
            records,
            key=lambda r: (r.manifest_path, r.obligation_id, r.role != "original"),
        )
    )
    _check(
        section["version"] == 1
        or section["omitted"]
        or (
            section["version"] == 4
            and any(r.counterexample_id.startswith("ce4-") for r in records)
        )
        or (section["version"] == 2 and any(r.method == "transition" for r in records))
        or (
            section["version"] == 3
            and any(r.counterexample_id.startswith("ce3-") for r in records)
        )
    )
    return tuple(records)


def _property_id(target, key):
    from .verification_obligation import VerificationObligation

    owner, path, name = target
    return VerificationObligation(
        manifest_path=owner,
        scope="artifact",
        rule="property",
        file_path=path,
        artifact_kind="function",
        qualified_name=name,
        property_id=key,
        requirement=f"{name} ensures {key}",
        required=True,
        evidence_kind="property",
    ).obligation_id


def _validate_v4(records, requirements):
    """Correlate physical records, including legacy ones, to one failed run."""
    from .typescript_counterexamples import TypeScriptCounterexample

    _check(len({r.project_id for r in records}) <= 1)
    groups = {}
    for item in records:
        target = item.manifest_path, item.file_path, item.function_name
        groups.setdefault(target, []).append(item)

    ids = set()
    rules = {target: {} for target in groups}
    for row in requirements:
        _check(isinstance(row, dict))
        oid = row["obligation_id"]
        _check(type(oid) is str and oid not in ids)
        ids.add(oid)
        if "property_id" not in row:
            continue
        target = row["manifest"], row["file_path"], row["qualified_name"]
        if target not in groups:
            continue
        key = row["property_id"]
        _check(
            type(key) is str
            and key not in rules[target]
            and re.fullmatch("[a-z][a-z0-9-]{0,63}", key)
            and row["required"] is True
            and row["scope"] == "artifact"
            and row["rule"] == "property"
            and row["signature"] is None
            and oid == _property_id(target, key)
        )
        rules[target][key] = row

    for target, items in groups.items():
        owner_rules = rules[target]
        first = items[0]
        ts = isinstance(first, TypeScriptCounterexample)
        _check(first.file_path.endswith(".ts" if ts else ".py"))
        failed = {k for k, r in owner_rules.items() if r["status"] == "failed"}
        for item in items:
            _check(
                item.property_id in failed
                and item.obligation_id == owner_rules[item.property_id]["obligation_id"]
            )
            _check(
                type(item) is type(first)
                and item.method == first.method
                and item.contract_digest == first.contract_digest
                and item.source_digest == first.source_digest
                and item.backend_version == first.backend_version
            )
            if ts:
                _check(
                    item.lock_digest == first.lock_digest
                    and item.execution_digest == first.execution_digest
                    and item.context_digest == first.context_digest
                    and item.emit_digest == first.emit_digest
                    and item.generator_version == first.generator_version
                )
        if ts and first.method == "transition":
            _check({"return-shape", "state-shape"} < owner_rules.keys())
            _validate_transition_group(items, set(owner_rules), failed)


def _validate_transition_group(items, keys, failed):
    observations = {}
    layout = None
    result_type = None
    for item in items:
        w = item.witness
        current = tuple(map(type, w.initial)), tuple(map(type, w.arguments))
        if layout is None:
            layout = current
        _check(layout == current and set(w.failed_ids) <= failed)
        if w.result is not None:
            if result_type is None:
                result_type = type(w.result)
            _check(type(w.result) is result_type)
        if w.reason == "exception":
            _check(set(w.failed_ids) == keys)
        _check(observations.setdefault((w.initial, w.arguments), w) == w)


def _valid_section(section, requirements=()):
    try:
        records = _parse_section(section)
        if section["version"] == 4:
            _validate_v4(records, requirements)
            return True
        for item in records:
            if not item.file_path.endswith(".ts"):
                continue
            expected = _property_id(
                (item.manifest_path, item.file_path, item.function_name),
                item.property_id,
            )
            if not item.counterexample_id.startswith("ce3-"):
                # Preserve legacy data-only reads of misplaced Python records.
                _check(section["version"] < 3 and item.obligation_id != expected)
                continue
            _check(item.obligation_id == expected)
            matches = [
                r
                for r in requirements
                if isinstance(r, dict) and r.get("obligation_id") == item.obligation_id
            ]
            _check(len(matches) == 1)
            row = matches[0]
            _check(
                row["required"] is True
                and row["status"] == "failed"
                and row["signature"] is None
                and row["scope"] == "artifact"
                and row["rule"] == "property"
                and row["manifest"] == item.manifest_path
                and row["property_id"] == item.property_id
                and row["file_path"] == item.file_path
                and row["qualified_name"] == item.function_name
            )
        return True
    except _ERRORS:
        return False


def read_counterexamples(packet_path: Path) -> tuple[Counterexample, ...]:
    from .failure_packet import (
        _open_owned_packet,
        _require_path_still_matches_fd,
        _require_single_link,
    )

    path = Path(packet_path)
    _check(path.absolute() == path.resolve() and ".." not in path.parts)
    opened = _open_owned_packet(path, create=False, read_only=True)
    _check(opened is not None)
    fd, payload = opened
    try:
        _require_path_still_matches_fd(path, fd)
        _require_single_link(path, fd)
        _check(payload["exit_code"] == 1 and "counterexamples" in payload)
        return _parse_section(payload["counterexamples"])
    finally:
        os.close(fd)
