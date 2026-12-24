"""What the person approved, stored so that a later change to it is noticed.

Implements the approval record in "Approval" and the rules in "States" of
``docs/plans/orchestrated-maid-runs.md``. The history of the run holds the
digest of ``approval.json``. This finds accidental and careless edits; it is not
a security boundary against a process running as the same user.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import PurePosixPath
from typing import Any

from maid_runner.core.change_assessment import (
    SensitivePathCategory,
    sensitive_path_category,
)
from maid_runner.orchestration.run_model import (
    AcceptanceCriterion,
    PlannedChild,
    RunLimits,
    RunPlan,
)
from maid_runner.orchestration.run_store import (
    RunFileMissingError,
    RunOwner,
    RunStore,
    StepEvent,
    StepEventKind,
)

_VERSION = 1
_FILE = "approval.json"
_STEP = "approval"
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_WRITABLE_SECTIONS = ("create", "edit", "scope", "delete", "snapshot")


class ApprovalError(Exception):
    """An approval is incomplete or cannot be recorded now."""


class ApprovalInvalidError(ApprovalError):
    """The stored approval is not the one that the person gave."""


class ApprovalReason(str, Enum):
    """What the person was asked to approve."""

    PLAN = "plan"
    CONTRACT_CHANGE = "contract_change"
    LIMITS = "limits"
    CRITICAL_PATHS = "critical_paths"
    EXTRA_ATTEMPTS = "extra_attempts"


# What an amendment may change, besides who approved it, when and where. An
# approval of the plan may change everything.
_AMENDABLE = {
    ApprovalReason.CONTRACT_CHANGE: {
        "plan",
        "contracts",
        "epic",
        "acknowledged_paths",
    },
    ApprovalReason.LIMITS: {"limits"},
    ApprovalReason.CRITICAL_PATHS: {"acknowledged_paths"},
    ApprovalReason.EXTRA_ATTEMPTS: set(),
}
_ALWAYS_NEW = {"reason", "approved_by", "approved_at", "terminal"}


@dataclass(frozen=True)
class ApprovedContract:
    """A copy of one manifest, as ``read_contract`` returned it.

    ``promoted_path`` is None for an epic, which is never promoted.
    ``after_promotion`` says that the copy was taken from the promoted file, so the
    changes that promotion makes are already in it.
    """

    slug: str
    draft_path: str
    promoted_path: str | None
    contract: dict[str, Any]
    after_promotion: bool = False

    def __post_init__(self) -> None:
        _require_text("slug", self.slug)
        _require_path("draft_path", self.draft_path)
        if self.promoted_path is not None:
            _require_path("promoted_path", self.promoted_path)
            # MAID names a plan lock after the file name of its manifest.
            if self.promoted_path.rpartition("/")[2] != f"{self.slug}.manifest.yaml":
                raise ApprovalError(f"{self.promoted_path!r} is not named {self.slug}")
        _require_plain("contract", self.contract)
        _require_flag("after_promotion", self.after_promotion)


@dataclass(frozen=True)
class Approval:
    """Everything one approval covers. It replaces the one before it."""

    reason: ApprovalReason
    plan: RunPlan
    contracts: tuple[ApprovedContract, ...]
    epic: ApprovedContract | None
    base_commit: str
    limits: RunLimits
    role_settings: dict[str, Any]
    setup_commands: tuple[tuple[str, ...], ...]
    check_commands: tuple[tuple[str, ...], ...]
    commits_granted: bool
    acknowledged_paths: tuple[str, ...]
    approved_by: str
    approved_at: str
    terminal: str

    def __post_init__(self) -> None:
        if not isinstance(self.reason, ApprovalReason):
            raise ApprovalError("reason must be an ApprovalReason")
        if not isinstance(self.plan, RunPlan) or not isinstance(self.limits, RunLimits):
            raise ApprovalError("an approval needs a RunPlan and RunLimits")
        if not _all(self.contracts, ApprovedContract):
            raise ApprovalError("contracts must be a tuple of ApprovedContract")
        if self.epic is not None and not isinstance(self.epic, ApprovedContract):
            raise ApprovalError("epic must be an ApprovedContract or None")
        if self.epic is not None and self.epic.promoted_path is not None:
            raise ApprovalError("an epic has no promoted path")
        if [contract.slug for contract in self.contracts] != [
            child.slug for child in self.plan.children
        ]:
            raise ApprovalError("each planned child needs its contract, in run order")
        if any(contract.promoted_path is None for contract in self.contracts):
            raise ApprovalError("the contract of a child needs its promoted path")
        if not isinstance(self.base_commit, str) or not _COMMIT.fullmatch(
            self.base_commit
        ):
            raise ApprovalError("base_commit must be a full commit ID")
        _require_plain("role_settings", self.role_settings)
        for name in ("setup_commands", "check_commands"):
            commands = getattr(self, name)
            if not isinstance(commands, tuple) or not all(
                command and _all(command, str) for command in commands
            ):
                raise ApprovalError(f"{name} must be a tuple of commands")
        _require_flag("commits_granted", self.commits_granted)
        if not _all(self.acknowledged_paths, str):
            raise ApprovalError("acknowledged_paths must be a tuple of text")
        if missing := _own_files(self.contracts, self.epic) - {
            *self.acknowledged_paths
        }:
            raise ApprovalError(f"the run's own files are missing: {sorted(missing)}")
        _require_text("approved_by", self.approved_by)
        _require_text("terminal", self.terminal)
        _require_utc(self.approved_at)


def paths_to_acknowledge(
    contracts: Iterable[ApprovedContract], epic: ApprovedContract | None = None
) -> tuple[str, ...]:
    """Return the paths that an approval of these contracts acknowledges.

    These are the run's own manifests and plan locks, and each declared path for
    which ``maid assess`` expects a person. Declared means listed in create,
    edit, scope, delete or snapshot.
    """
    contracts = tuple(contracts)
    found = _own_files(contracts, epic)
    for item in contracts:
        for path in _writable_paths(item.contract):
            if not _is_git_spelling(path):
                raise ApprovalError(f"{item.slug}: write {path!r} as git spells it")
            if _expects_person(path):
                found.add(path)
    return tuple(sorted(found))


def unacknowledged_paths(
    approval: Approval, changed_paths: Iterable[str], own_new_tests: Iterable[str]
) -> tuple[str, ...]:
    """Return changed paths that expect a person and were not acknowledged.

    ``own_new_tests`` are the test files that the comparison permitted. A path
    that cannot be judged is returned too.
    """
    known = {*approval.acknowledged_paths, *own_new_tests}
    return tuple(
        sorted(
            path
            for path in set(changed_paths)
            if path not in known and _expects_person(path)
        )
    )


def record_approval(owner: RunOwner, approval: Approval) -> None:
    """Store an approval that the person has just confirmed.

    A changed or withdrawn record cannot be amended. Only an approval of the
    whole plan can follow it, and a changed record is then discarded.
    """
    if not isinstance(approval, Approval):
        raise ApprovalError(f"{approval!r} is not an Approval")
    _require_settled(owner.store, owner.run_id)
    try:
        earlier = load_approvals(owner.store, owner.run_id)
        current = current_approval(owner.store, owner.run_id)
    except ApprovalInvalidError:
        earlier, current = (), None
    if approval.reason is not ApprovalReason.PLAN:
        _require_amendment(current, approval)
    content = _encode((*earlier, approval))
    data = {
        "action": "approved",
        "reason": approval.reason.value,
        "digest": _digest(content),
    }
    owner.record_intent(_STEP, data)
    owner.save_file(_FILE, content)
    owner.record_result(_STEP, data)


def withdraw_approval(owner: RunOwner) -> None:
    """Record that the person took the current approval back. The record stays."""
    if current_approval(owner.store, owner.run_id) is None:
        raise ApprovalError("there is no current approval to withdraw")
    data = {"action": "withdrawn"}
    owner.record_intent(_STEP, data)
    owner.record_result(_STEP, data)


def finish_interrupted_approval(owner: RunOwner) -> None:
    """Settle an approval or withdrawal that a dead driver left unfinished.

    An approval counts if its file was completely written. Otherwise it is
    recorded as abandoned, and what applied before it applies again.
    """
    pending = owner.store.pending_intent(owner.run_id)
    if pending is None or pending.step != _STEP:
        raise ApprovalError("no approval was interrupted")
    data = pending.data
    if data.get("action") == "approved":
        try:
            content = owner.store.read_file(owner.run_id, _FILE)
        except RunFileMissingError:
            content = b""
        if _digest(content) != data.get("digest"):
            data = {"action": "abandoned"}
    owner.record_result(_STEP, data)


def current_approval(store: RunStore, run_id: str) -> Approval | None:
    """Return the approval that applies now, or None without one."""
    approvals, action = _read_record(store, run_id)
    return approvals[-1] if action == "approved" else None


def load_approvals(store: RunStore, run_id: str) -> tuple[Approval, ...]:
    """Return every approval in order, once the record is known to be unchanged."""
    return _read_record(store, run_id)[0]


def _read_record(
    store: RunStore, run_id: str
) -> tuple[tuple[Approval, ...], str | None]:
    """Return every approval and the last action.

    The history is read once. A driver that writes meanwhile could otherwise make
    an older approval look current.
    """
    events = store.events(run_id)
    if events and events[-1].step == _STEP and events[-1].kind is StepEventKind.INTENT:
        raise ApprovalInvalidError("recording an approval was interrupted")
    results = _results(events)
    action = results[-1]["action"] if results else None
    digests = [
        data.get("digest") for data in results if data.get("action") == "approved"
    ]
    try:
        content = store.read_file(run_id, _FILE)
    except RunFileMissingError:
        if digests:
            raise ApprovalInvalidError(f"{_FILE} is missing") from None
        return (), action
    if not digests or _digest(content) != digests[-1]:
        raise ApprovalInvalidError(f"{_FILE} was changed after the approval")
    try:
        return _decode(content), action
    except (ApprovalError, KeyError, TypeError, ValueError) as error:
        raise ApprovalInvalidError(f"{_FILE} cannot be read: {error}") from error


def plan_to_data(plan: RunPlan) -> dict[str, Any]:
    """Return a run plan as plain JSON values."""
    return _plain(asdict(plan))


def plan_from_data(data: Mapping[str, Any]) -> RunPlan:
    """Return the run plan in ``data``. Raises ValueError if it is not one."""
    values = _fields(data, RunPlan)
    children = [_fields(child, PlannedChild) for child in _list(values["children"])]
    criteria = [
        _fields(item, AcceptanceCriterion) for item in _list(values["criteria"])
    ]
    return RunPlan(
        goal=values["goal"],
        children=tuple(
            PlannedChild(
                child["slug"],
                tuple(_list(child["depends_on"])),
                tuple(_list(child["planned_tests"])),
            )
            for child in children
        ),
        criteria=tuple(AcceptanceCriterion(**item) for item in criteria),
        assumptions=tuple(_list(values["assumptions"])),
        out_of_scope=tuple(_list(values["out_of_scope"])),
    )


def _results(events: Iterable[StepEvent]) -> list[dict[str, Any]]:
    """Return what happened to the approval, without abandoned attempts."""
    found = [
        event.data
        for event in events
        if event.step == _STEP
        and event.kind is StepEventKind.RESULT
        and event.data.get("action") != "abandoned"
    ]
    if found and found[-1].get("action") not in ("approved", "withdrawn"):
        raise ApprovalInvalidError(f"unknown approval action {found[-1]}")
    return found


def _require_settled(store: RunStore, run_id: str) -> None:
    pending = store.pending_intent(run_id)
    if pending is not None and pending.step == _STEP:
        raise ApprovalInvalidError("recording an approval was interrupted")


def _require_amendment(current: Approval | None, amended: Approval) -> None:
    if current is None:
        raise ApprovalError("there is no current approval to amend")
    allowed = _AMENDABLE[amended.reason] | _ALWAYS_NEW
    # Compared as they are stored, because in Python 1, 1.0 and True are equal.
    before, after = asdict(current), asdict(amended)
    changed = {
        name
        for name in before
        if json.dumps(before[name], sort_keys=True)
        != json.dumps(after[name], sort_keys=True)
    }
    if changed - allowed:
        raise ApprovalError(
            f"{amended.reason.value} cannot change {', '.join(sorted(changed - allowed))}"
        )


def _own_files(
    contracts: tuple[ApprovedContract, ...], epic: ApprovedContract | None
) -> set[str]:
    found = {contract.draft_path for contract in contracts}
    for contract in contracts:
        if contract.promoted_path is not None:
            found.add(contract.promoted_path)
            found.add(f".maid/plan-locks/{contract.slug}.lock.json")
    return found if epic is None else found | {epic.draft_path}


def _is_git_spelling(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        path == str(pure)
        and path == path.strip()
        and bool(pure.name)
        and not pure.root
        and ".." not in pure.parts
        and "\\" not in path
    )


def _expects_person(path: str) -> bool:
    try:
        return sensitive_path_category(path) is SensitivePathCategory.HUMAN_GATE
    except ValueError:
        return True


def _writable_paths(contract: Mapping[str, Any]) -> list[str]:
    files = contract.get("files")
    if not isinstance(files, dict):
        return []
    return [
        entry["path"]
        for section in _WRITABLE_SECTIONS
        for entry in files.get(section) or ()
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    ]


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _encode(approvals: tuple[Approval, ...]) -> bytes:
    value = {"version": _VERSION, "approvals": [asdict(item) for item in approvals]}
    return json.dumps(value, indent=2).encode() + b"\n"


def _decode(content: bytes) -> tuple[Approval, ...]:
    value = json.loads(content)
    if set(value) != {"version", "approvals"} or value["version"] != _VERSION:
        raise ValueError("unsupported version or format")
    return tuple(_approval(item) for item in value["approvals"])


def _approval(data: Any) -> Approval:
    values = _fields(data, Approval)
    epic = values["epic"]
    return Approval(
        **{
            **values,
            "reason": ApprovalReason(values["reason"]),
            "plan": plan_from_data(values["plan"]),
            "contracts": tuple(
                ApprovedContract(**_fields(item, ApprovedContract))
                for item in values["contracts"]
            ),
            "epic": (
                None
                if epic is None
                else ApprovedContract(**_fields(epic, ApprovedContract))
            ),
            "limits": RunLimits(**_fields(values["limits"], RunLimits)),
            "setup_commands": tuple(map(tuple, values["setup_commands"])),
            "check_commands": tuple(map(tuple, values["check_commands"])),
            "acknowledged_paths": tuple(values["acknowledged_paths"]),
        }
    )


def _fields(data: Any, kind: type) -> dict[str, Any]:
    names = set(kind.__dataclass_fields__)  # type: ignore[attr-defined]
    if not isinstance(data, Mapping) or set(data) != names:
        raise ValueError(f"a {kind.__name__} needs exactly {sorted(names)}")
    return dict(data)


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("expected a list")
    return value


def _all(value: Any, kind: type) -> bool:
    return isinstance(value, tuple) and all(isinstance(item, kind) for item in value)


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, allow_nan=False))


def _require_plain(name: str, value: Any) -> None:
    try:
        same = isinstance(value, dict) and _plain(value) == value
    except (TypeError, ValueError, RecursionError):
        same = False
    if not same:
        raise ApprovalError(f"{name} must be a mapping of plain JSON values")


def _require_text(name: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ApprovalError(f"{name} must be text")


def _require_path(name: str, value: Any) -> None:
    _require_text(name, value)
    if not _is_git_spelling(value):
        raise ApprovalError(f"write {name} {value!r} as git spells it")


def _require_flag(name: str, value: Any) -> None:
    if not isinstance(value, bool):
        raise ApprovalError(f"{name} must be True or False")


def _require_utc(value: Any) -> None:
    try:
        moment = datetime.fromisoformat(value)
        # Python versions differ in the other spellings that they accept.
        valid = moment.utcoffset() == timedelta(0) and moment.isoformat() == value
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ApprovalError("approved_at must be an ISO 8601 time with +00:00")
