"""What the history of a run says about its steps and gates.

Part of "Delivery report" in ``docs/plans/orchestrated-maid-runs.md``. The history is the
only source, so nothing here looks at the worktree.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.driver_commands import DriverSettings, maid_command
from maid_runner.orchestration.run_store import StepEvent, StepEventKind

_REVIEWERS = frozenset(role.value for role in AgentRole if not role.may_write)
_FINAL = "final verify "
_GATES = ("gate ", _FINAL)


@dataclass(frozen=True)
class RunStep:
    """One step of a run. ``result`` is None if nobody recorded how it ended."""

    name: str
    at: str
    data: dict[str, Any]
    result: dict[str, Any] | None

    @property
    def commit(self) -> str | None:
        """The commit that this step made, if it made one."""
        return (self.result or {}).get("commit")


@dataclass(frozen=True)
class GateRun:
    """The last run of a command that judged files.

    ``exit_code`` is None if it did not run to its end. ``commit`` is what the worktree
    was based on, and empty if that is not known. ``final`` marks the verify that judged
    the Outcome too.
    """

    command: str
    exit_code: int | None
    commit: str
    at: str
    final: bool = False


def run_steps(events: Iterable[StepEvent]) -> list[RunStep]:
    """Return each step of a history together with its result."""
    steps: list[RunStep] = []
    for event in events:
        if event.kind is StepEventKind.INTENT:
            steps.append(RunStep(event.step, event.at, event.data, None))
        else:
            begun = steps.pop()  # A result follows its intent, as the store checks.
            steps.append(RunStep(begun.name, begun.at, begun.data, event.data))
    return steps


def last_gates(steps: Iterable[RunStep]) -> tuple[GateRun, ...]:
    """Return the last group of gates that judged the same files, each one once.

    Another writer starts a new group, and so does a gate that runs again: a hook, a
    gate or the person can have changed files meanwhile.

    With them come the checks of the project that ran for the same files. Checks without
    a gate after them judged tests that have no code yet. A commit ends all of it. The
    installed maid is called ``maid``, because its folder can name the person.
    """
    installed = f"{shlex.join(maid_command(DriverSettings()))} "
    latest: dict[str, GateRun] = {}
    found: dict[str, GateRun] = {}
    for step in steps:
        if step.commit:
            latest, found = {}, {}
        elif step.name == "session" and step.data.get("role") not in _REVIEWERS:
            latest = {}  # If it changes nothing, no gate runs again.
        elif step.name == "command":
            purpose = str(step.data.get("purpose", ""))
            kind = next((i for i in (*_GATES, "check ") if purpose.startswith(i)), None)
            if kind is None:
                continue
            # Where the driver keeps the output is no part of what it ran.
            command = purpose[len(kind) :].partition(" --packet ")[0]
            if command.startswith(installed):
                command = f"maid {command.removeprefix(installed)}"
            if command in latest and kind != _FINAL:
                latest, found = {}, {}
            latest[command] = GateRun(
                command,
                (step.result or {}).get("exit_code"),
                step.data.get("commit") or "",
                step.at,
                final=kind == _FINAL,
            )
            if kind == _FINAL:
                found[command] = latest.pop(command)  # It joins the gates before it.
            elif kind in _GATES:
                found = dict(latest)
    return tuple(found.values())
