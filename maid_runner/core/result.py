"""Result types for MAID Runner v2 validation."""

from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .contract_impact import ContractImpact
    from .semantic_execution import ExhaustiveEvidence
    from .generated_evidence import GeneratedEvidence
    from .transition_execution import TransitionEvidence
    from .trust_boundaries import TrustBoundary
    from maid_runner.core.verification_requirements import VerificationRequirement
    from maid_runner.core._pytest_worker_execution import TestSchedulingNotice

from maid_runner.core.types import TestStream, ValidationMode


class ErrorCode(str, Enum):
    FILE_NOT_FOUND = "E001"
    FILE_READ_ERROR = "E002"
    MANIFEST_PARSE_ERROR = "E003"
    SCHEMA_VALIDATION_ERROR = "E004"

    DUPLICATE_FILE = "E100"
    FILE_IN_MULTIPLE_SECTIONS = "E101"
    SUPERSEDED_MANIFEST_NOT_FOUND = "E102"
    CIRCULAR_SUPERSESSION = "E103"
    EMPTY_ARTIFACTS = "E104"
    INVALID_TASK_TYPE = "E105"
    MIXED_SEQUENCE_NUMBERING = "E106"
    DUPLICATE_SEQUENCE_NUMBER = "E107"
    NON_MONOTONIC_SEQUENCE_ORDER = "E108"
    INACTIVE_MANIFEST_NOT_MARKED = "E109"
    ARTIFACT_DROPPED_BY_SUPERSESSION = "E110"
    GRANDFATHERED_SUPERSESSION = "E111"
    EMPTY_MANIFEST_SET = "E112"
    MANIFEST_PATH_OUTSIDE_PROJECT = "E113"
    CHANGED_FILE_OUTSIDE_MANIFEST_SCOPE = "E114"
    CHANGED_SCOPE_BASELINE_REQUIRED = "E115"
    CHANGED_SCOPE_BASELINE_INVALID = "E116"
    ACTIVE_MANIFEST_INACTIVE_STATUS = "E117"
    IMPRECISE_CREATED_TIMESTAMP = "E118"
    DUPLICATE_UNSEQUENCED_CREATED = "E119"

    ARTIFACT_NOT_USED_IN_TESTS = "E200"
    TEST_FILE_NOT_FOUND = "E201"
    TEST_FILE_NOT_IN_READONLY = "E202"
    MISSING_ASSERTIONS = "E210"
    NO_TEST_FILES = "E220"
    VALIDATE_COMMAND_DOES_NOT_RUN_TESTS = "E230"
    E2E_VALIDATE_COMMAND_NOT_ALLOWED = "E231"

    ARTIFACT_NOT_DEFINED = "E300"
    UNEXPECTED_ARTIFACT = "E301"
    TYPE_MISMATCH = "E302"
    SIGNATURE_MISMATCH = "E303"
    MISSING_RETURN_TYPE = "E304"
    FILE_SHOULD_BE_ABSENT = "E305"
    FILE_SHOULD_BE_PRESENT = "E306"
    VALIDATOR_NOT_AVAILABLE = "E307"
    SOURCE_PARSE_ERROR = "E308"
    COMPILER_RETURN_CONTRACT_UNAVAILABLE = "E309"
    STUB_FUNCTION_DETECTED = "E310"
    REMOVED_ARTIFACT_STILL_PRESENT = "E311"
    MISSING_REQUIRED_IMPORT = "E320"

    TEST_FUNCTION_MISSING_IN_CODE = "E600"
    TEST_FUNCTION_BEHAVIOR_MISMATCH = "E610"

    PLAN_LOCK_MISSING = "E700"
    BEHAVIORAL_TEST_MODIFIED_AFTER_LOCK = "E701"
    MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK = "E702"
    PLAN_LOCK_STALE = "E703"
    RED_PHASE_EVIDENCE_MISSING = "E704"
    RED_PHASE_EVIDENCE_INVALID = "E705"
    PLAN_LOCK_UNREADABLE = "E706"
    RED_EVIDENCE_COMMAND_MISMATCH = "E707"
    PLAN_LOCK_SCOPE_WIDENED = "E708"
    ARTIFACT_NOT_EXECUTED_BY_TESTS = "E710"
    ARTIFACT_KNOCKOUT_NOT_DETECTED = "E711"
    KNOCKOUT_HARNESS_FAILURE = "E712"
    DELIVERY_ATTESTATION_INVALID = "E713"
    DELIVERED_CONTENT_MISMATCH = "E714"
    CHAIN_MERGE_EQUIVALENCE_REGRESSION = "E715"

    ACCEPTANCE_TEST_FILE_NOT_FOUND = "E500"

    COHERENCE_DUPLICATE = "E400"
    COHERENCE_SIGNATURE_CONFLICT = "E401"
    COHERENCE_BOUNDARY_VIOLATION = "E402"
    COHERENCE_NAMING_VIOLATION = "E403"
    COHERENCE_DEPENDENCY_MISSING = "E404"

    INTERNAL_ERROR = "E900"
    UNSUPPORTED_LANGUAGE = "E901"
    VALIDATOR_PLUGIN_LOAD_FAILURE = "E902"
    VALIDATOR_PLUGIN_CONFLICT = "E903"


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Location:
    file: str
    line: Optional[int] = None
    column: Optional[int] = None
    end_line: Optional[int] = None
    end_column: Optional[int] = None


@dataclass(frozen=True)
class _FailedCommand:
    manifest_path: str
    argv: tuple[str, ...]
    exit_code: int
    output_tail: str

    @classmethod
    def capture(
        cls,
        manifest_path: str,
        argv: tuple[str, ...],
        exit_code: int,
        stdout: str,
        stderr: str,
    ) -> "_FailedCommand":
        # Keep each stream independently so a long stderr warning cannot displace
        # the stdout assertion, or vice versa.
        tails = [
            "\n".join(stream[-2048:].splitlines()[-25:])
            for stream in (stdout, stderr)
            if stream
        ]
        return cls(manifest_path, argv, exit_code, "\n".join(tails))

    def to_dict(self) -> dict:
        return {
            "manifest_path": self.manifest_path,
            "argv": list(self.argv),
            "exit_code": self.exit_code,
            "output_tail": self.output_tail,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "_FailedCommand":
        if (
            not isinstance(data, dict)
            or set(data) != {"manifest_path", "argv", "exit_code", "output_tail"}
            or not isinstance(data["output_tail"], str)
            or len(data["output_tail"]) > 4097
            or not isinstance(data["manifest_path"], str)
            or not data["manifest_path"]
            or not isinstance(data["argv"], list)
            or not data["argv"]
            or not all(isinstance(arg, str) for arg in data["argv"])
            or type(data["exit_code"]) is not int
            or data["exit_code"] == 0
        ):
            raise ValueError("Invalid failed command evidence")
        return cls(
            data["manifest_path"],
            tuple(data["argv"]),
            data["exit_code"],
            data["output_tail"],
        )


@dataclass(frozen=True)
class ValidationError:
    code: ErrorCode
    message: str
    severity: Severity = Severity.ERROR
    location: Optional[Location] = None
    suggestion: Optional[str] = None
    _failed_command: Optional[_FailedCommand] = None

    def to_dict(self) -> dict:
        d: dict = {
            "code": self.code.value,
            "message": self.message,
            "severity": self.severity.value,
        }
        if self.location:
            d["location"] = {
                "file": self.location.file,
                "line": self.location.line,
                "column": self.location.column,
            }
        if self._failed_command is not None:
            d["failed_command"] = self._failed_command.to_dict()
        if self.suggestion:
            d["suggestion"] = self.suggestion
        return d


class FileTrackingStatus(str, Enum):
    UNDECLARED = "undeclared"
    REGISTERED = "registered"
    SCOPE_ONLY = "scope_only"
    TRACKED = "tracked"


@dataclass(frozen=True)
class FileTrackingEntry:
    path: str
    status: FileTrackingStatus
    manifests: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileTrackingReport:
    entries: tuple[FileTrackingEntry, ...]

    @property
    def undeclared(self) -> list[FileTrackingEntry]:
        return [e for e in self.entries if e.status == FileTrackingStatus.UNDECLARED]

    @property
    def registered(self) -> list[FileTrackingEntry]:
        return [e for e in self.entries if e.status == FileTrackingStatus.REGISTERED]

    @property
    def scope_only(self) -> list[FileTrackingEntry]:
        return [e for e in self.entries if e.status == FileTrackingStatus.SCOPE_ONLY]

    @property
    def tracked(self) -> list[FileTrackingEntry]:
        return [e for e in self.entries if e.status == FileTrackingStatus.TRACKED]


@dataclass
class ValidationResult:
    success: bool
    manifest_slug: str
    manifest_path: str
    mode: ValidationMode
    errors: list[ValidationError] = field(default_factory=list)
    warnings: list[ValidationError] = field(default_factory=list)
    file_tracking: Optional[FileTrackingReport] = None
    duration_ms: Optional[float] = None

    def to_dict(self) -> dict:
        d: dict = {
            "success": self.success,
            "manifest": self.manifest_slug,
            "manifest_path": self.manifest_path,
            "mode": self.mode.value,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
        }
        if self.file_tracking:
            d["file_tracking"] = {
                "undeclared": [e.path for e in self.file_tracking.undeclared],
                "registered": [e.path for e in self.file_tracking.registered],
                "scope_only": [e.path for e in self.file_tracking.scope_only],
                "tracked": [e.path for e in self.file_tracking.tracked],
            }
        if self.duration_ms is not None:
            d["duration_ms"] = self.duration_ms
        return d

    def to_json(self) -> str:
        return _json.dumps(self.to_dict(), indent=2)


@dataclass
class BatchValidationResult:
    results: list[ValidationResult]
    total_manifests: int
    passed: int
    failed: int
    skipped: int
    chain_errors: list[ValidationError] = field(default_factory=list)
    duration_ms: Optional[float] = None

    @property
    def success(self) -> bool:
        return self.failed == 0 and not any(
            e.severity == Severity.ERROR for e in self.chain_errors
        )

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "total": self.total_manifests,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "chain_errors": [e.to_dict() for e in self.chain_errors],
            "results": [r.to_dict() for r in self.results],
            "duration_ms": self.duration_ms,
        }


@dataclass
class TestRunResult:
    manifest_slug: str
    command: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: float
    stream: TestStream = TestStream.IMPLEMENTATION

    @property
    def success(self) -> bool:
        return self.exit_code == 0


@dataclass
class BatchTestResult:
    results: list[TestRunResult]
    total: int
    passed: int
    failed: int
    chain_errors: list[ValidationError] = field(default_factory=list)
    duration_ms: Optional[float] = None
    scheduling_notices: tuple[TestSchedulingNotice, ...] = ()

    @property
    def success(self) -> bool:
        return self.failed == 0 and not any(
            e.severity == Severity.ERROR for e in self.chain_errors
        )

    @property
    def acceptance_results(self) -> list[TestRunResult]:
        return [r for r in self.results if r.stream == TestStream.ACCEPTANCE]

    @property
    def implementation_results(self) -> list[TestRunResult]:
        return [r for r in self.results if r.stream == TestStream.IMPLEMENTATION]


@dataclass(frozen=True)
class VerificationStageResult:
    """One stage result from the combined verify gate."""

    name: str
    success: bool
    skip_reason: Optional[str] = None
    _duration_ms: Optional[float] = None
    _validation: object | None = None
    _coherence: object | None = None
    _file_tracking: FileTrackingReport | None = None
    _tests: BatchTestResult | None = None
    _errors: tuple[object, ...] = ()


@dataclass(frozen=True)
class SemanticCheck:
    manifest_path: str
    qualified_name: str
    method: str
    domains: tuple[tuple[str, int | bool, int | bool], ...]
    obligation_ids: tuple[str, ...]
    evidence: ExhaustiveEvidence | GeneratedEvidence | TransitionEvidence


@dataclass(frozen=True)
class VerificationResult:
    """Aggregate result from the combined verify gate."""

    stages: tuple[VerificationStageResult, ...]
    duration_ms: Optional[float] = None
    expected_requirements: tuple[VerificationRequirement, ...] = ()
    requirements: tuple[VerificationRequirement, ...] = ()
    trust_boundaries: tuple[TrustBoundary, ...] = ()
    semantic_checks: tuple[SemanticCheck, ...] = ()
    contract_impact: ContractImpact | None = None
