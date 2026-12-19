"""Stable, per-manifest identities for verification requirements."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath

_STATES = {"pending", "satisfied", "failed", "skipped", "unsupported", "inconclusive"}
_KINDS = {
    "stage": {"stage"},
    "command": {"command"},
    "artifact": {"runtime", "knockout", "property"},
    "manifest": {"runtime", "knockout", "property"},
}


def _relative(path: str) -> str:
    normalized = PurePosixPath(path)
    if (
        not normalized.parts
        or normalized.is_absolute()
        or ".." in normalized.parts
        or "\\" in path
        or PureWindowsPath(path).drive
        or "\0" in path
    ):
        raise ValueError("Expected a project-relative POSIX path")
    return normalized.as_posix()


@dataclass(frozen=True, kw_only=True)
class VerificationObligation:
    """An expected check with an optional observation. Only identity fields are hashed."""

    manifest_path: str
    scope: str
    rule: str
    requirement: str
    required: bool
    evidence_kind: str
    file_path: str | None = None
    artifact_kind: str | None = None
    qualified_name: str | None = None
    signature: str | None = None
    command: tuple[str, ...] | None = field(default=None, repr=False)
    property_id: str | None = None
    source: str | None = None
    status: str = "pending"
    diagnostic: str | None = None
    obligation_id: str = field(init=False)

    def __post_init__(self) -> None:
        if (
            self.evidence_kind not in _KINDS.get(self.scope, ())
            or self.status not in _STATES
        ):
            raise ValueError("Invalid scope, evidence kind or status")
        if (
            not self.rule.strip()
            or not self.requirement.strip()
            or not isinstance(self.required, bool)
        ):
            raise ValueError("Invalid requirement")
        if self.status != "pending" and not self.source:
            raise ValueError("Observed results need a source")
        if self.status not in ("pending", "satisfied") and not self.diagnostic:
            raise ValueError("Adverse results need a diagnostic")
        context = (
            self.file_path,
            self.artifact_kind,
            self.qualified_name,
            self.signature,
            self.property_id,
        )
        if any(
            v is not None and not v.strip()
            for v in (*context, self.source, self.diagnostic)
        ):
            raise ValueError("Empty context")
        if self.scope == "artifact":
            if not self.file_path or not self.artifact_kind or not self.qualified_name:
                raise ValueError("Incomplete artifact identity")
            object.__setattr__(self, "file_path", _relative(self.file_path))
        elif any(v is not None for v in context):
            raise ValueError("Unexpected artifact identity")
        if self.scope == "command":
            if (
                self.rule not in ("implementation", "acceptance")
                or not isinstance(self.command, tuple)
                or not self.command
                or not all(isinstance(t, str) for t in self.command)
                or not self.command[0].strip()
            ):
                raise ValueError("Expected a command stream and argv")
        elif self.command is not None:
            raise ValueError("Unexpected command")
        object.__setattr__(self, "manifest_path", _relative(self.manifest_path))
        key = (
            self.manifest_path,
            self.scope,
            self.rule,
            self.file_path,
            self.artifact_kind,
            self.qualified_name,
            self.signature,
            self.command,
            self.property_id,
        )
        data = json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode()
        object.__setattr__(
            self, "obligation_id", "v1:" + hashlib.sha256(data).hexdigest()
        )


def order_obligations(
    records: tuple[VerificationObligation, ...],
) -> tuple[VerificationObligation, ...]:
    if len({r.obligation_id for r in records}) != len(records):
        raise ValueError("Duplicate obligation identity")
    return tuple(sorted(records, key=lambda r: r.obligation_id))
