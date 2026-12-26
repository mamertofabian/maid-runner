"""The planning phase: from an idea to drafts that a person can approve.

Implements the plan of "Approval" and the ``drafting`` state of
``docs/plans/orchestrated-maid-runs.md``. The planner writes drafts, checks that need
no model run first, and a fresh reviewer then examines the plan.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any

from maid_runner.core._command_integrity_test_discovery import (
    find_command_integrity_test_files,
)
from maid_runner.core._django_test_targets import (
    django_test_paths_from_validate_segment,
)
from maid_runner.core._test_command_targets import (
    test_files_covered_by_validate_command,
)
from maid_runner.core.config import load_config
from maid_runner.core.manifest import (
    ManifestLoadError,
    ManifestSchemaError,
    load_manifest,
)
from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.approval import plan_from_data, plan_to_data
from maid_runner.orchestration.contract_comparison import (
    ContractError,
    read_contract,
)
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.git_commands import git_paths, run_git
from maid_runner.orchestration.planning_prompts import (
    PLAN_REVIEW_SCHEMA,
    PLANNER_SCHEMA,
    plan_review_prompt,
    planner_message,
    planner_prompt,
)
from maid_runner.orchestration.run_model import (
    BlockReason,
    RunEvent,
    RunFacts,
    RunPlan,
    RunPosition,
    RunState,
    advance,
)
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    SessionTask,
    run_command,
    run_session,
)
from maid_runner.orchestration.run_store import (
    RunOwner,
    RunStore,
    RunStoreError,
)
from maid_runner.orchestration.session_changes import (
    WriteStep,
    allowed_changes,
    is_test_support_path,
)
from maid_runner.orchestration.workspace import uncommitted_files, uncommitted_paths

_FILE = "planning.json"
_DRAFTS = "manifests/drafts/"
_LISTED = 20
_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class InputKind(str, Enum):
    """What the person told the planner."""

    TASK = "task"
    ANSWER = "answer"
    FEEDBACK = "feedback"


@dataclass(frozen=True)
class PlanningInput:
    """One text from the person. ``questions`` are those that were open then."""

    kind: InputKind
    text: str
    questions: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanningRecord:
    """How far planning is. ``remarks`` are findings that do not block.

    ``drafts`` holds the fingerprint of every draft of the run, including the epic.
    ``problems`` are for the planner, and ``failure`` identifies the last ones with
    the drafts that caused them. ``attempts`` counts failed checks in a row and
    ``rounds`` counts reviews, both since the last text from the person. After
    ``given_up`` only such a text lets planning go on.
    """

    inputs: tuple[PlanningInput, ...]
    delivered: int = 0
    session: str | None = None
    questions: tuple[str, ...] = ()
    plan: RunPlan | None = None
    epic: str | None = None
    drafts: tuple[tuple[str, str], ...] = ()
    problems: str = ""
    failure: str = ""
    given_up: BlockReason | None = None
    remarks: tuple[str, ...] = ()
    reviewed: bool = False
    attempts: int = 0
    rounds: int = 0


def start_planning(owner: RunOwner, task: str) -> None:
    """Record the task of a new run. Raises ValueError without one."""
    _save(owner, PlanningRecord((_input(InputKind.TASK, task),)))


def tell_planner(owner: RunOwner, kind: InputKind, text: str) -> None:
    """Record an answer or feedback. It grants a new set of attempts and rounds."""
    if kind is InputKind.TASK:
        raise ValueError("a run has only one task")
    record = load_planning(owner.store, owner.run_id)
    _save(
        owner,
        replace(
            record,
            inputs=(*record.inputs, _input(kind, text, record.questions)),
            questions=(),
            given_up=None,
            reviewed=False,
            attempts=0,
            rounds=0,
        ),
    )


def load_planning(store: RunStore, run_id: str) -> PlanningRecord:
    """Return how far planning is. Raises RunStoreError if it cannot be read."""
    content = store.read_file(run_id, _FILE)
    try:
        return _record_from_data(json.loads(content))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise RunStoreError(f"run '{run_id}': corrupt {_FILE}: {error}") from error


def run_planning(context: RunContext) -> RunPosition:
    """Plan until the person is needed, and store and return the new position.

    That is needs_input or awaiting_approval. Raises RunBlockedError and
    RunStoppedError, and leaves the position as it is then. Can be called again
    after either of them, and after the person edited a draft. After a limit or no
    progress it blocks again until ``tell_planner`` was used. RunStoreError if a step
    is still open, GitError or OSError if the worktree cannot be read.
    """
    owner = context.owner
    position = owner.store.load(owner.run_id).position
    if position.state is not RunState.DRAFTING:
        raise ValueError(f"a run in state '{position.state.value}' is not planned")
    if pending := owner.store.pending_intent(owner.run_id):
        raise RunStoreError(f"the step '{pending.step}' of the run is still open")
    record = load_planning(owner.store, owner.run_id)
    if record.given_up is not None:
        raise _limit_reached(record, record.given_up)
    drafts = _run_drafts(context)
    if other := set(uncommitted_paths(context.workspace.path)) - set(drafts):
        raise RunBlockedError(
            BlockReason.SCOPE_VIOLATION,
            f"planning may not change these files: {', '.join(sorted(other)[:20])}",
        )
    while not record.questions:
        if record.problems or record.delivered < len(record.inputs):
            record = _ask_planner(context, record)
        elif (record := _with_current_drafts(context, record)).reviewed:
            break
        elif problems := _draft_problems(context, record):
            record = _rejected(context, record, problems)
        else:
            record = _reviewed(context, replace(record, attempts=0))
        _save(owner, record)
    event = (
        RunEvent.QUESTIONS_ASKED if record.questions else RunEvent.PLAN_NEEDS_APPROVAL
    )
    position = advance(position, event, RunFacts())
    owner.save_position(position)
    return position


def _ask_planner(context: RunContext, record: PlanningRecord) -> PlanningRecord:
    settings = context.agents.roles[AgentRole.PLANNER]
    skills = f".{settings.agent}/skills"
    adapter = context.adapters.get(settings.agent)
    resumed = record.session if adapter and adapter.can_resume else None
    if resumed is None:
        prompt = planner_prompt(skills, _plain(record.inputs))
        if record.plan is not None or record.problems:
            prompt += "\n" + planner_message((), _with_plan(record))
    else:
        new = record.inputs[record.delivered :]
        prompt = planner_message(_plain(new), record.problems)
    task = SessionTask(
        role=AgentRole.PLANNER,
        prompt=prompt,
        result_schema=PLANNER_SCHEMA,
        allowance=allowed_changes(WriteStep.PLANNING, run_drafts=_run_drafts(context)),
        resume_session=resumed,
    )
    try:
        session = run_session(context, task)
    except RunBlockedError as error:
        if error.reason is BlockReason.AGENT_UNAVAILABLE:
            # The CLI may not know the session any more. The next one starts afresh.
            _save(context.owner, replace(record, session=None))
        raise
    answer = session.result
    record = replace(
        record,
        delivered=len(record.inputs),
        session=session.session_id,
        questions=tuple(text for text in answer["questions"] if text.strip()),
        problems="",
        reviewed=False,
    )
    if record.questions:
        return record
    try:
        plan = plan_from_data(
            {
                key: value
                for key, value in answer.items()
                if key not in ("questions", "epic")
            }
        )
    except ValueError as error:
        return _rejected(context, record, [f"the plan is not valid: {error}"])
    return replace(record, plan=plan, epic=answer["epic"].strip() or None)


def _reviewed(context: RunContext, record: PlanningRecord) -> PlanningRecord:
    assert record.plan is not None
    agent = context.agents.roles[AgentRole.PLAN_REVIEWER].agent
    session = run_session(
        context,
        SessionTask(
            role=AgentRole.PLAN_REVIEWER,
            prompt=plan_review_prompt(
                f".{agent}/skills",
                _plain(record.inputs),
                plan_to_data(record.plan),
                [path for path, _ in record.drafts],
                _dependents(context, record),
            ),
            result_schema=PLAN_REVIEW_SCHEMA,
        ),
    )
    blocking: list[str] = []
    remarks: list[str] = []
    for finding in session.result["findings"]:
        text = f"{finding['location']}: {finding['problem']} {finding['suggestion']}"
        (blocking if finding["blocking"] else remarks).append(text.strip())
    record = replace(record, remarks=tuple(remarks), rounds=record.rounds + 1)
    if not blocking:
        return replace(record, reviewed=True)
    record = replace(record, problems=_listed(blocking))
    if record.rounds >= context.limits.review_rounds:
        raise _give_up(context, record, BlockReason.REVIEW_UNRESOLVED)
    return record


def _rejected(
    context: RunContext, record: PlanningRecord, problems: list[str]
) -> PlanningRecord:
    """Return the record with problems for the planner, unless that is useless."""
    drafts = _current_drafts(context)
    text = _listed(problems)
    failure = _digest([text, drafts])
    repeated = record.attempts > 0 and record.failure == failure
    record = replace(
        record,
        problems=text,
        failure=failure,
        drafts=drafts,
        reviewed=False,
        attempts=record.attempts + 1,
    )
    if repeated:
        raise _give_up(context, record, BlockReason.NO_PROGRESS)
    if record.attempts >= context.limits.attempts_per_gate:
        raise _give_up(context, record, BlockReason.ATTEMPTS_EXHAUSTED)
    return record


def _give_up(
    context: RunContext, record: PlanningRecord, reason: BlockReason
) -> RunBlockedError:
    """Record that only the person can help, and return the error to raise."""
    _save(context.owner, replace(record, given_up=reason))
    return _limit_reached(record, reason)


def _limit_reached(record: PlanningRecord, reason: BlockReason) -> RunBlockedError:
    tried = (
        f"the plan has blocking findings after {record.rounds} reviews"
        if reason is BlockReason.REVIEW_UNRESOLVED
        else f"the drafts fail after {record.attempts} attempts"
    )
    return RunBlockedError(reason, f"{tried}:\n{record.problems}")


def _draft_problems(context: RunContext, record: PlanningRecord) -> list[str]:
    """Return what is wrong with the drafts. No model is used."""
    if record.plan is None:
        return ["there is no plan yet"]
    top = context.workspace.path
    paths = _planned_paths(record)
    problems = [
        f"{path} belongs to no child and is not the epic"
        for path in _run_drafts(context)
        if path not in paths
    ]
    taken = _slugs_of_other_runs(context)
    for child in record.plan.children:
        if not _SLUG.fullmatch(child.slug):
            problems.append(f"{child.slug!r} is not a lowercase kebab-case slug")
        elif (top / f"manifests/{child.slug}.manifest.yaml").exists():
            problems.append(f"manifests/{child.slug}.manifest.yaml exists already")
        elif child.slug in taken:
            problems.append(f"run '{taken[child.slug]}' already plans '{child.slug}'")
    epic = record.epic
    if epic is not None and not (
        epic.startswith(_DRAFTS)
        and epic.endswith(".epic.yaml")
        and "/" not in epic.removeprefix(_DRAFTS)
    ):
        problems.append(f"the epic {epic!r} is not {_DRAFTS}<slug>.epic.yaml")
    if problems:
        return problems
    own = _run_drafts(context)
    for path in paths:
        # A link could lead to a file that changes after the review unnoticed.
        if (top / path).is_symlink() or not (top / path).is_file():
            problems.append(f"{path} is missing or not a regular file")
        elif path not in own:
            problems.append(f"{path} existed before this run; use another slug")
    if problems:
        return problems
    for path in paths:
        problems += _file_problems(context, path)
    return problems


def _file_problems(context: RunContext, path: str) -> list[str]:
    try:
        contract = read_contract(context.workspace.path / path)
    except ContractError as error:
        return [f"{path}: {error}"]
    command = maid_command(
        context.driver, "validate", path, "--mode", "schema", "--quiet"
    )
    result, output = run_command(context, f"check {path}", command)
    if not result.passed:
        return [f"{path}: maid validate failed:\n{output.strip()[-4000:]}"]
    found = [
        f"{path}: declares the test function {name!r}. Describe it in planned_tests"
        for name in _test_functions(contract)
    ]
    if path.endswith(".epic.yaml"):  # No command of an epic is ever run.
        return found
    if tests := _tests_without_command(context.workspace.path, path):
        more = f" and {len(tests) - _LISTED} more" if len(tests) > _LISTED else ""
        found.append(
            f"{path}: no command under validate runs all of these test files, "
            f"and maid test refuses that (E230): {', '.join(tests[:_LISTED])}{more}. If "
            "a file is only worth reading, leave it out of files.read. Otherwise name "
            "the whole file, without a selector, in a command"
        )
    return found


def _tests_without_command(top: Path, path: str) -> list[str]:
    """Return the test files that a draft names and none of its commands runs.

    maid test refuses them later (E230), and after the approval only a changed contract
    could help. The rest of its check needs the new test files, which are not written
    yet. No command is run here.
    """
    try:
        draft = load_manifest(top / path)
        wrappers = load_config(top).test_runner_wrappers
        tests = find_command_integrity_test_files(draft, top)
        accepted = draft.acceptance.tests if draft.acceptance else ()
        for command in (*draft.validate_commands, *accepted):
            covered = test_files_covered_by_validate_command(
                command,
                tests,
                top,
                django_test_paths_from_validate_segment=partial(
                    django_test_paths_from_validate_segment,
                    test_runner_wrappers=wrappers,
                ),
                test_runner_wrappers=wrappers,
            )
            tests = [name for name in tests if name not in covered]
        return tests
    except (ManifestLoadError, ManifestSchemaError, OSError, ValueError):
        return []  # The configured maid accepted the draft, and it decides later.


def _dependents(context: RunContext, record: PlanningRecord) -> str:
    """Return which locked manifests depend on the existing tests of the drafts."""
    found = []
    for path in _planned_paths(record):
        files = read_contract(context.workspace.path / path).get("files") or {}
        for entry in [*files.get("edit", []), *files.get("scope", [])]:
            name = entry["path"] if isinstance(entry, dict) else entry
            if is_test_support_path(name) and (context.workspace.path / name).is_file():
                command = maid_command(context.driver, "plan", "dependents", name)
                _, output = run_command(context, f"dependents of {name}", command)
                found.append(f"{name}:\n{output.strip()[:8000]}")
    return "\n\n".join(dict.fromkeys(found))


def _slugs_of_other_runs(context: RunContext) -> dict[str, str]:
    """Return the slugs that unfinished runs plan, with the run of each."""
    store = context.owner.store
    taken = {}
    for run_id in store.list_runs():
        if run_id == context.owner.run_id:
            continue
        try:
            state = store.load(run_id).position.state
            if state in (RunState.READY, RunState.CANCELLED):
                continue
            plan = load_planning(store, run_id).plan
        except RunStoreError:
            continue  # Another run's damaged data must not stop this one.
        taken.update({child.slug: run_id for child in plan.children} if plan else {})
    return taken


def _with_current_drafts(context: RunContext, record: PlanningRecord) -> PlanningRecord:
    drafts = _current_drafts(context)
    # A draft that the person edited after the review needs a new one.
    if record.reviewed and drafts != record.drafts:
        record = replace(record, reviewed=False, rounds=0)
    return replace(record, drafts=drafts)


def _planned_paths(record: PlanningRecord) -> tuple[str, ...]:
    assert record.plan is not None
    children = (f"{_DRAFTS}{item.slug}.manifest.yaml" for item in record.plan.children)
    return (*([record.epic] if record.epic else []), *children)


def _run_drafts(context: RunContext) -> tuple[str, ...]:
    return tuple(path for path, _ in _current_drafts(context))


def _current_drafts(context: RunContext) -> tuple[tuple[str, str], ...]:
    # The worktree was clean when the run started, so every new file is its own.
    place = context.workspace
    listed = run_git(
        place.path,
        *("ls-tree", "-r", "--name-only", "-z", place.base_commit, "--", _DRAFTS),
    )
    older = set(git_paths(listed))
    files = uncommitted_files(place.path).items()
    return tuple(
        item for item in files if item[0].startswith(_DRAFTS) and item[0] not in older
    )


def _test_functions(contract: Mapping[str, Any]) -> list[str]:
    files = contract.get("files") or {}
    return [
        artifact.get("name", "")
        for key in ("create", "edit")
        for entry in files.get(key) or []
        for artifact in entry.get("artifacts") or []
        if artifact.get("kind") == "test_function"
    ]


def _with_plan(record: PlanningRecord) -> str:
    plan = plan_to_data(record.plan) if record.plan else None
    shown = json.dumps(plan, indent=2, ensure_ascii=False)
    return f"{record.problems}\n\nAn earlier session returned this plan:\n{shown}"


def _input(
    kind: InputKind, text: str, questions: tuple[str, ...] = ()
) -> PlanningInput:
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"the {kind.value} is empty")
    return PlanningInput(kind, text, questions)


def _plain(inputs: tuple[PlanningInput, ...]) -> list[dict[str, str]]:
    texts = []
    for item in inputs:
        if item.questions:
            # A fresh session cannot understand an answer without its question.
            asked = _listed(list(item.questions))
            texts.append({"kind": "questions", "text": asked})
        texts.append({"kind": item.kind.value, "text": item.text})
    return texts


def _listed(problems: list[str]) -> str:
    return "\n".join(f"- {problem}" for problem in problems)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _save(owner: RunOwner, record: PlanningRecord) -> None:
    data = asdict(record)
    data["plan"] = plan_to_data(record.plan) if record.plan else None
    # Escaped, because a draft can have a name that is no Unicode.
    owner.save_file(_FILE, json.dumps(data, indent=2).encode())


def _record_from_data(data: dict[str, Any]) -> PlanningRecord:
    return PlanningRecord(
        **{
            **data,
            "inputs": tuple(
                PlanningInput(
                    InputKind(item["kind"]), item["text"], tuple(item["questions"])
                )
                for item in data["inputs"]
            ),
            "questions": tuple(data["questions"]),
            "plan": plan_from_data(data["plan"]) if data["plan"] else None,
            "drafts": tuple((path, value) for path, value in data["drafts"]),
            "remarks": tuple(data["remarks"]),
            "given_up": BlockReason(data["given_up"]) if data["given_up"] else None,
        }
    )
