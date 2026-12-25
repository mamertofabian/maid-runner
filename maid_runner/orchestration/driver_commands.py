"""Commands that the driver runs itself, and the settings that name them."""

from __future__ import annotations

import math
import shlex
import shutil
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from maid_runner.core.command_supervision import (
    CommandOutcome,
    run_supervised_command,
)
from maid_runner.orchestration.git_commands import git_environment

_KEYS = (
    "setup",
    "checks",
    "maid",
    "branch_prefix",
    "worktree_directory",
    "command_minutes",
)


@dataclass(frozen=True)
class DriverSettings:
    """How a run is prepared and checked, from ``.maidrc.yaml``."""

    setup: tuple[tuple[str, ...], ...] = ()
    checks: tuple[tuple[str, ...], ...] = ()
    maid: tuple[str, ...] = ("maid",)
    branch_prefix: str = "maid-run/"
    worktree_directory: str | None = None
    command_minutes: float = 60.0


@dataclass(frozen=True)
class CommandRecord:
    """One command that the driver ran. ``exit_code`` is None unless it finished."""

    command: tuple[str, ...]
    outcome: CommandOutcome
    exit_code: int | None
    duration_seconds: float
    error: str | None

    @property
    def passed(self) -> bool:
        """Whether the command finished with exit code 0."""
        return self.outcome is CommandOutcome.COMPLETED and self.exit_code == 0


def load_driver_settings(project_root: Path) -> DriverSettings:
    """Read the settings. Raises ValueError for a value that is not understood.

    A command is a list of words, or text that is split like in a shell. It never
    runs in a shell.
    """
    path = project_root / ".maidrc.yaml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DriverSettings()
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    section = document.get("orchestration") if isinstance(document, dict) else None
    given = section if isinstance(section, dict) else {}
    values = {key: given[key] for key in _KEYS if given.get(key) is not None}
    for key in ("setup", "checks"):
        if key in values:
            if not isinstance(values[key], list):
                raise ValueError(f"orchestration.{key} must be a list of commands")
            values[key] = tuple(_command(key, item) for item in values[key])
    if "maid" in values:
        values["maid"] = _command("maid", values["maid"])
    for key in ("branch_prefix", "worktree_directory"):
        if key in values and (not isinstance(values[key], str) or not values[key]):
            raise ValueError(f"orchestration.{key} must be text")
    minutes = values.get("command_minutes", 1)
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, (int, float))
        or not math.isfinite(minutes)
        or minutes <= 0
    ):
        raise ValueError("orchestration.command_minutes must be a positive number")
    return DriverSettings(**values)


def maid_command(settings: DriverSettings, *arguments: str) -> tuple[str, ...]:
    """Return a call of ``maid``.

    Without a setting it is the installation that runs the driver, so that a
    different ``maid`` on PATH does not judge the run.
    """
    if settings.maid != ("maid",):
        return (*settings.maid, *arguments)
    own = shutil.which("maid", path=str(Path(sys.executable).parent))
    return (own or "maid", *arguments)


def run_driver_command(
    command: Iterable[str],
    directory: Path,
    output: Path,
    settings: DriverSettings,
    should_stop: Callable[[], bool] | None = None,
) -> CommandRecord:
    """Run a command and end all of its processes before returning.

    Its output goes to the new files ``output`` and ``output`` + ``.err``.
    """
    words = tuple(command)
    result = run_supervised_command(
        words,
        cwd=directory,
        environment=git_environment(),
        timeout=settings.command_minutes * 60,
        stdout_path=output,
        stderr_path=output.with_name(f"{output.name}.err"),
        should_stop=should_stop,
    )
    return CommandRecord(
        command=words,
        outcome=result.outcome,
        exit_code=result.exit_code,
        duration_seconds=result.duration_seconds,
        error=result.error,
    )


def _command(key: str, value: Any) -> tuple[str, ...]:
    try:
        words = shlex.split(value) if isinstance(value, str) else value
    except ValueError as error:
        raise ValueError(f"orchestration.{key}: {error}: {value!r}") from error
    if (
        not isinstance(words, list)
        or not words
        or not all(isinstance(word, str) and word for word in words)
    ):
        raise ValueError(f"orchestration.{key}: {value!r} is not a command")
    return tuple(words)
