"""The delivery report of a run, as data and as Markdown.

Implements "Delivery report" of ``docs/plans/orchestrated-maid-runs.md``. Every fact comes
from the store of the run. No model writes any of it, but it quotes what models said.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from typing import Any

from maid_runner.orchestration.agent_session import AgentRole
from maid_runner.orchestration.approval import (
    Approval,
    ApprovalInvalidError,
    current_approval,
    load_approvals,
)
from maid_runner.orchestration.child_commit import CHILD_COMMIT, load_commit
from maid_runner.orchestration.child_outcome import load_outcome
from maid_runner.orchestration.code_review import load_code_review
from maid_runner.orchestration.contract_change import load_contract_change
from maid_runner.orchestration.hardening import load_hardening
from maid_runner.orchestration.implementation import load_implementation
from maid_runner.orchestration.locked_tests import ChangeKind, load_locked_tests
from maid_runner.orchestration.planning import load_planning
from maid_runner.orchestration.run_control import load_setup
from maid_runner.orchestration.run_history import RunStep, last_gates, run_steps
from maid_runner.orchestration.run_model import RunState
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwnedError,
    RunStore,
    RunStoreError,
)
from maid_runner.orchestration.run_view import describe_run, plain_text
from maid_runner.orchestration.whole_run import load_run_check

_COPIED = (
    *("run_id", "created_at", "state", "reason", "detail", "branch", "worktree"),
    *("base_commit", "drafts_commit", "sessions", "minutes", "reported_cost"),
    "next",
)
_ATTESTATION = "attestation.json"  # As ``check_run`` stores it
_COMMANDS = "commands of MAID"
_REVIEWERS = frozenset(role.value for role in AgentRole if not role.may_write)
# From "Agent processes" of the plan, and from what a link of a criterion means.
_PROTECTION = (
    "MAID knows that the command of a linked test passed, not the result of the one test.",
    "That tests fail without the code was proven for each command, not for each "
    "criterion. Whether the test of a criterion is meaningful was judged by a model.",
    "The comparison after each session covers the worktree and its git state. It does "
    "not cover ignored files, such as environments and caches, or the rest of the "
    "machine. How far a session was kept inside depends on the CLI that ran it.",
    "Gates and hooks ran the code of agents with your user rights, outside any sandbox.",
    "If the project is MAID Runner itself, most gates ran the version that was being "
    "changed. The installed version ran only the handoff verify.",
)


def describe_report(store: RunStore, run_id: str) -> dict[str, Any]:
    """Return what a run delivered and what is known about it, as plain JSON values.

    It also works for a run that is not ready, and says so. Raises RunStoreError if the
    run cannot be read, and RunControlError if its start was interrupted.
    """
    run = describe_run(store, run_id)
    load_setup(store, run_id)
    steps = run_steps(store.events(run_id))
    planning = load_planning(store, run_id)
    try:
        approval = current_approval(store, run_id)
        approvals = load_approvals(store, run_id)
        unreadable = ""
    except ApprovalInvalidError as error:
        approval, approvals, unreadable = None, (), str(error)
    children = [
        _child(store, run_id, child["slug"], steps, bool(child["reopened"]))
        for child in run["children"]
    ]
    whole = _whole_run(store, run_id)
    in_work = [i for i in children if not i["commits"] or i["reopened"]]
    wrote, gates = _gates_since_commit(steps)
    if approval and not wrote and all(child["commits"] for child in children):
        whole["gates"] = gates
    elif in_work:
        in_work[0]["open_gates"] = gates
    plan = approval.plan if approval else None
    report: dict[str, Any] = {
        **{key: run[key] for key in _COPIED},
        # Who was killed told no cost, so a session without a result counts too.
        "sessions_without_cost": sum(
            (step.result or {}).get("reported_cost") is None
            for step in steps
            if step.name == "session"
        ),
        "requests": [
            {"kind": item.kind.value, "text": item.text} for item in planning.inputs
        ],
        "goal": plan.goal if plan else None,
        "out_of_scope": list(plan.out_of_scope) if plan else [],
        "criteria": _criteria(store, run_id, approval, children),
        "children": children,
        "whole_run": whole,
        "commits": _commits(steps),
        "reviews": _reviews(steps),
        "plan_remarks": list(planning.remarks),
        "approvals": _approvals(approvals, steps),
        "decisions": _decisions(steps),
        "usage": _usage(steps),
        "attestation": None,
        "records": str(store.folder(run_id)),
    }
    problem = "none is made before the run is ready"
    try:
        stored = json.loads(store.read_file(run_id, _ATTESTATION))
        if "problem" in stored:
            problem = stored["problem"] or "the reason is unknown"
        else:
            problem, report["attestation"] = "", stored
    except RunFileMissingError:
        pass
    except (AttributeError, ValueError) as error:
        raise RunStoreError(
            f"run '{run_id}': corrupt {_ATTESTATION}: {error}"
        ) from error
    if report["state"] != RunState.READY.value:
        # A run can go on after it was made, for example if the driver died just then.
        problem, report["attestation"] = "none is made before the run is ready", None
    if report["attestation"]:
        path = store.folder(run_id) / _ATTESTATION
        report["next"].append(f"maid verify --delivered <branch> --attestation {path}")
    has_checks = bool(load_setup(store, run_id).driver.checks)
    report["not_verified"] = _not_verified(report, problem, has_checks)
    if unreadable:
        text = (
            "The approvals cannot be read, so the plan, its criteria and what a person"
        )
        report["not_verified"].append(f"{text} permitted are not shown: {unreadable}")
    report["limits_of_protection"] = list(_PROTECTION)
    return report


def save_report(store: RunStore, run_id: str) -> dict[str, Any]:
    """Return the report, and store it as ``report.json`` and ``report.md``.

    While a driver works on the run nothing is stored, because its next step makes the
    report old anyway.
    """
    # Made first, because whoever owns a run looks like a driver that works on it.
    before = store.events(run_id), store.load(run_id)
    report = describe_report(store, run_id)
    try:
        with store.own(run_id) as owner:
            if before != (store.events(run_id), store.load(run_id)):
                return report  # A driver has just stored or will store a newer one.
            data = json.dumps(report, indent=2).encode()
            owner.save_file("report.json", data + b"\n")
            text = render_report(report).encode(errors="backslashreplace")
            owner.save_file("report.md", text)
    except RunOwnedError:
        pass
    return report


def _child(
    store: RunStore, run_id: str, slug: str, steps: list[RunStep], reopened: bool
) -> dict[str, Any]:
    """Return what is known about one child.

    ``gates`` are those of its last commit, and ``open_gates`` judged what is not
    committed yet.
    """
    made = [
        number
        for number, step in enumerate(steps)
        if step.name == CHILD_COMMIT and step.commit and step.data["child"] == slug
    ]
    tests = load_hardening(store, run_id, slug)
    changed = load_locked_tests(store, run_id, slug)
    review = load_code_review(store, run_id, slug)
    contract = load_contract_change(store, run_id, slug)
    outcome = load_outcome(store, run_id, slug)
    put_back = dict(contract.dropped)
    return {
        "slug": slug,
        "commits": [steps[number].commit for number in made],
        "reopened": reopened,
        "gates": [asdict(i) for i in last_gates(steps[: made[-1]])] if made else [],
        "open_gates": [],
        "lock_revisions": [
            {"at": step.at, "form": step.data["form"], "reason": step.data["reason"]}
            for step in steps
            # One that was interrupted follows once more.
            if step.name == "lock_revision" and (step.result or {}).get("child") == slug
        ],
        "test_changes": [
            {"path": item.path, "kind": item.kind.value, "reason": item.reason}
            for item in changed.settled
        ],
        "untestable": [
            {"path": item.path, "reason": item.reason} for item in changed.untestable
        ],
        "contract_gaps": list(contract.settled),
        "withdrawn_gaps": list(contract.withdrawn),
        "put_back_files": sorted(put_back),
        "put_back_copy": contract.kept or None,
        "remarks": {
            "code": list(review.remarks),
            "tests": list(dict.fromkeys((*tests.remarks, *changed.remarks))),
            "contract": list(contract.remarks),
        },
        "notes": list(load_implementation(store, run_id, slug).notes),
        "index_problem": outcome.index_problem or None,
        "hidden_lock": load_commit(store, run_id, slug).hidden or None,
    }


def _criteria(
    store: RunStore,
    run_id: str,
    approval: Approval | None,
    children: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    finished = {i["slug"] for i in children if i["commits"] and not i["reopened"]}
    found = []
    for item in approval.plan.criteria if approval else ():
        tests = load_hardening(store, run_id, item.child)
        links = [link for link in tests.links if link.criterion == item.id]
        if links:
            status = "proven" if item.child in finished else "not judged yet"
        elif item.id in tests.accepted:
            status = "accepted without a test"
        else:
            status = "open"
        reasons = [i.reason for i in tests.unproven if i.criterion == item.id]
        found.append(
            {
                "id": item.id,
                "child": item.child,
                "text": item.text,
                "status": status,
                "tests": [
                    {"path": i.path, "test": i.test, "command": i.command}
                    for i in links
                ],
                "reason": reasons[-1] if reasons and not links else None,
            }
        )
    return found


def _gates_since_commit(steps: list[RunStep]) -> tuple[bool, list[dict[str, Any]]]:
    """Return what judged the files since the last commit, and if a writer worked.

    A gate counts no more once another writer has started after it.
    """
    since = 1 + max((n for n, step in enumerate(steps) if step.commit), default=-1)
    writers = [
        number
        for number, step in enumerate(steps)
        if number >= since
        and step.name == "session"
        and step.data["role"] not in _REVIEWERS
    ]
    start = writers[-1] if writers else since
    return bool(writers), [asdict(gate) for gate in last_gates(steps[start:])]


def _whole_run(store: RunStore, run_id: str) -> dict[str, Any]:
    """Return the check of everything. Its gates are known only with the children."""
    record = load_run_check(store, run_id)
    return {
        "gates": [],
        "rounds": record.rounds,
        "remarks": list(record.remarks),
        "epic": record.epic or None,
    }


def _commits(steps: list[RunStep]) -> list[dict[str, Any]]:
    return [
        {
            "commit": step.commit,
            "at": step.at,
            "content": step.data.get("child", "the approved drafts"),
            "files": sorted(step.data.get("files", ())),
        }
        for step in steps
        if step.commit
    ]


def _reviews(steps: list[RunStep]) -> list[dict[str, Any]]:
    """Return the verdict of every review, also of those that found something."""
    found = []
    for step in steps:
        if step.name != "session" or step.data["role"] not in _REVIEWERS:
            continue
        result = (step.result or {}).get("result")
        findings = result.get("findings") if isinstance(result, dict) else None
        blocking = advisory = None
        if isinstance(findings, list):
            blocking = sum(bool(item.get("blocking")) for item in findings)
            advisory = len(findings) - blocking
        found.append(
            {
                "at": step.at,
                "role": step.data["role"],
                "blocking": blocking,
                "advisory": advisory,
                "contract_gap": bool(result and result.get("contract_gap")),
            }
        )
    return found


def _approvals(
    approvals: Iterable[Approval], steps: list[RunStep]
) -> list[dict[str, Any]]:
    withdrawn: list[bool] = []
    for step in steps:
        action = (step.result or {}).get("action") if step.name == "approval" else None
        if action == "approved":
            withdrawn.append(False)
        elif action == "withdrawn":
            withdrawn[-1] = True
    found: list[dict[str, Any]] = []
    old: dict[str, Any] = {}
    for item, taken_back in zip(approvals, withdrawn):
        own = set()  # The manifests and locks of the run itself
        for contract in (*item.contracts, *([item.epic] if item.epic else [])):
            own |= {contract.draft_path, contract.promoted_path}
            own.add(f".maid/plan-locks/{contract.slug}.lock.json")
        found.append(
            {
                "reason": item.reason.value,
                "by": item.approved_by,
                "at": item.approved_at,
                "terminal": item.terminal,
                "commits_granted": item.commits_granted,
                "withdrawn": taken_back,
                "sensitive_paths": [i for i in item.acknowledged_paths if i not in own],
                "changed_contracts": [
                    i.slug
                    for i in item.contracts
                    if old and old.get(i.slug) != i.contract
                ],
            }
        )
        old = {i.slug: i.contract for i in item.contracts}
    return found


def _decisions(steps: list[RunStep]) -> list[dict[str, Any]]:
    """Return what the person decided while the run waited for them."""
    found: list[dict[str, Any]] = []
    accepted: RunStep | None = None
    for step in steps:
        if step.name not in ("accept", "decision") or "stop" not in (step.result or {}):
            continue  # An interrupted decision was made again.
        if step.name == "accept":
            accepted = step
            if step.data["stop"] != "drafts_commit":
                continue
        data = step.data
        by = accepted if accepted and accepted.data["stop"] == data["stop"] else None
        agreed = data.get("accepted", True)
        about = [*data.get("criteria", ()), *data.get("changes", ())]
        found.append(
            {
                "at": step.at,
                "stop": data["stop"],
                "child": data.get("child"),
                "accepted": agreed,
                "by": by.data["by"] if by and agreed else None,
                "terminal": by.data["terminal"] if by and agreed else None,
                "about": [i.get("criterion") or i.get("path") for i in about]
                or list(data.get("critical", ())),
                "feedback": data.get("feedback"),
            }
        )
        accepted = None
    return found


def _usage(steps: list[RunStep]) -> list[dict[str, Any]]:
    """Return what the sessions of each role used, and then the commands."""
    roles: dict[str, list[RunStep]] = {}
    for step in steps:
        if step.name == "session":
            roles.setdefault(step.data["role"], []).append(step)
    found = []
    for role, sessions in roles.items():
        results = [step.result or {} for step in sessions]
        costs = [
            i["reported_cost"] for i in results if i.get("reported_cost") is not None
        ]
        turns = [i["turns"] for i in results if i.get("turns") is not None]
        models = [i.get("reported_model") for i in results]
        found.append(
            {
                "role": role,
                "times": len(sessions),
                "turns": sum(turns) if turns else None,
                "sessions_without_turns": len(results) - len(turns),
                "minutes": _minutes(results),
                "reported_cost": round(sum(costs), 4) if costs else None,
                "models": sorted({name for name in models if name}),
            }
        )
    commands = [step.result or {} for step in steps if step.name == "command"]
    found.append(
        {
            "role": _COMMANDS,
            "times": len(commands),
            "turns": None,
            "sessions_without_turns": 0,
            "minutes": _minutes(commands),
            "reported_cost": None,
            "models": [],
        }
    )
    return found


def _minutes(results: list[dict[str, Any]]) -> float:
    return round(sum(i.get("duration_seconds") or 0.0 for i in results) / 60, 1)


def _not_verified(
    report: Mapping[str, Any], attestation: str, has_checks: bool
) -> list[str]:
    """Return everything that was skipped, is unknown or was not verified."""
    found = []
    if report["state"] != RunState.READY.value:
        found.append("The run is not ready. This is only what is known so far.")
    if not report["whole_run"]["gates"]:
        found.append("No gate has judged the whole run as it is now.")
    judged = [("the whole run", report["whole_run"]["gates"])]
    judged += [(i["slug"], [*i["gates"], *i["open_gates"]]) for i in report["children"]]
    for name, gates in judged:
        for gate in gates:
            if gate["exit_code"] != 0:
                end = (
                    "did not run to its end" if gate["exit_code"] is None else "failed"
                )
                found.append(f"A gate of {name} {end}: {gate['command']}")
        if not all(gate["commit"] for gate in gates):
            found.append(f"The commit that gates of {name} started on is unknown.")
    for item in report["criteria"]:
        if item["status"] != "proven":
            found.append(f"{item['id']} is {item['status']}: {item['text']}")
    if not has_checks:
        found.append(
            "The project names no checks of its own under orchestration.checks, so only "
            "MAID and the tests judged the code."
        )
    if missing := report["sessions_without_cost"]:
        found.append(
            f"The cost of {missing} of {report['sessions']} sessions is unknown."
        )
    for item in report["usage"]:
        if missing := item["sessions_without_turns"]:
            total = f"{item['times']} sessions as {item['role']}"
            found.append(f"The turns of {missing} of {total} are unknown.")
    for child in report["children"]:
        slug = child["slug"]
        if child["open_gates"]:
            found.append(
                f"{slug}: gates without a commit judged the files as they were then. A "
                "hook, a gate or a person can have changed files since."
            )
        if text := child["index_problem"]:
            found.append(f"{slug}: the index of Outcomes was not refreshed: {text}")
        if path := child["hidden_lock"]:
            found.append(f"{slug}: git ignores {path}, so no commit holds this lock.")
        for item in child["test_changes"]:
            if ChangeKind(item["kind"]).is_weaker:
                found.append(
                    f"{slug}: a locked test was {item['kind']}, and a person permitted "
                    f"it: {item['path']}: {item['reason']}"
                )
        for item in child["untestable"]:
            found.append(f"{slug}: no failing test was possible: {item['reason']}")
    paths = {
        path
        for item in report["approvals"]
        for path in item["sensitive_paths"]
        if not item["withdrawn"]
    }
    if paths:
        listed = ", ".join(sorted(paths))
        found.append(f"A person permitted changes of sensitive files: {listed}")
    epic = report["whole_run"]["epic"]
    if epic and epic != "consumed":
        found.append(f"The epic was not marked as consumed: {epic}")
    if attestation:
        found.append(f"There is no attestation for maid verify: {attestation}")
    return found


def render_report(report: Mapping[str, Any]) -> str:
    """Return the text of :func:`describe_report` as Markdown.

    What agents wrote stays on its line and cannot add headings, links or images.
    """
    state = report["state"] + (f" ({report['reason']})" if report["reason"] else "")
    lines = [f"# Report of run {report['run_id']}: {state}", ""]
    if report["detail"]:
        lines += [f"Why: {_text(report['detail'])}", ""]
    lines += _section(
        "What was requested",
        [f"{item['kind']}: {_text(item['text'])}" for item in report["requests"]],
    )
    if report["goal"]:
        lines += _section("What was planned", [_text(report["goal"])])
    lines += _section("Not included", map(_text, report["out_of_scope"]))
    lines += _section("Acceptance criteria", _criterion_lines(report["criteria"]))
    lines += _section(
        "Skipped, unknown or not verified",
        map(_text, report["not_verified"] or ["Nothing that the run knows of."]),
    )
    lines += _section(
        "Branch and commits",
        [
            f"branch {_code(report['branch'])}, from {_code(report['base_commit'])}",
            *(
                f"{_code(item['commit'])}: {_text(item['content'])}"
                + "".join(f"\n  - {_code(path)}" for path in item["files"])
                for item in report["commits"]
            ),
        ],
    )
    for child in report["children"]:
        lines += _section(f"Child {_text(child['slug'])}", _child_lines(child))
    whole = report["whole_run"]
    lines += _section(
        "Whole run",
        [
            *_gate_lines(whole["gates"], "on"),
            *(f"remark: {_text(text)}" for text in whole["remarks"]),
        ],
    )
    lines += _section(
        "Reviews",
        [
            *map(_review_line, report["reviews"]),
            *(f"remark about the plan: {_text(i)}" for i in report["plan_remarks"]),
        ],
    )
    lines += _section(
        "Approvals and decisions",
        [
            *map(_approval_line, report["approvals"]),
            *map(_decision_line, report["decisions"]),
        ],
    )
    cost = report["reported_cost"]
    lines += _section(
        "Time and cost",
        [
            f"{report['sessions']} sessions, {report['minutes']} minutes, reported "
            f"cost {'unknown' if cost is None else cost}",
            *map(_usage_line, report["usage"]),
        ],
    )
    lines += _section("Limits of the protection", report["limits_of_protection"])
    lines += _section(
        "Next",
        [
            *map(_code, report["next"]),
            f"prompts, output and records: {_code(report['records'])}",
        ],
    )
    return "\n".join(lines).rstrip("\n") + "\n"


def _section(title: str, items: Iterable[str]) -> list[str]:
    found = [f"- {item}" for item in items]
    return [f"## {title}", "", *found, ""] if found else []


def _criterion_lines(criteria: Iterable[Mapping[str, Any]]) -> list[str]:
    found = []
    for item in criteria:
        text = f"**{_text(item['id'])}, {item['status']}**: {_text(item['text'])}"
        if item["reason"]:
            text += f"\n  - no test, because: {_text(item['reason'])}"
        for test in item["tests"]:
            name = _code(f"{test['path']}: {test['test']}")
            text += f"\n  - {name}, run by {_code(test['command'])}"
        found.append(text)
    return found


def _child_lines(child: Mapping[str, Any]) -> list[str]:
    if child["commits"]:
        state = f"committed as {', '.join(map(_code, child['commits']))}"
    else:
        state = "not committed"
    lines = [state + (", and in work again" if child["reopened"] else "")]
    # The commit came after its gates, with the files that they judged.
    lines += _gate_lines(child["gates"], "on the files after")
    lines += [
        f"not committed yet: {line}"
        for line in _gate_lines(child["open_gates"], "on the files after")
    ]
    lines += [f"contract changed: {_text(i)}" for i in child["contract_gaps"]]
    lines += [f"reported, but withdrawn: {_text(i)}" for i in child["withdrawn_gaps"]]
    lines += [
        f"locked test {item['kind']}: {_code(item['path'])}: {_text(item['reason'])}"
        for item in child["test_changes"]
    ]
    lines += [
        f"lock revised ({_text(item['form'])}): {_text(item['reason'])}"
        for item in child["lock_revisions"]
    ]
    if child["put_back_files"]:
        text = f"put back: {', '.join(map(_code, child['put_back_files']))}"
        if child["put_back_copy"]:
            text += f", with a copy in {_code(child['put_back_copy'])}"
        lines.append(text)
    for source, remarks in child["remarks"].items():
        lines += [f"remark about the {source}: {_text(text)}" for text in remarks]
    return lines + [
        f"note of the implementer: {_text(text)}" for text in child["notes"]
    ]


def _gate_lines(gates: Iterable[Mapping[str, Any]], where: str) -> list[str]:
    return [
        f"{_code(item['command'])}: "
        + (
            "did not run to its end"
            if item["exit_code"] is None
            else f"exit code {item['exit_code']}"
        )
        + f", {where} {_code(item['commit']) if item['commit'] else 'an unknown commit'}"
        + (", together with the Outcome" if item["final"] else "")
        for item in gates
    ]


def _review_line(item: Mapping[str, Any]) -> str:
    if item["blocking"] is None:
        verdict = "no verdict"
    else:
        verdict = f"{item['blocking']} blocking, {item['advisory']} advisory"
    gap = ", and a gap in the contract" if item["contract_gap"] else ""
    return f"{item['at']} {_text(item['role'])}: {verdict}{gap}"


def _approval_line(item: Mapping[str, Any]) -> str:
    text = f"{_text(item['at'])} approved ({item['reason']}) by {_text(item['by'])}"
    text += ", commits " + ("permitted" if item["commits_granted"] else "not permitted")
    if item["changed_contracts"]:
        text += f", changed: {', '.join(map(_text, item['changed_contracts']))}"
    return text + (", taken back later" if item["withdrawn"] else "")


def _decision_line(item: Mapping[str, Any]) -> str:
    text = f"{item['at']} {item['stop']}: "
    text += "accepted" if item["accepted"] else "refused"
    if item["accepted"]:
        text += f" by {_text(item['by'] or 'somebody unknown')}"
        text += f" at {_text(item['terminal'])}" if item["terminal"] else ""
    if item["child"]:
        text += f", for {_text(item['child'])}"
    if item["about"]:
        text += f": {', '.join(map(_code, item['about']))}"
    return text + (
        f". They said: {_text(item['feedback'])}" if item["feedback"] else ""
    )


def _usage_line(item: Mapping[str, Any]) -> str:
    text = f"{_text(item['role'])}: {item['times']} times, {item['minutes']} minutes"
    if item["role"] != _COMMANDS:
        turns, cost = item["turns"], item["reported_cost"]
        text += f", turns {'unknown' if turns is None else turns}"
        text += f", cost {'unknown' if cost is None else cost}"
    return text + (
        f", {', '.join(map(_text, item['models']))}" if item["models"] else ""
    )


def _text(value: Any) -> str:
    """Return text on one line that Markdown cannot take for anything else.

    No link, image, HTML, code, heading or list can begin in it.
    """
    shown = re.sub(r"([\\`<\[*~])", r"\\\1", _line(value))
    # Some viewers make links of bare addresses.
    shown = re.sub(r"(?i)(:(?=//)|www(?=\.))", r"\1\\", shown)
    shown = re.sub(r"(?<![^\W_])_|_(?![^\W_])", r"\_", shown)
    return re.sub(r"^(\d+(?=[.)])|)([-+=>#~|.)])", r"\1\\\2", shown)


def _line(value: Any) -> str:
    return plain_text(" ".join(str(value).split()))


def _code(value: Any) -> str:
    """Return a path or a command as code, whatever it holds."""
    shown = _line(value)
    fence = "`" * (1 + max(map(len, re.findall("`+", shown)), default=0))
    space = " " if "`" in shown else ""
    return f"{fence}{space}{shown}{space}{fence}"
