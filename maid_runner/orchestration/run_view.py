"""What a person reads about a run, as data and as text.

Implements ``maid run show`` and ``maid run status`` in "Approval" and "What the
person does" of ``docs/plans/orchestrated-maid-runs.md``. The text is built from the
data, so both always say the same.
"""

from __future__ import annotations

import difflib
import json
import shlex
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict
from typing import Any

import yaml

from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
    plan_to_data,
)
from maid_runner.orchestration.child_commit import waiting_commit
from maid_runner.orchestration.child_commit import child_commits
from maid_runner.orchestration.contract_change import (
    ContractChangeRecord,
    open_change,
    plan_changes,
)
from maid_runner.orchestration.driver_commands import DriverSettings, maid_command
from maid_runner.orchestration.hardening import waiting_child
from maid_runner.orchestration.locked_tests import waiting_tests
from maid_runner.orchestration.planning import load_planning
from maid_runner.orchestration.run_control import (
    RunControlError,
    approval_problem,
    block_detail,
    drafts_commit,
    load_setup,
)
from maid_runner.orchestration.run_model import (
    BlockReason,
    ResumeCondition,
    RunState,
    StopReason,
    resume_condition,
)
from maid_runner.orchestration.run_store import (
    RunStore,
    RunStoreError,
    StepEvent,
    StepEventKind,
)

_CHANGES = {
    "create": "new",
    "edit": "changed",
    "scope": "may be changed",
    "delete": "deleted",
    "snapshot": "described",
    "read": "only read",
}
_HIDDEN = ("Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp")
_SHOWN = ("goal", "description", "files", "validate")


def describe_plan(
    approval: Approval, driver: DriverSettings, remarks: Iterable[str] = ()
) -> dict[str, Any]:
    """Return everything that an approval covers, as plain JSON values.

    ``remarks`` are findings of the plan review that do not block.
    """
    plan = plan_to_data(approval.plan)
    epic = [approval.epic] if approval.epic else []
    own = set()
    for item in (*approval.contracts, *epic):
        own |= {item.draft_path, item.promoted_path}
        own.add(f".maid/plan-locks/{item.slug}.lock.json")
    children = []
    for child, item in zip(plan["children"], approval.contracts):
        contract = item.contract
        children.append(
            {
                **child,
                "goal": contract.get("goal"),
                "description": contract.get("description"),
                "manifest": item.draft_path,
                "files": _files(contract),
                "criteria": [
                    {"id": criterion["id"], "text": criterion["text"]}
                    for criterion in plan["criteria"]
                    if criterion["child"] == child["slug"]
                ],
                "validate": [
                    _command(value) for value in contract.get("validate") or []
                ],
                "contract": contract,
            }
        )
    return {
        "goal": plan["goal"],
        "epic": approval.epic.draft_path if approval.epic else None,
        "epic_contract": approval.epic.contract if approval.epic else None,
        "children": children,
        "assumptions": plan["assumptions"],
        "out_of_scope": plan["out_of_scope"],
        "remarks": list(remarks),
        "sensitive_paths": [
            path for path in approval.acknowledged_paths if path not in own
        ],
        "limits": asdict(approval.limits),
        "agents": approval.role_settings,
        "commands": [
            *(_command(command) for command in approval.setup_commands),
            _command(maid_command(driver, "validate")),
            *(_command(command) for command in approval.check_commands),
            _command(maid_command(driver, "test")),
        ],
        "base_commit": approval.base_commit,
        "commits_granted": approval.commits_granted,
        "permissions": _permissions(approval),
    }


def describe_change(
    change: ContractChangeRecord, before: Approval, now: Approval
) -> dict[str, Any]:
    """Return what the person must know to approve a changed contract.

    ``before`` is the approval that applied when the gap was reported, and ``now`` the
    one that would replace the current one. Nothing that differs is left out.
    """
    known = before.acknowledged_paths
    return {
        "child": change.slug,
        "reported": list(change.gaps),
        "reason": change.reason,
        "plan": plan_changes(before.plan, now.plan),
        "contracts": _contract_differences(before, now),
        "sensitive_paths": [
            path for path in now.acknowledged_paths if path not in known
        ],
        "remarks": list(change.remarks),
    }


def _contract_differences(before: Approval, now: Approval) -> dict[str, str]:
    """Return the complete difference of every manifest that is not as before."""
    olds = [item for item in (*before.contracts, before.epic) if item]
    news = [item for item in (*now.contracts, now.epic) if item]
    found = {}
    for old, new in zip(olds, news):
        first, second = _as_yaml(old.contract), _as_yaml(new.contract)
        if difference := _marked_difference(first, second):
            promoted = new.after_promotion and new.promoted_path
            found[promoted or new.draft_path] = "\n".join(difference)
    return found


def _as_yaml(contract: Mapping[str, Any]) -> str:
    """Return a manifest as text again. The approval holds only what it says.

    A part that is used twice is written twice, and not as a reference to the first one.
    """
    own = json.loads(json.dumps(contract))
    return yaml.dump(own, Dumper=_Readable, sort_keys=False, allow_unicode=True)


class _Readable(yaml.SafeDumper):
    """Shows characters that end a line for Python, but not on every terminal."""

    def text(self, value: str) -> yaml.Node:
        # Between double quotes YAML writes them as codes that nothing else looks like.
        odd = any(character in value for character in "\x85\u2028\u2029")
        style = '"' if odd else None
        return self.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Readable.add_representer(str, _Readable.text)


def _marked_difference(old: str, new: str) -> list[str]:
    """Return how two YAML texts differ, with its place above every changed block."""
    before, after = old.splitlines(), new.splitlines()
    old_root, new_root = (yaml.compose(text, yaml.SafeLoader) for text in (old, new))
    lines: list[str] = []
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    for number, group in enumerate(matcher.get_grouped_opcodes(3)):
        if number:
            lines.append("...")
        for tag, first, last, start, end in group:
            if tag == "equal":
                lines += [f" {line}" for line in before[first:last]]
                continue
            places = []
            if first < last:
                places.append(" > ".join(_place(old_root, first)))
            if start < end:
                places.append(" > ".join(_place(new_root, start)))
            lines.append(f"@@ {', now '.join(dict.fromkeys(places))} @@")
            lines += [f"-{line}" for line in before[first:last]]
            lines += [f"+{line}" for line in after[start:end]]
    return lines


def _place(node: yaml.Node | None, line: int) -> list[str]:
    """Return the keys and names that lead to a line, from the outside to the inside."""
    if isinstance(node, yaml.MappingNode):
        inside = [pair for pair in node.value if pair[0].start_mark.line <= line]
        if inside:
            key, value = inside[-1]
            return [_one_line(key), *_place(value, line)]
    if isinstance(node, yaml.SequenceNode):
        items = [item for item in node.value if item.start_mark.line <= line]
        if items and isinstance(items[-1], yaml.MappingNode):
            named = {_one_line(key): value for key, value in items[-1].value}
            texts = [
                _one_line(named[key])
                for key in ("path", "kind", "of", "name")
                if isinstance(named.get(key), yaml.ScalarNode)
            ]
            return [" ".join(texts), *_place(items[-1], line)]
    return []


def _one_line(node: yaml.Node) -> str:
    return " ".join(str(node.value).split())


def describe_run(store: RunStore, run_id: str) -> dict[str, Any]:
    """Return where a run is and what it needs, as plain JSON values.

    Raises RunStoreError if the run cannot be read.
    """
    record = store.load(run_id)
    position = record.position
    data: dict[str, Any] = {
        "run_id": run_id,
        "created_at": record.created_at,
        "state": position.state.value,
        "reason": next(
            (item.value for item in (position.block, position.stop) if item), None
        ),
        "detail": block_detail(store, run_id),
        "driver_running": store.is_owned(run_id),
        "cancel_requested": store.cancel_requested(run_id),
        "task": None,
        "questions": [],
        "worktree": None,
        "branch": None,
        "base_commit": None,
        "drafts_commit": drafts_commit(store, run_id),
        "children": _progress(store, run_id),
        "limits": None,
        **_usage(store.events(run_id)),
    }
    try:
        planning = load_planning(store, run_id)
        data["task"] = planning.inputs[0].text
        data["questions"] = list(planning.questions)
        setup = load_setup(store, run_id)
        data["worktree"] = str(setup.workspace.path)
        data["branch"] = setup.workspace.branch
        data["base_commit"] = setup.workspace.base_commit
        data["limits"] = asdict(setup.limits)
    except (RunControlError, RunStoreError):
        pass  # The start was interrupted. What is missing stays None.
    if position.stop is StopReason.DRAFTS_COMMIT:
        data["detail"] = (
            "MAID may not commit without asking. Accepting permits one commit of the "
            f"approved manifests on the branch {data['branch']}."
        )
    if position.stop is StopReason.UNPROVEN_CRITERION:
        data["detail"] = _unproven(store, run_id)
    if position.stop is StopReason.WEAKER_TEST:
        data["detail"] = _weaker(store, run_id)
    if position.stop in (StopReason.CHILD_COMMIT, StopReason.CRITICAL_CHANGE):
        data["detail"] = _commit_question(store, run_id, data)
    waits = position.state in (RunState.DRAFTING, RunState.AWAITING_APPROVAL)
    if waits and (change := open_change(store, run_id)):
        # One line for each, so that it cannot look like another part.
        gaps = " ".join(" ".join(change.gaps).split())
        data["detail"] = f"The contract of {change.slug} may be wrong: {gaps}"
    data["next"] = _next_steps(run_id, data, position.block)
    paused = (position.blocked_from or position.state) is RunState.RUNNING
    if data["driver_running"] or data["cancel_requested"]:
        paused = False
    if position.block in (BlockReason.COMMIT_FAILED, BlockReason.RECOVERY_AMBIGUOUS):
        paused = False  # Resume settles a commit.
    if paused and any(not item["commits"] for item in data["children"]):
        data["next"] = [
            "Going on with a child after a stop is not available yet. Its files are "
            f"kept in {data['worktree']}. End the run with maid run cancel {run_id}."
        ]
    if data["next"] and (problem := approval_problem(store, run_id)):
        data["detail"] = problem
        data["next"] = [f"maid run cancel {run_id}"]
    return data


def render_plan(plan: Mapping[str, Any]) -> str:
    """Return the text of :func:`describe_plan`."""
    lines = [f"Goal: {plain_text(plan['goal'])}"]
    if plan["epic"]:
        lines.append(f"Epic: {plain_text(plan['epic'])}")
        lines += _listed("Content of the epic", _flat(plan["epic_contract"]))
    for number, child in enumerate(plan["children"], start=1):
        lines += [
            "",
            f"{number}. {plain_text(child['slug'])}: {plain_text(child['goal'])}",
        ]
        if child["description"]:
            lines.append(f"   About: {plain_text(child['description'], '     ')}")
        if child["depends_on"]:
            lines.append(f"   After: {plain_text(', '.join(child['depends_on']))}")
        lines.append(f"   Manifest: {plain_text(child['manifest'])}")
        for file in child["files"]:
            lines.append(f"   {file['change']}: {plain_text(file['path'])}")
            lines += [
                f"     {plain_text(text, '       ')}" for text in file["artifacts"]
            ]
        lines += _listed("Criteria", _criteria(child), "   ")
        lines += _listed("Planned tests", child["planned_tests"], "   ")
        lines += _listed("Checked with", child["validate"], "   ")
        rest = {
            key: value for key, value in child["contract"].items() if key not in _SHOWN
        }
        lines += _listed("Also in the manifest", _flat(rest), "   ")
    lines.append("")
    lines += _listed("Assumptions", plan["assumptions"])
    lines += _listed("Not included", plan["out_of_scope"])
    lines += _listed("Remarks of the plan review", plan["remarks"])
    lines += _listed("Sensitive paths", plan["sensitive_paths"])
    lines += _listed("Limits", _limits(plan["limits"]))
    lines += _listed("Agents", _agents(plan["agents"]))
    lines.append(f"Starts from commit: {plan['base_commit']}")
    lines += _listed("Commands that MAID runs", plan["commands"])
    lines += _listed("What an approval permits", plan["permissions"])
    return "\n".join(lines) + "\n"


def render_change(change: Mapping[str, Any]) -> str:
    """Return the text of :func:`describe_change`."""
    lines = [f"A contract that you approved must change: {plain_text(change['child'])}"]
    lines += _listed("What was reported", change["reported"])
    lines.append(f"Why it must change: {plain_text(change['reason'])}")
    lines += _listed("What changes in the plan", change["plan"])
    for path, difference in change["contracts"].items():
        lines.append(f"What changes in {plain_text(path)}:")
        # Every line with its own mark, because the indentation says what it belongs to.
        lines += [f"  | {_visible(line)}" for line in difference.split("\n")]
    lines += _listed("New sensitive paths", change["sensitive_paths"])
    lines += _listed("Remarks of all reviews so far", change["remarks"])
    lines.append("Everything else stays as you approved it.")
    return "\n".join(lines) + "\n"


def render_run(run: Mapping[str, Any]) -> str:
    """Return the text of :func:`describe_run`."""
    state = run["state"] + (f" ({run['reason']})" if run["reason"] else "")
    if run["driver_running"]:
        state += ", a driver is working on it"
    lines = [f"Run {run['run_id']}: {state}"]
    if run["task"]:
        lines.append(f"Task: {plain_text(run['task'])}")
    if run["detail"]:
        lines.append(f"Why: {plain_text(run['detail'])}")
    lines += _listed("Questions", run["questions"])
    for name, key in (
        ("Worktree", "worktree"),
        ("Branch", "branch"),
        ("Commit of the drafts", "drafts_commit"),
    ):
        if run[key]:
            lines.append(f"{name}: {plain_text(run[key])}")
    lines += _listed("Children", _children(run))
    lines.append(f"Used: {_used(run)}")
    if run["limits"]:
        lines += _listed("Limits", _limits(run["limits"]))
    lines += _listed("Next", run["next"])
    return "\n".join(lines) + "\n"


def _files(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    files = contract.get("files") or {}
    return [
        {
            "path": entry["path"] if isinstance(entry, dict) else entry,
            "change": change,
            "artifacts": [
                *(_artifact(artifact) for artifact in _entries(entry)),
                *(_flat(_without(entry, "path", "artifacts"))),
            ],
        }
        for section, change in _CHANGES.items()
        for entry in files.get(section) or []
    ]


def _entries(entry: Any) -> list[Any]:
    return entry.get("artifacts") or [] if isinstance(entry, dict) else []


def _without(value: Any, *names: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if key not in names}


def _flat(value: Any, name: str = "") -> Iterator[str]:
    """Return a line for each value of a manifest, so that none stays unseen."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _flat(item, f"{name}.{key}" if name else str(key))
    elif isinstance(value, list):
        for item in value:
            nested = isinstance(item, (dict, list))
            yield f"{name}: {'; '.join(_flat(item)) if nested else item}"
    else:
        yield f"{name}: {value}" if name else str(value)


def _artifact(artifact: Mapping[str, Any]) -> str:
    """Return one line. What has no place in the signature follows in brackets."""
    placed = {"kind", "name"}
    owner = ""
    if artifact.get("of"):
        owner = f"{artifact['of']}."
        placed.add("of")
    text = f"{artifact.get('kind')} {owner}{artifact.get('name')}"
    if "args" in artifact:
        placed.add("args")
        arguments = []
        for item in artifact["args"] or []:
            shown = str(item.get("name"))
            if "type" in item:
                shown += f": {item['type']}"
            if "default" in item:
                shown += f" = {item['default']}"
            if rest := "; ".join(_flat(_without(item, "name", "type", "default"))):
                shown += f" [{rest}]"
            arguments.append(shown)
        text += f"({', '.join(arguments)})"
    elif artifact.get("bases"):
        placed.add("bases")
        text += f"({', '.join(artifact['bases'])})"
    for key, mark in (("returns", " -> "), ("type", ": ")):
        if artifact.get(key):
            placed.add(key)
            text += f"{mark}{artifact[key]}"
    if rest := "; ".join(_flat(_without(artifact, *placed))):
        text += f" [{rest}]"
    return text


def _command(command: Any) -> str:
    return command if isinstance(command, str) else shlex.join(map(str, command))


def _permissions(approval: Approval) -> list[str]:
    commits = (
        "MAID commits on the branch of the run without asking again."
        if approval.commits_granted
        else "MAID asks before every commit."
    )
    return [
        "Agents change files and run commands in the worktree of the run, with your "
        "user rights.",
        "MAID runs the commands above and the tests that agents write, with your user "
        "rights.",
        commits,
        "Nothing is pushed or merged.",
    ]


def _usage(events: tuple[StepEvent, ...]) -> dict[str, Any]:
    sessions = [
        event.data
        for event in events
        if event.kind is StepEventKind.RESULT and event.step == "session"
    ]
    costs = [data.get("reported_cost") for data in sessions]
    known = [cost for cost in costs if cost is not None]
    seconds = sum(
        event.data.get("duration_seconds") or 0.0
        for event in events
        if event.kind is StepEventKind.RESULT
    )
    return {
        "sessions": sum(
            event.kind is StepEventKind.INTENT and event.step == "session"
            for event in events
        ),
        "minutes": round(seconds / 60, 1),
        "reported_cost": round(sum(known), 4) if known else None,
        "sessions_without_cost": len(costs) - len(known),
    }


def _progress(store: RunStore, run_id: str) -> list[dict[str, Any]]:
    """Return the children of the approved plan with their commits, in their order."""
    try:
        approval = current_approval(store, run_id)
    except ApprovalInvalidError:
        return []
    children: list[dict[str, Any]] = []
    working = _worked_since_commit(store.events(run_id))
    for child in approval.plan.children if approval else ():
        commits = list(child_commits(store, run_id, child.slug))
        begun = bool(commits) or working
        children.append({"slug": child.slug, "commits": commits, "begun": begun})
        working = working and bool(commits)  # Only one child is in work.
    return children


def _worked_since_commit(events: Iterable[StepEvent]) -> bool:
    """Whether a session followed the last commit. The first one is of the drafts."""
    committed = worked = False
    for event in events:
        if event.kind is StepEventKind.RESULT and event.data.get("commit"):
            committed, worked = True, False
        elif event.step == "session":
            worked = committed
    return worked


def _children(run: Mapping[str, Any]) -> list[str]:
    lines = []
    for child in run["children"]:
        if child["commits"]:
            text = f"committed as {', '.join(child['commits'])}"
        else:
            text = "in work" if child["begun"] else "not begun"
        lines.append(f"{child['slug']}: {text}")
    return lines


def _next_steps(
    run_id: str, data: Mapping[str, Any], block: BlockReason | None
) -> list[str]:
    state = RunState(data["state"])
    if state in (RunState.READY, RunState.CANCELLED):
        return []
    cancel = f"maid run cancel {run_id}"
    if data["worktree"] is None or data["cancel_requested"]:
        return [cancel]
    if data["driver_running"]:
        return [f"wait, or {cancel}"]
    resume = f"maid run resume {run_id}"
    reject = f'maid run reject {run_id} --feedback "..."'
    done = data["children"] and all(item["commits"] for item in data["children"])
    if state is RunState.RUNNING and done:
        return [
            "The check of the whole run is not available yet. All children are committed "
            f"on {data['branch']}. Check them there with maid verify --profile handoff "
            f"--since {data['base_commit']}, and end the run with {cancel}."
        ]
    if block is not None:
        needed = resume_condition(block)
        if needed is ResumeCondition.FEEDBACK_GIVEN:
            resume += ' --feedback "..."'
        elif needed is ResumeCondition.HIGHER_LIMIT_CONFIRMED:
            if data["drafts_commit"]:
                return [cancel]  # The limits of an approved plan cannot be changed.
            resume += " with a higher --max-sessions, --max-minutes or --max-cost"
        return [resume, cancel]
    return {
        RunState.NEEDS_INPUT: [f'maid run answer {run_id} "..."', cancel],
        RunState.AWAITING_APPROVAL: [
            f"maid run show {run_id}",
            f"maid run approve {run_id}",
            reject,
        ],
        RunState.AWAITING_PERSON: [f"maid run accept {run_id}", reject],
    }.get(state, [resume, cancel])


def _unproven(store: RunStore, run_id: str) -> str:
    child = waiting_child(store, run_id)
    plan = load_planning(store, run_id).plan
    texts = {item.id: item.text for item in plan.criteria} if plan else {}
    lines = [
        f"- {item.criterion}: {texts.get(item.criterion)} Reason: "
        # One line, so that it cannot look like another criterion.
        + " ".join(item.reason.split())
        for item in child.unproven
        if item.criterion not in child.accepted
    ]
    return "\n".join(
        [
            f"These criteria of {child.slug} have no test. Accepting leaves them "
            "unproven. Rejecting with feedback sends them back to the test author.",
            *lines,
        ]
    )


def _weaker(store: RunStore, run_id: str) -> str:
    child = waiting_tests(store, run_id)
    rejecting = (
        "Its contract was changed. Rejecting with feedback sends the tests back to "
        "their author."
        if child.relock
        else "Rejecting with feedback brings all of its locked tests back, and the "
        "implementer goes on."
    )
    lines = []
    for item in child.changes:
        if item.kind.is_weaker:
            # One line, so that it cannot look like another change.
            reason = " ".join(item.reason.split())
            lines.append(f"- {item.path} ({item.kind.value}): {reason}")
            lines += [f"    {line}" for line in item.difference.splitlines()[1:]]
    return "\n".join(
        [
            f"These locked tests of {child.slug} became weaker or are gone. Accepting "
            f"permits that. {rejecting}",
            f"Their author says: {' '.join(child.summary.split())}",
            *lines,
        ]
    )


def _commit_question(store: RunStore, run_id: str, data: Mapping[str, Any]) -> str:
    child = waiting_commit(store, run_id)
    if child.critical:
        head = (
            f"{child.slug} changes sensitive files that the approval does not cover. "
            "Accepting adds them to the approval. Rejecting with feedback changes the "
            "contract."
        )
    else:
        head = (
            f"MAID may not commit without asking. {child.slug} passed every check and "
            f"its review. Accepting permits one commit of these files on the branch "
            f"{data['branch']}. Rejecting with feedback sends them back to the "
            "implementer."
        )
    see = (
        f"See the changes with: git -C {data['worktree']} diff HEAD. It does not show "
        "new files, so read those there."
    )
    # One line for each, so that a name cannot look like another part.
    names = [
        " ".join(path.split()) + (" (new)" if path in child.new else "")
        for path in child.critical or child.paths
    ]
    return "\n".join([head, see, *(f"- {name}" for name in names)])


def _criteria(child: Mapping[str, Any]) -> list[str]:
    return [f"{item['id']}: {item['text']}" for item in child["criteria"]]


def _limits(limits: Mapping[str, Any]) -> list[str]:
    names = {
        "attempts_per_gate": "failed attempts per check",
        "review_rounds": "review rounds",
        "max_sessions": "sessions",
        "max_minutes": "minutes",
        "max_reported_cost": "reported cost",
    }
    return [
        f"{text}: {'unlimited' if limits[key] is None else limits[key]}"
        for key, text in names.items()
    ]


def _agents(settings: Mapping[str, Any]) -> list[str]:
    lines = []
    for role, item in settings["roles"].items():
        model = item["model"] or "its own default model"
        effort = f", effort {item['effort']}" if item["effort"] else ""
        lines.append(f"{role}: {item['agent']}, {model}{effort}")
    return [*lines, f"at most {settings['session_minutes']:g} minutes per session"]


def _used(run: Mapping[str, Any]) -> str:
    cost = run["reported_cost"]
    text = f"{run['sessions']} sessions, {run['minutes']} minutes, reported cost "
    text += "unknown" if cost is None else str(cost)
    if cost is not None and run["sessions_without_cost"]:
        count = run["sessions_without_cost"]
        text += (
            f" without {count} session{'' if count == 1 else 's'} that reported none"
        )
    return text


def _listed(title: str, items: Iterable[str], indent: str = "") -> list[str]:
    found = [f"{indent}- {plain_text(item, f'{indent}  ')}" for item in items]
    return [f"{indent}{title}:", *found] if found else []


def plain_text(value: Any, indent: str = "  ") -> str:
    """Return text that does not pretend to be another part of the output.

    Agents write most of it. A control character could hide or replace lines on the
    terminal, so it is shown as its code. Later lines start with ``indent`` and a bar,
    which no line of MAID itself does.
    """
    lines = str(value if value is not None else "").strip().split("\n")
    return f"\n{indent}| ".join(_visible(line) for line in lines)


def _visible(line: str) -> str:
    return "".join(
        (
            character
            if character == "\t" or unicodedata.category(character) not in _HIDDEN
            else f"\\u{ord(character):04x}"
        )
        for character in line
    )
