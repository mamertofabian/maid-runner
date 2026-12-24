"""Public recognition of test-runner commands and test file names.

The rules are the ones validation already uses. This module only reports what a
command or path looks like; deciding what to allow is the caller's job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from maid_runner.core._file_discovery import is_test_file
from maid_runner.core._test_runner_invocation import _test_runner_invocation
from maid_runner.core.config import TestRunnerWrapperConfig

_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHELL_SYNTAX = re.compile(r"[;&|<>()$`\r\n]")


@dataclass(frozen=True)
class RunnerCommand:
    """One test-runner command. ``launcher + arguments`` is the whole command."""

    runner: str
    launcher: tuple[str, ...]
    arguments: tuple[str, ...]


def recognize_runner_command(
    command: tuple[str, ...],
    test_runner_wrappers: tuple[TestRunnerWrapperConfig, ...] = (),
) -> RunnerCommand | None:
    """Split a single test-runner command, or return None if it is not one.

    ``launcher`` keeps every word before the runner's own arguments, including
    environment assignments and the executable's path, because each can change
    what runs. A command with shell syntax is never recognised.
    """
    if any(_SHELL_SYNTAX.search(word) for word in command):
        return None
    invocation = _test_runner_invocation(list(command), test_runner_wrappers)
    if invocation is None:
        return None
    runner, arguments = invocation
    split = len(command) - len(arguments)
    if command[split:] != tuple(arguments):
        return None
    return RunnerCommand(runner, command[:split], command[split:])


def is_collected_test_path(path: str) -> bool:
    """Whether a test runner collects this repository-relative path by its name.

    False for conftest.py, mod.rs, helpers and configuration, and for a path that
    is empty or absolute, starts with a drive letter and colon, or has a ".."
    segment or a control character. True does not mean the file is safe to add.
    """
    candidate = path.replace("\\", "/")
    parts = PurePosixPath(candidate).parts
    if (
        not parts
        or ".." in parts
        or candidate.startswith("/")
        or _CONTROL_CHARACTER.search(candidate)
        or re.match(r"[A-Za-z]:", candidate)
        or parts[-1] == "conftest.py"
    ):
        return False
    if parts[-1].endswith(".rs"):
        return parts[-2:-1] == ("tests",) and parts[-1] != "mod.rs"
    return is_test_file("/".join(parts))
