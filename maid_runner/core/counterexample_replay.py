"""Re-evaluate one approved scalar witness against the current implementation."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from .transition_execution import TransitionObservation
from .counterexamples import _inputs, _authorize, _check, _ERRORS, read_counterexamples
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
    transition: TransitionObservation | None = None


def _walk_packet_path(root: Path, packet_path: Path) -> Path:
    """Resolve parent steps only through real, symlink-free directories."""
    absolute = packet_path.is_absolute()
    original = packet_path if absolute else root / packet_path
    parts = packet_path.parts[1:] if absolute else packet_path.parts
    current = Path(packet_path.anchor) if absolute else root
    _check(bool(parts))
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "..":
            _check(not last)
            current = current.parent
            continue
        current = current / part
        mode = os.lstat(current).st_mode
        _check(not stat.S_ISLNK(mode) and (last or stat.S_ISDIR(mode)))
    # The kernel lookup keeps search-permission checks on every original component.
    _check(os.path.samestat(os.stat(original), os.lstat(current)))
    return current


def replay_counterexample(
    project_root: Path,
    packet_path: Path,
    counterexample_id: str,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> ReplayResult:
    """Check only the selected property, without updating verification state."""
    if isinstance(counterexample_id, str) and counterexample_id.startswith(
        ("ce3-", "ce4-")
    ):
        from .typescript_replay import replay_typescript_case

        return replay_typescript_case(
            project_root,
            packet_path,
            counterexample_id,
            timeout_seconds,
            output_limit_bytes,
        )
    try:
        root = project_root.resolve(strict=True)
        path = _walk_packet_path(root, packet_path)
        records = read_counterexamples(path)
        matches = [
            item for item in records if item.counterexample_id == counterexample_id
        ]
        _check(len(matches) == 1)
        item = matches[0]
        _check(item.file_path.endswith(".py"))
        _check(item.witness is not None and item.lock_digest)
        plan, lock, current = _authorize(root, item)
        observed = _run_semantic(
            root,
            item.file_path,
            plan,
            timeout_seconds,
            output_limit_bytes,
            inputs=_inputs(plan, item.witness),
        )
        _check(_authorize(root, item)[1:] == (lock, current))
        _check(records == read_counterexamples(path))
        transition = isinstance(observed, TransitionObservation)
        passed = (
            item.property_id not in observed.failed_ids
            if transition
            else (
                observed.reason == "satisfied"
                or item.property_id not in _witness_failures(plan, observed)
            )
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
            observed.result if transition else observed.actual,
            None if passed else observed.reason,
            observed if transition else None,
        )
    except _ERRORS:
        raise ValueError(
            "Replay requires a current approved case and stable supervised execution"
        ) from None
