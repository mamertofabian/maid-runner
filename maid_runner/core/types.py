"""Core data types for MAID Runner v2."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ArtifactKind(str, Enum):
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    ATTRIBUTE = "attribute"
    INTERFACE = "interface"
    TYPE = "type"
    ENUM = "enum"
    NAMESPACE = "namespace"
    TEST_FUNCTION = "test_function"


_SIGNATURE_KINDS = frozenset({ArtifactKind.FUNCTION, ArtifactKind.METHOD})


def _validate_artifact_signature(
    kind: ArtifactKind,
    signature: Optional[str],
) -> None:
    if signature is None:
        return
    if not isinstance(signature, str) or not signature:
        raise ValueError("artifact signature must be a non-empty string")
    if kind not in _SIGNATURE_KINDS:
        raise ValueError(
            "artifact signature is supported only for function or method artifacts"
        )


def _artifact_contract_key(merge_key: str, signature: Optional[str]) -> str:
    if signature is None:
        return merge_key
    return f"exact:{len(merge_key)}:{merge_key}{len(signature)}:{signature}"


class TaskType(str, Enum):
    FEATURE = "feature"
    FIX = "fix"
    REFACTOR = "refactor"
    SNAPSHOT = "snapshot"
    SYSTEM_SNAPSHOT = "system-snapshot"


class ValidationMode(str, Enum):
    SCHEMA = "schema"
    BEHAVIORAL = "behavioral"
    IMPLEMENTATION = "implementation"


class FileMode(str, Enum):
    CREATE = "create"
    EDIT = "edit"
    READ = "read"
    SCOPE = "scope"
    DELETE = "delete"
    SNAPSHOT = "snapshot"


class TestStream(str, Enum):
    ACCEPTANCE = "acceptance"
    IMPLEMENTATION = "implementation"


class OutcomeStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class AcceptanceConfig:
    tests: tuple[tuple[str, ...], ...] = ()
    immutable: bool = True


@dataclass(frozen=True)
class OutcomeLesson:
    lesson_type: str
    summary: str
    tags: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class OutcomeReviewNote:
    source: str
    severity: str
    summary: str


@dataclass(frozen=True)
class OutcomeValidationEvidence:
    command: tuple[str, ...]
    status: str
    summary: str


@dataclass(frozen=True)
class AgentProvenance:
    model: str
    reasoning_effort: Optional[str] = None
    provider: Optional[str] = None
    client: Optional[str] = None
    skills: tuple[str, ...] = ()
    instructions_fingerprint: Optional[str] = None
    source: Optional[str] = None


@dataclass(frozen=True)
class OutcomeRecord:
    status: OutcomeStatus
    summary: str
    rationale: Optional[str] = None
    lessons: tuple[OutcomeLesson, ...] = ()
    review_notes: tuple[OutcomeReviewNote, ...] = ()
    validation: tuple[OutcomeValidationEvidence, ...] = ()
    completed_at: Optional[str] = None
    agent: Optional[AgentProvenance] = None


@dataclass(frozen=True)
class TemptationSpec:
    risk: str
    instead: str


@dataclass(frozen=True)
class TestFunctionSetup:
    auth_required: bool = False
    test_data: dict = field(default_factory=dict)
    setup_actions: tuple[dict, ...] = ()


@dataclass(frozen=True)
class TestFunctionDetails:
    source_scenario: str = ""
    tags: tuple[str, ...] = ()
    setup: TestFunctionSetup = field(default_factory=TestFunctionSetup)
    actions: tuple[dict, ...] = ()
    expected: dict = field(default_factory=dict)
    dependencies: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ArgSpec:
    name: str
    type: Optional[str] = None
    default: Optional[str] = None


@dataclass(frozen=True)
class Assumption:
    """A local author declaration, independent of verification evidence."""

    id: str
    dependency: str
    guarantee: str
    evidence: str


@dataclass(frozen=True)
class IntegerDomain:
    parameter: str
    minimum: int
    maximum: int


@dataclass(frozen=True)
class Postcondition:
    id: str
    expression: str


@dataclass(frozen=True)
class GenerationPolicy:
    seed: int
    examples: int
    max_attempts: int
    shrink_steps: int


@dataclass(frozen=True)
class StateField:
    name: str
    type: str
    minimum: int | None = None
    maximum: int | None = None


@dataclass(frozen=True)
class StateFixture:
    parameter: str
    shape: str
    fields: tuple[StateField, ...]


@dataclass(frozen=True)
class PreservationRule:
    id: str
    path: str


@dataclass(frozen=True)
class SemanticContract:
    domains: tuple[IntegerDomain, ...]
    requires: tuple[str, ...]
    ensures: tuple[Postcondition, ...]
    strategy: str = "exhaustive"
    generation: GenerationPolicy | None = None
    counterexample_inputs: bool = False
    mode: str = "pure"
    state: StateFixture | None = None
    preserves: tuple[PreservationRule, ...] = ()


@dataclass(frozen=True)
class ArtifactSpec:
    kind: ArtifactKind
    name: str
    description: Optional[str] = None
    args: tuple[ArgSpec, ...] = ()
    returns: Optional[str] = None
    raises: tuple[str, ...] = ()
    is_async: bool = False
    bases: tuple[str, ...] = ()
    type_parameters: tuple[str, ...] = ()
    of: Optional[str] = None
    type_annotation: Optional[str] = None
    test_details: Optional[TestFunctionDetails] = None
    default_hook: bool = False
    signature: Optional[str] = None
    replaces: Optional[str] = None
    verification_require: tuple[str, ...] = ()
    assumption_ids: tuple[str, ...] = ()
    contract: SemanticContract | None = None

    def __post_init__(self) -> None:
        _validate_artifact_signature(self.kind, self.signature)

    @property
    def qualified_name(self) -> str:
        if self.of:
            return f"{self.of}.{self.name}"
        return self.name

    @property
    def is_private(self) -> bool:
        if self.name.startswith("_"):
            return True
        if self.of and self.of.startswith("_"):
            return True
        return False

    def merge_key(self) -> str:
        if self.kind == ArtifactKind.METHOD and self.of:
            return f"{self.kind.value}:{self.of}.{self.name}"
        if self.kind == ArtifactKind.ATTRIBUTE and self.of:
            return f"{self.kind.value}:{self.of}.{self.name}"
        if self.kind == ArtifactKind.TEST_FUNCTION:
            return self.name
        return f"{self.kind.value}:{self.name}"

    def contract_key(self) -> str:
        return _artifact_contract_key(self.merge_key(), self.signature)


@dataclass(frozen=True)
class FileSpec:
    path: str
    artifacts: tuple[ArtifactSpec, ...]
    status: str = "present"
    mode: FileMode = FileMode.CREATE
    imports: tuple[str, ...] = ()

    @property
    def is_strict(self) -> bool:
        return self.mode in (FileMode.CREATE, FileMode.SNAPSHOT)

    @property
    def is_absent(self) -> bool:
        return self.status == "absent" or self.mode == FileMode.DELETE


@dataclass(frozen=True)
class DeleteSpec:
    path: str
    reason: Optional[str] = None


@dataclass(frozen=True)
class ScopeSpec:
    path: str
    reason: str


@dataclass(frozen=True)
class RemovedArtifactSpec:
    kind: ArtifactKind
    name: str
    file: str
    of: Optional[str] = None
    reason: str = ""


@dataclass(frozen=True)
class TestPinReplacement:
    """One exact behavioral pin claimed from a prior active manifest."""

    owner: str
    path: str


@dataclass(frozen=True)
class Manifest:
    slug: str
    source_path: str
    goal: str
    validate_commands: tuple[tuple[str, ...], ...]
    files_create: tuple[FileSpec, ...] = ()
    files_edit: tuple[FileSpec, ...] = ()
    files_read: tuple[str, ...] = ()
    files_scope: tuple[ScopeSpec, ...] = ()
    files_delete: tuple[DeleteSpec, ...] = ()
    files_snapshot: tuple[FileSpec, ...] = ()
    schema_version: str = "2"
    task_type: Optional[TaskType] = None
    description: Optional[str] = None
    supersedes: tuple[str, ...] = ()
    sequence_number: Optional[int] = None
    version_tag: Optional[str] = None
    created: Optional[str] = None
    metadata: Optional[dict] = None
    acceptance: Optional[AcceptanceConfig] = None
    temptations: tuple[TemptationSpec, ...] = ()
    removed_artifacts: tuple[RemovedArtifactSpec, ...] = ()
    outcome: Optional[OutcomeRecord] = None
    replaces_test_pins: tuple[TestPinReplacement, ...] = ()
    verification_require: tuple[str, ...] = ()
    assumptions: tuple[Assumption, ...] = ()

    @property
    def all_file_specs(self) -> list[FileSpec]:
        return (
            list(self.files_create) + list(self.files_edit) + list(self.files_snapshot)
        )

    @property
    def all_writable_paths(self) -> set[str]:
        paths = {fs.path for fs in self.files_create}
        paths |= {fs.path for fs in self.files_edit}
        paths |= {ds.path for ds in self.files_delete}
        paths |= {fs.path for fs in self.files_snapshot}
        paths |= {ss.path for ss in self.files_scope}
        return paths

    @property
    def all_referenced_paths(self) -> set[str]:
        return self.all_writable_paths | set(self.files_read)

    @property
    def is_superseded_by(self) -> bool:
        raise NotImplementedError("Use ManifestChain.is_superseded()")

    def file_spec_for(self, path: str) -> Optional[FileSpec]:
        for fs in self.all_file_specs:
            if fs.path == path:
                return fs
        return None

    def artifacts_for(self, path: str) -> tuple[ArtifactSpec, ...]:
        fs = self.file_spec_for(path)
        return fs.artifacts if fs else ()
