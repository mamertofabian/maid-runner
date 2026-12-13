"""Validate-command test target parsing helpers."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Callable

from maid_runner.core.config import TestRunnerWrapperConfig
from maid_runner.core._file_discovery import is_test_file
from maid_runner.core._rust_support import _cargo_test_paths
from maid_runner.core._test_runner_invocation import (
    _TEST_RUNNER_VALUE_FLAGS,
    _UNITTEST_TEST_RUNNER,
    _has_non_executing_test_runner_mode,
    _has_test_runner_selector,
    _is_django_test_runner_value_flag,
    _runs_django_test_runner,
    _runs_known_test_runner,
    _test_runner_invocation,
    _test_runner_target_scan_segment,
)

_DjangoPathResolver = Callable[[list[str], Path, Path], list[str]]

_PLAYWRIGHT_MULTI_VALUE_FLAGS = frozenset({"--project"})
_PLAYWRIGHT_STANDALONE_FLAGS = frozenset(
    {
        "--debug",
        "--fail-on-flaky-tests",
        "--forbid-only",
        "--fully-parallel",
        "--headed",
        "--help",
        "--last-failed",
        "--list",
        "--pass-with-no-tests",
        "--quiet",
        "--ui",
        "-h",
        "-x",
    }
)
_PLAYWRIGHT_VALUE_FLAGS = frozenset(
    {
        "--config",
        "--global-timeout",
        "--grep",
        "--grep-invert",
        "--max-failures",
        "--output",
        "--repeat-each",
        "--reporter",
        "--retries",
        "--shard",
        "--test-list",
        "--timeout",
        "--trace",
        "--ui-host",
        "--ui-port",
        "--workers",
        "-c",
        "-g",
        "-j",
    }
)
_SHELL_COMMANDS = frozenset({"bash", "sh", "zsh"})
_SHELL_ASSIGNMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)")


def test_paths_from_validate_command(
    command: tuple[str, ...],
    project_root: Path,
    *,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None = None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...] = (),
) -> list[str]:
    return list(
        dict.fromkeys(
            _validate_command_test_paths(
                command,
                project_root,
                Path("."),
                django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
                test_runner_wrappers=test_runner_wrappers,
                unwrap_shells=True,
            )
        )
    )


def _shell_segment_test_paths(
    segment: tuple[str, ...],
    script_index: int,
    project_root: Path,
    cwd: Path,
    *,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...],
) -> list[str]:
    """Collect test paths from a ``bash|sh|zsh -c`` segment run in ``cwd``."""
    script_command: list[str] = []
    for script_segment in _split_shell_command(segment[script_index]):
        if script_command:
            script_command.append("&&")
        script_command.extend(script_segment)
    script_paths = _validate_command_test_paths(
        tuple(script_command),
        project_root,
        cwd,
        django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
        test_runner_wrappers=test_runner_wrappers,
        unwrap_shells=True,
    )
    # Operands after the script are positional parameters, not shell code.
    # Drop the shell options so ``-c`` does not consume the first operand.
    argument_paths = _validate_command_test_paths(
        segment[:1] + segment[script_index + 1 :],
        project_root,
        cwd,
        django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
        test_runner_wrappers=test_runner_wrappers,
        unwrap_shells=False,
    )
    return [*_expand_shell_glob_paths(script_paths, project_root), *argument_paths]


def _expand_shell_glob_paths(paths: list[str], project_root: Path) -> list[str]:
    """Replace glob paths from a shell script with the files the shell matches."""
    expanded: list[str] = []
    for path in paths:
        if not _has_glob_pattern(path):
            expanded.append(path)
            continue
        expanded.extend(
            candidate.relative_to(project_root).as_posix()
            for candidate in sorted(project_root.glob(path))
            if candidate.is_file()
        )
    return expanded


def _validate_command_test_paths(
    command: tuple[str, ...],
    project_root: Path,
    cwd: Path,
    *,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...],
    unwrap_shells: bool,
) -> list[str]:
    paths: list[str] = []

    for segment in command_segments(command):
        if not segment:
            continue

        if segment[0] == "cd":
            if len(segment) > 1:
                cwd = Path(_normalize_relative_path(cwd / segment[1]))
            continue

        script_index = _shell_script_index(tuple(segment)) if unwrap_shells else None
        if script_index is not None:
            paths.extend(
                _shell_segment_test_paths(
                    tuple(segment),
                    script_index,
                    project_root,
                    cwd,
                    django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
                    test_runner_wrappers=test_runner_wrappers,
                )
            )
            continue

        django_runner = _runs_django_test_runner(segment, test_runner_wrappers)
        allow_explicit_directories = _runs_known_test_runner(
            segment, test_runner_wrappers
        )
        scan_segment = _test_runner_target_scan_segment(segment, test_runner_wrappers)
        invocation = _test_runner_invocation(segment, test_runner_wrappers)
        if invocation is not None and invocation[0] == "cargo":
            paths.extend(_cargo_test_paths(invocation[1], project_root, cwd))
            continue
        unittest_runner = (
            invocation is not None and invocation[0] == _UNITTEST_TEST_RUNNER
        )
        rooted = _vitest_root_targets(scan_segment, invocation, cwd, project_root)
        if rooted is not None:
            paths.extend(rooted)
            continue
        index = 0
        while index < len(scan_segment):
            part = scan_segment[index]
            if part in {"-C", "--cwd", "--dir", "--prefix"} and index + 1 < len(
                scan_segment
            ):
                cwd = Path(_normalize_relative_path(cwd / scan_segment[index + 1]))
                index += 2
                continue
            if django_runner and _is_django_test_runner_value_flag(part):
                index += 2 if "=" not in part and index + 1 < len(scan_segment) else 1
                continue
            if part in _TEST_RUNNER_VALUE_FLAGS and index + 1 < len(scan_segment):
                index += 2
                continue
            if part.startswith("-"):
                index += 1
                continue

            if not django_runner:
                if unittest_runner and not _is_concrete_unittest_test_file(
                    part, project_root, cwd
                ):
                    return []
                candidate = _normalize_relative_path(cwd / part)
                if _looks_like_test_path(
                    candidate,
                    project_root,
                    allow_explicit_directories=allow_explicit_directories,
                ):
                    paths.append(candidate)
            index += 1

        if django_test_paths_from_validate_segment is not None:
            paths.extend(
                django_test_paths_from_validate_segment(
                    segment,
                    project_root,
                    cwd,
                )
            )

    return paths


def test_files_covered_by_validate_command(
    command: tuple[str, ...],
    test_files: list[str],
    project_root: Path,
    *,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None = None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...] = (),
) -> set[str]:
    covered: set[str] = set()
    for target in test_paths_from_executing_validate_command(
        command,
        project_root,
        django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
        test_runner_wrappers=test_runner_wrappers,
    ):
        for test_file in test_files:
            if _test_target_covers_file(target, test_file, project_root):
                covered.add(test_file)
    return covered


def test_paths_from_executing_validate_command(
    command: tuple[str, ...],
    project_root: Path,
    *,
    allow_selectors: bool = False,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None = None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...] = (),
) -> list[str]:
    shell_segments = _shell_wrapped_command_segments(command)
    if shell_segments is not None:
        return _test_paths_from_executing_shell_segments(
            shell_segments,
            project_root,
            allow_selectors=allow_selectors,
            django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
            test_runner_wrappers=test_runner_wrappers,
        )

    paths: list[str] = []
    cwd = Path(".")
    segment = list(command)

    if not segment:
        return paths
    if any(part in {"&&", "||", ";"} for part in segment):
        return paths
    if segment[0] == "cd":
        return paths
    if not _runs_known_test_runner(segment, test_runner_wrappers):
        return paths
    if _has_non_executing_test_runner_mode(segment, test_runner_wrappers):
        return paths
    if not allow_selectors and _has_test_runner_selector(segment, test_runner_wrappers):
        return paths

    django_runner = _runs_django_test_runner(segment, test_runner_wrappers)
    scan_segment = _test_runner_target_scan_segment(segment, test_runner_wrappers)
    invocation = _test_runner_invocation(segment, test_runner_wrappers)
    if invocation is not None and invocation[0] == "cargo":
        return _cargo_test_paths(invocation[1], project_root, cwd)
    unittest_runner = invocation is not None and invocation[0] == _UNITTEST_TEST_RUNNER
    if invocation is not None and invocation[0] == "playwright":
        scan_segment = _playwright_target_scan_segment(scan_segment)
    rooted = _vitest_root_targets(scan_segment, invocation, cwd, project_root)
    if rooted is not None:
        return rooted
    index = 0
    while index < len(scan_segment):
        part = scan_segment[index]
        if part in {"-C", "--cwd", "--dir", "--prefix"} and index + 1 < len(
            scan_segment
        ):
            cwd = Path(_normalize_relative_path(cwd / scan_segment[index + 1]))
            index += 2
            continue
        if django_runner and _is_django_test_runner_value_flag(part):
            index += 2 if "=" not in part and index + 1 < len(scan_segment) else 1
            continue
        if part in _TEST_RUNNER_VALUE_FLAGS and index + 1 < len(scan_segment):
            index += 2
            continue
        if part.startswith("-"):
            index += 1
            continue

        if not django_runner:
            if unittest_runner and not _is_concrete_unittest_test_file(
                part, project_root, cwd
            ):
                return []
            raw_candidate = _normalize_relative_path(cwd / part)
            if (
                invocation is not None
                and invocation[0] == "node"
                and (
                    any(char in part for char in "*?[]{}()!\\")
                    or not (project_root / raw_candidate).is_file()
                )
            ):
                # Node treats directory arguments as modules, not recursive
                # test selectors, and expands glob syntax even when a literal
                # file exists. Only concrete literal files prove coverage here.
                return []
            if "::" in raw_candidate and not allow_selectors:
                index += 1
                continue
            candidate = _normalize_test_selector(cwd / part) or "."
            if _looks_like_test_path(
                candidate,
                project_root,
                allow_explicit_directories=True,
            ):
                paths.append(candidate)
        index += 1

    if django_test_paths_from_validate_segment is not None:
        paths.extend(
            django_test_paths_from_validate_segment(
                segment,
                project_root,
                cwd,
            )
        )

    return paths


def _test_paths_from_executing_shell_segments(
    segments: list[list[str]],
    project_root: Path,
    *,
    allow_selectors: bool,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...],
) -> list[str]:
    paths: list[str] = []
    cwd = Path(".")
    variables: dict[str, Path] = {"PWD": cwd}
    saw_runner = False

    for raw_segment in segments:
        segment = _strip_shell_assignments(raw_segment, variables, cwd)
        if not segment:
            continue

        if segment[0] == "cd":
            if saw_runner or len(segment) != 2:
                return []
            resolved = _resolve_shell_path(segment[1], variables)
            if resolved is None:
                return []
            next_cwd = Path(_normalize_relative_path(cwd / resolved))
            if not (project_root / next_cwd).is_dir():
                return []
            cwd = next_cwd
            variables["PWD"] = cwd
            continue

        if saw_runner:
            return []
        segment = _expand_shell_path_tokens(segment, variables)
        if not _runs_known_test_runner(segment, test_runner_wrappers):
            return []
        invocation = _test_runner_invocation(
            segment, test_runner_wrappers, allow_node=False
        )
        if invocation is None or invocation[0] in {_UNITTEST_TEST_RUNNER, "node"}:
            return []
        if _has_non_executing_test_runner_mode(segment, test_runner_wrappers):
            return []
        if not allow_selectors and _has_test_runner_selector(
            segment, test_runner_wrappers
        ):
            return []

        saw_runner = True
        paths.extend(
            _test_paths_from_executing_runner_segment(
                segment,
                project_root,
                cwd,
                allow_selectors=allow_selectors,
                django_test_paths_from_validate_segment=django_test_paths_from_validate_segment,
                test_runner_wrappers=test_runner_wrappers,
            )
        )

    return paths if saw_runner else []


def _test_paths_from_executing_runner_segment(
    segment: list[str],
    project_root: Path,
    cwd: Path,
    *,
    allow_selectors: bool,
    django_test_paths_from_validate_segment: _DjangoPathResolver | None,
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...],
) -> list[str]:
    paths: list[str] = []
    django_runner = _runs_django_test_runner(segment, test_runner_wrappers)
    scan_segment = _test_runner_target_scan_segment(segment, test_runner_wrappers)
    invocation = _test_runner_invocation(segment, test_runner_wrappers)
    if invocation is not None and invocation[0] == "cargo":
        return _cargo_test_paths(invocation[1], project_root, cwd)
    unittest_runner = invocation is not None and invocation[0] == _UNITTEST_TEST_RUNNER
    if invocation is not None and invocation[0] == "playwright":
        scan_segment = _playwright_target_scan_segment(scan_segment)
    rooted = _vitest_root_targets(scan_segment, invocation, cwd, project_root)
    if rooted is not None:
        return rooted
    index = 0
    while index < len(scan_segment):
        part = scan_segment[index]
        if part in {"-C", "--cwd", "--dir", "--prefix"} and index + 1 < len(
            scan_segment
        ):
            cwd = Path(_normalize_relative_path(cwd / scan_segment[index + 1]))
            index += 2
            continue
        if django_runner and _is_django_test_runner_value_flag(part):
            index += 2 if "=" not in part and index + 1 < len(scan_segment) else 1
            continue
        if part in _TEST_RUNNER_VALUE_FLAGS and index + 1 < len(scan_segment):
            index += 2
            continue
        if part.startswith("-"):
            index += 1
            continue

        if not django_runner:
            if unittest_runner and not _is_concrete_unittest_test_file(
                part, project_root, cwd
            ):
                return []
            raw_candidate = _normalize_relative_path(cwd / part)
            if "::" in raw_candidate and not allow_selectors:
                index += 1
                continue
            candidate = _normalize_test_selector(cwd / part) or "."
            if _looks_like_test_path(
                candidate,
                project_root,
                allow_explicit_directories=True,
            ):
                paths.append(candidate)
        index += 1

    if django_test_paths_from_validate_segment is not None:
        paths.extend(
            django_test_paths_from_validate_segment(
                segment,
                project_root,
                cwd,
            )
        )

    return paths


def _is_concrete_unittest_test_file(
    target: str,
    project_root: Path,
    cwd: Path,
) -> bool:
    target_path = Path(target)
    if target_path.is_absolute() or ".." in target_path.parts:
        return False

    root = project_root.resolve()
    lexical_candidate = project_root / cwd
    for part in target_path.parts:
        lexical_candidate /= part
        if lexical_candidate.is_symlink():
            return False
    candidate = lexical_candidate.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return candidate.is_file()


def _shell_wrapped_command_segments(command: tuple[str, ...]) -> list[list[str]] | None:
    script_index = _shell_script_index(command)
    if script_index is None:
        return None
    return _split_shell_command(command[script_index])


def _shell_script_index(command: tuple[str, ...]) -> int | None:
    """Return the index of the script operand of ``bash|sh|zsh -c``."""
    parts = list(command)
    if len(parts) < 3 or Path(parts[0]).name not in _SHELL_COMMANDS:
        return None

    index = 1
    while index < len(parts):
        part = parts[index]
        if _is_shell_command_string_flag(part):
            if index + 1 >= len(parts):
                return None
            return index + 1
        if part == "--" or part.startswith("-"):
            index += 1
            continue
        return None
    return None


def _is_shell_command_string_flag(part: str) -> bool:
    return part.startswith("-") and "c" in part and not part.startswith("--")


def _split_shell_command(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return []

    segments: list[list[str]] = [[]]
    for token in tokens:
        if token == "||":
            return []
        if token in {";", "&&", "||"}:
            segments.append([])
            continue
        segments[-1].append(token)
    return segments


def _strip_shell_assignments(
    segment: list[str],
    variables: dict[str, Path],
    cwd: Path,
) -> list[str]:
    index = 0
    assignments: list[tuple[str, Path]] = []
    while index < len(segment):
        match = _SHELL_ASSIGNMENT_RE.fullmatch(segment[index])
        if match is None:
            break
        name, value = match.groups()
        resolved = _resolve_shell_path(value, variables)
        if resolved is not None:
            assignments.append((name, Path(_normalize_relative_path(cwd / resolved))))
        index += 1
    if index >= len(segment):
        variables.update(assignments)
        return []
    return segment[index:]


def _expand_shell_path_tokens(
    segment: list[str],
    variables: dict[str, Path],
) -> list[str]:
    return [_expand_shell_path_token(part, variables) for part in segment]


def _expand_shell_path_token(part: str, variables: dict[str, Path]) -> str:
    resolved = _resolve_shell_path(part, variables)
    if resolved is None:
        return part
    if resolved.is_absolute():
        return resolved.as_posix()
    return _normalize_relative_path(resolved)


def _resolve_shell_path(value: str, variables: dict[str, Path]) -> Path | None:
    if value == "$PWD":
        return variables.get("PWD", Path("."))
    for name, path in variables.items():
        prefix = f"${name}/"
        if value.startswith(prefix):
            suffix = value[len(prefix) :]
            if path == Path(".") and name != "PWD":
                return Path("/") / suffix
            return path / suffix
    if "$" in value:
        return None
    return Path(value)


def _vitest_root_targets(
    scan_segment: list[str],
    invocation: tuple[str, list[str]] | None,
    cwd: Path,
    project_root: Path,
) -> list[str] | None:
    """Resolve explicit rooted Vitest targets without treating root as a target."""
    if invocation is None or invocation[0] != "vitest":
        return None
    args = invocation[1]
    root_values: list[str] = []
    remaining: list[str] = []
    index = 0
    while index < len(args):
        part = args[index]
        if part == "--":
            remaining.extend(args[index:])
            break
        if part in ("--root", "-r"):
            if index + 1 == len(args) or args[index + 1].startswith("-"):
                return []
            root_values.append(args[index + 1])
            index += 2
            continue
        if part.startswith("--root="):
            root_values.append(part.split("=", 1)[1])
            index += 1
            continue
        if part.startswith("-r") and not part.startswith("--"):
            # Joined short-option shapes have no proven root binding here.
            return []
        if part in _TEST_RUNNER_VALUE_FLAGS and index + 1 < len(args):
            value = args[index + 1]
            if (
                value in {"--", "--root", "-r"}
                or value.startswith("--root=")
                or (value.startswith("-r") and not value.startswith("--"))
            ):
                # A missing option value must not swallow a root control token
                # and expose its path as a supposedly executing selector.
                return []
            remaining.extend(args[index : index + 2])
            index += 2
            continue
        remaining.append(part)
        index += 1
    if not root_values:
        return None
    if len(root_values) != 1:
        return []
    value = root_values[0]
    if not value or any(char in value for char in "$`*?[]{}\x00"):
        return []

    # Invocation args exclude the runner itself; scan prefixes retain wrapper
    # cwd options. These affect only this runner, never later command segments.
    process_cwd = project_root / cwd
    prefix = scan_segment[: len(scan_segment) - len(args)]
    index = 0
    while index < len(prefix):
        if prefix[index] in {"-C", "--cwd", "--dir", "--prefix"}:
            if index + 1 == len(prefix):
                return []
            process_cwd = process_cwd / prefix[index + 1]
            index += 2
        else:
            index += 1
    selected_root = (process_cwd / value).resolve()
    if not selected_root.is_dir():
        return []
    repo = project_root.resolve()
    paths: list[str] = []
    seen: set[Path] = set()
    options = True
    index = 0
    while index < len(remaining):
        part = remaining[index]
        if part == "--" and options:
            options = False
            index += 1
            continue
        if index == 0 and part in {"run", "list", "watch", "bench"}:
            index += 1
            continue
        if options and part in _TEST_RUNNER_VALUE_FLAGS and index + 1 < len(remaining):
            index += 2
            continue
        if options and part.startswith("-"):
            index += 1
            continue
        if not part or any(char in part for char in "$`*?[]{}\x00"):
            index += 1
            continue
        for base in (process_cwd, selected_root):
            candidate = (base / part).resolve()
            try:
                candidate.relative_to(selected_root)
                relative = candidate.relative_to(repo).as_posix()
            except ValueError:
                continue
            if candidate in seen or not candidate.exists():
                continue
            if _looks_like_test_path(relative, repo, allow_explicit_directories=True):
                seen.add(candidate)
                paths.append(relative)
        index += 1
    return paths


def _playwright_target_scan_segment(parts: list[str]) -> list[str]:
    targets: list[str] = []
    index = 0
    while index < len(parts):
        part = parts[index]
        if part == "--":
            targets.extend(parts[index + 1 :])
            break
        if part in {"-C", "--cwd", "--dir", "--prefix"}:
            if index + 1 < len(parts):
                targets.extend([part, parts[index + 1]])
            index += 2
            continue
        if part in _PLAYWRIGHT_STANDALONE_FLAGS or (
            part.startswith("-") and "=" in part
        ):
            index += 1
            continue
        if part in _PLAYWRIGHT_MULTI_VALUE_FLAGS:
            index += 1
            while index < len(parts):
                value = parts[index]
                if value.startswith("-") or is_test_file(value):
                    break
                index += 1
            continue
        if part in _PLAYWRIGHT_VALUE_FLAGS:
            index += 2
            continue
        if part.startswith("-"):
            index += 1
            if index < len(parts) and not parts[index].startswith("-"):
                if not is_test_file(parts[index]):
                    index += 1
            continue
        targets.append(part)
        index += 1
    return targets


def _normalize_test_selector(path: Path) -> str:
    normalized = _normalize_relative_path(path)
    path_part, separator, _ = normalized.partition("::")
    if not separator:
        return normalized
    return path_part


def _test_target_covers_file(
    target: str,
    test_file: str,
    project_root: Path,
) -> bool:
    target = target.rstrip("/")
    test_file = test_file.rstrip("/")
    if target in {"", "."}:
        return True
    if target == test_file:
        return True
    if _has_glob_pattern(target):
        return any(
            candidate.is_file()
            and _normalize_relative_path(candidate.relative_to(project_root))
            == test_file
            for candidate in project_root.glob(target)
        )

    full_target = project_root / target
    if full_target.is_dir():
        return test_file.startswith(f"{target}/")

    return False


def command_segments(command: tuple[str, ...]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for part in command:
        if part in {"&&", "||", ";"}:
            segments.append([])
        else:
            segments[-1].append(part)
    return segments


def _normalize_relative_path(path: Path) -> str:
    parts: list[str] = []
    for part in path.parts:
        if part in ("", ".", "/"):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def _looks_like_test_path(
    path: str,
    project_root: Path,
    *,
    allow_explicit_directories: bool = False,
) -> bool:
    if "$" in path:
        return False
    if is_test_file(path):
        return True
    if _has_glob_pattern(path):
        return any(
            is_test_file(candidate.as_posix())
            for candidate in project_root.glob(path)
            if candidate.is_file()
        )

    full_path = project_root / path
    if not full_path.is_dir():
        return False

    test_dir_names = {"test", "tests", "__tests__", "spec", "specs"}
    return allow_explicit_directories or any(
        part.lower() in test_dir_names for part in full_path.parts
    )


def _has_glob_pattern(path: str) -> bool:
    return any(char in path for char in "*?[")
