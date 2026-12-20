"""Re-evaluate one approved scalar witness against the current implementation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .counterexamples import _authorize, _check, _ERRORS, read_counterexamples
from .semantic_execution import _run_semantic, _witness_failures


@dataclass(frozen=True)
class ReplayResult:
    counterexample_id: str
    obligation_id: str
    property_id: str
    method: str
    backend_version: str
    original_source_digest: str
    current_source_digest: str
    source_changed: bool
    status: str
    actual: int | bool | None
    diagnostic: str | None


def replay_counterexample(
    project_root: Path,
    packet_path: Path,
    counterexample_id: str,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> ReplayResult:
    """Check only the selected property, without updating verification state."""
    try:
        root = project_root.resolve(strict=True)
        path = root / packet_path
        records = read_counterexamples(path)
        matches = [
            item for item in records if item.counterexample_id == counterexample_id
        ]
        _check(len(matches) == 1)
        item = matches[0]
        _check(item.witness is not None and item.lock_digest)
        plan, lock, current = _authorize(root, item)
        observed = _run_semantic(
            root,
            item.file_path,
            plan,
            timeout_seconds,
            output_limit_bytes,
            inputs=item.witness.inputs,
        )
        _check(_authorize(root, item)[1:] == (lock, current))
        _check(records == read_counterexamples(path))
        passed = (
            observed.reason == "satisfied"
            or item.property_id not in _witness_failures(plan, observed)
        )
        status = (
            "satisfied"
            if passed
            else "reproduced" if observed == item.witness else "changed-failure"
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
            observed.actual,
            None if passed else observed.reason,
        )
    except _ERRORS:
        raise ValueError(
            "Replay requires a current approved case and stable supervised execution"
        ) from None
