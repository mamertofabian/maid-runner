"""Project existing MAID results onto a single manifest's expected checks."""

from __future__ import annotations

from collections import Counter
from pathlib import PurePosixPath
from dataclasses import replace

from .artifact_coverage import ArtifactCoverageReport
from .knockout import KnockoutReport
from .result import ErrorCode, VerificationResult
from .types import ArtifactKind, Manifest
from .verification_obligation import VerificationObligation, order_obligations


def _observed(row, status, source, reason=None):
    return replace(
        row,
        status=status,
        source=source,
        diagnostic=reason if status != "satisfied" else None,
    )


def expected_obligations(
    manifest: Manifest, stages: tuple[str, ...], in_test_scope: bool
) -> tuple[VerificationObligation, ...]:
    if not stages:
        raise ValueError("Missing stage plan")

    def new(scope, rule, kind, description, **context):
        return VerificationObligation(
            manifest_path=manifest.source_path,
            scope=scope,
            rule=rule,
            requirement=description,
            required=scope == "stage",
            evidence_kind=kind,
            **context,
        )

    rows = [new("stage", stage, "stage", "Run-wide " + stage) for stage in stages]
    for stream, commands in (
        ("implementation", manifest.validate_commands),
        ("acceptance", manifest.acceptance.tests if manifest.acceptance else ()),
    ):
        for argv in commands:
            row = new("command", stream, "command", stream + " command", command=argv)
            if stream == "acceptance" or not in_test_scope or "tests" not in stages:
                row = _observed(row, "skipped", "plan", "Outside test selection")
            rows.append(row)
    for spec in manifest.all_file_specs:
        if spec.status != "present":
            continue
        for art in spec.artifacts:
            if art.kind not in (ArtifactKind.FUNCTION, ArtifactKind.METHOD):
                continue
            for rule, stage, kind in (
                ("coverage", "artifact_coverage", "runtime"),
                ("knockout", "knockout", "knockout"),
            ):
                row = new(
                    "artifact",
                    rule,
                    kind,
                    rule + " " + art.qualified_name,
                    file_path=spec.path,
                    artifact_kind=art.kind.value,
                    qualified_name=art.qualified_name,
                    signature=art.signature,
                )
                if stage not in stages:
                    row = _observed(row, "skipped", "plan", "Stage disabled")
                rows.append(row)
    return order_obligations(tuple(rows))


def _artifact_key(item):
    return (
        PurePosixPath(item.file_path).as_posix(),
        item.artifact_kind,
        ".".join(filter(None, (item.parent_class, item.artifact_name))),
    )


def _unexplained_miss(report, coverage):
    """Only a matching negative finding can explain a normal miss diagnostic."""
    items = report.findings if coverage else report.results
    misses = []
    for item in items:
        positive = item.executed if coverage else item.detected
        if not positive:
            path, _, name = _artifact_key(item)
            marker = (
                f"'{name}'"
                if coverage
                else f"detection for {name} in {item.file_path}."
            )
            misses.append((path, marker))
    for error in report.errors:
        if not error.location or not any(
            PurePosixPath(error.location.file).as_posix() == path
            and marker in error.message
            for path, marker in misses
        ):
            return True
    return False


def _artifact_status(row, stage, unique, report, current):
    if any(
        getattr(e, "code", None) == ErrorCode.VALIDATOR_NOT_AVAILABLE
        for e in stage._errors
    ):
        return "unsupported"
    if not current or not unique or report is None:
        return "inconclusive"
    coverage = row.rule == "coverage"
    miss = (
        ErrorCode.ARTIFACT_NOT_EXECUTED_BY_TESTS
        if coverage
        else ErrorCode.ARTIFACT_KNOCKOUT_NOT_DETECTED
    )
    if any(e.code == ErrorCode.VALIDATOR_NOT_AVAILABLE for e in report.errors):
        return "unsupported"
    if coverage and report.provenance == "partial":
        return "inconclusive"
    if any(e.code != miss for e in report.errors):
        return "inconclusive"
    key = (row.file_path, row.artifact_kind, row.qualified_name)
    matches = [
        item
        for item in (report.findings if coverage else report.results)
        if _artifact_key(item) == key
    ]
    if len(matches) != 1:
        return "inconclusive"
    item = matches[0]
    positive = item.executed if coverage else item.detected
    if positive and report.errors and _unexplained_miss(report, coverage):
        return "inconclusive"
    if coverage:
        return "satisfied" if item.executed else "failed"
    proof = item.proof
    if (
        not proof
        or proof.diagnostics
        or _artifact_key(proof.identity) != key
        or proof.baseline_exit_code != 0
        or proof.restored_exit_code != 0
        or proof.mutant_exit_code < 0
        or item.detected != (proof.mutant_exit_code != 0)
    ):
        return "inconclusive"
    return "satisfied" if item.detected else "failed"


def _command_states(manifest, stage, origins):
    runs = stage._tests.results if stage and stage._tests else []
    states = {}
    for run, argvs in zip(runs, origins, strict=True):
        for argv in argvs:
            if (
                argv not in manifest.validate_commands
                or run.stream.value != "implementation"
                or run.manifest_slug not in ("batch", manifest.slug)
            ):
                raise ValueError("Invalid command attribution")
            if argv in states or run.manifest_slug == "batch" or len(argvs) != 1:
                states[argv] = "inconclusive"
            else:
                states[argv] = "satisfied" if run.success else "failed"
    return states


def reconcile_obligations(
    expected: tuple[VerificationObligation, ...],
    manifest: Manifest,
    result: VerificationResult,
    coverage: ArtifactCoverageReport | None,
    knockout: KnockoutReport | None,
    runtime_current: bool,
    knockout_current: bool,
    command_origins: tuple[tuple[tuple[str, ...], ...], ...],
    tests_completed: bool = False,
) -> tuple[VerificationObligation, ...]:
    stages = {s.name: s for s in result.stages}
    if len(stages) != len(result.stages):
        raise ValueError("Duplicate verification stage")
    commands = _command_states(manifest, stages.get("tests"), command_origins)
    counts = Counter(
        (r.rule, r.file_path, r.artifact_kind, r.qualified_name)
        for r in expected
        if r.scope == "artifact"
    )

    def project(row):
        if row.manifest_path != manifest.source_path:
            raise ValueError("Wrong manifest")
        if row.rule == "property" or row.status in ("skipped", "unsupported"):
            return row
        name = (
            row.rule
            if row.scope == "stage"
            else (
                "tests"
                if row.scope == "command"
                else "artifact_coverage" if row.rule == "coverage" else "knockout"
            )
        )
        stage = stages.get(name)
        if not stage:
            return row
        if stage.skip_reason is not None:
            return _observed(row, "skipped", name, "Stage skipped")
        if row.scope == "stage":
            status = "satisfied" if stage.success else "failed"
        elif row.scope == "command":
            status = commands.get(
                row.command,
                "inconclusive" if stage.success or tests_completed else "pending",
            )
            if status == "pending":
                return row
        else:
            unique = (
                counts[row.rule, row.file_path, row.artifact_kind, row.qualified_name]
                == 1
            )
            report, current = (
                (coverage, runtime_current)
                if row.rule == "coverage"
                else (knockout, knockout_current)
            )
            status = _artifact_status(row, stage, unique, report, current)
        return _observed(
            row,
            status,
            name,
            {
                "failed": "Check failed",
                "unsupported": "Backend unavailable",
                "inconclusive": "Incomplete or ambiguous evidence",
            }.get(status),
        )

    return order_obligations(tuple(project(row) for row in expected))
