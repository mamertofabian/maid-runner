"""Runtime execution coverage checks for declared Python artifacts."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from maid_runner.core._runtime_command_executor import (
    RuntimeCommandExecutor,
    RuntimeCommandRecord,
    RuntimeFileExecution,
    SubprocessRuntimeCommandExecutor,
)
from maid_runner.core._knockout_snapshot import ProjectSnapshotBackend
from maid_runner.core._test_command_execution import _darwin_worker_scope
from maid_runner.core.config import load_config
from maid_runner.core.diagnostic_policy import no_validator_severity
from maid_runner.core.module_paths import file_to_module_path, resolve_reexport
from maid_runner.core.result import (
    ErrorCode,
    Location,
    Severity,
    ValidationError,
    _FailedCommand,
)
from maid_runner.core.types import ArtifactKind, ArtifactSpec, Manifest
from maid_runner.core.runtime_evidence import (
    _runtime_evidence_is_current,
    RuntimeCommandEvidence,
    RuntimeCommandIdentity,
    RuntimeEvidenceBundle,
)

if TYPE_CHECKING:
    from maid_runner.core._artifact_coverage_fallback_worker import (
        ArtifactCoverageFallbackRun,
    )


_PYTEST_SUMMARY_DURATION = re.compile(
    r"(?m)^(?P<prefix>(?:=+[ \t]*)?(?:\d+[ \t]+(?:failed|passed|skipped|"
    r"xfailed|xpassed|deselected|error|errors|warning|warnings)"
    r"(?:,[ \t]*)?)+[ \t]+in[ \t]+)\d+(?:\.\d+)?s"
    r"(?P<suffix>[ \t]*=+)?(?P<trailing>[ \t]*\r?)$"
)


@dataclass(frozen=True)
class ArtifactCoverageFinding:
    artifact_name: str
    artifact_kind: str
    parent_class: str | None
    file_path: str
    executed: bool

    def to_dict(self) -> dict:
        return {
            "artifact_name": self.artifact_name,
            "artifact_kind": self.artifact_kind,
            "parent_class": self.parent_class,
            "file_path": self.file_path,
            "executed": self.executed,
        }


@dataclass(frozen=True)
class ArtifactCoverageExecutionSummary:
    """Batch-level disclosure of how the exact coverage commands executed.

    Silent parallelism would be worse than the serial loop it replaces, so a
    batch that ran isolated lanes always carries this summary through every
    per-manifest report. The counts describe the whole batch, not one manifest.
    """

    command_count: int
    isolated_count: int
    serial_count: int
    lane_count: int

    def to_dict(self) -> dict:
        return {
            "command_count": self.command_count,
            "isolated_count": self.isolated_count,
            "serial_count": self.serial_count,
            "lane_count": self.lane_count,
        }

    def describe(self) -> str:
        return (
            f"{self.command_count} unique commands, "
            f"{self.isolated_count} isolated ({self.lane_count} lanes), "
            f"{self.serial_count} serial in-place"
        )


@dataclass(frozen=True)
class ArtifactCoverageReport:
    findings: tuple[ArtifactCoverageFinding, ...]
    errors: tuple[ValidationError, ...]
    execution: ArtifactCoverageExecutionSummary | None = None
    provenance: str | None = None
    cache_hit: bool = False

    @property
    def success(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        payload = {
            "success": self.success,
            "findings": [finding.to_dict() for finding in self.findings],
            "errors": [error.to_dict() for error in self.errors],
        }
        if self.execution is not None:
            payload["execution"] = self.execution.to_dict()
        if self.provenance is not None:
            payload["provenance"] = self.provenance
        if self.cache_hit:
            payload["cache_hit"] = True
        return payload


def merge_artifact_coverage_reports(
    reports: Iterable[ArtifactCoverageReport],
) -> ArtifactCoverageReport:
    """Union coverage findings while retaining fail-closed diagnostics."""
    findings_by_identity: dict[
        tuple[str, str, str | None, str], ArtifactCoverageFinding
    ] = {}
    preserved_errors: list[ValidationError] = []
    execution: ArtifactCoverageExecutionSummary | None = None

    for report in reports:
        if execution is None and report.execution is not None:
            execution = report.execution

        false_finding_counts: dict[tuple[str, str], int] = {}
        for finding in report.findings:
            if finding.executed:
                continue
            diagnostic_identity = (
                finding.file_path,
                _display_artifact_name(finding),
            )
            false_finding_counts[diagnostic_identity] = (
                false_finding_counts.get(diagnostic_identity, 0) + 1
            )

        e710_identities: list[tuple[str, str] | None] = []
        e710_counts: dict[tuple[str, str], int] = {}
        for error in report.errors:
            if error.code != ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS:
                e710_identities.append(None)
                continue
            identity = next(
                (
                    candidate
                    for candidate in false_finding_counts
                    if error.location is not None
                    and error.location.file == candidate[0]
                    and f"'{candidate[1]}'" in error.message
                ),
                None,
            )
            e710_identities.append(identity)
            if identity is not None:
                e710_counts[identity] = e710_counts.get(identity, 0) + 1

        for error, identity in zip(report.errors, e710_identities):
            if error.code != ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS:
                preserved_errors.append(error)
                continue
            if (
                identity is None
                or e710_counts[identity] != false_finding_counts[identity]
            ):
                preserved_errors.append(error)

        for finding in report.findings:
            identity = (
                finding.file_path,
                finding.artifact_kind,
                finding.parent_class,
                finding.artifact_name,
            )
            existing = findings_by_identity.get(identity)
            if existing is None or (finding.executed and not existing.executed):
                findings_by_identity[identity] = finding

    merged_findings = tuple(findings_by_identity.values())
    for finding in merged_findings:
        if not finding.executed:
            preserved_errors.append(
                ValidationError(
                    code=ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS,
                    message=(
                        "No body line of declared artifact "
                        f"'{_display_artifact_name(finding)}' was executed by tests"
                    ),
                    location=Location(file=finding.file_path),
                    suggestion=(
                        "Strengthen the behavioral test so it executes the "
                        "declared artifact body."
                    ),
                )
            )

    return ArtifactCoverageReport(
        findings=merged_findings,
        errors=tuple(preserved_errors),
        execution=execution,
    )


@dataclass(frozen=True)
class EvidenceArtifactCoverageResult:
    """Per-manifest reports and exact commands used as safe fallbacks."""

    reports: Mapping[str, ArtifactCoverageReport]
    fallback_identities: tuple[RuntimeCommandIdentity, ...]
    isolated_fallback_identities: tuple[RuntimeCommandIdentity, ...]
    serial_fallback_identities: tuple[RuntimeCommandIdentity, ...]
    complete: bool
    isolated_worker_errors: tuple[ValidationError, ...] = ()
    isolated_material_project_writes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "reports", MappingProxyType(dict(self.reports)))
        object.__setattr__(self, "fallback_identities", tuple(self.fallback_identities))
        object.__setattr__(
            self,
            "isolated_fallback_identities",
            tuple(self.isolated_fallback_identities),
        )
        object.__setattr__(
            self,
            "serial_fallback_identities",
            tuple(self.serial_fallback_identities),
        )
        object.__setattr__(
            self, "isolated_worker_errors", tuple(self.isolated_worker_errors)
        )
        object.__setattr__(
            self,
            "isolated_material_project_writes",
            tuple(self.isolated_material_project_writes),
        )


def coverage_is_available() -> bool:
    try:
        import coverage  # noqa: F401
    except ImportError:
        return False
    return True


def run_artifact_coverage(
    manifest: Manifest,
    project_root: Path,
    executor: RuntimeCommandExecutor | None = None,
) -> ArtifactCoverageReport:
    if executor is None:
        if not coverage_is_available():
            return _coverage_unavailable_report()
        executor = SubprocessRuntimeCommandExecutor()

    root = Path(project_root)
    timeout_seconds = load_config(root).artifact_coverage.timeout_seconds
    coverage_targets = _coverage_targets(manifest, root)
    if not coverage_targets:
        return ArtifactCoverageReport(findings=(), errors=())

    target_files = _coverage_target_files(root, coverage_targets)
    command_errors: list[ValidationError] = []
    report_errors: list[ValidationError] = []
    execution_data: dict[str, RuntimeFileExecution] = {}
    for original_command in manifest.validate_commands:
        pytest_args = _pytest_args(original_command)
        if pytest_args is None:
            continue
        command_run = executor.execute(
            pytest_args,
            target_files,
            root,
            timeout_seconds,
        )
        if command_run.returncode != 0:
            command_errors.append(
                _coverage_command_error(
                    original_command,
                    manifest_path=manifest.source_path,
                    exit_code=command_run.returncode,
                    stdout=command_run.stdout,
                    stderr=command_run.stderr,
                )
            )
        if command_run.report_errors and not report_errors:
            report_errors.extend(command_run.report_errors)
        _merge_execution_data(execution_data, command_run.execution_data)

    if report_errors:
        execution_data = {}

    findings, execution_errors, incomplete = _evaluate_instrumented_targets(
        manifest, root, coverage_targets, execution_data
    )
    return ArtifactCoverageReport(
        findings=tuple(findings),
        errors=tuple(command_errors + report_errors + execution_errors),
        provenance="partial" if incomplete else "exact",
    )


def run_artifact_coverage_batch(
    manifests: Sequence[Manifest],
    project_root: Path,
    executor: RuntimeCommandExecutor | None = None,
    *,
    jobs: int | None = None,
    max_processes: int | None = None,
    snapshot_backend: ProjectSnapshotBackend | None = None,
    isolated_runner: (
        Callable[
            [
                Sequence[RuntimeCommandIdentity],
                Path,
                Mapping[RuntimeCommandIdentity, set[str]],
                ProjectSnapshotBackend,
                RuntimeCommandExecutor,
                int,
                int,
            ],
            ArtifactCoverageFallbackRun,
        ]
        | None
    ) = None,
) -> dict[str, ArtifactCoverageReport]:
    """Run shared pytest commands once and return per-manifest reports.

    With more than one lane the deduplicated unique commands run through the
    hardened isolated boundary (snapshot-per-lane, weighted process budget,
    material-write detection) and only worker-escalated identities replay in
    place. ``jobs`` of one preserves the byte-for-byte serial in-place loop.
    ``None`` ``jobs``/``max_processes`` resolve from ``artifact_coverage``
    and ``test_execution`` config; explicit arguments always win.
    """
    ordered_manifests = list(manifests)
    if executor is None:
        if not coverage_is_available():
            return {
                manifest.source_path: _coverage_unavailable_report()
                for manifest in ordered_manifests
            }
        executor = SubprocessRuntimeCommandExecutor()

    root = Path(project_root)
    config = load_config(root)
    timeout_seconds = config.artifact_coverage.timeout_seconds
    if jobs is None:
        jobs = config.artifact_coverage.fallback_jobs
    if max_processes is None:
        max_processes = config.test_execution.max_processes
    targets_by_manifest = {
        manifest.source_path: _coverage_targets(manifest, root)
        for manifest in ordered_manifests
    }
    commands_by_manifest: dict[str, list[tuple[tuple[str, ...], tuple[str, ...]]]] = {}
    target_files_by_command: dict[tuple[str, ...], set[str]] = {}
    command_by_pytest_args: dict[tuple[str, ...], tuple[str, ...]] = {}

    for manifest in ordered_manifests:
        targets = targets_by_manifest[manifest.source_path]
        command_entries: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        if targets:
            target_files = _coverage_target_files(root, targets)
            for command in manifest.validate_commands:
                pytest_args = _pytest_args(command)
                if pytest_args is None:
                    continue
                command_entries.append((pytest_args, command))
                target_files_by_command.setdefault(pytest_args, set()).update(
                    target_files
                )
                command_by_pytest_args.setdefault(pytest_args, tuple(command))
        commands_by_manifest[manifest.source_path] = command_entries

    isolated_ran = jobs > 1 and bool(target_files_by_command)
    if isolated_ran:
        command_runs, uncovered_errors, summary = _run_coverage_commands_isolated(
            target_files_by_command,
            command_by_pytest_args,
            root,
            executor,
            timeout_seconds,
            jobs,
            max_processes,
            snapshot_backend,
            isolated_runner,
        )
    else:
        command_runs = {
            pytest_args: executor.execute(
                pytest_args,
                target_files,
                root,
                timeout_seconds,
            )
            for pytest_args, target_files in target_files_by_command.items()
        }
        uncovered_errors = {}
        summary = None

    reports: dict[str, ArtifactCoverageReport] = {}
    for manifest in ordered_manifests:
        manifest_path = manifest.source_path
        targets = targets_by_manifest[manifest_path]
        command_entries = commands_by_manifest[manifest_path]
        if not targets:
            reports[manifest_path] = ArtifactCoverageReport(findings=(), errors=())
            continue
        if not command_entries:
            reports[manifest_path] = run_artifact_coverage(
                manifest,
                root,
                executor=executor,
            )
            continue

        command_errors: list[ValidationError] = []
        report_errors: list[ValidationError] = []
        execution_data: dict[str, RuntimeFileExecution] = {}
        for pytest_args, original_command in command_entries:
            command_run = command_runs.get(pytest_args)
            if command_run is None:
                command_errors.extend(uncovered_errors.get(pytest_args, ()))
                continue
            if command_run.returncode != 0:
                command_errors.append(
                    _coverage_command_error(
                        original_command,
                        manifest_path=manifest.source_path,
                        exit_code=command_run.returncode,
                        stdout=command_run.stdout,
                        stderr=command_run.stderr,
                    )
                )
            if command_run.report_errors and not report_errors:
                report_errors.extend(command_run.report_errors)
            _merge_execution_data(execution_data, command_run.execution_data)

        if report_errors:
            execution_data = {}
        findings, execution_errors, incomplete = _evaluate_instrumented_targets(
            manifest, root, targets, execution_data
        )
        reports[manifest_path] = ArtifactCoverageReport(
            findings=tuple(findings),
            errors=tuple(command_errors + report_errors + execution_errors),
            provenance="partial" if incomplete else "exact",
        )

    if summary is not None:
        reports = {
            manifest_path: replace(report, execution=summary)
            for manifest_path, report in reports.items()
        }
    return reports


@_darwin_worker_scope()
def _run_coverage_commands_isolated(
    target_files_by_command: Mapping[tuple[str, ...], set[str]],
    command_by_pytest_args: Mapping[tuple[str, ...], tuple[str, ...]],
    root: Path,
    executor: RuntimeCommandExecutor,
    timeout_seconds: float,
    jobs: int,
    max_processes: int,
    snapshot_backend: ProjectSnapshotBackend | None,
    isolated_runner: object | None,
) -> tuple[
    dict[tuple[str, ...], RuntimeCommandRecord],
    dict[tuple[str, ...], tuple[ValidationError, ...]],
    ArtifactCoverageExecutionSummary,
]:
    """Route unique coverage commands through the isolated lane boundary.

    Records from lanes that were not escalated are authoritative; escalated
    identities replay exactly once in place so a snapshot artifact can never
    become the verdict. Worker diagnostics surface only for an identity that
    ends with neither a record nor an escalation, because that alone is a
    silent evidence hole.
    """
    from maid_runner.core._artifact_coverage_fallback_worker import (
        run_isolated_artifact_coverage_fallbacks,
    )
    from maid_runner.core._knockout_snapshot import (
        SharedEnvironmentProjectSnapshotBackend,
    )

    runner = isolated_runner or run_isolated_artifact_coverage_fallbacks
    backend = snapshot_backend or SharedEnvironmentProjectSnapshotBackend()

    args_by_identity: dict[RuntimeCommandIdentity, tuple[str, ...]] = {}
    targets_by_identity: dict[RuntimeCommandIdentity, set[str]] = {}
    identities: list[RuntimeCommandIdentity] = []
    for index, (pytest_args, target_files) in enumerate(
        target_files_by_command.items()
    ):
        identity = RuntimeCommandIdentity(
            manifest_path="<artifact-coverage-batch>",
            command_index=index,
            command=command_by_pytest_args[pytest_args],
        )
        identities.append(identity)
        args_by_identity[identity] = pytest_args
        targets_by_identity[identity] = target_files

    isolated_run = runner(
        identities,
        root,
        targets_by_identity,
        backend,
        executor,
        jobs,
        max_processes,
    )

    escalated = set(isolated_run.serial_fallback_identities)
    command_runs: dict[tuple[str, ...], RuntimeCommandRecord] = {}
    worker_errors: dict[tuple[str, ...], tuple[ValidationError, ...]] = {}
    for result in isolated_run.results:
        pytest_args = args_by_identity.get(result.identity)
        if pytest_args is None:
            continue
        if result.identity not in escalated and result.command_run is not None:
            command_runs.setdefault(pytest_args, result.command_run)
        if result.errors:
            worker_errors[pytest_args] = tuple(result.errors)

    serial_args: set[tuple[str, ...]] = set()
    for identity in isolated_run.serial_fallback_identities:
        pytest_args = args_by_identity.get(identity)
        if pytest_args is None or pytest_args in serial_args:
            continue
        serial_args.add(pytest_args)
        command_runs[pytest_args] = executor.execute(
            pytest_args,
            target_files_by_command[pytest_args],
            root,
            timeout_seconds,
        )

    uncovered_errors = {
        pytest_args: errors
        for pytest_args, errors in worker_errors.items()
        if pytest_args not in command_runs
    }
    command_count = len(target_files_by_command)
    serial_count = len(serial_args)
    summary = ArtifactCoverageExecutionSummary(
        command_count=command_count,
        isolated_count=command_count - serial_count,
        serial_count=serial_count,
        lane_count=jobs,
    )
    return command_runs, uncovered_errors, summary


def evaluate_artifact_coverage_from_evidence(
    manifests: Sequence[Manifest],
    project_root: Path,
    evidence: RuntimeEvidenceBundle,
    fallback_executor: RuntimeCommandExecutor | None = None,
    fallback_jobs: int = 1,
    max_processes: int = 1,
    snapshot_backend: ProjectSnapshotBackend | None = None,
    isolated_runner: (
        Callable[
            [
                Sequence[RuntimeCommandIdentity],
                Path,
                Mapping[RuntimeCommandIdentity, set[str]],
                ProjectSnapshotBackend,
                RuntimeCommandExecutor,
                int,
                int,
            ],
            ArtifactCoverageFallbackRun,
        ]
        | None
    ) = None,
    evidence_mode: str = "exact",
) -> EvidenceArtifactCoverageResult:
    """Evaluate exact attributed contexts, falling back per unsafe command."""
    from maid_runner.core._artifact_coverage_fallback_worker import (
        run_isolated_artifact_coverage_fallbacks,
    )
    from maid_runner.core._knockout_snapshot import (
        SharedEnvironmentProjectSnapshotBackend,
    )

    ordered_manifests = list(manifests)
    root = Path(project_root).resolve()
    current = _runtime_evidence_is_current(
        evidence,
        ordered_manifests,
        root,
        pytest_workers=evidence.pytest_workers,
        child_environment=(
            fallback_executor._child_environment()
            if isinstance(fallback_executor, SubprocessRuntimeCommandExecutor)
            else None
        ),
    )
    evidence_by_identity = {
        (
            command.identity.manifest_path,
            command.identity.command_index,
            command.identity.command,
        ): command
        for command in evidence.commands
    }
    timeout_seconds = load_config(root).artifact_coverage.timeout_seconds
    executor = fallback_executor
    fallback_identities: list[RuntimeCommandIdentity] = []
    targets_by_identity: dict[RuntimeCommandIdentity, set[str]] = {}
    fallback_runs: dict[RuntimeCommandIdentity, RuntimeCommandRecord] = {}
    reports: dict[str, ArtifactCoverageReport] = {}

    for manifest in ordered_manifests:
        targets = _coverage_targets(manifest, root)
        target_files = _coverage_target_files(root, targets)
        for index, original_command in enumerate(manifest.validate_commands):
            if _pytest_args(original_command) is None:
                continue
            identity = RuntimeCommandIdentity(
                manifest.source_path, index, original_command
            )
            command_evidence = evidence_by_identity.get(
                (manifest.source_path, index, tuple(original_command))
            )
            if (
                evidence_mode != "derived"
                and targets
                and (not current or not _command_evidence_is_reusable(command_evidence))
            ):
                fallback_identities.append(identity)
                targets_by_identity[identity] = target_files

    isolated_identities: tuple[RuntimeCommandIdentity, ...] = ()
    serial_identities: tuple[RuntimeCommandIdentity, ...] = ()
    isolated_worker_errors: tuple[ValidationError, ...] = ()
    isolated_material_project_writes: tuple[str, ...] = ()
    if fallback_identities:
        if executor is None:
            if not coverage_is_available():
                unavailable = {
                    item.source_path: _coverage_unavailable_report()
                    for item in ordered_manifests
                }
                return EvidenceArtifactCoverageResult(
                    unavailable,
                    tuple(fallback_identities),
                    (),
                    (),
                    False,
                )
            executor = SubprocessRuntimeCommandExecutor()
        if fallback_jobs > 1:
            runner = isolated_runner or run_isolated_artifact_coverage_fallbacks
            isolated_run = runner(
                fallback_identities,
                root,
                targets_by_identity,
                snapshot_backend or SharedEnvironmentProjectSnapshotBackend(),
                executor,
                fallback_jobs,
                max_processes,
            )
            isolated_worker_errors = tuple(
                error for result in isolated_run.results for error in result.errors
            )
            isolated_material_project_writes = tuple(
                path
                for result in isolated_run.results
                for path in result.material_project_writes
            )
            escalated = set(isolated_run.serial_fallback_identities)
            isolated_identities = tuple(
                identity
                for identity in fallback_identities
                if identity not in escalated
            )
            serial_identities = tuple(isolated_run.serial_fallback_identities)
            fallback_runs = {
                result.identity: result.command_run
                for result in isolated_run.results
                if result.command_run is not None and result.identity not in escalated
            }
        else:
            serial_identities = tuple(fallback_identities)

        if serial_identities:
            for identity in serial_identities:
                pytest_args = _pytest_args(identity.command)
                if pytest_args is None:  # pragma: no cover - inventoried above
                    continue
                fallback_runs[identity] = executor.execute(
                    pytest_args,
                    targets_by_identity[identity],
                    root,
                    timeout_seconds,
                )

    for manifest in ordered_manifests:
        targets = _coverage_targets(manifest, root)
        if not targets:
            reports[manifest.source_path] = ArtifactCoverageReport((), ())
            continue
        target_files = _coverage_target_files(root, targets)
        command_errors: list[ValidationError] = []
        report_errors: list[ValidationError] = []
        execution_data: dict[str, RuntimeFileExecution] = {}

        for index, original_command in enumerate(manifest.validate_commands):
            pytest_args = _pytest_args(original_command)
            if pytest_args is None:
                continue
            identity = RuntimeCommandIdentity(
                manifest_path=manifest.source_path,
                command_index=index,
                command=original_command,
            )
            command_evidence = evidence_by_identity.get(
                (manifest.source_path, index, tuple(original_command))
            )
            if identity in fallback_runs:
                command_run = fallback_runs[identity]
                command_execution = command_run.execution_data
            else:
                if command_evidence is None:
                    continue
                command_run = command_evidence.result
                command_execution = _execution_from_attributed_contexts(
                    command_evidence
                )

            if command_run.returncode != 0:
                command_errors.append(
                    _coverage_command_error(
                        original_command,
                        manifest_path=manifest.source_path,
                        exit_code=command_run.returncode,
                        stdout=command_run.stdout,
                        stderr=command_run.stderr,
                    )
                )
            if command_run.report_errors and not report_errors:
                report_errors.extend(command_run.report_errors)
            _merge_execution_data(execution_data, command_execution)

        if report_errors:
            execution_data = {}
        findings, execution_errors, incomplete = _evaluate_instrumented_targets(
            manifest, root, targets, execution_data
        )
        reports[manifest.source_path] = ArtifactCoverageReport(
            findings=tuple(findings),
            errors=tuple(command_errors + report_errors + execution_errors),
            provenance="partial" if incomplete else evidence_mode,
        )

    return EvidenceArtifactCoverageResult(
        reports=reports,
        fallback_identities=tuple(fallback_identities),
        isolated_fallback_identities=isolated_identities,
        serial_fallback_identities=serial_identities,
        complete=(
            current
            and not fallback_identities
            and not any(report.provenance == "partial" for report in reports.values())
        ),
        isolated_worker_errors=isolated_worker_errors,
        isolated_material_project_writes=isolated_material_project_writes,
    )


def _command_evidence_is_reusable(
    command: RuntimeCommandEvidence | None,
) -> bool:
    return command is not None and command.completeness.complete


def _execution_from_attributed_contexts(
    command: RuntimeCommandEvidence,
) -> dict[str, RuntimeFileExecution]:
    selected = set(command.selected_nodeids)
    combined: dict[str, RuntimeFileExecution] = {}
    for context in command.contexts:
        if not selected.intersection(context.consuming_nodeids):
            continue
        if (
            context.kind == "fixture"
            and context.context_id in command.completeness.unproven_fixture_lifecycles
        ):
            continue
        if context.kind not in {"node", "fixture", "collection"}:
            continue
        _union_execution_data(combined, context.execution_data)
    return combined


def _union_execution_data(
    destination: dict[str, RuntimeFileExecution],
    source: Mapping[str, RuntimeFileExecution],
) -> None:
    for file_path, execution in source.items():
        existing = destination.get(file_path)
        destination[file_path] = RuntimeFileExecution(
            executed_lines=(
                execution.executed_lines
                if existing is None
                else existing.executed_lines | execution.executed_lines
            ),
            called_qualnames=(
                execution.called_qualnames
                if existing is None
                else existing.called_qualnames | execution.called_qualnames
            ),
        )


def _evaluate_instrumented_targets(
    manifest: Manifest,
    root: Path,
    targets: list[tuple[str, ArtifactSpec]],
    execution_data: Mapping[str, RuntimeFileExecution],
) -> tuple[list[ArtifactCoverageFinding], list[ValidationError], bool]:
    findings, errors = _evaluate_targets(root, targets, execution_data)
    # An empty result already exempts abstract/runtime-exempt contracts from
    # runtime observation. Preserve that established applicability policy.
    instrumentation_errors = (
        _coverage_instrumentation_errors(manifest, root) if findings or errors else []
    )
    if instrumentation_errors:
        # Preserve measured execution, but absence in a partial collection does
        # not establish that an uninstrumented Python test never ran the body.
        findings = [finding for finding in findings if finding.executed]
        errors = [
            error
            for error in errors
            if error.code != ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS
        ]
    return findings, errors + instrumentation_errors, bool(instrumentation_errors)


def _coverage_instrumentation_errors(
    manifest: Manifest, root: Path
) -> list[ValidationError]:
    from maid_runner.core._test_runner_invocation import (
        _PYTEST_TEST_RUNNERS,
        _test_runner_invocation,
    )

    wrappers = load_config(root).test_runner_wrappers
    python_runners = _PYTEST_TEST_RUNNERS | {"unittest", "django"}
    instrumentable = False
    unsupported = []
    for command in manifest.validate_commands:
        if _pytest_args(command) is not None:
            instrumentable = True
            continue
        invocation = _test_runner_invocation(list(command), wrappers)
        if invocation is not None and invocation[0] in python_runners:
            unsupported.append(command)
    if instrumentable and not unsupported:
        return []
    messages = [
        "Artifact coverage instrumentation unavailable for Python test command: "
        + " ".join(command)
        for command in unsupported
    ]
    if not messages:
        messages.append(
            "Artifact coverage instrumentation unavailable: no supported pytest "
            "command in validate: "
            + "; ".join(" ".join(command) for command in manifest.validate_commands)
        )
    return [
        ValidationError(
            code=ErrorCode.VALIDATOR_NOT_AVAILABLE,
            severity=Severity.ERROR,
            message=message,
            location=Location(file=manifest.source_path),
            suggestion=(
                "Use a supported pytest instrumentation command in its intended "
                "environment. Do not move isolated tests onto the host or treat "
                "unknown execution as proof of nonexecution."
            ),
        )
        for message in messages
    ]


def _coverage_unavailable_report() -> ArtifactCoverageReport:
    return ArtifactCoverageReport(
        findings=(),
        errors=(
            ValidationError(
                code=ErrorCode.VALIDATOR_NOT_AVAILABLE,
                message=(
                    "Artifact coverage requires coverage.py from the quality "
                    "extra; install maid-runner[quality]."
                ),
                severity=no_validator_severity("coverage.py"),
            ),
        ),
    )


def _coverage_command_error(
    command: tuple[str, ...],
    *,
    manifest_path: str,
    exit_code: int,
    stdout: str,
    stderr: str,
) -> ValidationError:
    def normalize(stream: str) -> str:
        return _PYTEST_SUMMARY_DURATION.sub(
            r"\g<prefix><duration>\g<suffix>\g<trailing>", stream.strip()
        )

    stdout, stderr = normalize(stdout), normalize(stderr)
    return ValidationError(
        code=ErrorCode.INTERNAL_ERROR,
        message=f"Artifact coverage validate command failed: {' '.join(command)}",
        suggestion=_bounded_diagnostic_suggestion(stderr or stdout),
        _failed_command=_FailedCommand.capture(
            manifest_path, command, exit_code, stdout, stderr
        ),
    )


def _bounded_diagnostic_suggestion(output: str) -> str | None:
    suggestion_limit = 500
    if len(output) <= suggestion_limit:
        return output or None

    truncation_marker = "...<truncated>..."
    pathological_line_limit = 200
    compacted_lines: list[str] = []
    for line in output.splitlines(keepends=True):
        raw_content = line.rstrip("\r\n")
        line_ending = line[len(raw_content) :]
        content = raw_content
        if len(content) > suggestion_limit:
            retained = pathological_line_limit - len(truncation_marker)
            prefix_length = (retained * 7) // 10
            suffix_length = retained - prefix_length
            content = (
                content[:prefix_length] + truncation_marker + content[-suffix_length:]
            )
        compacted_lines.append(content + line_ending)

    tail_start, tail = _whole_line_tail(compacted_lines, suggestion_limit)
    if tail_start == 0:
        return tail or None

    separator = "...<diagnostic truncated>...\n"
    context_line = _actionable_diagnostic_line(compacted_lines)
    if context_line is None:
        _, bounded_tail = _whole_line_tail(
            compacted_lines,
            suggestion_limit - len(separator),
        )
        if not bounded_tail:
            return tail or None
        return (separator + bounded_tail) or None

    if context_line in tail:
        return tail or None

    minimum_tail_budget = 320
    maximum_context_size = suggestion_limit - len(separator) - minimum_tail_budget
    if len(context_line) > maximum_context_size:
        return tail or None

    remaining = suggestion_limit - len(context_line) - len(separator)
    _, bounded_tail = _whole_line_tail(compacted_lines, remaining)
    if not bounded_tail:
        return tail or None
    return (context_line + separator + bounded_tail) or None


def _whole_line_tail(lines: list[str], limit: int) -> tuple[int, str]:
    start = len(lines)
    size = 0
    for index in range(len(lines) - 1, -1, -1):
        line_size = len(lines[index])
        if size + line_size > limit:
            break
        start = index
        size += line_size
    return start, "".join(lines[start:])


def _actionable_diagnostic_line(lines: list[str]) -> str | None:
    for prefixes in (('"message":',), ('"suggestion":',)):
        for line in reversed(lines):
            if line.lstrip().startswith(prefixes):
                return line
    for line in reversed(lines):
        content = re.sub(r"^E[ \t]+", "", line.lstrip())
        if re.match(r"^[A-Za-z_][\w.]*?(?:Error|Exception):", content):
            return line
    for prefixes in (("> ",), ("E ",), ("FAILED ", "ERROR ")):
        for line in reversed(lines):
            if line.lstrip().startswith(prefixes):
                return line
    return None


def _merge_execution_data(
    destination: dict[str, RuntimeFileExecution],
    source: Mapping[str, RuntimeFileExecution],
) -> None:
    # The single-manifest runner appends line coverage across commands while
    # each command overwrites calls.json. Preserve that behavior so one-line
    # artifacts receive the same result from the batch and legacy paths.
    for file_path, execution in tuple(destination.items()):
        destination[file_path] = RuntimeFileExecution(
            executed_lines=execution.executed_lines,
            called_qualnames=frozenset(),
        )
    for file_path, execution in source.items():
        existing = destination.get(file_path)
        if existing is None:
            destination[file_path] = RuntimeFileExecution(
                executed_lines=frozenset(execution.executed_lines),
                called_qualnames=frozenset(execution.called_qualnames),
            )
            continue
        destination[file_path] = RuntimeFileExecution(
            executed_lines=existing.executed_lines | execution.executed_lines,
            called_qualnames=(existing.called_qualnames | execution.called_qualnames),
        )


def _coverage_targets(manifest: Manifest, root: Path) -> list[tuple[str, ArtifactSpec]]:
    targets: list[tuple[str, ArtifactSpec]] = []
    for file_spec in manifest.all_file_specs:
        if not file_spec.path.endswith(".py"):
            continue
        if not (root / file_spec.path).exists():
            continue
        classes_with_declared_methods = {
            artifact.of
            for artifact in file_spec.artifacts
            if artifact.kind == ArtifactKind.METHOD and artifact.of is not None
        }
        for artifact in file_spec.artifacts:
            if artifact.kind in (ArtifactKind.FUNCTION, ArtifactKind.METHOD):
                targets.append((file_spec.path, artifact))
            elif (
                artifact.kind == ArtifactKind.CLASS
                and artifact.name in classes_with_declared_methods
            ):
                targets.append((file_spec.path, artifact))
    return targets


def _coverage_target_files(
    root: Path,
    targets: Sequence[tuple[str, ArtifactSpec]],
) -> set[str]:
    """Return declared files plus safely resolved one-level re-export targets."""
    files = {str((root / file_path).resolve()) for file_path, _artifact in targets}
    for file_path, artifact in targets:
        resolved = _resolved_reexport_target(root, file_path, artifact)
        if resolved is not None:
            resolved_file, _resolved_name = resolved
            files.add(str((root / resolved_file).resolve()))
    return files


def _resolved_reexport_target(
    root: Path,
    file_path: str,
    artifact: ArtifactSpec,
) -> tuple[str, str] | None:
    """Resolve a direct package function export to its source file and name."""
    declaration = Path(file_path)
    if artifact.kind != ArtifactKind.FUNCTION or declaration.name != "__init__.py":
        return None
    module = file_to_module_path(declaration, root)
    resolved = resolve_reexport(module, artifact.name, root)
    if resolved is None:
        return None
    resolved_module, resolved_name = resolved
    module_path = root / Path(*resolved_module.split("."))
    source_path = module_path.with_suffix(".py")
    if not source_path.is_file():
        source_path = module_path / "__init__.py"
    if not source_path.is_file():
        return None
    try:
        relative = source_path.relative_to(root).as_posix()
    except ValueError:
        return None
    return relative, resolved_name


def _pytest_args(command: tuple[str, ...]) -> tuple[str, ...] | None:
    parts = list(command)
    if len(parts) >= 2 and parts[:2] == ["uv", "run"]:
        parts = parts[2:]
    if not parts:
        return None
    executable = Path(parts[0]).name
    if executable in {"pytest", "py.test"}:
        return tuple(parts[1:])
    if (
        executable.startswith("python")
        and len(parts) >= 3
        and parts[1:3] == ["-m", "pytest"]
    ):
        return tuple(parts[3:])
    return None


def _evaluate_targets(
    root: Path,
    targets: list[tuple[str, ArtifactSpec]],
    execution_data_by_file: Mapping[str, RuntimeFileExecution],
) -> tuple[list[ArtifactCoverageFinding], list[ValidationError]]:
    findings: list[ArtifactCoverageFinding] = []
    errors: list[ValidationError] = []
    ast_cache: dict[str, _ArtifactLineIndex] = {}
    executed_cache: dict[str, RuntimeFileExecution] = {}
    class_method_executed: dict[tuple[str, str], bool] = {}
    classes_with_runtime_methods: set[tuple[str, str]] = set()

    for file_path, artifact in targets:
        if artifact.kind != ArtifactKind.METHOD or artifact.of is None:
            continue
        index = _line_index_for_file(ast_cache, root, file_path)
        span = index.methods.get((artifact.of, artifact.name))
        if span is None or not span.abstract_contract:
            classes_with_runtime_methods.add((file_path, artifact.of))

    for file_path, artifact in targets:
        index = _line_index_for_file(ast_cache, root, file_path)
        execution_data = executed_cache.setdefault(
            file_path,
            _execution_data_for_file(file_path, execution_data_by_file),
        )
        if artifact.kind == ArtifactKind.METHOD:
            span = index.methods.get((artifact.of or "", artifact.name))
            if span is not None and span.abstract_contract:
                continue
            executed = _span_executed(span, execution_data)
            class_method_executed[(file_path, artifact.of or "")] = (
                class_method_executed.get((file_path, artifact.of or ""), False)
                or executed
            )
        elif artifact.kind == ArtifactKind.FUNCTION:
            span = index.functions.get(artifact.name)
            if span is None:
                resolved = _resolved_reexport_target(root, file_path, artifact)
                if resolved is not None:
                    resolved_file, resolved_name = resolved
                    resolved_index = _line_index_for_file(
                        ast_cache, root, resolved_file
                    )
                    resolved_execution = executed_cache.setdefault(
                        resolved_file,
                        _execution_data_for_file(
                            resolved_file,
                            execution_data_by_file,
                        ),
                    )
                    span = resolved_index.functions.get(resolved_name)
                    execution_data = resolved_execution
            executed = _span_executed(span, execution_data)
        elif (
            artifact.kind == ArtifactKind.CLASS
            and (file_path, artifact.name) not in classes_with_runtime_methods
        ):
            continue
        else:
            executed = False
        findings.append(_finding(file_path, artifact, executed))

    corrected_findings: list[ArtifactCoverageFinding] = []
    for finding in findings:
        if finding.artifact_kind == ArtifactKind.CLASS:
            executed = class_method_executed.get(
                (finding.file_path, finding.artifact_name),
                False,
            )
            finding = ArtifactCoverageFinding(
                artifact_name=finding.artifact_name,
                artifact_kind=finding.artifact_kind,
                parent_class=finding.parent_class,
                file_path=finding.file_path,
                executed=executed,
            )
        corrected_findings.append(finding)
        if not finding.executed:
            errors.append(
                ValidationError(
                    code=ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS,
                    message=(
                        "No body line of declared artifact "
                        f"'{_display_artifact_name(finding)}' was executed by tests"
                    ),
                    location=Location(file=finding.file_path),
                    suggestion=(
                        "Strengthen the behavioral test so it executes the "
                        "declared artifact body."
                    ),
                )
            )

    return corrected_findings, errors


def _finding(
    file_path: str,
    artifact: ArtifactSpec,
    executed: bool,
) -> ArtifactCoverageFinding:
    return ArtifactCoverageFinding(
        artifact_name=artifact.name,
        artifact_kind=artifact.kind.value,
        parent_class=artifact.of,
        file_path=file_path,
        executed=executed,
    )


def _display_artifact_name(finding: ArtifactCoverageFinding) -> str:
    if finding.parent_class:
        return f"{finding.parent_class}.{finding.artifact_name}"
    return finding.artifact_name


@dataclass(frozen=True)
class _ArtifactLineIndex:
    functions: dict[str, "_ArtifactLineSpan"]
    methods: dict[tuple[str, str], "_ArtifactLineSpan"]


@dataclass(frozen=True)
class _ArtifactLineSpan:
    body_lines: set[int]
    qualname: str
    abstract_contract: bool = False
    definition_line: int = 0
    definition_column: int = 0


def _line_index_for_file(
    cache: dict[str, _ArtifactLineIndex],
    root: Path,
    file_path: str,
) -> _ArtifactLineIndex:
    index = cache.get(file_path)
    if index is None:
        index = _build_line_index(root / file_path)
        cache[file_path] = index
    return index


def _build_line_index(file_path: Path) -> _ArtifactLineIndex:
    tree = ast.parse(file_path.read_text(), filename=str(file_path))
    return _build_line_index_from_tree(tree)


def _build_line_index_from_tree(
    tree: ast.Module, *, direct_only: bool = False
) -> _ArtifactLineIndex:
    from maid_runner.validators._python_implementation import (
        _protocol_contract_positions,
    )

    visitor = _LineIndexVisitor(
        _stdlib_abstractmethod_bindings(tree),
        _protocol_contract_positions(tree),
        direct_only=direct_only,
    )
    if direct_only:
        for child in tree.body:
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                visitor.visit(child)
    else:
        visitor.visit(tree)
    return _ArtifactLineIndex(
        functions=visitor.functions,
        methods=visitor.methods,
    )


class _LineIndexVisitor(ast.NodeVisitor):
    def __init__(
        self,
        abstractmethod_bindings: frozenset[str],
        protocol_positions: dict[tuple[int, int], frozenset[tuple[int, int]]],
        *,
        direct_only: bool = False,
    ) -> None:
        self.functions: dict[str, _ArtifactLineSpan] = {}
        self.methods: dict[tuple[str, str], _ArtifactLineSpan] = {}
        self._class_stack: list[str] = []
        self._abstractmethod_bindings = abstractmethod_bindings
        self._protocol_positions = protocol_positions
        self._protocol_stack: list[frozenset[tuple[int, int]] | None] = []
        self._direct_only = direct_only
        self._module_class_names: set[str] = set()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if not self._class_stack:
            # A replacement module class has its own namespace, including
            # absent members. Nested owners cannot replace this namespace.
            self._module_class_names.add(node.name)
            for key in [key for key in self.methods if key[0] == node.name]:
                del self.methods[key]
        self._class_stack.append(node.name)
        self._protocol_stack.append(
            self._protocol_positions.get((node.lineno, node.col_offset))
        )
        for child in node.body:
            if not self._direct_only or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                self.visit(child)
        self._class_stack.pop()
        self._protocol_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._record_function(node)

    def _record_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        qualname = ".".join([*self._class_stack, node.name])
        lines = _body_lines(
            node,
            qualname=qualname,
            abstractmethod_bindings=self._abstractmethod_bindings,
            protocol_contract=(
                bool(self._protocol_stack)
                and self._protocol_stack[-1] is not None
                and (node.lineno, node.col_offset) in self._protocol_stack[-1]
            ),
        )
        if self._class_stack:
            if (
                len(self._class_stack) > 1
                and self._class_stack[-1] in self._module_class_names
            ):
                return
            self.methods[(self._class_stack[-1], node.name)] = lines
        else:
            self.functions[node.name] = lines


def _body_lines(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    qualname: str,
    abstractmethod_bindings: frozenset[str],
    protocol_contract: bool = False,
) -> _ArtifactLineSpan:
    statements = list(node.body)
    if (
        statements
        and isinstance(statements[0], ast.Expr)
        and isinstance(statements[0].value, ast.Constant)
        and isinstance(statements[0].value.value, str)
    ):
        statements = statements[1:]
    if not statements:
        statements = list(node.body)
    body_lines: set[int] = set()
    for statement in statements:
        end = getattr(statement, "end_lineno", None) or statement.lineno
        start = max(statement.lineno, node.lineno + 1)
        if start <= end:
            body_lines.update(range(start, end + 1))
    return _ArtifactLineSpan(
        body_lines=body_lines,
        qualname=qualname,
        abstract_contract=protocol_contract
        or _is_abstract_contract(node, abstractmethod_bindings),
        definition_line=node.lineno,
        definition_column=node.col_offset,
    )


def _is_abstract_contract(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    bindings: frozenset[str],
) -> bool:
    """Recognize exact decorator spellings bound directly to stdlib abc."""
    for decorator in node.decorator_list:
        if (
            "abstractmethod" in bindings
            and isinstance(decorator, ast.Name)
            and decorator.id == "abstractmethod"
        ):
            return True
        if (
            "abc" in bindings
            and isinstance(decorator, ast.Attribute)
            and decorator.attr == "abstractmethod"
            and isinstance(decorator.value, ast.Name)
            and decorator.value.id == "abc"
        ):
            return True
    return False


def _stdlib_abstractmethod_bindings(tree: ast.Module) -> frozenset[str]:
    """Return unshadowed direct bindings to ``abc`` contract decorators."""
    visitor = _ModuleBindingVisitor()
    visitor.visit(tree)
    bindings: set[str] = set()
    if visitor.sources.get("abstractmethod") == ["abc.abstractmethod"]:
        bindings.add("abstractmethod")
    if visitor.sources.get("abc") == ["abc"]:
        bindings.add("abc")
    return frozenset(bindings)


class _ModuleBindingVisitor(ast.NodeVisitor):
    """Collect module-scope bindings while ignoring nested lexical scopes."""

    def __init__(self) -> None:
        self.sources: dict[str, list[str]] = {}

    def _record(self, name: str, source: str) -> None:
        if name in {"abc", "abstractmethod"}:
            self.sources.setdefault(name, []).append(source)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".", 1)[0]
            source = "abc" if alias.name == "abc" and bound == "abc" else "other"
            self._record(bound, source)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name
            source = (
                "abc.abstractmethod"
                if node.level == 0
                and node.module == "abc"
                and alias.name == "abstractmethod"
                and bound == "abstractmethod"
                else "other"
            )
            self._record(bound, source)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record(node.name, "other")
        self._visit_function_definition_expressions(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._record(node.name, "other")
        self._visit_function_definition_expressions(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._record(node.name, "other")
        for expression in [*node.decorator_list, *node.bases, *node.keywords]:
            self.visit(expression)
        for type_parameter in getattr(node, "type_params", ()):
            self.visit(type_parameter)

    def _visit_function_definition_expressions(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        for type_parameter in getattr(node, "type_params", ()):
            self.visit(type_parameter)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self._record(node.id, "other")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            isinstance(node.ctx, (ast.Store, ast.Del))
            and node.attr == "abstractmethod"
            and isinstance(node.value, ast.Name)
            and node.value.id == "abc"
        ):
            self._record("abc", "other")
        self.generic_visit(node)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, (node.key, node.value))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        values: tuple[ast.expr, ...],
    ) -> None:
        for generator in generators:
            self.visit(generator.iter)
            for condition in generator.ifs:
                self.visit(condition)
        for value in values:
            self.visit(value)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name is not None:
            self._record(node.name, "other")
        if node.type is not None:
            self.visit(node.type)
        for statement in node.body:
            self.visit(statement)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name is not None:
            self._record(node.name, "other")
        if node.pattern is not None:
            self.visit(node.pattern)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name is not None:
            self._record(node.name, "other")

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest is not None:
            self._record(node.rest, "other")
        for key in node.keys:
            self.visit(key)
        for pattern in node.patterns:
            self.visit(pattern)


def _span_executed(
    span: _ArtifactLineSpan | None,
    execution_data: RuntimeFileExecution,
) -> bool:
    if span is None:
        return False
    return bool(
        span.body_lines.intersection(execution_data.executed_lines)
        or span.qualname in execution_data.called_qualnames
    )


def _execution_data_for_file(
    file_path: str,
    execution_data_by_file: Mapping[str, RuntimeFileExecution],
) -> RuntimeFileExecution:
    target = Path(file_path)
    target_resolved = target.resolve()
    executed_lines: set[int] = set()
    called_qualnames: set[str] = set()
    for covered_path, execution_data in execution_data_by_file.items():
        covered = Path(covered_path)
        is_match = False
        if covered == target:
            is_match = True
        else:
            try:
                is_match = covered.resolve() == target_resolved
            except OSError:
                pass
        if not is_match and covered.as_posix().endswith(target.as_posix()):
            is_match = True
        if is_match:
            executed_lines.update(execution_data.executed_lines)
            called_qualnames.update(execution_data.called_qualnames)
    return RuntimeFileExecution(
        executed_lines=frozenset(executed_lines),
        called_qualnames=frozenset(called_qualnames),
    )
