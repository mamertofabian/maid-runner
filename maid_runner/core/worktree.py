"""Git worktree scope checks for MAID validation."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
import subprocess
from pathlib import Path
from typing import Optional, Union

from maid_runner.core._file_discovery import is_test_file
from maid_runner.core.chain import ManifestChain
from maid_runner.core.result import ErrorCode, Location, Severity, ValidationError
from maid_runner.core.types import Manifest

# Scope the passive discovery policy to one assessment or report read.
# Ordinary verification still uses the caller's configured Git behavior.
_passive: ContextVar[set[str] | None] = ContextVar("passive_discovery", default=None)


def _git_run(argv, **kwargs):
    if _passive.get() is not None:
        _, command, *args = argv
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        env.update(
            GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"
        )
        kwargs["env"] = env
        if command == "log":
            # History metrics are keyed relative to the selected project.
            args.insert(0, "--relative")
        if command in {"diff", "status"}:
            args.insert(0, "--ignore-submodules=dirty")
        if command in {"diff", "log", "show"}:
            args[:0] = ["--no-ext-diff", "--no-textconv"]
        argv = [
            "git",
            "--no-replace-objects",
            "--literal-pathspecs",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "submodule.recurse=false",
            "-c",
            "log.showSignature=false",
            command,
            *args,
        ]
    return subprocess.run(argv, **kwargs)


def _check_passive_index(root):
    # Even a name-only diff can invoke nested Git or run a clean filter.
    # Inspect the index and attribute names without refreshing the index.
    def read(*args, data=None):
        return _git_run(
            ["git", *args], cwd=root, input=data, capture_output=True, timeout=10
        )

    index = read("ls-files", "--stage", "-z")
    if index.returncode:
        raise RuntimeError("Cannot read Git index for passive comparison")
    paths = []
    for record in index.stdout.split(b"\0"):
        if record.startswith(b"160000 "):
            raise RuntimeError("Passive Git comparison unavailable for submodules")
        if record:
            paths.append(record.split(b"\t", 1)[1])
    configured = read(
        "config",
        "--null",
        "--name-only",
        "--get-regexp",
        r"^filter\..*\.(clean|process)$",
    )
    if configured.returncode == 1 or not paths:
        return
    drivers = {
        name[7:].rsplit(b".", 1)[0] for name in configured.stdout.split(b"\0") if name
    }
    attrs = read(
        "check-attr", "-z", "--stdin", "filter", data=b"\0".join(paths) + b"\0"
    )
    values = attrs.stdout.split(b"\0")
    if (
        configured.returncode
        or attrs.returncode
        or len(values) != 3 * len(paths) + 1
        or drivers.intersection(values[2::3])
    ):
        raise RuntimeError("Cannot compare active Git filters passively")


@contextmanager
def _passive_discovery(root):
    existing = _passive.get()
    if existing is not None:
        yield existing
        return
    signals: set[str] = set()
    token = _passive.set(signals)
    try:
        _check_passive_index(root)
        yield signals
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Passive Git discovery timed out") from exc
    finally:
        _passive.reset(token)


_SOURCE_EXTENSIONS = {
    ".cs",
    ".cshtml",
    ".js",
    ".jsx",
    ".py",
    ".razor",
    ".resx",
    ".svelte",
    ".ts",
    ".tsx",
}


@dataclass(frozen=True)
class ChangedScopeBaseline:
    """Resolved task baseline for changed-scope validation."""

    source: str
    commitish: str


@dataclass(frozen=True)
class BaselineDeclaration:
    """One manifest's declared changed-scope baseline.

    Reports what `resolve_changed_scope_baseline` actually considered, so a
    caller can name the manifests that disagree instead of leaving the user to
    search the manifest tree.
    """

    manifest_path: str
    commitish: str


@dataclass(frozen=True)
class ChangedScopeDecision:
    """Result of changed-scope evaluation for verify."""

    errors: tuple[ValidationError, ...] = ()
    skip_reason: Optional[str] = None


class _ChangedScopeBaselineError(RuntimeError):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error = ValidationError(
            code=code,
            message=message,
            severity=Severity.ERROR,
            suggestion=suggestion,
        )


def changed_files(project_root: Union[str, Path]) -> "tuple[str, ...]":
    """Return git-reported changed file paths relative to the project root."""
    root = Path(project_root)
    merge_resolution_paths = _merge_resolution_changed_files(root)
    if merge_resolution_paths is not None:
        return merge_resolution_paths
    prefix = _git_prefix(root)
    try:
        result = _git_run(
            [
                "git",
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                "--",
                ".",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Worktree scope gate requires git metadata: git executable not found"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Worktree scope gate requires git metadata: git status timed out"
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = "Worktree scope gate requires git metadata"
        if detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message)

    return _to_project_relative_paths(_parse_porcelain_z(result.stdout), prefix)


def _merge_resolution_changed_files(root: Path) -> tuple[str, ...] | None:
    """Return edits relative to Git's automatic merge result when available."""
    if not _git_object_exists(root, "MERGE_HEAD") or not _git_object_exists(
        root, "AUTO_MERGE^{tree}"
    ):
        return None
    try:
        result = _git_run(
            [
                "git",
                "diff",
                "--name-status",
                "-z",
                "--relative",
                "AUTO_MERGE",
                "--",
                ".",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    tracked = _parse_name_status_z(result.stdout)
    try:
        untracked = _untracked_paths(root)
    except RuntimeError:
        return None
    return tuple(dict.fromkeys((*tracked, *untracked)))


def _git_object_exists(root: Path, revision: str) -> bool:
    try:
        result = _git_run(
            ["git", "rev-parse", "--verify", "--quiet", revision],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def resolve_changed_scope_baseline(
    chain: ManifestChain,
    since: Optional[str] = None,
    base_ref: Optional[str] = None,
) -> ChangedScopeBaseline:
    """Resolve the explicit or manifest-declared changed-scope baseline."""
    if since and base_ref:
        raise _ChangedScopeBaselineError(
            ErrorCode.CHANGED_SCOPE_BASELINE_INVALID,
            "--changed-scope accepts either --since or --base-ref, not both",
            suggestion="Pass one baseline source for the task window.",
        )
    if since:
        return ChangedScopeBaseline(source="since", commitish=since)
    if base_ref:
        return ChangedScopeBaseline(source="base-ref", commitish=base_ref)

    bases = {
        str(manifest.metadata.get("maid_task_base")).strip()
        for manifest in _baseline_metadata_manifests(chain)
        if isinstance(manifest.metadata, dict)
        and manifest.metadata.get("maid_task_base")
    }
    if len(bases) == 1:
        return ChangedScopeBaseline(source="metadata", commitish=next(iter(bases)))
    if len(bases) > 1:
        raise _ChangedScopeBaselineError(
            ErrorCode.CHANGED_SCOPE_BASELINE_INVALID,
            "Active manifests declare conflicting metadata.maid_task_base values",
            suggestion=(
                "Make active manifest metadata agree, or pass --since/--base-ref "
                "for this validation run."
            ),
        )

    raise _ChangedScopeBaselineError(
        ErrorCode.CHANGED_SCOPE_BASELINE_REQUIRED,
        "--changed-scope requires --since, --base-ref, or metadata.maid_task_base",
        suggestion=(
            "Pass the task baseline explicitly; MAID will not guess main, dev, "
            "or a remote branch."
        ),
    )


def describe_changed_scope_baselines(
    chain: ManifestChain,
) -> "tuple[BaselineDeclaration, ...]":
    """Report the baseline declarations changed-scope resolution considered.

    Shares `_baseline_metadata_manifests` with `resolve_changed_scope_baseline`
    so the reported cause cannot drift from the resolution that raised.
    """
    project_root = getattr(chain, "_project_root", None)
    root = Path(project_root) if project_root is not None else Path(".")
    declarations = [
        BaselineDeclaration(
            manifest_path=_project_relative_manifest_path(manifest, root),
            commitish=str(manifest.metadata["maid_task_base"]).strip(),
        )
        for manifest in _baseline_metadata_manifests(chain)
        if isinstance(manifest.metadata, dict)
        and manifest.metadata.get("maid_task_base")
    ]
    return tuple(sorted(declarations, key=lambda entry: entry.manifest_path))


def _baseline_metadata_manifests(chain: ManifestChain) -> "list[Manifest]":
    """Active manifests whose metadata baselines count for resolution.

    `maid_task_base` is a current-task declaration, so only manifests with
    uncommitted worktree changes (the task in flight) are considered;
    committed historical declarations would otherwise poison bare baseline
    resolution forever once two completed tasks disagree. When git state
    cannot be read, every active manifest is considered: degraded
    environments keep the chain-wide behavior and only get stricter.
    """
    active = chain.active_manifests()
    declaring = [
        manifest
        for manifest in active
        if isinstance(manifest.metadata, dict)
        and manifest.metadata.get("maid_task_base")
    ]
    if not declaring:
        return active
    project_root = getattr(chain, "_project_root", None)
    if project_root is None:
        return active
    try:
        changed = set(changed_files(project_root))
    except RuntimeError:
        return active
    return [
        manifest
        for manifest in declaring
        if _project_relative_manifest_path(manifest, Path(project_root)) in changed
    ]


def _project_relative_manifest_path(manifest: "Manifest", project_root: Path) -> str:
    path = Path(manifest.source_path)
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return _normalize_git_path(str(path))


def changed_files_since(
    project_root: Union[str, Path],
    baseline: ChangedScopeBaseline,
) -> "tuple[str, ...]":
    """Return files changed from the task baseline to the current worktree."""
    root = Path(project_root)
    commitish = _baseline_commitish(root, baseline)
    if (
        baseline.source == "since"
        and baseline.commitish == "HEAD"
        and _single_merge_head_exists(root)
    ):
        commitish = "MERGE_HEAD"
    tracked = _changed_tracked_paths_since(root, commitish)
    untracked = _untracked_paths(root)
    return tuple(dict.fromkeys((*tracked, *untracked)))


def _single_merge_head_exists(root: Path) -> bool:
    try:
        result = _git_run(
            ["git", "rev-parse", "--git-path", "MERGE_HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0 or not result.stdout.strip():
        return False

    merge_head_path = Path(result.stdout.strip())
    if not merge_head_path.is_absolute():
        merge_head_path = root / merge_head_path
    try:
        heads = [line for line in merge_head_path.read_text().splitlines() if line]
    except OSError:
        return False
    return len(heads) == 1 and _git_object_exists(root, "MERGE_HEAD")


def validate_changed_scope(
    project_root: Union[str, Path],
    chain: ManifestChain,
    since: Optional[str] = None,
    base_ref: Optional[str] = None,
    include_tests: bool = False,
) -> list[ValidationError]:
    """Report baseline-changed files outside active writable manifest scope."""
    try:
        baseline = resolve_changed_scope_baseline(chain, since=since, base_ref=base_ref)
        paths = changed_files_since(project_root, baseline)
    except _ChangedScopeBaselineError as exc:
        return [exc.error]
    except RuntimeError as exc:
        return [
            ValidationError(
                code=ErrorCode.FILE_READ_ERROR,
                message=str(exc),
                severity=Severity.ERROR,
            )
        ]

    return _scope_errors_for_paths(paths, chain, include_tests=include_tests)


def evaluate_changed_scope(
    project_root: Union[str, Path],
    chain: ManifestChain,
    since: Optional[str] = None,
    base_ref: Optional[str] = None,
    include_tests: bool = False,
    allow_clean_tree_skip: bool = False,
) -> ChangedScopeDecision:
    """Evaluate changed scope with verify's clean-tree skip policy."""
    try:
        baseline = resolve_changed_scope_baseline(chain, since=since, base_ref=base_ref)
        paths = changed_files_since(project_root, baseline)
    except _ChangedScopeBaselineError as exc:
        if (
            allow_clean_tree_skip
            and exc.error.code == ErrorCode.CHANGED_SCOPE_BASELINE_REQUIRED
        ):
            try:
                if not changed_files(project_root):
                    return ChangedScopeDecision(skip_reason="no baseline; clean tree")
            except RuntimeError:
                pass
        return ChangedScopeDecision(errors=(exc.error,))
    except RuntimeError as exc:
        return ChangedScopeDecision(
            errors=(
                ValidationError(
                    code=ErrorCode.FILE_READ_ERROR,
                    message=str(exc),
                    severity=Severity.ERROR,
                ),
            )
        )

    return ChangedScopeDecision(
        errors=tuple(_scope_errors_for_paths(paths, chain, include_tests=include_tests))
    )


def validate_worktree_scope(
    project_root: Union[str, Path],
    chain: ManifestChain,
    include_tests: bool = False,
) -> list[ValidationError]:
    """Report changed files that are outside active writable manifest scope."""
    try:
        paths = changed_files(project_root)
    except RuntimeError as exc:
        return [
            ValidationError(
                code=ErrorCode.FILE_READ_ERROR,
                message=str(exc),
                severity=Severity.ERROR,
            )
        ]

    return _scope_errors_for_paths(paths, chain, include_tests=include_tests)


def _scope_errors_for_paths(
    paths: tuple[str, ...],
    chain: ManifestChain,
    *,
    include_tests: bool,
) -> list[ValidationError]:
    writable_paths = _active_writable_paths(chain)
    errors: list[ValidationError] = []

    for path in paths:
        if not _is_source_path(path):
            continue
        if is_test_file(path) and not include_tests:
            continue
        if path in writable_paths:
            continue
        errors.append(
            ValidationError(
                code=ErrorCode.CHANGED_FILE_OUTSIDE_MANIFEST_SCOPE,
                message=(f"Changed file '{path}' is outside writable manifest scope"),
                severity=Severity.ERROR,
                location=Location(file=path),
                suggestion=(
                    "Declare the file in files.create, files.edit, files.scope, "
                    "or files.delete for the active manifest chain, or revert "
                    "the change."
                ),
            )
        )

    return errors


def _baseline_commitish(root: Path, baseline: ChangedScopeBaseline) -> str:
    if baseline.source != "base-ref":
        return baseline.commitish

    try:
        result = _git_run(
            ["git", "merge-base", baseline.commitish, "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git executable not found"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git merge-base timed out"
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = f"Changed-scope baseline is invalid: {baseline.commitish}"
        if detail:
            message = f"{message}: {detail}"
        raise _ChangedScopeBaselineError(
            ErrorCode.CHANGED_SCOPE_BASELINE_INVALID,
            message,
        )
    return result.stdout.strip()


def _changed_tracked_paths_since(root: Path, commitish: str) -> tuple[str, ...]:
    try:
        result = _git_run(
            [
                "git",
                "diff",
                "--name-status",
                "-z",
                "--relative",
                commitish,
                "--",
                ".",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git executable not found"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git diff timed out"
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = f"Changed-scope baseline is invalid: {commitish}"
        if detail:
            message = f"{message}: {detail}"
        raise _ChangedScopeBaselineError(
            ErrorCode.CHANGED_SCOPE_BASELINE_INVALID,
            message,
        )
    return _parse_name_status_z(result.stdout)


def _untracked_paths(root: Path) -> tuple[str, ...]:
    try:
        result = _git_run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z", "--", "."],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git executable not found"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Changed-scope gate requires git metadata: git ls-files timed out"
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = "Changed-scope gate requires git metadata"
        if detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message)
    paths = tuple(
        _normalize_git_path(path) for path in result.stdout.split("\0") if path
    )
    return tuple(dict.fromkeys(paths))


def _parse_name_status_z(output: str) -> tuple[str, ...]:
    paths: list[str] = []
    fields = [field for field in output.split("\0") if field]
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if index >= len(fields):
            break
        path = fields[index]
        index += 1
        if status.startswith(("R", "C")):
            if index >= len(fields):
                break
            new_path = fields[index]
            index += 1
            paths.append(_normalize_git_path(path))
            paths.append(_normalize_git_path(new_path))
        else:
            paths.append(_normalize_git_path(path))
    return tuple(dict.fromkeys(paths))


def _parse_porcelain_z(output: str) -> tuple[str, ...]:
    paths: list[str] = []
    fields = output.split("\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4:
            continue

        status = entry[:2]
        path = entry[3:]
        if path:
            paths.append(_normalize_git_path(path))

        if "R" in status or "C" in status:
            original_path = fields[index] if index < len(fields) else ""
            index += 1
            if "R" in status and original_path:
                paths.append(_normalize_git_path(original_path))

    return tuple(dict.fromkeys(paths))


def _git_prefix(root: Path) -> str:
    try:
        result = _git_run(
            ["git", "rev-parse", "--show-prefix"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Worktree scope gate requires git metadata: git executable not found"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Worktree scope gate requires git metadata: git rev-parse timed out"
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = "Worktree scope gate requires git metadata"
        if detail:
            message = f"{message}: {detail}"
        raise RuntimeError(message)

    lines = result.stdout.splitlines()
    return _normalize_git_path(lines[0] if lines else "")


def _to_project_relative_paths(paths: tuple[str, ...], prefix: str) -> tuple[str, ...]:
    if not prefix:
        return paths

    project_paths: list[str] = []
    for path in paths:
        if not path.startswith(prefix):
            continue
        rel_path = path[len(prefix) :]
        if rel_path:
            project_paths.append(rel_path)

    return tuple(dict.fromkeys(project_paths))


def _normalize_git_path(path: str) -> str:
    return path.replace("\\", "/")


def _is_source_path(path: str) -> bool:
    return Path(path).suffix in _SOURCE_EXTENSIONS


def _active_writable_paths(chain: ManifestChain) -> set[str]:
    paths: set[str] = set()
    for manifest in chain.active_manifests():
        paths.update(manifest.all_writable_paths)
    return paths
