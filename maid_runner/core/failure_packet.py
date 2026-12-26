"""Failure packet construction for retry-capable MAID gates."""

from __future__ import annotations

import json
import os
import platform
import re
import stat
from pathlib import Path, PureWindowsPath
from typing import Union

from maid_runner import __version__
from maid_runner.core.diagnostics_registry import render_next_action
from maid_runner.core.manifest import load_manifest, slug_from_path
from maid_runner.core.result import (
    BatchTestResult,
    BatchValidationResult,
    FileTrackingEntry,
    FileTrackingStatus,
    Severity,
    ValidationError,
    ValidationResult,
    ErrorCode,
    Location,
    VerificationResult,
)
from maid_runner.core.types import ArtifactKind, FileSpec, Manifest

_OUTPUT_TAIL_LINES = 50
_ARTIFACT_RE = re.compile(r"Artifact '([^']+)'")
_FUNCTION_RE = re.compile(r"Function '([^']+)'")
_PACKET_VERSION = 1
_PACKET_KEYS = {
    "packet_version",
    "command",
    "exit_code",
    "project_root",
    "manifest",
    "diagnostics",
    "test_output",
    "environment",
}


def build_failure_packet(
    command: list[str],
    exit_code: int,
    project_root: Union[str, Path],
    validation: "BatchValidationResult | ValidationResult | VerificationResult",
    test_results: BatchTestResult | None = None,
) -> dict:
    root = Path(project_root).resolve()
    tests = _test_results_from_validation(validation, test_results)
    findings = [
        (error, path, None)
        for error, path in _diagnostics_from_test_results(test_results)
    ]
    if isinstance(validation, VerificationResult):
        for stage in validation.stages:
            if stage.name == "requirements":
                continue
            findings.extend(
                (error, path, stage.name) for error, path in _stage_diagnostics(stage)
            )
    else:
        findings.extend(
            (error, path, None)
            for error, path in _diagnostics_from_validation(validation)
        )

    failed_commands = []
    for error, path, stage_name in findings:
        evidence = error._failed_command
        if evidence is not None:
            failed_commands.append(
                {
                    "stage": stage_name,
                    "manifest": slug_from_path(evidence.manifest_path),
                    "command": " ".join(evidence.argv),
                    "argv": list(evidence.argv),
                    "exit_code": evidence.exit_code,
                    "output_tail": evidence.output_tail,
                }
            )
    failed_manifest_paths = _failed_manifest_paths(
        validation, tests, [(e, p) for e, p, _ in findings]
    )

    # Preserve independent validation/command failures before adding the
    # requirement stage's owner paths. A single owner can have both.
    manifest_failures = failed_manifest_paths
    policy = {}
    unmet_ids = set()
    diagnostics = _diagnostic_entries(findings)
    if isinstance(validation, VerificationResult) and validation.requirements:
        from .verification_requirements import _records

        from .requirement_verdict import _RequirementFailure

        # A corrupt observation can block even when the check was advisory.
        # Follow the evaluated verdict instead of re-deriving it from flags.
        unmet_ids = {
            failure.obligation_id
            for stage in validation.stages
            if stage.name == "requirements"
            for failure in stage._errors
            if isinstance(failure, _RequirementFailure)
        }
        policy["requirements"] = _records(validation.requirements)
        for item in policy["requirements"]:
            if item["obligation_id"] not in unmet_ids:
                continue
            owner = item["manifest"]
            failed_manifest_paths = sorted(set(failed_manifest_paths) | {owner})
            diagnostics.append(
                dict(
                    stage="requirements",
                    file=owner,
                    code="verification.require",
                    message=f"{item['rule']} {item['status']} {item['obligation_id']}",
                    next_action="Check the declaration and rerun its evidence producer.",
                    suggestion="Inspect maid obligations for the owning manifest.",
                    line=None,
                )
            )
    if isinstance(validation, VerificationResult) and validation.trust_boundaries:
        policy["trust_boundaries"] = _trust_section(
            validation.trust_boundaries,
            root,
            manifest_failures,
            policy.get("requirements", ()),
            unmet_ids,
        )
    return {
        **policy,
        "packet_version": _PACKET_VERSION,
        "command": list(command),
        "exit_code": exit_code,
        "project_root": str(root),
        "manifest": _manifest_entries(failed_manifest_paths, root),
        "diagnostics": diagnostics,
        "test_output": [*_test_output_entries(tests), *failed_commands],
        "environment": {
            "maid_version": __version__,
            "python_version": platform.python_version(),
        },
    }


def write_failure_packet(packet: dict, path: Union[str, Path]) -> None:
    if not _is_failure_packet_payload(packet):
        raise ValueError("Refusing to write malformed MAID failure packet payload")
    packet_path = Path(path)
    packet_path.parent.mkdir(parents=True, exist_ok=True)
    opened = _open_owned_packet(packet_path, create=True)
    if opened is None:  # pragma: no cover - create=True always opens or raises
        raise ValueError(f"Could not create failure packet destination {packet_path}")
    fd, _existing = opened
    try:
        _write_packet_to_fd(fd, packet)
        _require_path_still_matches_fd(packet_path, fd)
    finally:
        os.close(fd)


def clear_failure_packet(path: Union[str, Path]) -> bool:
    packet_path = Path(path)
    opened = _open_owned_packet(packet_path, create=False)
    if opened is None:
        return False
    fd, existing = opened
    try:
        cleared = {
            **existing,
            "exit_code": 0,
            "manifest": [],
            "diagnostics": [],
            "test_output": [],
        }
        cleared.pop("requirements", None)
        cleared.pop("counterexamples", None)
        cleared.pop("trust_boundaries", None)
        _write_packet_to_fd(fd, cleared)
        _require_path_still_matches_fd(packet_path, fd)
        return True
    finally:
        os.close(fd)


def _open_owned_packet(
    packet_path: Path, *, create: bool, read_only: bool = False
) -> tuple[int, dict] | None:
    """Open one stable packet inode without following ownership across paths."""
    flags = (os.O_RDONLY if read_only else os.O_RDWR) | getattr(os, "O_BINARY", 0)
    for _attempt in range(3):
        try:
            path_stat = os.lstat(packet_path)
        except FileNotFoundError:
            if not create:
                return None
            try:
                fd = os.open(packet_path, flags | os.O_CREAT | os.O_EXCL, 0o666)
            except FileExistsError:
                continue
            try:
                _require_path_still_matches_fd(packet_path, fd)
                _require_single_link(packet_path, fd)
                return fd, {}
            except Exception:
                os.close(fd)
                raise

        _require_regular_non_symlink(packet_path, path_stat)
        try:
            fd = os.open(packet_path, flags)
        except FileNotFoundError:
            continue
        try:
            _require_path_still_matches_fd(packet_path, fd)
            _require_single_link(packet_path, fd)
            if read_only:
                stat_info = os.fstat(fd)
                if stat_info.st_size > 4 * 1024 * 1024 or (
                    hasattr(os, "getuid") and stat_info.st_uid != os.getuid()
                ):
                    raise ValueError("Unowned or oversized packet")
            payload = (
                _read_packet_from_fd(packet_path, fd, limited=True)
                if read_only
                else _read_packet_from_fd(packet_path, fd)
            )
            return fd, payload
        except Exception:
            os.close(fd)
            raise

    raise ValueError(
        f"Refusing failure packet destination {packet_path}: path changed while opening"
    )


def _require_regular_non_symlink(packet_path: Path, path_stat: os.stat_result) -> None:
    if stat.S_ISLNK(path_stat.st_mode):
        raise ValueError(
            f"Refusing failure packet destination {packet_path}: symbolic links "
            "are not MAID-owned packet files"
        )
    if not stat.S_ISREG(path_stat.st_mode):
        raise ValueError(
            f"Refusing failure packet destination {packet_path}: existing path "
            "is not a regular MAID failure packet file"
        )


def _require_single_link(packet_path: Path, fd: int) -> None:
    if os.fstat(fd).st_nlink != 1:
        raise ValueError(
            f"Refusing failure packet destination {packet_path}: hard-linked files "
            "are not MAID-owned packet files"
        )


def _require_path_still_matches_fd(packet_path: Path, fd: int) -> None:
    try:
        path_stat = os.lstat(packet_path)
    except FileNotFoundError as exc:
        raise ValueError(
            f"Failure packet destination {packet_path} changed during failure packet "
            "update"
        ) from exc
    fd_stat = os.fstat(fd)
    if (
        stat.S_ISLNK(path_stat.st_mode)
        or path_stat.st_dev != fd_stat.st_dev
        or path_stat.st_ino != fd_stat.st_ino
    ):
        raise ValueError(
            f"Failure packet destination {packet_path} changed during failure packet "
            "update"
        )


def _read_packet_from_fd(packet_path: Path, fd: int, *, limited=False) -> dict:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
        if limited and len(chunks) > 64:
            raise ValueError("Oversized failure packet")

    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("Duplicate packet field")
        return dict(pairs)

    try:
        payload = json.loads(b"".join(chunks).decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"Refusing failure packet destination {packet_path}: existing file "
            "is not a MAID failure packet"
        ) from exc
    if not _is_failure_packet_payload(payload):
        raise ValueError(
            f"Refusing failure packet destination {packet_path}: existing file "
            "is not a MAID failure packet"
        )
    return payload


def _write_packet_to_fd(fd: int, packet: dict) -> None:
    data = _packet_bytes(packet)
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    offset = 0
    while offset < len(data):
        written = os.write(fd, data[offset:])
        if written <= 0:  # pragma: no cover - defensive OS boundary
            raise OSError("failure packet write made no progress")
        offset += written
    os.ftruncate(fd, len(data))
    os.fsync(fd)


_TRUST_BUDGET = 16 * 1024
_TRUST_FIELDS = {
    "id",
    "manifest_path",
    "evidence",
    "manifest_wide",
    "artifact_keys",
    "obligation_ids",
    "failed_obligation_ids",
}


def _trust_bytes(section: dict) -> int:
    # One additional member in a nonempty object, including indentation and
    # comma. Compare small envelopes using exactly the packet writer's encoding.
    return len(_packet_bytes({"base": 0, "trust_boundaries": section})) - len(
        _packet_bytes({"base": 0})
    )


def _label(value: str) -> str:
    # Escape the introducer as well as controls. Literal escape-like labels
    # therefore cannot alias another owner when validating the saved packet.
    return "".join(
        c if c.isprintable() and c != "%" else f"%{ord(c):06X}" for c in value
    )


def _trust_section(boundaries, root, paths, requirements, unmet_ids):
    owners = set()
    for raw in paths:
        path = Path(raw)
        if path.is_absolute():
            try:
                path = path.relative_to(root)
            except ValueError:
                continue
        owners.add(path.as_posix())
    failures = {}
    for item in requirements:
        if item["obligation_id"] not in unmet_ids:
            continue
        if item["scope"] == "artifact":
            failures.setdefault(item["manifest"], set()).add(item["obligation_id"])
        elif item["scope"] == "manifest":
            owners.add(item["manifest"])
        # A repeated run-wide stage row is not evidence of owner failure.
    entries = []
    for b in boundaries:
        # Selection limits the test stage, not repository-wide validation.
        # A failed owner remains relevant even if its tests were excluded.
        ids = failures.get(b.manifest_path, set())
        matched = sorted(ids.intersection(b.obligation_ids))
        if b.manifest_path not in owners and not matched:
            continue
        entries.append(
            dict(
                manifest_path=_label(b.manifest_path),
                id=b.assumption.id,
                evidence=b.assumption.evidence,
                manifest_wide=b.manifest_wide,
                artifact_keys=sorted(
                    [_label(p), _label(key)] for p, key in b.artifact_keys
                ),
                obligation_ids=list(b.obligation_ids),
                failed_obligation_ids=matched,
            )
        )
    attribution = "unknown" if not owners else "manifest-only"
    if failures:
        attribution = "mixed" if owners else "artifact"
    section = dict(
        attribution=attribution,
        total=len(entries),
        omitted=len(entries),
        declarations=[],
    )
    for item in sorted(entries, key=lambda v: (v["manifest_path"], v["id"])):
        # Invalid scopes count as omitted. Never broaden them to the owner.
        if not _valid_trust_entry(item):
            continue
        section["declarations"].append(item)
        section["omitted"] -= 1
        if _trust_bytes(section) > _TRUST_BUDGET:
            section["declarations"].pop()
            section["omitted"] += 1
            break
    return section


def _relative_label(value) -> bool:
    """Allow relative file labels, including spaces, but never shell syntax."""
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or PureWindowsPath(value).drive
    ):
        return False
    parts = value.split("/")
    if not re.search(r"\.\w+$", parts[-1]):
        return False
    return all(
        part not in ("", ".", "..")
        and part == part.strip()
        and " -" not in part
        and re.fullmatch(r"(?:[\w. +\-]|%[0-9A-F]{6}|<U\+[0-9A-F]{4,6}>)+", part)
        for part in parts
    )


def _valid_ids(values) -> bool:
    return (
        isinstance(values, list)
        and all(
            isinstance(v, str) and re.fullmatch(r"v1:[0-9a-f]{64}", v) for v in values
        )
        and sorted(set(values)) == values
    )


def _identifier(name: str) -> bool:
    # Labels may contain escaped controls. No command syntax, whitespace,
    # assignments, arbitrary signature text or path components are allowed.
    token = re.sub(r"%[0-9A-F]{6}", "_", name).replace("$", "_")
    return all(part.isidentifier() for part in token.split("."))


def _safe_artifact_key(key) -> bool:
    if not isinstance(key, str):
        return False
    if key.startswith("exact:"):
        # contract_key frames both the merge identity and signature by length.
        # Accept only simple parenthesized type names for packet transport.
        match = re.fullmatch(r"exact:([1-9][0-9]{0,5}):(.+)", key)
        if not match:
            return False
        n = int(match[1])
        key, suffix = match[2][:n], match[2][n:]
        length, _, signature = suffix.partition(":")
        if (
            length != str(len(signature))
            or not signature.startswith("(")
            or not signature.endswith(")")
        ):
            return False
        if signature != "()" and not all(
            _identifier(t) for t in signature[1:-1].split(",")
        ):
            return False
        if not key.startswith(("function:", "method:")):
            return False
    kind, separator, name = key.partition(":")
    if not separator:
        return _identifier(key)
    return kind in {k.value for k in ArtifactKind} and _identifier(name)


def _valid_trust_entry(item) -> bool:
    if not isinstance(item, dict) or set(item) != _TRUST_FIELDS:
        return False
    keys = item["artifact_keys"]
    return (
        isinstance(item["id"], str)
        and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", item["id"]) is not None
        and _relative_label(item["manifest_path"])
        and item["manifest_path"].endswith((".yaml", ".yml", ".json"))
        and item["evidence"] in ("external", "mocked", "unverified")
        and type(item["manifest_wide"]) is bool
        and isinstance(keys, list)
        and bool(keys) != item["manifest_wide"]
        and all(
            isinstance(k, list)
            and len(k) == 2
            and _relative_label(k[0])
            and _safe_artifact_key(k[1])
            for k in keys
        )
        and keys == [list(k) for k in sorted(set(map(tuple, keys)))]
        and _valid_ids(item["obligation_ids"])
        and _valid_ids(item["failed_obligation_ids"])
        and set(item["failed_obligation_ids"]) <= set(item["obligation_ids"])
    )


def _valid_trust_section(section) -> bool:
    if not isinstance(section, dict) or set(section) != {
        "attribution",
        "total",
        "omitted",
        "declarations",
    }:
        return False
    entries = section["declarations"]
    if not isinstance(entries, list) or not all(_valid_trust_entry(e) for e in entries):
        return False
    identities = [(e["manifest_path"], e["id"]) for e in entries]
    mode = section["attribution"]
    return (
        mode in ("unknown", "manifest-only", "artifact", "mixed")
        and type(section["omitted"]) is int
        and section["omitted"] >= 0
        and type(section["total"]) is int
        and section["total"] == len(entries) + section["omitted"]
        and identities == sorted(set(identities))
        and (mode != "unknown" or section["total"] == 0)
        and (
            mode != "manifest-only"
            or not any(e["failed_obligation_ids"] for e in entries)
        )
        and (mode != "artifact" or all(e["failed_obligation_ids"] for e in entries))
        and _trust_bytes(section) <= _TRUST_BUDGET
    )


def _packet_bytes(packet: dict) -> bytes:
    return (json.dumps(packet, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _is_failure_packet_payload(payload: object) -> bool:
    from .counterexamples import _valid_section

    return (
        isinstance(payload, dict)
        and payload.get("packet_version") == _PACKET_VERSION
        and set(payload) - {"requirements", "trust_boundaries", "counterexamples"}
        == _PACKET_KEYS
        and (
            "counterexamples" not in payload
            or (
                type(payload.get("exit_code")) is int
                and payload["exit_code"] == 1
                and _valid_section(
                    payload["counterexamples"], payload.get("requirements", ())
                )
            )
        )
        and ("requirements" not in payload or isinstance(payload["requirements"], list))
        and (
            "trust_boundaries" not in payload
            or _valid_trust_section(payload["trust_boundaries"])
        )
    )


def _failed_manifest_paths(
    validation: "BatchValidationResult | ValidationResult | VerificationResult",
    test_results: list,
    diagnostics: list[tuple[ValidationError, str]],
) -> list[str]:
    paths: set[str] = set()
    slug_paths = _manifest_paths_by_slug(validation)
    for result in _failed_validation_results(validation):
        paths.add(result.manifest_path)
    for result in test_results:
        if result.success:
            continue
        manifest_path = slug_paths.get(result.manifest_slug)
        if manifest_path is not None:
            paths.add(manifest_path)
    for error, manifest_path in diagnostics:
        if manifest_path:
            paths.add(manifest_path)
            continue
        diagnostic_path = _manifest_path_from_error(error)
        if diagnostic_path:
            paths.add(diagnostic_path)
    return sorted(paths)


def _manifest_paths_by_slug(
    validation: "BatchValidationResult | ValidationResult | VerificationResult",
) -> dict[str, str]:
    return {
        result.manifest_slug: result.manifest_path
        for result in _validation_results(validation)
    }


def _failed_validation_results(
    validation: "BatchValidationResult | ValidationResult | VerificationResult",
) -> list[ValidationResult]:
    if isinstance(validation, ValidationResult):
        return [validation] if not validation.success else []
    if isinstance(validation, BatchValidationResult):
        return [result for result in validation.results if not result.success]

    results: list[ValidationResult] = []
    for stage in validation.stages:
        stage_validation = getattr(stage, "_validation", None)
        if isinstance(stage_validation, ValidationResult):
            if not stage_validation.success or (
                not stage.success and stage_validation.warnings
            ):
                results.append(stage_validation)
        elif isinstance(stage_validation, BatchValidationResult):
            for result in stage_validation.results:
                if not result.success or (not stage.success and result.warnings):
                    results.append(result)
    return results


def _validation_results(
    validation: "BatchValidationResult | ValidationResult | VerificationResult",
) -> list[ValidationResult]:
    if isinstance(validation, ValidationResult):
        return [validation]
    if isinstance(validation, BatchValidationResult):
        return list(validation.results)
    results: list[ValidationResult] = []
    for stage in validation.stages:
        stage_validation = getattr(stage, "_validation", None)
        if isinstance(stage_validation, ValidationResult):
            results.append(stage_validation)
        elif isinstance(stage_validation, BatchValidationResult):
            results.extend(stage_validation.results)
    return results


def _stage_diagnostics(stage) -> list[tuple[ValidationError, str]]:
    diagnostics: list[tuple[ValidationError, str]] = []
    if stage._validation is not None:
        diagnostics.extend(_diagnostics_from_validation(stage._validation))
    if stage._coherence is not None:
        diagnostics.extend(_diagnostics_from_coherence(stage._coherence))
    if stage._file_tracking is not None:
        diagnostics.extend(_diagnostics_from_file_tracking(stage._file_tracking))
    diagnostics.extend(_diagnostics_from_test_results(stage._tests))
    for item in stage._errors:
        if isinstance(item, ValidationError):
            findings = (item,)
        elif isinstance(item, str) and not stage.success:
            findings = (ValidationError(code=ErrorCode.INTERNAL_ERROR, message=item),)
        else:
            findings = getattr(item, "errors", ())
        for error in findings:
            if isinstance(error, ValidationError):
                failure = error._failed_command
                path = (
                    failure.manifest_path
                    if failure
                    else _manifest_path_from_error(error)
                )
                diagnostics.append((error, path))
    return diagnostics


def _diagnostics_from_validation(
    validation: "BatchValidationResult | ValidationResult",
) -> list[tuple[ValidationError, str]]:
    diagnostics: list[tuple[ValidationError, str]] = []
    if isinstance(validation, BatchValidationResult):
        diagnostics.extend(
            (error, _manifest_path_from_error(error))
            for error in validation.chain_errors
        )
        for result in sorted(validation.results, key=lambda item: item.manifest_path):
            diagnostics.extend((error, result.manifest_path) for error in result.errors)
            diagnostics.extend(
                (warning, result.manifest_path) for warning in result.warnings
            )
        return diagnostics

    diagnostics.extend((error, validation.manifest_path) for error in validation.errors)
    diagnostics.extend(
        (warning, validation.manifest_path) for warning in validation.warnings
    )
    return diagnostics


def _diagnostics_from_test_results(
    test_results: BatchTestResult | None,
) -> list[tuple[ValidationError, str]]:
    if test_results is None:
        return []
    return [
        (error, _manifest_path_from_error(error)) for error in test_results.chain_errors
    ]


def _diagnostics_from_coherence(coherence) -> list[tuple[ValidationError, str]]:
    diagnostics: list[tuple[ValidationError, str]] = []
    for issue in getattr(coherence, "issues", ()):
        manifest_path = _coherence_issue_manifest_path(issue)
        diagnostics.append(
            (
                ValidationError(
                    code=_coherence_issue_code(issue),
                    message=getattr(issue, "message", str(issue)),
                    severity=_coherence_issue_severity(issue),
                    location=(
                        Location(file=getattr(issue, "file"))
                        if getattr(issue, "file", None)
                        else None
                    ),
                    suggestion=getattr(issue, "suggestion", None),
                ),
                manifest_path,
            )
        )
    return diagnostics


def _coherence_issue_code(issue) -> ErrorCode:
    issue_type = getattr(getattr(issue, "issue_type", None), "value", "")
    return {
        "duplicate": ErrorCode.COHERENCE_DUPLICATE,
        "signature_conflict": ErrorCode.COHERENCE_SIGNATURE_CONFLICT,
        "boundary_violation": ErrorCode.COHERENCE_BOUNDARY_VIOLATION,
        "naming": ErrorCode.COHERENCE_NAMING_VIOLATION,
        "dependency": ErrorCode.COHERENCE_DEPENDENCY_MISSING,
    }.get(issue_type, ErrorCode.COHERENCE_BOUNDARY_VIOLATION)


def _coherence_issue_severity(issue) -> Severity:
    severity = getattr(getattr(issue, "severity", None), "value", "")
    if severity == Severity.WARNING.value:
        return Severity.WARNING
    if severity == Severity.INFO.value:
        return Severity.INFO
    return Severity.ERROR


def _coherence_issue_manifest_path(issue) -> str:
    manifests = tuple(getattr(issue, "manifests", ()) or ())
    if not manifests:
        return ""
    first = manifests[0]
    if first.endswith((".manifest.yaml", ".manifest.yml", ".manifest.json")):
        return first
    return f"manifests/{first}.manifest.yaml"


def _diagnostics_from_file_tracking(report) -> list[tuple[ValidationError, str]]:
    diagnostics: list[tuple[ValidationError, str]] = []
    for entry in getattr(report, "entries", ()):
        if not isinstance(entry, FileTrackingEntry):
            continue
        if entry.status not in {
            FileTrackingStatus.UNDECLARED,
            FileTrackingStatus.REGISTERED,
        }:
            continue
        diagnostics.append(
            (
                ValidationError(
                    code=ErrorCode.CHANGED_FILE_OUTSIDE_MANIFEST_SCOPE,
                    message=(
                        f"File tracking reported {entry.status.value} file: "
                        f"{entry.path}"
                    ),
                    severity=Severity.ERROR,
                    location=Location(file=entry.path),
                    suggestion=(
                        "Declare the file in an active manifest or remove the "
                        "untracked production change."
                    ),
                ),
                "",
            )
        )
    return diagnostics


def _manifest_path_from_error(error: ValidationError) -> str:
    location = error.location
    if location is None:
        return ""
    file = str(location.file)
    if ".manifest." in file:
        return file
    return ""


def _test_results_from_validation(
    validation: BatchValidationResult | ValidationResult | VerificationResult,
    test_results: BatchTestResult | None,
) -> list:
    results = list(test_results.results) if test_results is not None else []
    if isinstance(validation, VerificationResult):
        for stage in validation.stages:
            tests = getattr(stage, "_tests", None)
            if tests is not None:
                results.extend(tests.results)
    return results


def _manifest_entries(manifest_paths: list[str], project_root: Path) -> list[dict]:
    entries = []
    for path in manifest_paths:
        try:
            manifest = load_manifest(project_root / path)
        except Exception:
            entries.append(_fallback_manifest_entry(path, project_root))
            continue
        entries.append(_manifest_entry(manifest, project_root))
    return entries


def _fallback_manifest_entry(path: str, project_root: Path) -> dict:
    return {
        "path": _display_manifest_path(path, project_root),
        "goal": None,
        "type": None,
        "declared_files": [],
        "validate": [],
    }


def _manifest_entry(manifest: Manifest, project_root: Path) -> dict:
    return {
        "path": _display_manifest_path(manifest.source_path, project_root),
        "goal": manifest.goal,
        "type": manifest.task_type.value if manifest.task_type else None,
        "declared_files": _declared_file_entries(manifest),
        "validate": [" ".join(command) for command in manifest.validate_commands],
    }


def _declared_file_entries(manifest: Manifest) -> list[dict]:
    entries: list[dict] = []
    for section, specs in (
        ("create", manifest.files_create),
        ("edit", manifest.files_edit),
        ("snapshot", manifest.files_snapshot),
    ):
        for spec in specs:
            entries.append(_file_spec_entry(section, spec))
    for path in manifest.files_read:
        entries.append({"section": "read", "path": path, "artifacts": []})
    for spec in manifest.files_delete:
        entries.append({"section": "delete", "path": spec.path, "artifacts": []})
    return sorted(entries, key=lambda item: (item["path"], item["section"]))


def _file_spec_entry(section: str, spec: FileSpec) -> dict:
    return {
        "section": section,
        "path": spec.path,
        "artifacts": sorted(artifact.qualified_name for artifact in spec.artifacts),
    }


def _diagnostic_entries(
    findings: list[tuple[ValidationError, str, str | None]],
) -> list[dict]:
    entries = []
    for error, path, stage in sorted(
        findings, key=lambda item: _diagnostic_sort_key((item[0], item[1]))
    ):
        entry = _diagnostic_entry(error, path)
        if stage is not None:
            entry["stage"] = stage
        entries.append(entry)
    return entries


def _diagnostic_entry(error: ValidationError, manifest_path: str) -> dict:
    location = error.location
    file = location.file if location else None
    artifact = _artifact_from_message(error.message)
    command = _command_from_message(error.message)
    values = {
        "file": file or "",
        "test": file or "",
        "artifact": artifact,
        "command": command,
        "manifest": manifest_path,
    }
    try:
        next_action = render_next_action(error.code.value, values)
    except (KeyError, ValueError):
        next_action = None

    return {
        "code": error.code.value,
        "message": error.message,
        "file": file,
        "line": location.line if location else None,
        "suggestion": error.suggestion,
        "next_action": next_action,
    }


def _diagnostic_sort_key(item: tuple[ValidationError, str]) -> tuple:
    error, manifest_path = item
    location = error.location
    return (
        manifest_path,
        location.file if location else "",
        location.line if location and location.line is not None else -1,
        error.code.value,
        error.message,
        error.severity.value if isinstance(error.severity, Severity) else "",
    )


def _artifact_from_message(message: str) -> str:
    for pattern in (_ARTIFACT_RE, _FUNCTION_RE):
        match = pattern.search(message)
        if match:
            return match.group(1)
    return ""


def _command_from_message(message: str) -> str:
    if "`" not in message:
        return ""
    parts = message.split("`")
    return parts[1] if len(parts) > 1 else ""


def _test_output_entries(results: list) -> list[dict]:
    entries = []
    for result in results:
        if result.success:
            continue
        combined = "\n".join(part for part in (result.stdout, result.stderr) if part)
        entries.append(
            {
                "manifest": result.manifest_slug,
                "command": " ".join(result.command),
                "exit_code": result.exit_code,
                "output_tail": _tail_lines(combined),
            }
        )
    return sorted(entries, key=lambda item: (item["manifest"], item["command"]))


def _tail_lines(output: str) -> str:
    lines = output.splitlines()
    return "\n".join(lines[-_OUTPUT_TAIL_LINES:])


def _display_manifest_path(path: str, project_root: Path) -> str:
    manifest_path = Path(path)
    try:
        return str(manifest_path.resolve().relative_to(project_root))
    except ValueError:
        return str(manifest_path)
