"""Summary view helpers for MAID verify results."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .contract_impact import ContractImpact
    from .trust_boundaries import TrustBoundary

from maid_runner.core.verification_obligation import VerificationObligation
from maid_runner.core.result import (
    Severity,
    ValidationError,
    VerificationResult,
    SemanticCheck,
)


@dataclass(frozen=True)
class VerifyWarningGroup:
    code: Optional[str]
    message: str
    location: Optional[str]
    count: int


@dataclass(frozen=True)
class VerifyRecoveryGroup:
    """Repeated E701 recovery guidance with contributing manifest paths."""

    code: str
    suggestion: str
    manifest_paths: tuple[str, ...]
    count: int


@dataclass(frozen=True)
class VerifySummary:
    success: bool
    blocking_stages: tuple[str, ...]
    warning_blocking_stages: tuple[str, ...]
    passed_stages: tuple[str, ...]
    skipped_stages: tuple[str, ...]
    warning_groups: tuple[VerifyWarningGroup, ...]
    info_groups: tuple[VerifyWarningGroup, ...]
    raw_warning_count: int
    raw_info_count: int
    recovery_groups: tuple[VerifyRecoveryGroup, ...] = ()
    obligations: tuple[VerificationObligation, ...] = ()
    trust_boundaries: tuple[TrustBoundary, ...] = ()
    semantic_checks: tuple[SemanticCheck, ...] = ()
    contract_impact: ContractImpact | None = None


def build_verify_summary(result: VerificationResult) -> VerifySummary:
    warning_counts: dict[tuple[Optional[str], Optional[str], str], int] = {}
    ordered_keys: list[tuple[Optional[str], Optional[str], str]] = []

    for warning in _iter_validation_warnings(result):
        key = (_error_code(warning), _render_location(warning), warning.message)
        if key not in warning_counts:
            ordered_keys.append(key)
            warning_counts[key] = 0
        warning_counts[key] += 1

    info_counts: dict[Optional[str], int] = {}
    ordered_info_codes: list[Optional[str]] = []
    for info in _iter_validation_infos(result):
        code = _error_code(info)
        if code not in info_counts:
            ordered_info_codes.append(code)
            info_counts[code] = 0
        info_counts[code] += 1

    warning_groups = tuple(
        VerifyWarningGroup(
            code=code,
            location=location,
            message=message,
            count=warning_counts[(code, location, message)],
        )
        for code, location, message in ordered_keys
    )
    info_groups = tuple(
        VerifyWarningGroup(
            code=code,
            location=None,
            message=_info_group_message(code, info_counts[code]),
            count=info_counts[code],
        )
        for code in ordered_info_codes
    )
    recovery_groups = _build_recovery_groups(result)

    return VerifySummary(
        trust_boundaries=result.trust_boundaries,
        semantic_checks=result.semantic_checks,
        contract_impact=result.contract_impact,
        success=all(stage.success for stage in result.stages),
        blocking_stages=tuple(
            stage.name for stage in result.stages if not stage.success
        ),
        warning_blocking_stages=tuple(
            stage.name
            for stage in result.stages
            if not stage.success and _stage_is_warning_driven(stage)
        ),
        passed_stages=tuple(
            stage.name
            for stage in result.stages
            if stage.success and getattr(stage, "skip_reason", None) is None
        ),
        skipped_stages=tuple(
            stage.name
            for stage in result.stages
            if getattr(stage, "skip_reason", None) is not None
        ),
        warning_groups=warning_groups,
        info_groups=info_groups,
        recovery_groups=recovery_groups,
        raw_warning_count=sum(warning_counts.values()),
        raw_info_count=sum(info_counts.values()),
    )


def _build_recovery_groups(
    result: VerificationResult,
) -> tuple[VerifyRecoveryGroup, ...]:
    counts: dict[tuple[str, str], int] = {}
    manifest_paths: dict[tuple[str, str], list[str]] = {}
    ordered_keys: list[tuple[str, str]] = []

    for validation in _iter_manifest_validations(result):
        manifest_path = getattr(validation, "manifest_path", None)
        if not manifest_path:
            continue
        for error in getattr(validation, "errors", ()):
            code = _error_code(error)
            suggestion = getattr(error, "suggestion", None)
            if code != "E701" or not suggestion:
                continue
            key = (code, str(suggestion))
            if key not in counts:
                ordered_keys.append(key)
                counts[key] = 0
                manifest_paths[key] = []
            counts[key] += 1
            rendered_manifest_path = str(manifest_path)
            if rendered_manifest_path not in manifest_paths[key]:
                manifest_paths[key].append(rendered_manifest_path)

    return tuple(
        VerifyRecoveryGroup(
            code=code,
            suggestion=suggestion,
            manifest_paths=tuple(manifest_paths[(code, suggestion)]),
            count=counts[(code, suggestion)],
        )
        for code, suggestion in ordered_keys
        if counts[(code, suggestion)] > 1
    )


def _iter_manifest_validations(result: VerificationResult):
    for stage in result.stages:
        validation = getattr(stage, "_validation", None)
        if validation is None:
            continue
        nested = getattr(validation, "results", None)
        if nested is not None:
            yield from nested
        elif getattr(validation, "manifest_path", None):
            yield validation


def _iter_validation_warnings(result: VerificationResult):
    for stage in result.stages:
        for finding in _iter_stage_findings(stage):
            if _is_warning(finding):
                yield finding


def _iter_validation_infos(result: VerificationResult):
    for stage in result.stages:
        for finding in _iter_stage_findings(stage):
            if _is_info(finding):
                yield finding


def _stage_is_warning_driven(stage) -> bool:
    saw_warning = False

    for finding in _iter_stage_findings(stage):
        if _is_error(finding):
            return False
        if _is_warning(finding):
            saw_warning = True

    return saw_warning


def _iter_stage_findings(stage):
    validation = getattr(stage, "_validation", None)
    if validation is not None:
        yield from _iter_validation_findings(validation)

    for error in getattr(stage, "_errors", ()):
        if _holds_nested_findings(error):
            yield from _iter_validation_findings(error)
        else:
            yield error


def _holds_nested_findings(candidate) -> bool:
    """Whether a stage error entry is a report wrapping findings, not a finding.

    Stages such as artifact_coverage and knockout store a whole report object in
    ``_errors``; its ValidationErrors live in the report's own ``errors`` tuple.
    Such a report is traversed instead of being yielded, so the container is
    never counted alongside the findings it holds. ValidationError and the plain
    strings other stages store expose none of these attributes.

    A candidate carrying its own ``severity`` is treated as a finding even if it
    also exposes nested attributes, so a future finding type that grows one is
    counted rather than silently dropped.
    """
    if hasattr(candidate, "severity"):
        return False
    return any(
        hasattr(candidate, attribute)
        for attribute in ("errors", "warnings", "chain_errors")
    )


def _iter_validation_findings(validation):
    yield from getattr(validation, "errors", ())
    yield from getattr(validation, "warnings", ())
    yield from getattr(validation, "chain_errors", ())

    for item in getattr(validation, "results", ()):
        yield from getattr(item, "errors", ())
        yield from getattr(item, "warnings", ())


def _is_warning(error: ValidationError) -> bool:
    severity = getattr(error, "severity", None)
    return getattr(severity, "value", severity) == Severity.WARNING.value


def _is_info(error: ValidationError) -> bool:
    severity = getattr(error, "severity", None)
    return getattr(severity, "value", severity) == Severity.INFO.value


def _is_error(error) -> bool:
    severity = getattr(error, "severity", None)
    if severity is None:
        return True
    return getattr(severity, "value", severity) == Severity.ERROR.value


def _error_code(error: ValidationError) -> Optional[str]:
    code = getattr(error, "code", None)
    value = getattr(code, "value", code)
    if value is None:
        return None
    return str(value)


def _info_group_message(code: Optional[str], count: int) -> str:
    if code == "E307":
        plural = "" if count == 1 else "s"
        return f"no validator available for {count} declared non-code file{plural}"
    plural = "" if count == 1 else "s"
    return f"{count} informational diagnostic{plural}"


def _render_location(error: ValidationError) -> Optional[str]:
    location = getattr(error, "location", None)
    if location is None:
        return None

    file = getattr(location, "file", None)
    if not file:
        return None

    rendered = str(file)
    line = getattr(location, "line", None)
    column = getattr(location, "column", None)
    end_line = getattr(location, "end_line", None)
    end_column = getattr(location, "end_column", None)

    if line is not None:
        rendered = f"{rendered}:{line}"
        if column is not None:
            rendered = f"{rendered}:{column}"

    if end_line is not None:
        rendered = f"{rendered}-{end_line}"
        if end_column is not None:
            rendered = f"{rendered}:{end_column}"

    return rendered
