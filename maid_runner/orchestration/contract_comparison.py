"""Compare a child's contract with the copy that the person approved.

Implements "Tests are written after approval" of
``docs/plans/orchestrated-maid-runs.md``. Whatever is not listed there as a
permitted change needs a new approval, including anything unknown.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

from maid_runner.core.manifest import ManifestLoadError, load_manifest_raw
from maid_runner.core.runner_recognition import (
    is_collected_test_path,
    recognize_runner_command,
)

# The statuses that `maid manifest promote` removes.
_INACTIVE_STATUSES = frozenset(
    {"archive", "archived", "draft", "epic", "legacy", "planning"}
)

_PYTHON_PREFIXES = ((), ("uv", "run"), ("poetry", "run"), ("pdm", "run"))
_NODE_PREFIXES = (("npx",), ("pnpm", "exec"), ("yarn",))
_KNOWN_LAUNCHERS: dict[str, frozenset[tuple[str, ...]]] = {
    "pytest": frozenset(
        prefix + form
        for prefix in _PYTHON_PREFIXES
        for form in (
            ("pytest",),
            ("python", "-m", "pytest"),
            ("python3", "-m", "pytest"),
        )
    ),
    "vitest": frozenset(prefix + ("vitest",) for prefix in _NODE_PREFIXES),
    "jest": frozenset(prefix + ("jest",) for prefix in _NODE_PREFIXES),
}
# Options that only change what is printed.
_KNOWN_OPTIONS: dict[str, frozenset[str]] = {
    "pytest": frozenset(
        {
            "-v",
            "-vv",
            "--verbose",
            "-q",
            "-qq",
            "--quiet",
            "-ra",
            "--tb=short",
            "--tb=long",
            "--tb=line",
            "--tb=no",
        }
    ),
    "vitest": frozenset({"--reporter=verbose", "--reporter=dot"}),
    "jest": frozenset({"--verbose"}),
}

# Other characters can hide a path from the reader or mean something to a runner:
# pytest reads options from "@file", and jest and vitest match patterns.
_PLAIN_PATH = re.compile(r"\w[\w./@+-]*")
_TOOL_DIRECTORIES = frozenset({"node_modules", "site-packages", "venv"})
_TEST_DIRECTORIES = frozenset({"test", "tests", "__tests__", "spec", "specs", "e2e"})
_RUNNER_CONFIGURATION = re.compile(
    r"\.?pytest\.ini|pyproject\.toml|tox\.ini|setup\.cfg|\.coveragerc|noxfile\.py"
    r"|package\.json|\.mocharc\..+|deno\.jsonc?|bunfig\.toml|foundry\.toml"
    r"|cargo\.toml"
    r"|(vite|vitest|jest|playwright|cypress|babel)\.(config|setup|workspace)\..+",
    re.IGNORECASE,
)
# Files whose content MAID can describe with artifacts.
_CODE_SUFFIXES = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".mts",
        ".cts",
        ".svelte",
        ".cs",
        ".rs",
        ".sol",
    }
)
_ABSENT = object()


class ContractError(ValueError):
    """A contract is missing or cannot be compared."""


@dataclass(frozen=True)
class ChildContext:
    """What the comparison must know about the run and the current child.

    ``promoted_created`` is the ``created`` value that the driver read directly
    after it promoted the child. It is None before promotion, and also when the
    approved copy itself was taken after promotion. ``base_paths`` are the files of the
    last commit, and ``own_paths`` those that this child has added to them.
    """

    draft_path: str
    promoted_path: str
    promoted_created: str | None
    base_paths: frozenset[str]
    other_child_paths: frozenset[str]
    driver_outcome: Mapping[str, Any] | None = None
    own_paths: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ContractChange:
    """One difference from the approved contract. ``None`` means absent."""

    location: str
    before: Any
    after: Any
    permitted: bool


def read_contract(path: Path) -> dict[str, Any]:
    """Return a manifest as plain JSON values, ready to store or compare."""
    try:
        return _plain(load_manifest_raw(path))
    except (ManifestLoadError, OSError, ValueError, RecursionError) as error:
        raise ContractError(f"cannot read {path}: {error}") from error


def compare_contracts(
    approved: Mapping[str, Any] | None,
    current: Mapping[str, Any],
    context: ChildContext,
) -> tuple[ContractChange, ...]:
    """Return every difference, and whether the approval already permits it.

    The changes that promotion itself makes are not differences.
    """
    if approved is None:
        raise ContractError("there is no approved copy to compare with")
    before, after = _plain(approved), _plain(current)
    launchers = _approved_launchers(before)
    if context.promoted_created is not None:
        _promote(before, context)
    changes: list[ContractChange] = []
    for key in _changed_keys(before, after):
        old, new = before.get(key), after.get(key)
        if key == "files" and isinstance(old, dict) and isinstance(new, dict):
            changes.extend(_compare_files(old, new, context))
        elif key == "temptations":
            changes.append(_change(key, old, new, _additions(old, new) is not None))
        elif key == "validate":
            added = _additions(old, new)
            tests = _declared_tests(after)
            permitted = added is not None and all(
                _is_known_test_command(command, launchers, tests) for command in added
            )
            changes.append(_change(key, old, new, permitted))
        elif key == "outcome":
            written = context.driver_outcome
            permitted = written is not None and _same(_plain(written), new)
            changes.append(_change(key, old, new, permitted))
        else:
            changes.append(_change(key, old, new, False))
    return tuple(changes)


def unapproved_test_edits(
    approved: Mapping[str, Any] | None,
    changed_paths: Iterable[str],
    context: ChildContext,
) -> tuple[str, ...]:
    """Return changed test, helper and runner files that need approval first.

    ``changed_paths`` are spelled as git reports them with ``-z``, unquoted.
    """
    if approved is None:
        raise ContractError("there is no approved copy to compare with")
    contract = _plain(approved)
    edited = _declared_paths(contract, "edit", "delete") | {
        pin.get("path")
        for pin in _list(contract.get("replaces_test_pins"))
        if isinstance(pin, dict) and isinstance(pin.get("path"), str)
    }
    scoped = _declared_paths(contract, "scope")
    declared = edited | scoped | _declared_paths(contract, "create")
    existing = _existing(context)
    found = []
    for path in sorted(set(changed_paths)):
        parts = PurePosixPath(path.replace("\\", "/")).parts
        name = parts[-1] if parts else ""
        if path.startswith('"'):
            allowed = False  # Quoted by git, so its real spelling is unknown.
        elif _RUNNER_CONFIGURATION.fullmatch(name):
            allowed = path in declared
        elif (
            is_collected_test_path(path)
            or name == "conftest.py"
            or _TEST_DIRECTORIES.intersection(part.lower() for part in parts[:-1])
        ):
            is_code = PurePosixPath(name).suffix.lower() in _CODE_SUFFIXES
            if path.casefold() in existing and is_code:
                allowed = path in edited
            elif path.casefold() in existing:
                allowed = path in edited | scoped
            else:
                allowed = path in declared or _is_own_new_test(path, context)
        else:
            allowed = True
        if not allowed:
            found.append(path)
    return tuple(found)


def new_test_files(
    contract: Mapping[str, Any], context: ChildContext
) -> frozenset[str]:
    """Return the new tests that the validation commands name and no other child declares.

    The person who approved these commands has seen the files, although nothing
    declares them before they are written.
    """
    found = set()
    for command in _list(_plain(contract).get("validate")):
        words = _words(command)
        recognised = recognize_runner_command(words) if words else None
        for word in recognised.arguments if recognised else ():
            path = word.partition("::")[0]
            if _is_own_new_test(path, context):
                found.add(path)
    return frozenset(found)


def _compare_files(
    before: dict[str, Any], after: dict[str, Any], context: ChildContext
) -> Iterable[ContractChange]:
    for key in _changed_keys(before, after):
        old, new = before.get(key), after.get(key)
        location = f"files.{key}"
        if key == "read":
            yield _change(location, old, new, _additions(old, new) is not None)
        elif key in ("create", "edit"):
            yield from _compare_entries(location, old, new, context)
        else:
            yield _change(location, old, new, False)


def _compare_entries(
    location: str, old: Any, new: Any, context: ChildContext
) -> Iterable[ContractChange]:
    before, after = _by_path(old), _by_path(new)
    paths = _changed_keys(before or {}, after or {})
    if (
        before is None
        or after is None
        or not paths
        or [path for path in before if path in after]
        != [path for path in after if path in before]
    ):
        # Malformed, reordered, or changed between absent and empty.
        yield _change(location, old, new, False)
        return
    for path in paths:
        entry, changed = before.get(path), after.get(path)
        if entry is not None and changed is not None:
            permitted = _only_adds_tests(path, entry, changed)
        else:
            permitted = (
                location == "files.create"
                and changed is not None
                and _is_own_new_test(path, context)
                and set(changed) == {"path", "artifacts"}
                and _are_tests(changed["artifacts"])
            )
        yield _change(f"{location}[{path}]", entry, changed, permitted)


def _only_adds_tests(path: str, before: dict[str, Any], after: dict[str, Any]) -> bool:
    rest = [
        {key: value for key, value in entry.items() if key != "artifacts"}
        for entry in (before, after)
    ]
    return (
        is_collected_test_path(path)
        and _same(*rest)
        and _are_tests(_additions(before.get("artifacts"), after.get("artifacts")))
    )


def _are_tests(artifacts: Any) -> bool:
    return (
        isinstance(artifacts, list)
        and bool(artifacts)
        and all(
            isinstance(artifact, dict)
            and artifact.get("kind") == "test_function"
            and "replaces" not in artifact
            for artifact in artifacts
        )
    )


def _is_own_new_test(path: str, context: ChildContext) -> bool:
    """Whether this is a new test file that only the current child uses."""
    parts = PurePosixPath(path).parts
    return (
        is_collected_test_path(path)
        and path == PurePosixPath(path).as_posix()
        and _PLAIN_PATH.fullmatch(path) is not None
        and not any(
            part.startswith(".") or part.lower() in _TOOL_DIRECTORIES for part in parts
        )
        and path.casefold() not in _existing(context)
    )


def _existing(context: ChildContext) -> set[str]:
    """Files that are not the child's own, also after it was committed."""
    earlier = context.base_paths - context.own_paths
    return _folded(earlier | context.other_child_paths)


def _is_known_test_command(
    command: Any, approved_launchers: set[tuple[str, ...]], tests: set[str]
) -> bool:
    words = _words(command)
    recognised = recognize_runner_command(words) if words else None
    if recognised is None:
        return False
    runner, arguments = recognised.runner, recognised.arguments
    known = _KNOWN_LAUNCHERS.get(runner, frozenset())
    if recognised.launcher not in known and recognised.launcher not in (
        approved_launchers
    ):
        return False
    if runner == "vitest":
        # Without "run", vitest waits for file changes.
        if arguments[:1] != ("run",):
            return False
        arguments = arguments[1:]
    options = _KNOWN_OPTIONS.get(runner, frozenset())
    targets = [word for word in arguments if word not in options]
    return bool(targets) and all(
        target in tests and _PLAIN_PATH.fullmatch(target) for target in targets
    )


def _approved_launchers(contract: dict[str, Any]) -> set[tuple[str, ...]]:
    """Launchers the person has seen, except those that set a variable."""
    launchers = set()
    for command in _list(contract.get("validate")):
        words = _words(command)
        recognised = recognize_runner_command(words) if words else None
        if recognised and not any("=" in word for word in recognised.launcher):
            launchers.add(recognised.launcher)
    return launchers


def _words(command: Any) -> tuple[str, ...]:
    if isinstance(command, str):
        try:
            return tuple(shlex.split(command))
        except ValueError:
            return ()
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        return tuple(command)
    return ()


def _declared_tests(contract: dict[str, Any]) -> set[str]:
    files = contract.get("files")
    entries = [
        entry
        for section in ("create", "edit")
        for entry in _list(files.get(section) if isinstance(files, dict) else None)
        if isinstance(entry, dict)
    ]
    return {
        entry["path"]
        for entry in entries
        if isinstance(entry.get("path"), str)
        and is_collected_test_path(entry["path"])
        and any(_are_tests([artifact]) for artifact in _list(entry.get("artifacts")))
    }


def _declared_paths(contract: dict[str, Any], *sections: str) -> set[str]:
    files = contract.get("files")
    if not isinstance(files, dict):
        return set()
    return {
        entry["path"]
        for section in sections
        for entry in _list(files.get(section))
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    }


def _promote(before: dict[str, Any], context: ChildContext) -> None:
    """Apply to the approved copy what `maid manifest promote` does."""
    old, new = context.draft_path, context.promoted_path
    commands = before.get("validate")
    if isinstance(commands, list):
        before["validate"] = [_promoted_command(item, old, new) for item in commands]
    metadata = before.get("metadata")
    if isinstance(metadata, dict):
        status = str(metadata.get("status", "")).strip().lower()
        if status in _INACTIVE_STATUSES:
            del metadata["status"]
            if not metadata:
                del before["metadata"]
    before["created"] = context.promoted_created


def _promoted_command(command: Any, old: str, new: str) -> Any:
    if isinstance(command, str):
        return command.replace(old, new)
    if isinstance(command, list):
        return [new if word == old else word for word in command]
    return command


def _by_path(entries: Any) -> dict[str, dict[str, Any]] | None:
    if entries is None:
        return {}
    if not isinstance(entries, list):
        return None
    found: dict[str, dict[str, Any]] = {}
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or path in found:
            return None
        found[path] = entry
    return found


def _additions(before: Any, after: Any) -> list[Any] | None:
    """Return the new items, or None if an old one was changed, moved or removed."""
    if before is None:
        before = []
    if not isinstance(before, list) or not isinstance(after, list):
        return None
    remaining = list(before)
    added = []
    for item in after:
        if remaining and _same(remaining[0], item):
            remaining.pop(0)
        else:
            added.append(item)
    return None if remaining else added


def _changed_keys(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return sorted(
        key
        for key in before.keys() | after.keys()
        if not _same(before.get(key, _ABSENT), after.get(key, _ABSENT))
    )


def _same(first: Any, second: Any) -> bool:
    if first is _ABSENT or second is _ABSENT:
        return first is second
    return _text(first) == _text(second)


def _text(value: Any) -> str:
    # Plain equality would treat true, 1 and 1.0 as the same value.
    return json.dumps(value, sort_keys=True)


def _change(location: str, before: Any, after: Any, permitted: bool) -> ContractChange:
    return ContractChange(location, before, after, permitted)


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _folded(paths: Iterable[str]) -> set[str]:
    return {path.casefold() for path in paths}


def _plain(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError("a contract must be a mapping")
    try:
        _refuse_other_keys(value)
        return json.loads(json.dumps(dict(value), allow_nan=False, default=_date))
    except ContractError:
        raise
    except (TypeError, ValueError, RecursionError) as error:
        raise ContractError(f"a contract holds an unsupported value: {error}") from None


def _date(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def _refuse_other_keys(value: Any) -> None:
    """Refuse keys that JSON would turn into text."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ContractError(f"a contract has the key {key!r}, which is no text")
            _refuse_other_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _refuse_other_keys(item)
