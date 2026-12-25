"""What one agent session changed, and whether its step allowed that.

Implements the step table and the comparison after every session in "Roles and
sessions" of ``docs/plans/orchestrated-maid-runs.md``. Nothing here repairs or
deletes a change.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any

from maid_runner.core.runner_recognition import (
    is_collected_test_path,
    recognize_runner_command,
)
from maid_runner.orchestration.contract_comparison import (
    _KNOWN_LAUNCHERS,
    _KNOWN_OPTIONS,
    _PLAIN_PATH,
    _TEST_DIRECTORIES,
    _declared_paths,
    _list,
    _words,
)
from maid_runner.orchestration.git_commands import GitError, git_paths, run_git
from maid_runner.orchestration.workspace import (
    RunWorkspace,
    fingerprint,
    uncommitted_files,
)

_DRAFTS = "manifests/drafts"
_DRAFT_SUFFIXES = (".manifest.yaml", ".epic.yaml")
_LOCKS = ".maid/plan-locks"
# Runner files that hold nothing but test settings. Others, such as pyproject.toml,
# also serve production code.
_TEST_RUNNER_FILE = re.compile(
    r"\.?pytest\.ini|\.coveragerc|\.mocharc\..+|setuptests\..+"
    r"|(vitest|jest|playwright|cypress)\.(config|setup|workspace)\..+",
    re.IGNORECASE,
)
# Read by later agent sessions in the same worktree, and often ignored by git.
_AGENT_FOLDERS = frozenset({".agent", ".agents", ".claude", ".codex", ".gemini"})
_AGENT_PARTS = frozenset(
    {"agent-memory", "agent-memory-local", "agents", "bin", "commands", "extensions"}
    | {"hooks", "output-styles", "plugins", "policies", "prompts", "rules", "scripts"}
    | {"skills", "workflows"}
)
_LEFTOVERS = (".lock", ".log", ".pyc", ".tmp")
_AGENT_FILE = re.compile(
    r"(claude|agents|gemini)(\.[^.]+)?\.md|\.mcp\.json", re.IGNORECASE
)
# Tools that never run a test, and what can stand before them.
_LAUNCHERS = (
    *(("uv", "run"), ("poetry", "run"), ("pdm", "run"), ("python", "-m")),
    *(("python3", "-m"), ("npx",), ("pnpm", "exec")),
)
_CHECKERS = frozenset(
    {"black", "eslint", "flake8", "isort", "mypy"}
    | {"prettier", "pyright", "ruff", "tsc"}
)
_VALIDATE_OPTIONS = frozenset({"--mode", "--quiet", "-q"})
_SHELL = re.compile(r"[;&|<>$`()\n]")
# Settings that change what git shows, runs or commits. Others are shared with
# worktrees where normal work goes on.
_GUARDED_SETTINGS = (
    "alias.",
    "author.",
    "commit.",
    "committer.",
    "core.",
    "diff.",
    "extensions.",
    "filter.",
    "gpg.",
    "hook.",
    "include.",
    "includeif.",
    "status.",
    "submodule.",
    "user.",
)


class WriteStep(str, Enum):
    """The step that a session works on, which decides what it may change."""

    PLANNING = "planning"
    TESTS = "tests"
    IMPLEMENTATION = "implementation"
    CONTRACT_CHANGE = "contract_change"
    TEST_GAP = "test_gap"
    REVIEW = "review"


class Guarded(str, Enum):
    """What no session may ever change. A change blocks the run at once."""

    REPOSITORY = "repository"
    HEAD = "head"
    INDEX = "index"
    PLAN_LOCKS = "plan_locks"
    APPROVAL = "approval"
    HOOKS = "hooks"
    GIT_SETTINGS = "git_settings"
    IGNORE_RULES = "ignore_rules"


@dataclass(frozen=True)
class Allowance:
    """The files one session may change, as git spells them."""

    paths: frozenset[str] = frozenset()
    new_drafts: bool = False


@dataclass(frozen=True)
class WorktreeState:
    """Fingerprints of a run's worktree at one moment.

    ``files`` holds only files that differ from HEAD, and ignored files that could
    hide others or change the tests.
    """

    files: dict[str, str]
    guarded: dict[Guarded, str]
    tracked_drafts: frozenset[str]


@dataclass(frozen=True)
class SessionChanges:
    """What differs between two states.

    ``forbidden`` goes back to the session for correction. ``guarded`` blocks.
    """

    changed: tuple[str, ...]
    forbidden: tuple[str, ...]
    guarded: tuple[Guarded, ...]


def allowed_changes(
    step: WriteStep,
    manifest_path: str | None = None,
    contract: Mapping[str, Any] | None = None,
    run_drafts: Iterable[str] = (),
) -> Allowance:
    """Return what a session of this step may change.

    ``manifest_path`` is the draft or promoted manifest of the current child and
    ``contract`` its content. ``run_drafts`` are the drafts of this run that are
    not promoted yet.
    """
    if step is WriteStep.REVIEW:
        return Allowance()
    drafts = frozenset(run_drafts)
    if step is WriteStep.PLANNING:
        return Allowance(drafts, new_drafts=True)
    if manifest_path is None:
        raise ValueError(f"{step.value} needs the manifest of the child")
    if step is WriteStep.CONTRACT_CHANGE:
        return Allowance(drafts | {manifest_path})
    if contract is None:
        raise ValueError(f"{step.value} needs the contract of the child")
    declared = {
        path
        for path in _declared_paths(dict(contract), "create", "edit", "scope", "delete")
        # A path with a slash at the end would allow a whole repository.
        if path != manifest_path
        and not path.startswith((f"{_DRAFTS}/", ".maid/"))
        and not path.endswith("/")
    }
    tests = {
        path
        for path in declared
        if is_test_support_path(path) and not _is_production_code(path, contract)
    }
    if step is WriteStep.IMPLEMENTATION:
        return Allowance(frozenset(declared - tests))
    return Allowance(frozenset(tests | {manifest_path}))


def is_test_support_path(path: str) -> bool:
    """Whether a file is a test or something that only tests use."""
    return (
        is_collected_test_path(path)
        or is_collected_test_path(path.lower())
        or _is_for_tests_only(path)
    )


def _is_for_tests_only(path: str) -> bool:
    pure = PurePosixPath(path)
    name = pure.name.lower()
    folders = {part.lower() for part in pure.parts[:-1]}
    return (
        name == "conftest.py"
        or name.endswith(".snap")
        or _TEST_RUNNER_FILE.fullmatch(name) is not None
        or bool(folders & {*_TEST_DIRECTORIES, "__mocks__", "__snapshots__"})
    )


def _is_production_code(path: str, contract: Mapping[str, Any]) -> bool:
    """Whether the contract shows that only the name of a file is that of a test.

    It declares public code there and no test, and every one of its commands surely
    does not run the file. An example is ``core/test_runner.py``. In doubt the name
    decides, because an implementer must not change the tests of its own work.
    """
    if _is_for_tests_only(path):
        return False
    files = contract.get("files")
    artifacts = [
        artifact
        for section in ("create", "edit")
        for entry in _list(files.get(section) if isinstance(files, dict) else None)
        if isinstance(entry, dict) and entry.get("path") == path
        for artifact in _list(entry.get("artifacts"))
    ]
    if not artifacts or any(_is_test_artifact(artifact) for artifact in artifacts):
        return False
    acceptance = contract.get("acceptance")
    groups = [contract.get("validate")]
    if acceptance is not None:
        groups.append(acceptance.get("tests") if isinstance(acceptance, dict) else "")
    return all(
        isinstance(group, list) and group and all(_spares(item, path) for item in group)
        for group in groups
    )


def _is_test_artifact(artifact: Any) -> bool:
    if not isinstance(artifact, dict):
        return True
    name = artifact.get("name")
    return (
        not isinstance(name, str)
        or str(artifact.get("kind")).lower() == "test_function"
        or re.match(r"test(_|[A-Z0-9]|$)", name) is not None
        or not name.isidentifier()
    )


def _spares(command: Any, path: str) -> bool:
    """Whether a validation command surely does not run this file as a test.

    Only plain forms that are understood completely count. Their list is short on
    purpose, because runners have many ways to find more tests.
    """
    words = _words(command)
    if any(_SHELL.search(word) for word in words):
        return False
    runner = recognize_runner_command(words)
    if runner is None:
        while launcher := next(
            (item for item in _LAUNCHERS if words[: len(item)] == item), None
        ):
            words = words[len(launcher) :]
        if words[:2] in (("maid", "validate"), ("maid_runner", "validate")):
            options = {word for word in words if word.startswith("-")}
            return options <= _VALIDATE_OPTIONS
        return words[:1] != () and words[0] in _CHECKERS
    if runner.launcher not in _KNOWN_LAUNCHERS.get(runner.runner, ()):
        return False
    arguments = " ".join(runner.arguments)
    if runner.runner == "pytest":
        arguments = re.sub(r"(^| )-n (\d+|auto)(?= |$)", "", arguments)
    elif runner.runner == "vitest":
        if not arguments.startswith("run "):
            return False  # It would wait for file changes.
        arguments = arguments.removeprefix("run ")
    targets = [
        word for word in arguments.split() if word not in _KNOWN_OPTIONS[runner.runner]
    ]
    return bool(targets) and all(
        _names_other_tests(word, path, runner.runner) for word in targets
    )


def _names_other_tests(word: str, path: str, runner: str) -> bool:
    """Whether a target of a test runner is a test, and cannot mean this file."""
    target = word.partition("::")[0] if runner == "pytest" else word
    parts = target.lower().split("/")
    if not _PLAIN_PATH.fullmatch(target) or ".." in parts:
        return False
    # vitest and jest look for a part of a path, in which a dot is any character.
    if re.search(re.escape(target).replace(r"\.", "."), path, re.IGNORECASE):
        return False
    # They also look in the folders above the project, so a folder is not enough.
    return is_collected_test_path(target) or (
        runner == "pytest" and not _TEST_DIRECTORIES.isdisjoint(parts)
    )


def capture_state(workspace: RunWorkspace, approval: bytes | None) -> WorktreeState:
    """Return the state now. ``approval`` is the content of the approval record.

    Raises GitError or OSError if the state cannot be read, for example because a
    session damaged the repository. The run must then block.
    """
    top = workspace.path
    index = run_git(top, "ls-files", "--stage", "-v", "-z")
    guarded = {
        Guarded.REPOSITORY: run_git(
            top,
            *("rev-parse", "--absolute-git-dir", "--show-toplevel"),
            *("--path-format=absolute", "--git-common-dir"),
        ),
        Guarded.HEAD: run_git(top, "rev-parse", "HEAD")
        + run_git(top, "rev-parse", "--symbolic-full-name", "HEAD"),
        Guarded.INDEX: index,
        Guarded.PLAN_LOCKS: fingerprint(top / _LOCKS).encode(),
        Guarded.APPROVAL: b"none" if approval is None else b"=" + approval,
        Guarded.HOOKS: fingerprint(_git_path(top, "hooks"), follow_links=True).encode(),
        Guarded.GIT_SETTINGS: _settings(top, workspace.branch),
        Guarded.IGNORE_RULES: _ignore_rules(top),
    }
    return WorktreeState(
        files={
            path: value
            for path, value in _files(top).items()
            if not path.startswith(f"{_LOCKS}/")
        },
        guarded={key: _digest(value) for key, value in guarded.items()},
        tracked_drafts=frozenset(
            git_paths(run_git(top, "ls-files", "-z", "--", _DRAFTS))
        ),
    )


def session_changes(
    before: WorktreeState, after: WorktreeState, allowance: Allowance
) -> SessionChanges:
    """Return the changes since ``before`` and those that nobody allowed.

    A change that was reverted is no longer a change.
    """
    changed = sorted(
        path
        for path in before.files.keys() | after.files.keys()
        if before.files.get(path) != after.files.get(path)
    )
    return SessionChanges(
        changed=tuple(changed),
        forbidden=tuple(
            path
            for path in changed
            if path not in allowance.paths
            and not (allowance.new_drafts and _is_new_draft(path, before))
        ),
        guarded=tuple(
            item for item in Guarded if before.guarded[item] != after.guarded[item]
        ),
    )


def _is_new_draft(path: str, before: WorktreeState) -> bool:
    folder, _, name = path.rpartition("/")
    return (
        folder == _DRAFTS
        and name.endswith(_DRAFT_SUFFIXES)
        and path not in before.tracked_drafts
        and path not in before.files
    )


def _files(top: Path) -> dict[str, str]:
    return {**uncommitted_files(top), **_hidden(top), **_submodules(top)}


def _submodules(top: Path) -> dict[str, str]:
    """Return the state of every submodule, because git can be told not to show it.

    Git never looks into the folder of a submodule that is not checked out.
    """
    states = {}
    for entry in run_git(top, "ls-files", "--stage", "-z").split(b"\0"):
        folder = top / (path := os.fsdecode(entry.partition(b"\t")[2]))
        if not entry.startswith(b"160000 ") or folder.is_symlink():
            continue
        if not folder.is_dir():
            continue  # Git shows that it is missing.
        if run_git(folder, "rev-parse", "--show-prefix").strip():
            states[path] = f"not checked out {fingerprint(folder)}"
        else:
            head = os.fsdecode(run_git(folder, "rev-parse", "HEAD"))
            content = repr((head, sorted(_files(folder).items())))
            states[path] = f"submodule {_digest(content.encode())}"
    return states


def _hidden(top: Path) -> dict[str, str]:
    """Return ignored files that git does not show but that a run must notice.

    A session can write a .gitignore that also ignores itself. Folders of tools, such
    as .pytest_cache, do the same.
    """
    output = run_git(
        top,
        *("ls-files", "--others", "--ignored", "--exclude-standard"),
        *("--directory", "-z"),
    )
    paths = []
    for path in git_paths(output):
        # A folder that is ignored as a whole ends with a slash.
        if not path.endswith("/"):
            if (
                _hides_or_configures(path)
                or is_collected_test_path(path)
                or _instructs_agents(path)
            ):
                paths.append(path)
        elif not _AGENT_FOLDERS.isdisjoint(path.lower().split("/")):
            inside = run_git(
                top,
                *("ls-files", "--others", "--ignored", "--exclude-standard", "-z"),
                *("--", path),
            )
            paths += [name for name in git_paths(inside) if _instructs_agents(name)]
    return {path: fingerprint(top / path) for path in paths}


def _instructs_agents(path: str) -> bool:
    """Whether an agent CLI reads this file by itself, or runs it for a hook.

    Hooks also keep their own state in the folders of the CLIs, which is not read. A
    link or a repository can stand in the place of a folder.
    """
    parts = path.rstrip("/").lower().split("/")
    if "__pycache__" in parts or parts[-1].endswith(_LEFTOVERS):
        return False
    for index, part in enumerate(parts):
        if part in _AGENT_FOLDERS:
            inside = parts[index + 1 :]
            if len(inside) > 1:
                return inside[0] in _AGENT_PARTS
            # A folder ends with a slash. It is a repository of its own.
            return not (inside and path.endswith("/")) or inside[0] in _AGENT_PARTS
    return _AGENT_FILE.fullmatch(parts[-1]) is not None


def _hides_or_configures(path: str) -> bool:
    *folders, name = path.split("/")
    return name == "conftest.py" or (
        name in (".gitignore", ".gitattributes")
        and not any(folder.startswith(".") for folder in folders)
    )


def _settings(top: Path, branch: str) -> bytes:
    own = f"branch.{branch}."
    kept = []
    for entry in run_git(top, "config", "--list", "-z").split(b"\0"):
        # Git lowers the section and the name, but not the part between them.
        name = os.fsdecode(entry.partition(b"\n")[0])
        if name.startswith((*_GUARDED_SETTINGS, own)):
            kept.append(entry)
    return b"\0".join(kept)


def _ignore_rules(top: Path) -> bytes:
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "git"
    files = [
        _git_path(top, "info/exclude"),
        _git_path(top, "info/attributes"),
        home / "ignore",
        home / "attributes",
    ]
    for name in ("core.excludesFile", "core.attributesFile"):
        try:
            value = run_git(top, "config", "--type=path", "--get", name)
        except GitError:
            continue  # Not set.
        files.append(top / os.fsdecode(value.rstrip(b"\n")))
    return "\n".join(fingerprint(path, follow_links=True) for path in files).encode()


def _git_path(top: Path, name: str) -> Path:
    output = run_git(top, "rev-parse", "--git-path", name)
    return top / os.fsdecode(output.removesuffix(b"\n"))


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
