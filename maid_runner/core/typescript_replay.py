"""Read-only verification of one approved TypeScript case against fresh emit."""

import os
from dataclasses import replace
from pathlib import Path

import yaml

from .counterexample_replay import ReplayResult, _walk_packet_path
from .counterexamples import _authorize, _check, _ERRORS, _parse_section
from .failure_packet import (
    _open_owned_packet,
    _require_path_still_matches_fd,
    _require_single_link,
)
from .generated_evidence import _version
from .semantic_expressions import failed_postconditions
from .typescript_contract import prepare_typescript_contract
from .typescript_counterexamples import TypeScriptCounterexample, _context_digest
from .typescript_freshness import _current_inputs
from .typescript_program import (
    _deadline,
    _identity,
    _read_json,
    _remaining,
    _sha,
    resolve_typescript_program,
    resolve_typescript_transition_program,
)
from .typescript_worker import run_typescript_cases


def _snapshot_packet(root, packet_path):
    path = _walk_packet_path(root, packet_path)
    opened = _open_owned_packet(path, create=False, read_only=True)
    if opened is None:
        raise ValueError("Missing packet")
    fd, payload = opened
    try:
        stat = os.fstat(fd)
        raw = os.pread(fd, 4 * 1024 * 1024 + 1, 0)
        _check(
            len(raw) == stat.st_size <= 4 * 1024 * 1024 and _read_json(raw) == payload
        )
        _check(payload["exit_code"] == 1)
        records = _parse_section(payload["counterexamples"])
        _require_path_still_matches_fd(path, fd)
        _require_single_link(path, fd)
        return records, (path, stat.st_dev, stat.st_ino, stat.st_ctime_ns, _sha(raw))
    finally:
        os.close(fd)


def _historical_program(item, program, inputs):
    path = item.file_path
    _check(
        item.context_digest
        == _context_digest(
            path, inputs, program.runtime_version, program.compiler_version
        )
    )
    # The recorded application may have been repaired. Bind the historical
    # digest to the old source and emit, never to bytes supplied as code.
    old = tuple((k, item.source_digest if k == path else v) for k, v in inputs)
    _check(
        item.execution_digest
        == _identity(
            path,
            program.export_name,
            program.parameter_types,
            program.return_type,
            old,
            program.runtime_version,
            program.compiler_version,
            item.emit_digest,
        )
    )
    if program.source_digest == item.source_digest:
        _check(program.emit_digest == item.emit_digest)


def replay_typescript_case(
    project_root: Path,
    packet_path: Path,
    counterexample_id: str,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> ReplayResult:
    """Rebuild authority locally and check just the selected rule and tuple."""
    try:
        deadline = _deadline(timeout_seconds, output_limit_bytes)
        root = project_root.resolve(strict=True)
        snapshot = _snapshot_packet(root, packet_path)
        records = snapshot[0]
        selected = [r for r in records if r.counterexample_id == counterexample_id]
        _check(len(selected) == 1)
        item = selected[0]
        _check(
            type(item) is TypeScriptCounterexample and item.witness and item.lock_digest
        )
        if item.method == "generated":
            _check(item.generator_version == _version())
        plan, lock, current = _authorize(root, item)
        if item.role == "minimized":
            original = next(
                r
                for r in records
                if r.obligation_id == item.obligation_id and r.role == "original"
            )
            _check(plan.artifact.contract.generation.shrink_steps > 0)
            _check(_authorize(root, original)[1:] == (lock, current))
        inputs = _current_inputs(root, item.file_path, plan)
        _check(inputs is not None and dict(inputs)[item.file_path] == current)
        transition = item.method == "transition"
        resolve = (
            resolve_typescript_transition_program
            if transition
            else resolve_typescript_program
        )
        program = resolve(
            root, item.file_path, plan, _remaining(deadline), output_limit_bytes
        )
        _check(current == program.source_digest)
        _historical_program(item, program, inputs)

        def unchanged():
            _remaining(deadline)
            _check(_authorize(root, item)[1:] == (lock, current))
            _check(_current_inputs(root, item.file_path, plan) == inputs)
            _check(_snapshot_packet(root, packet_path) == snapshot)
            _remaining(deadline)

        unchanged()
        observation = None
        if transition:
            from .typescript_transition_evidence import _observe_selected

            observation = _observe_selected(
                root,
                program,
                plan,
                item.witness,
                item.property_id,
                deadline,
                output_limit_bytes,
            )
            actual = observation.result
            failed = bool(observation.failed_ids)
            reproduced = observation == replace(
                item.witness, failed_ids=(item.property_id,)
            )
        else:
            args = item.witness.inputs
            (actual,) = run_typescript_cases(
                root, program, (args,), _remaining(deadline), output_limit_bytes
            )
            # A sibling expression can overflow even when the selected rule
            # passes. Narrow only this judgement, never the approved identity.
            artifact = plan.artifact
            contract = artifact.contract
            rules = tuple(r for r in contract.ensures if r.id == item.property_id)
            _check(len(rules) == 1)
            selected_plan = prepare_typescript_contract(
                item.file_path,
                replace(artifact, contract=replace(contract, ensures=rules)),
            )
            failed = item.property_id in failed_postconditions(
                selected_plan, args, actual
            )
            reproduced = actual == item.witness.actual
        unchanged()
        status = (
            "satisfied"
            if not failed
            else "reproduced" if reproduced else "changed-failure"
        )
        return ReplayResult(
            item.counterexample_id,
            item.obligation_id,
            item.property_id,
            item.method,
            item.backend_version,
            item.source_digest,
            current,
            current != item.source_digest,
            status,
            actual,
            (observation.reason if observation else "violation") if failed else None,
            observation,
        )
    except (*_ERRORS, SyntaxError, AttributeError, StopIteration, yaml.YAMLError):
        raise ValueError(
            "Replay requires a current approved case and stable supervised execution"
        ) from None
