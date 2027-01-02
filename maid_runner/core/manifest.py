"""Manifest loading, saving, and schema validation for MAID Runner v2."""

from __future__ import annotations

from collections.abc import Hashable
from datetime import datetime
import json
from pathlib import Path
from pathlib import PureWindowsPath
import re
import shlex
from typing import Union
import uuid

import jsonschema
import yaml

from maid_runner.core._test_runner_invocation import (
    _PACKAGE_RUNNER_WRAPPERS,
    _package_runner_inner_command,
    _strip_environment_prefix,
    _test_runner_target_scan_segment,
    _uv_run_inner_command,
)
from maid_runner.core.result import ErrorCode, Location, ValidationError
from maid_runner.core.types import (
    AcceptanceConfig,
    IntegerDomain,
    Postcondition,
    SemanticContract,
    GenerationPolicy,
    AgentProvenance,
    ArgSpec,
    ArtifactKind,
    ArtifactSpec,
    Assumption,
    DeleteSpec,
    FileMode,
    FileSpec,
    Manifest,
    OutcomeLesson,
    OutcomeRecord,
    OutcomeReviewNote,
    OutcomeStatus,
    OutcomeValidationEvidence,
    RemovedArtifactSpec,
    ScopeSpec,
    TaskType,
    TemptationSpec,
    TestFunctionDetails,
    TestFunctionSetup,
    TestPinReplacement,
)

_SCHEMA_DIR = Path(__file__).parent.parent / "schemas"
_RFC3339_DATE_TIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}" r"(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)

# ASCII-only and flush-left on purpose: writers call Path.write_text without an
# explicit encoding, and chain._has_leading_inactive_marker_comment tests
# startswith("#") on the raw line, so an indented banner line would hide a
# following manifest-kind marker.
MANIFEST_HEADER_COMMENT = (
    "# MAID manifest - a machine-checked contract for one change.\n"
    "# Declares the intent, the files it may touch, and the commands that verify it.\n"
    "# Nothing here is needed to build or run this project; safe to ignore.\n"
    "# What it is: https://github.com/mamertofabian/maid-runner\n"
)
_HEADER_SENTINEL = MANIFEST_HEADER_COMMENT.splitlines()[0]
_LEADING_MARKER_PREFIXES = (
    "# manifest-kind:",
    "# draft-kind:",
    "# archive-kind:",
)


class ManifestLoadError(Exception):
    def __init__(self, path: str, reason: str):
        self.path = path
        self.reason = reason
        super().__init__(f"Failed to load manifest {path}: {reason}")


class ManifestSchemaError(Exception):
    def __init__(self, path: str, errors: list[str]):
        self.path = path
        self.errors = errors
        super().__init__(f"Schema validation failed for {path}: {'; '.join(errors)}")


# Manifest parsing is the single largest cost in loading a chain: 2.53s of a
# 3.09s load across 463 manifests on the pure-Python loader, versus 0.276s on
# libyaml. pyyaml>=6.0 does not guarantee the C extension is compiled into the
# installed wheel, so selection is conditional rather than an unguarded import.
# The duplicate-key constructor below is registered on whichever class wins, so
# rejection is a property of this loader and not of the base it happens to use.
_YamlSafeLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _DuplicateKeySafeLoader(_YamlSafeLoaderBase):  # type: ignore[valid-type,misc]
    pass


def _construct_mapping_rejecting_duplicate_keys(
    loader: yaml.SafeLoader,
    node: yaml.nodes.MappingNode,
    deep: bool = False,
) -> dict:
    loader.flatten_mapping(node)
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, Hashable):
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found unhashable key",
                key_node.start_mark,
            )
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate YAML key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DuplicateKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_rejecting_duplicate_keys,
)


def slug_from_path(path: Union[str, Path]) -> str:
    name = Path(path).name
    for suffix in (".manifest.json", ".manifest.yaml", ".manifest.yml"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def prepend_manifest_header(rendered: str) -> str:
    """Return rendered manifest YAML with the self-describing banner on top.

    A committed manifest often lands in a repository where nobody else uses
    MAID, so it has to introduce itself. Insertion is idempotent, and a leading
    ``# manifest-kind:``, legacy ``# draft-kind:``, or ``# archive-kind:``
    marker keeps line 1 so draft classification is unaffected. Nothing else in
    ``rendered`` is modified.
    """
    # Scoped to the leading comment block, not the whole document: a manifest
    # that quotes the banner in its description must still receive one. Compared
    # with trailing whitespace stripped, because backfill reads manifests an
    # editor or formatter may have touched and must not stack a second banner.
    for line in rendered.splitlines():
        if line.strip() == "":
            continue
        if not line.startswith("#"):
            break
        if line.rstrip() == _HEADER_SENTINEL:
            return rendered
    marker, newline, remainder = rendered.partition("\n")
    if newline and marker.startswith(_LEADING_MARKER_PREFIXES):
        return f"{marker}{newline}{MANIFEST_HEADER_COMMENT}{remainder}"
    return f"{MANIFEST_HEADER_COMMENT}{rendered}"


def backfill_manifest_header(manifest_path: Union[str, Path]) -> bool:
    """Add the self-describing banner to a manifest file when it is missing.

    Returns True when the file was updated and False when it already carried the
    banner. OSError intentionally propagates so CLI callers can keep the
    backfill advisory without hiding write failures from direct callers.
    """
    path = Path(manifest_path)
    original = path.read_text()
    updated = prepend_manifest_header(original)
    if updated == original:
        return False
    temporary_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary_path.write_text(updated)
        temporary_path.replace(path)
    except OSError:
        temporary_path.unlink(missing_ok=True)
        raise
    return True


def validate_manifest_schema(data: dict, schema_version: str = "2") -> list[str]:
    schema_file = _SCHEMA_DIR / f"manifest.v{schema_version}.schema.json"
    if not schema_file.exists():
        return [f"Schema file not found: {schema_file}"]
    schema = json.loads(schema_file.read_text())
    validator = jsonschema.Draft7Validator(
        schema,
        format_checker=jsonschema.FormatChecker(),
    )
    errors = [_format_schema_error(e, data) for e in validator.iter_errors(data)]
    if not errors and schema_version == "2":
        errors.extend(_assumption_errors(data))
        errors.extend(_semantic_errors(data))
    errors.extend(_validate_outcome_completed_at(data))
    return errors


_REMOVED_TEST_ARTIFACT_HINT = (
    "Hint: test artifacts never need removed_artifacts entries. The "
    "supersession preservation audit exempts test_function artifacts, and "
    "test removals cannot be verified structurally. Delete the obsolete "
    "tests and declare the surviving contract (including its tests) in the "
    "superseding manifest."
)


def _semantic_errors(data):
    from collections import Counter
    from .typescript_contract import (
        _check_svelte_boundary,
        prepare_typescript_contract,
        prepare_typescript_transition,
    )
    from .semantic_contract import _validate_target
    from .semantic_expressions import prepare_semantic_contract

    sections = ("create", "edit", "snapshot")
    targets = Counter(
        (Path(f["path"]), a["name"])
        for section in sections
        for f in data.get("files", {}).get(section, ())
        if f["path"].endswith(".ts")
        for a in f["artifacts"]
        if a["kind"] == "function"
    )
    for section in sections:
        for i, spec in enumerate(data.get("files", {}).get(section, ())):
            for j, art in enumerate(spec["artifacts"]):
                if "contract" not in art:
                    continue
                location = f"files.{section}.{i}.artifacts.{j}.contract"
                try:
                    if spec.get("status") == "absent":
                        raise ValueError("Target must be present")
                    artifact = _parse_artifact(art)
                    if spec["path"].endswith(".ts"):
                        if targets[Path(spec["path"]), art["name"]] != 1:
                            raise ValueError("Ambiguous TypeScript declaration")
                        binder = (
                            prepare_typescript_transition
                            if artifact.contract.state
                            else prepare_typescript_contract
                        )
                        binder(spec["path"], artifact)
                        continue
                    _check_svelte_boundary(spec["path"])
                    _validate_target(spec["path"])
                    if artifact.contract.mode == "transition":
                        from .transition_contract import prepare_transition

                        prepare_transition(artifact)
                    else:
                        prepare_semantic_contract(artifact)
                except (ValueError, TypeError) as exc:
                    yield f"{location}: {exc}"


def _assumption_errors(data: dict) -> list[str]:
    errors = []
    ids = set()
    for index, item in enumerate(data.get("assumptions", ())):
        if item["id"] in ids:
            errors.append(f"assumptions.{index}.id: duplicate local ID")
        ids.add(item["id"])
    for section in ("create", "edit", "snapshot"):
        for i, spec in enumerate(data.get("files", {}).get(section, ())):
            for j, art in enumerate(spec["artifacts"]):
                for k, ref in enumerate(art.get("assumption_ids", ())):
                    if ref not in ids:
                        errors.append(
                            f"files.{section}.{i}.artifacts.{j}.assumption_ids.{k}: undeclared local ID"
                        )
    return errors


def _format_schema_error(error: jsonschema.ValidationError, data: dict) -> str:
    parts = list(error.absolute_path)
    if len(parts) >= 5 and parts[0] == "files" and parts[3] == "artifacts":
        art = data["files"][parts[1]][parts[2]]["artifacts"][parts[4]]
        if isinstance(art, dict) and "contract" in art:
            if len(parts) == 5:
                parts.extend(
                    key for key in ("signature", "of", "type_parameters") if key in art
                )
            return ".".join(map(str, parts[:6])) + ": invalid semantic contract"
    if "contract" in error.absolute_path:
        return ".".join(map(str, error.absolute_path)) + ": invalid semantic contract"
    if any(key in error.absolute_path for key in ("assumptions", "assumption_ids")):
        path = ".".join(map(str, error.absolute_path))
        return f"{path}: invalid assumption ({error.validator})"
    if not error.absolute_path:
        return error.message
    path = ".".join(str(part) for part in error.absolute_path)
    return f"{path}: {error.message}{_removed_test_artifact_hint(error)}"


def _removed_test_artifact_hint(error: jsonschema.ValidationError) -> str:
    path = list(error.absolute_path)
    if (
        error.validator == "enum"
        and error.instance == "test_function"
        and len(path) >= 2
        and path[0] == "removed_artifacts"
        and path[-1] == "kind"
    ):
        return f" {_REMOVED_TEST_ARTIFACT_HINT}"
    return ""


def _validate_outcome_completed_at(data: dict) -> list[str]:
    if not isinstance(data, dict):
        return []

    outcome = data.get("outcome")
    if not isinstance(outcome, dict):
        return []

    completed_at = outcome.get("completed_at")
    if not isinstance(completed_at, str):
        return []

    if not _RFC3339_DATE_TIME_RE.fullmatch(completed_at):
        return [f"{completed_at!r} is not a valid RFC 3339 date-time"]

    try:
        datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    except ValueError:
        return [f"{completed_at!r} is not a valid RFC 3339 date-time"]
    return []


def validate_manifest_paths(
    manifest: Manifest,
    project_root: Union[str, Path],
) -> list[ValidationError]:
    """Reject manifest-declared paths that resolve outside project_root."""
    root = Path(project_root)
    errors: list[ValidationError] = []

    for section, path in _iter_manifest_declared_paths(manifest, root):
        if _path_is_within_project(root, path):
            continue
        errors.append(
            ValidationError(
                code=ErrorCode.MANIFEST_PATH_OUTSIDE_PROJECT,
                message=(
                    f"Manifest path in {section} escapes the project root: '{path}'"
                ),
                location=Location(file=path),
                suggestion=(
                    "Use a project-relative path inside the repository; "
                    "absolute and parent-relative paths are not allowed."
                ),
            )
        )

    return errors


def _iter_manifest_declared_paths(
    manifest: Manifest,
    project_root: Path,
) -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []

    for fs in manifest.files_create:
        paths.append(("files.create", fs.path))
    for fs in manifest.files_edit:
        paths.append(("files.edit", fs.path))
    for fs in manifest.files_snapshot:
        paths.append(("files.snapshot", fs.path))
    for ss in manifest.files_scope:
        paths.append(("files.scope", ss.path))
    for path in manifest.files_read:
        paths.append(("files.read", path))
    for ds in manifest.files_delete:
        paths.append(("files.delete", ds.path))
    for pin in manifest.replaces_test_pins:
        paths.append(("replaces_test_pins", pin.path))
    for spec in manifest.removed_artifacts:
        paths.append(("removed_artifacts", spec.file))

    for cmd in manifest.validate_commands:
        for path in _test_paths_from_command(cmd, project_root):
            paths.append(("validate command", path))

    if manifest.acceptance is not None:
        for cmd in manifest.acceptance.tests:
            command_paths = [
                *_test_paths_from_command(cmd, project_root),
                *_acceptance_test_paths_from_command(cmd),
            ]
            for path in dict.fromkeys(command_paths):
                paths.append(("acceptance.tests", path))

    return paths


def _path_is_within_project(project_root: Path, file_path: str) -> bool:
    candidate = Path(file_path)
    windows_candidate = PureWindowsPath(file_path)
    if candidate.is_absolute() or windows_candidate.is_absolute():
        return False
    if windows_candidate.drive:
        return False
    try:
        project_abs = project_root.resolve()
        full = (project_root / candidate).resolve()
        full.relative_to(project_abs)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def _test_paths_from_command(
    command: tuple[str, ...],
    project_root: Path,
) -> list[str]:
    paths: list[str] = []
    persistent_cwd = Path(".")

    for segment in _command_segments(command):
        if not segment:
            continue
        if segment[0] == "cd":
            if len(segment) > 1:
                persistent_cwd = persistent_cwd / segment[1]
            continue

        command_cwd = persistent_cwd
        allow_explicit_directories = _runs_known_test_runner(segment)
        outer_command = _unwrap_acceptance_execution_wrappers(segment)
        uses_npx = bool(outer_command) and Path(outer_command[0]).name.lower() == "npx"
        index = 0
        while index < len(segment):
            part = segment[index]
            option = part.split("=", 1)[0]
            if (
                uses_npx
                and "=" not in part
                and option in {"-p", "--package", *_NPX_VALUE_OPTIONS}
                and index + 1 < len(segment)
            ):
                index += 2
                continue
            if part in _ACCEPTANCE_CWD_OPTIONS and index + 1 < len(segment):
                command_cwd = command_cwd / segment[index + 1]
                index += 2
                continue
            if "=" in part and option in _ACCEPTANCE_CWD_OPTIONS:
                command_cwd = command_cwd / part.split("=", 1)[1]
                index += 1
                continue
            if part.startswith("-"):
                option_path = _path_value_from_option_assignment(part)
                if option_path is not None:
                    candidate = _display_path(command_cwd / option_path)
                    if _looks_like_test_path(
                        candidate,
                        project_root,
                        allow_explicit_directories=allow_explicit_directories,
                    ):
                        paths.append(candidate)
                index += 1
                continue

            candidate = _display_path(command_cwd / part)
            if _looks_like_test_path(
                candidate,
                project_root,
                allow_explicit_directories=allow_explicit_directories,
            ):
                paths.append(candidate)
            index += 1

    return paths


_ACCEPTANCE_NON_TARGET_VALUE_OPTIONS = {
    "-b",
    "-c",
    "-e",
    "-g",
    "-k",
    "-o",
    "-P",
    "-p",
    "-r",
    "-t",
    "--browser",
    "--ci-build-id",
    "--config",
    "--config-file",
    "--env",
    "--grep",
    "--grep-invert",
    "--group",
    "--key",
    "--output",
    "--port",
    "--project",
    "--reporter",
    "--reporter-options",
    "--shard",
    "--spec",
    "--tag",
    "--test-list",
    "--testNamePattern",
    "--timeout",
    "--trace",
    "--workers",
}
_ACCEPTANCE_CWD_OPTIONS = {"-C", "--cwd", "--dir", "--prefix"}
_CYPRESS_PACKAGE_RUNNERS = _PACKAGE_RUNNER_WRAPPERS | {"npm", "bun"}
_NPX_VALUE_OPTIONS = {
    "-c",
    "--call",
    "--cache",
    "--node-options",
    "--npm",
    "--shell",
    "--userconfig",
}
_ACCEPTANCE_NON_TARGET_VALUE_OPTIONS.update({"-p", "--package", *_NPX_VALUE_OPTIONS})
_ACCEPTANCE_NON_TARGET_VALUE_OPTIONS.update(_ACCEPTANCE_CWD_OPTIONS)
_SHELL_COMMANDS = {"bash", "sh", "zsh"}
_ENV_VALUE_OPTIONS = {
    "-C",
    "-S",
    "-u",
    "--chdir",
    "--split-string",
    "--unset",
}


def _acceptance_test_paths_from_command(
    command: tuple[str, ...],
) -> list[str]:
    paths: list[str] = []
    persistent_cwd = Path(".")

    for segment in _command_segments(command):
        if not segment:
            continue
        if segment[0] == "cd":
            if len(segment) > 1:
                persistent_cwd = persistent_cwd / segment[1]
            continue

        command_cwd = _package_runner_command_cwd(segment, persistent_cwd)
        supports_cypress_spec = _runs_cypress_spec_command(segment)
        is_shell_command = _effective_shell_command_name(segment) in _SHELL_COMMANDS
        index = 0
        while index < len(segment):
            part = segment[index]
            option = part.split("=", 1)[0]

            if supports_cypress_spec and part == "--spec" and index + 1 < len(segment):
                spec_value = segment[index + 1]
                index += 2
            elif supports_cypress_spec and part.startswith("--spec="):
                spec_value = part.partition("=")[2]
                index += 1
            else:
                spec_value = None

            if spec_value is not None:
                for value in spec_value.split(","):
                    if not value:
                        continue
                    candidate = _display_command_path(command_cwd, value)
                    paths.append(candidate)
                continue

            if part.startswith("-"):
                if (
                    is_shell_command
                    and part.startswith("-")
                    and not part.startswith("--")
                    and "c" in part[1:]
                    and index + 1 < len(segment)
                ):
                    index += 3 if segment[index + 1] == "--" else 2
                    continue
                index += (
                    2
                    if "=" not in part
                    and option in _ACCEPTANCE_NON_TARGET_VALUE_OPTIONS
                    and index + 1 < len(segment)
                    else 1
                )
                continue

            candidate = _display_command_path(command_cwd, part)
            if _is_test_file(candidate):
                paths.append(candidate)
            index += 1

    return paths


def _display_command_path(command_cwd: Path, value: str) -> str:
    value_path = Path(value)
    windows_path = PureWindowsPath(value)
    if value_path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
        return value
    return _display_path(command_cwd / value_path)


def _package_runner_command_cwd(segment: list[str], base_cwd: Path) -> Path:
    outer = _unwrap_acceptance_execution_wrappers(segment)
    if not outer:
        return base_cwd
    command_name = Path(outer[0]).name.lower()
    if command_name not in _CYPRESS_PACKAGE_RUNNERS:
        return base_cwd

    command_cwd = base_cwd
    index = 1
    while index < len(outer):
        part = outer[index]
        option = part.split("=", 1)[0]
        if part in _ACCEPTANCE_CWD_OPTIONS and index + 1 < len(outer):
            command_cwd = command_cwd / outer[index + 1]
            index += 2
            continue
        if "=" in part and option in _ACCEPTANCE_CWD_OPTIONS:
            command_cwd = command_cwd / part.split("=", 1)[1]
            index += 1
            continue
        if part in {"exec", "dlx", "x"} or not part.startswith("-"):
            break
        index += 1
    return command_cwd


def _runs_cypress_spec_command(segment: list[str]) -> bool:
    outer_normalized = _unwrap_acceptance_execution_wrappers(segment)
    raw_command_name = (
        Path(outer_normalized[0]).name.lower() if outer_normalized else ""
    )
    normalized_segment = _strip_npx_package_options(outer_normalized)
    effective = normalized_segment
    if raw_command_name in _CYPRESS_PACKAGE_RUNNERS:
        package_inner = _package_runner_inner_command(
            normalized_segment,
            preserve_cwd_options=False,
        )
        if package_inner is not None:
            effective = package_inner
    else:
        effective = _test_runner_target_scan_segment(segment)
    while effective and effective[0] == "--":
        effective = effective[1:]
    if not effective:
        return False

    command_name = Path(effective[0]).name.lower()
    if command_name == "cypress":
        return True
    if command_name != "nx":
        return False

    args = effective[1:]
    if args and _nx_target_is_e2e(args[0]):
        return True
    if len(args) > 1 and args[0].lower() in {"run", "r"} and _nx_target_is_e2e(args[1]):
        return True

    for index, part in enumerate(args):
        normalized = part.lower()
        if normalized in {"--target", "-t"} and index + 1 < len(args):
            if _nx_target_is_e2e(args[index + 1]):
                return True
        if normalized.startswith("--target=") or normalized.startswith("-t="):
            if _nx_target_is_e2e(normalized.split("=", 1)[1]):
                return True
    return False


def _unwrap_acceptance_execution_wrappers(segment: list[str]) -> list[str]:
    current = _strip_environment_prefix(segment)
    while current:
        command_name = Path(current[0]).name.lower()
        if command_name == "uv" and len(current) >= 3 and current[1] == "run":
            inner = _uv_run_inner_command(current)
            if inner is None:
                break
            current = _strip_environment_prefix(inner)
            continue
        if command_name in {"poetry", "pdm"} and len(current) >= 3:
            if current[1] != "run":
                break
            current = _strip_environment_prefix(current[2:])
            continue
        break
    return current


def _effective_shell_command_name(segment: list[str]) -> str:
    effective = _test_runner_target_scan_segment(segment)
    if effective and Path(effective[0]).name.lower() in _SHELL_COMMANDS:
        return Path(effective[0]).name.lower()
    if not segment or Path(segment[0]).name.lower() != "env":
        return ""

    index = 1
    while index < len(segment):
        part = segment[index]
        if "=" in part and not part.startswith("-"):
            index += 1
            continue
        option = part.split("=", 1)[0]
        if part.startswith("-"):
            index += (
                2
                if "=" not in part
                and option in _ENV_VALUE_OPTIONS
                and index + 1 < len(segment)
                else 1
            )
            continue
        return Path(part).name.lower()
    return ""


def _strip_npx_package_options(segment: list[str]) -> list[str]:
    if not segment or Path(segment[0]).name.lower() != "npx":
        return segment

    normalized = [segment[0]]
    index = 1
    while index < len(segment):
        part = segment[index]
        if part in {"-p", "--package"} and index + 1 < len(segment):
            index += 2
            continue
        if part.startswith("--package="):
            index += 1
            continue
        if part.startswith("-"):
            if (
                "=" not in part
                and part in _NPX_VALUE_OPTIONS
                and index + 1 < len(segment)
            ):
                index += 2
            else:
                normalized.append(part)
                index += 1
            continue
        normalized.extend(segment[index:])
        break
    return normalized


def _nx_target_is_e2e(value: str) -> bool:
    parts = value.lower().split(":")
    return parts[0] == "e2e" or (len(parts) > 1 and parts[1] == "e2e")


def _command_segments(command: tuple[str, ...]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for part in command:
        if part in {"&&", "||", ";"}:
            segments.append([])
        else:
            segments[-1].append(part)
    return segments


def _runs_known_test_runner(segment: list[str]) -> bool:
    test_runners = {
        "pytest",
        "py.test",
        "vitest",
        "jest",
        "playwright",
    }
    return any(Path(part).name in test_runners for part in segment)


def _path_value_from_option_assignment(part: str) -> str | None:
    if "=" not in part:
        return None

    option, value = part.split("=", 1)
    if not value:
        return None

    path_options = {
        "-C",
        "-c",
        "--basetemp",
        "--config",
        "--confcutdir",
        "--cov",
        "--cov-config",
        "--cwd",
        "--dir",
        "--prefix",
        "--project",
        "--rootdir",
    }
    if option not in path_options:
        return None

    return value


def _looks_like_test_path(
    path: str,
    project_root: Path,
    *,
    allow_explicit_directories: bool,
) -> bool:
    if _is_test_file(path):
        return True

    path_obj = Path(path)
    test_dir_names = {"test", "tests", "__tests__", "spec", "specs"}
    if path_obj.name.lower() in test_dir_names:
        return True

    if not allow_explicit_directories:
        return False
    if any(part.lower() in test_dir_names for part in path_obj.parts):
        return True
    if "/" in path or "\\" in path:
        return True

    full_path = project_root / path
    return full_path.is_dir()


def _is_test_file(path: str) -> bool:
    from maid_runner.core._file_discovery import is_test_file

    return is_test_file(path)


def _display_path(path: Path) -> str:
    text = str(path)
    if text.startswith("./"):
        return text[2:]
    return text


# The suffixes load_manifest_raw dispatches on, mapped to the format a writer
# must emit for that suffix. Manifest writers share this so they cannot drift
# away from the reader and emit a file MAID rejects on read.
_SUFFIX_FORMATS = {".json": "json", ".yaml": "yaml", ".yml": "yaml"}


def load_manifest_raw(path: Union[str, Path]) -> dict:
    path = Path(path)
    if not path.exists():
        raise ManifestLoadError(str(path), "File not found")
    text = path.read_text()
    if path.suffix == ".json":
        return json.loads(text)
    elif path.suffix in (".yaml", ".yml"):
        try:
            return yaml.load(text, Loader=_DuplicateKeySafeLoader)
        except yaml.YAMLError as exc:
            raise ManifestLoadError(str(path), str(exc)) from exc
    else:
        raise ManifestLoadError(str(path), f"Unknown extension: {path.suffix}")


def load_manifest(path: Union[str, Path]) -> Manifest:
    path = Path(path)
    try:
        data = load_manifest_raw(path)
    except ManifestLoadError:
        raise
    except Exception as exc:
        raise ManifestLoadError(str(path), str(exc)) from exc

    if not isinstance(data, dict):
        errors = validate_manifest_schema(data)
        raise ManifestSchemaError(str(path), errors)

    # Detect v1 and convert
    from maid_runner.compat.v1_loader import is_v1_manifest, convert_v1_to_v2

    if is_v1_manifest(data):
        data = convert_v1_to_v2(data)

    errors = validate_manifest_schema(data)
    if errors:
        raise ManifestSchemaError(str(path), errors)

    return _parse_manifest(data, path)


def save_manifest(manifest: Manifest, path: Union[str, Path]) -> None:
    """Write a manifest in the format its output suffix implies.

    ``load_manifest_raw`` dispatches on the output suffix when reading the file
    back, so an unsupported suffix is rejected before anything is written rather
    than silently receiving YAML and producing a file MAID cannot load.
    """
    path = Path(path)
    # Matched case-sensitively on purpose: load_manifest_raw and manifest chain
    # discovery both dispatch on the exact lowercase suffix, so accepting
    # ".YAML" here would write a file MAID cannot load back.
    output_format = _SUFFIX_FORMATS.get(path.suffix)
    if output_format is None:
        raise ValueError(
            f"Unsupported manifest output suffix {path.suffix!r}: "
            f"use one of {', '.join(sorted(_SUFFIX_FORMATS))}"
        )

    # An empty tuple alone means no declaration. Reject invalid containers
    # before serialization can silently omit them or coerce them to lists.
    declarations = [manifest.verification_require]
    declarations.extend(
        a.verification_require for f in manifest.all_file_specs for a in f.artifacts
    )
    if any(
        not isinstance(items, tuple) or not all(isinstance(item, str) for item in items)
        for items in declarations
    ):
        raise ValueError("verification_require must be a tuple of evidence kinds")
    if not isinstance(manifest.assumptions, tuple) or not all(
        isinstance(a, Assumption) for a in manifest.assumptions
    ):
        raise ValueError("assumptions must be a tuple of Assumption values")
    references = [
        a.assumption_ids for f in manifest.all_file_specs for a in f.artifacts
    ]
    if any(
        not isinstance(ids, tuple) or not all(isinstance(i, str) for i in ids)
        for ids in references
    ):
        raise ValueError("assumption_ids must be a tuple of local IDs")
    data = _manifest_to_dict(manifest)
    if (
        any(declarations)
        or manifest.assumptions
        or any(references)
        or any(
            a.contract is not None for f in manifest.all_file_specs for a in f.artifacts
        )
    ):
        errors = validate_manifest_schema(data)
        if errors:
            raise ValueError("Invalid manifest: " + "; ".join(errors))
    if output_format == "json":
        # JSON has no comment syntax, so the self-describing banner is omitted.
        path.write_text(json.dumps(data, indent=2))
        return
    rendered = yaml.dump(data, default_flow_style=False, sort_keys=False)
    path.write_text(prepend_manifest_header(rendered))


def _parse_manifest(data: dict, path: Path) -> Manifest:
    slug = slug_from_path(path)
    files = data.get("files", {})

    files_create = tuple(
        _parse_file_spec(f, FileMode.CREATE) for f in files.get("create", [])
    )
    files_edit = tuple(
        _parse_file_spec(f, FileMode.EDIT) for f in files.get("edit", [])
    )
    files_read = tuple(files.get("read", []))
    files_scope = tuple(
        ScopeSpec(path=s["path"], reason=s["reason"]) for s in files.get("scope", [])
    )
    files_delete = tuple(
        DeleteSpec(path=d["path"], reason=d.get("reason"))
        for d in files.get("delete", [])
    )
    files_snapshot = tuple(
        _parse_file_spec(f, FileMode.SNAPSHOT) for f in files.get("snapshot", [])
    )

    validate_commands = _parse_validate(data.get("validate", []))

    task_type = TaskType(data["type"]) if "type" in data else None

    acceptance = None
    if "acceptance" in data:
        acc_data = data["acceptance"]
        acceptance = AcceptanceConfig(
            tests=_parse_validate(acc_data.get("tests", [])),
            immutable=acc_data.get("immutable", True),
        )

    return Manifest(
        slug=slug,
        source_path=str(path.resolve()),
        assumptions=tuple(Assumption(**a) for a in data.get("assumptions", ())),
        verification_require=tuple(data.get("verification", {}).get("require", ())),
        goal=data["goal"],
        validate_commands=validate_commands,
        files_create=files_create,
        files_edit=files_edit,
        files_read=files_read,
        files_scope=files_scope,
        files_delete=files_delete,
        files_snapshot=files_snapshot,
        schema_version=data.get("schema", "2"),
        task_type=task_type,
        description=data.get("description"),
        supersedes=tuple(data.get("supersedes", [])),
        replaces_test_pins=tuple(
            TestPinReplacement(**pin) for pin in data.get("replaces_test_pins", [])
        ),
        sequence_number=data.get("sequence_number"),
        version_tag=data.get("version_tag"),
        created=data.get("created"),
        metadata=data.get("metadata"),
        acceptance=acceptance,
        temptations=_parse_temptations(data.get("temptations", [])),
        removed_artifacts=_parse_removed_artifacts(data.get("removed_artifacts", [])),
        outcome=_parse_outcome(data.get("outcome")),
    )


def _parse_outcome(data: dict | None) -> OutcomeRecord | None:
    if data is None:
        return None
    return OutcomeRecord(
        status=OutcomeStatus(data["status"]),
        summary=data["summary"],
        rationale=data.get("rationale"),
        lessons=tuple(
            OutcomeLesson(
                lesson_type=item["lesson_type"],
                summary=item["summary"],
                tags=tuple(item.get("tags", [])),
                paths=tuple(item.get("paths", [])),
            )
            for item in data.get("lessons", [])
        ),
        review_notes=tuple(
            OutcomeReviewNote(
                source=item["source"],
                severity=item["severity"],
                summary=item["summary"],
            )
            for item in data.get("review_notes", [])
        ),
        validation=tuple(
            OutcomeValidationEvidence(
                command=tuple(item["command"]),
                status=item["status"],
                summary=item["summary"],
            )
            for item in data.get("validation", [])
        ),
        completed_at=data.get("completed_at"),
        agent=_parse_agent_provenance(data.get("agent")),
    )


def _parse_agent_provenance(data: dict | None) -> AgentProvenance | None:
    if data is None:
        return None
    return AgentProvenance(
        model=data["model"],
        reasoning_effort=data.get("reasoning_effort"),
        provider=data.get("provider"),
        client=data.get("client"),
        skills=tuple(data.get("skills", [])),
        instructions_fingerprint=data.get("instructions_fingerprint"),
        source=data.get("source"),
    )


def _parse_removed_artifacts(data: list) -> tuple[RemovedArtifactSpec, ...]:
    return tuple(
        RemovedArtifactSpec(
            kind=ArtifactKind(item["kind"]),
            name=item["name"],
            file=item["file"],
            of=item.get("of"),
            reason=item.get("reason", ""),
        )
        for item in data
    )


def _parse_file_spec(data: dict, mode: FileMode) -> FileSpec:
    artifacts = tuple(_parse_artifact(a) for a in data.get("artifacts", []))
    return FileSpec(
        path=data["path"],
        artifacts=artifacts,
        status=data.get("status", "present"),
        mode=mode,
        imports=tuple(data.get("imports", [])),
    )


def _parse_artifact(data: dict) -> ArtifactSpec:
    args = tuple(
        ArgSpec(
            name=a["name"],
            type=a.get("type"),
            default=a.get("default"),
        )
        for a in data.get("args", [])
    )

    returns = data.get("returns")
    if isinstance(returns, dict):
        returns = returns.get("type")

    kind = ArtifactKind(data["kind"])

    test_details = None
    if kind == ArtifactKind.TEST_FUNCTION:
        # Test function details may be at artifact level or nested in test_function_details
        # The enriched manifests have source_scenario, tags, setup, actions, expected,
        # dependencies directly on the artifact object.
        # Also check test_function_details for backwards compat with the nested format.
        nest = data.get("test_function_details", {})
        # Merge: artifact-level fields take precedence over nested
        source = data.get("source_scenario", nest.get("source_scenario", ""))
        tags = data.get("tags", nest.get("tags", []))
        nested_setup = nest.get("setup", {})
        setup_data = data.get("setup", {})
        # Merge setup: artifact-level wins
        merged_setup = {**nested_setup, **setup_data}
        test_details = TestFunctionDetails(
            source_scenario=source,
            tags=tuple(tags),
            setup=TestFunctionSetup(
                auth_required=merged_setup.get("auth_required", False),
                test_data=merged_setup.get("test_data", {}),
                setup_actions=tuple(merged_setup.get("setup_actions", [])),
            ),
            actions=tuple(data.get("actions", nest.get("actions", []))),
            expected=data.get("expected", nest.get("expected", {})),
            dependencies=data.get("dependencies", nest.get("dependencies", {})),
        )

    contract = None
    if "contract" in data:
        from .types import StateFixture, StateField, PreservationRule

        raw = data["contract"]
        state = raw.get("state")
        bounds = raw.get("domains", {})
        integer = "number" if returns in ("number", "boolean") else "int"
        names = [arg.name for arg in args if arg.type == integer]
        if set(names) != set(bounds):
            raise ValueError("Provide bounds for exactly the integer parameters")
        contract = SemanticContract(
            tuple(IntegerDomain(n, bounds[n]["min"], bounds[n]["max"]) for n in names),
            tuple(raw.get("requires", ())),
            tuple(Postcondition(**p) for p in raw["ensures"]),
            mode=raw.get("mode", "pure"),
            state=(
                StateFixture(
                    state["parameter"],
                    state["shape"],
                    tuple(
                        StateField(f["name"], f["type"], f.get("min"), f.get("max"))
                        for f in state["fields"]
                    ),
                )
                if state
                else None
            ),
            preserves=tuple(PreservationRule(**p) for p in raw.get("preserves", ())),
            counterexample_inputs=raw.get("counterexample_inputs", False),
            strategy=raw.get("strategy", "exhaustive"),
            generation=(
                GenerationPolicy(**raw["generation"]) if "generation" in raw else None
            ),
        )
    return ArtifactSpec(
        kind=kind,
        contract=contract,
        assumption_ids=tuple(data.get("assumption_ids", ())),
        name=data["name"],
        description=data.get("description"),
        args=args,
        returns=returns,
        raises=tuple(data.get("raises", [])),
        is_async=data.get("async", False),
        bases=tuple(data.get("bases", [])),
        type_parameters=tuple(data.get("type_parameters", [])),
        of=data.get("of"),
        type_annotation=data.get("type"),
        test_details=test_details,
        default_hook=data.get("default_hook", False),
        signature=data.get("signature"),
        replaces=data.get("replaces"),
        verification_require=tuple(data.get("verification", {}).get("require", ())),
    )


def _parse_validate(data: list) -> tuple[tuple[str, ...], ...]:
    if not data:
        return ()
    commands = []
    for item in data:
        if isinstance(item, str):
            commands.append(tuple(shlex.split(item)))
        else:
            commands.append(tuple(item))
    return tuple(commands)


def _parse_temptations(data: list) -> tuple[TemptationSpec, ...]:
    return tuple(
        TemptationSpec(risk=item["risk"], instead=item["instead"]) for item in data
    )


def _manifest_to_dict(manifest: Manifest) -> dict:
    data: dict = {
        "schema": manifest.schema_version,
        "goal": manifest.goal,
    }
    if manifest.assumptions:
        data["assumptions"] = [
            dict(
                id=a.id,
                dependency=a.dependency,
                guarantee=a.guarantee,
                evidence=a.evidence,
            )
            for a in manifest.assumptions
        ]
    if manifest.verification_require:
        data["verification"] = {"require": list(manifest.verification_require)}
    if manifest.task_type:
        data["type"] = manifest.task_type.value
    if manifest.description:
        data["description"] = manifest.description
    if manifest.temptations:
        data["temptations"] = [
            {"risk": t.risk, "instead": t.instead} for t in manifest.temptations
        ]

    files: dict = {}
    if manifest.files_create:
        files["create"] = [_file_spec_to_dict(fs) for fs in manifest.files_create]
    if manifest.files_edit:
        files["edit"] = [_file_spec_to_dict(fs) for fs in manifest.files_edit]
    if manifest.files_read:
        files["read"] = list(manifest.files_read)
    if manifest.files_scope:
        files["scope"] = [
            {
                "path": ss.path,
                "reason": ss.reason,
            }
            for ss in manifest.files_scope
        ]
    if manifest.files_delete:
        files["delete"] = [
            {"path": ds.path, **({"reason": ds.reason} if ds.reason else {})}
            for ds in manifest.files_delete
        ]
    if manifest.files_snapshot:
        files["snapshot"] = [_file_spec_to_dict(fs) for fs in manifest.files_snapshot]
    if files:
        data["files"] = files

    # Preserve argv structure losslessly on write.
    data["validate"] = [list(cmd) for cmd in manifest.validate_commands]

    if manifest.acceptance is not None:
        acc: dict = {
            "tests": [list(cmd) for cmd in manifest.acceptance.tests],
        }
        if not manifest.acceptance.immutable:
            acc["immutable"] = False
        data["acceptance"] = acc

    if manifest.removed_artifacts:
        data["removed_artifacts"] = [
            {
                "kind": ra.kind.value,
                "name": ra.name,
                "file": ra.file,
                **({"of": ra.of} if ra.of else {}),
                **({"reason": ra.reason} if ra.reason else {}),
            }
            for ra in manifest.removed_artifacts
        ]
    if manifest.replaces_test_pins:
        data["replaces_test_pins"] = [
            {"owner": pin.owner, "path": pin.path}
            for pin in manifest.replaces_test_pins
        ]
    if manifest.supersedes:
        data["supersedes"] = list(manifest.supersedes)
    if manifest.sequence_number is not None:
        data["sequence_number"] = manifest.sequence_number
    if manifest.version_tag is not None:
        data["version_tag"] = manifest.version_tag
    if manifest.created:
        data["created"] = manifest.created
    if manifest.metadata:
        data["metadata"] = manifest.metadata
    if manifest.outcome:
        data["outcome"] = _outcome_to_dict(manifest.outcome)

    return data


def _outcome_to_dict(outcome: OutcomeRecord) -> dict:
    data = {
        "status": outcome.status.value,
        "summary": outcome.summary,
    }
    if outcome.rationale is not None:
        data["rationale"] = outcome.rationale
    if outcome.lessons:
        data["lessons"] = [
            {
                "lesson_type": lesson.lesson_type,
                "summary": lesson.summary,
                **({"tags": list(lesson.tags)} if lesson.tags else {}),
                **({"paths": list(lesson.paths)} if lesson.paths else {}),
            }
            for lesson in outcome.lessons
        ]
    if outcome.review_notes:
        data["review_notes"] = [
            {
                "source": note.source,
                "severity": note.severity,
                "summary": note.summary,
            }
            for note in outcome.review_notes
        ]
    if outcome.validation:
        data["validation"] = [
            {
                "command": list(evidence.command),
                "status": evidence.status,
                "summary": evidence.summary,
            }
            for evidence in outcome.validation
        ]
    if outcome.completed_at is not None:
        data["completed_at"] = outcome.completed_at
    if outcome.agent is not None:
        data["agent"] = _agent_provenance_to_dict(outcome.agent)
    return data


def _agent_provenance_to_dict(agent: AgentProvenance) -> dict:
    data = {"model": agent.model}
    if agent.reasoning_effort is not None:
        data["reasoning_effort"] = agent.reasoning_effort
    if agent.provider is not None:
        data["provider"] = agent.provider
    if agent.client is not None:
        data["client"] = agent.client
    if agent.skills:
        data["skills"] = list(agent.skills)
    if agent.instructions_fingerprint is not None:
        data["instructions_fingerprint"] = agent.instructions_fingerprint
    if agent.source is not None:
        data["source"] = agent.source
    return data


def _file_spec_to_dict(fs: FileSpec) -> dict:
    d: dict = {"path": fs.path}
    if fs.status != "present":
        d["status"] = fs.status
    d["artifacts"] = [_artifact_to_dict(a) for a in fs.artifacts]
    if fs.imports:
        d["imports"] = list(fs.imports)
    return d


def _artifact_to_dict(spec: ArtifactSpec) -> dict:
    d: dict = {"kind": spec.kind.value, "name": spec.name}
    if spec.assumption_ids:
        d["assumption_ids"] = list(spec.assumption_ids)
    if spec.verification_require:
        d["verification"] = {"require": list(spec.verification_require)}
    if spec.description:
        d["description"] = spec.description
    if spec.of:
        d["of"] = spec.of
    if spec.contract is not None:
        from .semantic_contract import _validate_binding

        c = _validate_binding(spec)
        from dataclasses import asdict

        d["contract"] = {
            **({"counterexample_inputs": True} if c.counterexample_inputs else {}),
            **(
                {"strategy": c.strategy, "generation": asdict(c.generation)}
                if c.generation
                else {}
            ),
            **(
                {
                    "domains": {
                        v.parameter: {"min": v.minimum, "max": v.maximum}
                        for v in c.domains
                    }
                }
                if c.domains
                else {}
            ),
            "requires": list(c.requires),
            "ensures": [{"id": v.id, "expression": v.expression} for v in c.ensures],
        }
        if c.state:
            d["contract"].update(
                mode=c.mode,
                state=dict(
                    parameter=c.state.parameter,
                    shape=c.state.shape,
                    fields=[
                        dict(
                            name=f.name,
                            type=f.type,
                            **(
                                {"min": f.minimum, "max": f.maximum}
                                if f.type in ("int", "number")
                                else {}
                            ),
                        )
                        for f in c.state.fields
                    ],
                ),
                preserves=[asdict(p) for p in c.preserves],
            )
    if spec.args or spec.contract is not None:
        d["args"] = [
            {
                "name": a.name,
                **({"type": a.type} if a.type else {}),
                **({"default": a.default} if a.default else {}),
            }
            for a in spec.args
        ]
    if spec.returns:
        d["returns"] = spec.returns
    if spec.replaces is not None:
        d["replaces"] = spec.replaces
    if spec.signature is not None:
        d["signature"] = spec.signature
    if spec.raises:
        d["raises"] = list(spec.raises)
    if spec.is_async:
        d["async"] = True
    if spec.bases:
        d["bases"] = list(spec.bases)
    if spec.type_parameters:
        d["type_parameters"] = list(spec.type_parameters)
    if spec.type_annotation:
        d["type"] = spec.type_annotation
    if spec.default_hook:
        d["default_hook"] = True
    if spec.test_details is not None:
        td = spec.test_details
        # Serialize test function fields at artifact level
        if td.source_scenario:
            d["source_scenario"] = td.source_scenario
        if td.tags:
            d["tags"] = list(td.tags)
        setup: dict = {}
        if td.setup.auth_required:
            setup["auth_required"] = td.setup.auth_required
        if td.setup.test_data:
            setup["test_data"] = td.setup.test_data
        if td.setup.setup_actions:
            setup["setup_actions"] = list(td.setup.setup_actions)
        if setup:
            d["setup"] = setup
        if td.actions:
            d["actions"] = list(td.actions)
        if td.expected:
            d["expected"] = td.expected
        if td.dependencies:
            d["dependencies"] = td.dependencies
    return d
