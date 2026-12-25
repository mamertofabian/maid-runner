"""Prepare a run's worktree and check the untouched base.

Implements preflight in "Storage and recovery" of
``docs/plans/orchestrated-maid-runs.md``. A base that already fails blocks the
run, because later failures could not be attributed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from maid_runner.orchestration.driver_commands import (
    CommandRecord,
    DriverSettings,
    maid_command,
    run_driver_command,
)
from maid_runner.orchestration.workspace import (
    RunWorkspace,
    WorkspaceError,
    head_commit,
    uncommitted_paths,
)

_SKILLS = (
    "maid-implementation-review",
    "maid-implementer",
    "maid-plan-review",
    "maid-planner",
)


@dataclass(frozen=True)
class PreflightReport:
    """What preflight ran, and the first problem or None if the base is good."""

    commit: str
    commands: tuple[CommandRecord, ...]
    problem: str | None


def missing_skills(directory: Path, agents: Iterable[str]) -> tuple[str, ...]:
    """Return the skill files that the agent CLIs of a run lack in ``directory``."""
    needed = [
        Path(f".{agent}") / "skills" / skill / "SKILL.md"
        for agent in sorted(set(agents))
        for skill in _SKILLS
    ]
    return tuple(path.as_posix() for path in needed if not (directory / path).is_file())


def run_preflight(
    workspace: RunWorkspace,
    settings: DriverSettings,
    agents: Iterable[str],
    record_directory: Path,
    should_stop: Callable[[], bool] | None = None,
) -> PreflightReport:
    """Run setup, skill check, ``maid validate``, project checks and ``maid test``.

    Stops at the first problem. Output is kept in ``record_directory`` as
    ``01.txt``, ``02.txt`` and so on. The folder must exist, and each call needs its
    own.
    """
    commit = head_commit(workspace)
    commands: list[CommandRecord] = []

    def report(problem: str | None) -> PreflightReport:
        return PreflightReport(commit, tuple(commands), problem)

    def failure(planned: Iterable[tuple[str, ...]]) -> str | None:
        for command in planned:
            record = run_driver_command(
                command,
                workspace.path,
                record_directory / f"{len(commands) + 1:02}.txt",
                settings,
                should_stop,
            )
            commands.append(record)
            shown = " ".join(command)
            if not record.passed:
                reason = record.error or (
                    record.outcome.value
                    if record.exit_code is None
                    else f"exit code {record.exit_code}"
                )
                return f"{shown}: {reason}"
            if head_commit(workspace) != commit:
                raise WorkspaceError(f"{shown} made a commit")
            if changed := uncommitted_paths(workspace.path):
                return f"{shown} changed files: {', '.join(changed[:20])}"
        return None

    if changed := uncommitted_paths(workspace.path):
        return report(f"the worktree has changes: {', '.join(changed[:20])}")
    if problem := failure(settings.setup):
        return report(problem)
    if missing := missing_skills(workspace.path, agents):
        return report(
            f"skills are missing: {', '.join(missing)}. Install them with maid init, "
            "commit them, and start again."
        )
    # A project that starts with MAID has no manifest yet, which maid refuses by default.
    has_manifests = any((workspace.path / "manifests").glob("*.manifest.yaml"))
    empty = () if has_manifests else ("--allow-empty",)
    return report(
        failure(
            (
                maid_command(settings, "validate", *empty),
                *settings.checks,
                maid_command(settings, "test"),
            )
        )
    )
