"""Behavioral contract for the stored approval record (136-03c)."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import sys
from dataclasses import FrozenInstanceError, replace

import pytest

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.orchestration.approval import ApprovalReason
except ModuleNotFoundError:
    pass

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs flock")

CONTRACT = {
    "goal": "Add rate limiting",
    "files": {
        "create": [{"path": "src/limit.py", "artifacts": []}],
        "edit": [
            {"path": "src/auth/session.py", "artifacts": []},
            {"path": "Makefile", "artifacts": []},
        ],
        "scope": [{"path": "db/migrations/0001.sql", "reason": "x"}],
        "delete": [{"path": "src/security/old.py"}],
        "snapshot": [{"path": "src/acl.py", "artifacts": []}],
        "read": ["src/oauth.py"],
    },
}


def _plan(**changes):
    from maid_runner.orchestration.run_model import (
        AcceptanceCriterion,
        PlannedChild,
        RunPlan,
    )

    plan = RunPlan(
        goal="Limit requests",
        children=(
            PlannedChild("add-limit", (), ("The sixth request is refused.",)),
            PlannedChild("show-limit", ("add-limit",), ("The header is sent.",)),
        ),
        criteria=(
            AcceptanceCriterion("AC1", "A sixth request is refused.", "add-limit"),
            AcceptanceCriterion("AC2", "Clients see the limit.", "show-limit"),
        ),
        assumptions=("One server.",),
        out_of_scope=(),
    )
    return replace(plan, **changes)


def _contract(slug, **changes):
    from maid_runner.orchestration.approval import ApprovedContract

    contract = ApprovedContract(
        slug=slug,
        draft_path=f"manifests/drafts/{slug}.manifest.yaml",
        promoted_path=f"manifests/{slug}.manifest.yaml",
        contract=CONTRACT,
        after_promotion=False,
    )
    return replace(contract, **changes)


def _epic():
    from maid_runner.orchestration.approval import ApprovedContract

    path = "manifests/drafts/limits.epic.yaml"
    return ApprovedContract("limits", path, None, {"goal": "Epic"})


OWN_FILES = (
    ".maid/plan-locks/add-limit.lock.json",
    ".maid/plan-locks/show-limit.lock.json",
    "manifests/add-limit.manifest.yaml",
    "manifests/drafts/add-limit.manifest.yaml",
    "manifests/drafts/limits.epic.yaml",
    "manifests/drafts/show-limit.manifest.yaml",
    "manifests/show-limit.manifest.yaml",
)


def _approval(**changes):
    from maid_runner.orchestration.approval import Approval
    from maid_runner.orchestration.run_model import RunLimits

    approval = Approval(
        reason=ApprovalReason.PLAN,
        plan=_plan(),
        contracts=(_contract("add-limit"), _contract("show-limit")),
        epic=_epic(),
        base_commit="a" * 40,
        limits=RunLimits(max_sessions=9, max_reported_cost=2.5),
        role_settings={"implementer": {"agent": "claude", "model": None}},
        setup_commands=(("uv", "sync"),),
        check_commands=(("ruff", "check", "."), ("mypy",)),
        commits_granted=True,
        acknowledged_paths=(*OWN_FILES, "src/auth/session.py"),
        approved_by="ada",
        approved_at="2026-12-24T10:00:00+00:00",
        terminal="/dev/pts/3",
    )
    return replace(approval, **changes)


@pytest.fixture
def store(tmp_path):
    from maid_runner.orchestration.run_store import RunStore

    store = RunStore(tmp_path / "maid-runs")
    store.create("r1")
    return store


def _record(store, *approvals):
    from maid_runner.orchestration.approval import record_approval

    with store.own("r1") as owner:
        for approval in approvals:
            record_approval(owner, approval)


def _record_path(tmp_path):
    return tmp_path / "maid-runs" / "r1" / "approval.json"


def test_recorded_approval_is_current_and_complete_for_another_reader(tmp_path, store):
    from maid_runner.orchestration.approval import current_approval, load_approvals
    from maid_runner.orchestration.run_store import RunStore

    assert current_approval(store, "r1") is None
    assert load_approvals(store, "r1") == ()

    approval = _approval()
    _record(store, approval)
    read = current_approval(RunStore(tmp_path / "maid-runs"), "r1")

    assert read == approval
    assert read.reason is ApprovalReason.PLAN
    assert (read.plan, read.limits) == (approval.plan, approval.limits)
    assert [item.slug for item in read.contracts] == ["add-limit", "show-limit"]
    assert read.contracts[0].contract == CONTRACT
    assert read.contracts[0].after_promotion is False
    assert read.contracts[0].draft_path == "manifests/drafts/add-limit.manifest.yaml"
    assert read.contracts[0].promoted_path == "manifests/add-limit.manifest.yaml"
    assert (read.epic.contract, read.epic.promoted_path) == ({"goal": "Epic"}, None)
    assert (read.base_commit, read.commits_granted) == ("a" * 40, True)
    assert read.role_settings["implementer"]["agent"] == "claude"
    assert read.setup_commands == (("uv", "sync"),)
    assert read.check_commands == (("ruff", "check", "."), ("mypy",))
    assert read.acknowledged_paths == (*OWN_FILES, "src/auth/session.py")
    assert (read.approved_by, read.terminal) == ("ada", "/dev/pts/3")
    assert read.approved_at == "2026-12-24T10:00:00+00:00"
    with pytest.raises(FrozenInstanceError):
        read.commits_granted = False


def test_run_without_an_epic_can_be_approved(store):
    from maid_runner.orchestration.approval import current_approval

    _record(store, _approval(epic=None))

    assert current_approval(store, "r1").epic is None


def test_stored_format_is_fixed(store):
    from maid_runner.orchestration.approval import withdraw_approval

    _record(store, _approval())
    content = store.read_file("r1", "approval.json")
    with store.own("r1") as owner:
        withdraw_approval(owner)

    approved = {
        "action": "approved",
        "reason": "plan",
        "digest": hashlib.sha256(content).hexdigest(),
    }
    withdrawn = {"action": "withdrawn"}
    assert [(e.kind.value, e.step, e.data) for e in store.events("r1")] == [
        ("intent", "approval", approved),
        ("result", "approval", approved),
        ("intent", "approval", withdrawn),
        ("result", "approval", withdrawn),
    ]
    value = json.loads(content)
    assert (set(value), value["version"]) == ({"version", "approvals"}, 1)
    (saved,) = value["approvals"]
    assert saved["reason"] == "plan"
    assert saved["contracts"][0]["contract"] == CONTRACT


def _amended(reason, **changes):
    return _approval(
        reason=reason,
        approved_by="grace",
        approved_at="2026-12-25T10:00:00+00:00",
        terminal="/dev/pts/4",
        **changes,
    )


def test_amendment_replaces_the_current_approval_and_keeps_the_history(store):
    from maid_runner.orchestration.approval import current_approval, load_approvals
    from maid_runner.orchestration.run_model import RunLimits

    first = _approval()
    changed = _amended(
        ApprovalReason.CONTRACT_CHANGE,
        plan=_plan(goal="Limit all requests"),
        contracts=(
            _contract("add-limit", contract={"goal": "New"}, after_promotion=True),
            _contract("show-limit"),
        ),
        epic=replace(_epic(), contract={"goal": "New epic"}),
        acknowledged_paths=(*OWN_FILES, "src/oauth.py"),
    )
    limits = replace(changed, reason=ApprovalReason.LIMITS, limits=RunLimits())
    critical = replace(
        limits,
        reason=ApprovalReason.CRITICAL_PATHS,
        acknowledged_paths=(*OWN_FILES, "src/oauth.py", "src/acl.py"),
    )
    attempts = replace(critical, reason=ApprovalReason.EXTRA_ATTEMPTS)
    _record(store, first, changed, limits, critical, attempts)

    assert load_approvals(store, "r1") == (first, changed, limits, critical, attempts)
    assert current_approval(store, "r1") == attempts
    assert [reason.value for reason in ApprovalReason] == [
        "plan",
        "contract_change",
        "limits",
        "critical_paths",
        "extra_attempts",
    ]


def _other_values():
    from maid_runner.orchestration.run_model import RunLimits

    return {
        "plan": _plan(goal="Another goal"),
        "contracts": (_contract("add-limit", contract={}), _contract("show-limit")),
        "epic": None,
        "base_commit": "b" * 40,
        "limits": RunLimits(),
        "role_settings": {},
        "setup_commands": (),
        "check_commands": (),
        "commits_granted": False,
        "acknowledged_paths": OWN_FILES,
    }


def test_amendment_can_change_only_what_its_reason_covers(store):
    from maid_runner.orchestration.approval import (
        ApprovalError,
        load_approvals,
        record_approval,
    )

    allowed = {
        ApprovalReason.CONTRACT_CHANGE: {
            *("plan", "contracts", "epic", "acknowledged_paths")
        },
        ApprovalReason.LIMITS: {"limits"},
        ApprovalReason.CRITICAL_PATHS: {"acknowledged_paths"},
        ApprovalReason.EXTRA_ATTEMPTS: set(),
    }
    _record(store, _approval())
    with store.own("r1") as owner:
        for reason, names in allowed.items():
            for name, value in _other_values().items():
                if name not in names:
                    with pytest.raises(ApprovalError, match=name):
                        record_approval(owner, _amended(reason, **{name: value}))

    assert load_approvals(store, "r1") == (_approval(),)
    everything = _approval(**_other_values())
    _record(store, everything)
    assert load_approvals(store, "r1") == (_approval(), everything)


@pytest.mark.parametrize(
    "damage",
    [
        lambda path: path.write_bytes(path.read_bytes().replace(b"ada", b"eve")),
        lambda path: path.write_bytes(path.read_bytes() + b"\n"),
        lambda path: path.write_bytes(b""),
        lambda path: path.unlink(),
    ],
)
def test_changed_record_is_refused_and_only_a_new_plan_approval_replaces_it(
    tmp_path, store, damage
):
    from maid_runner.orchestration.approval import (
        ApprovalError,
        ApprovalInvalidError,
        current_approval,
        load_approvals,
    )

    _record(store, _approval(), _approval(reason=ApprovalReason.LIMITS))
    damage(_record_path(tmp_path))

    for read in (current_approval, load_approvals):
        with pytest.raises(ApprovalInvalidError, match="approval.json"):
            read(store, "r1")
    for reason in list(ApprovalReason)[1:]:
        with pytest.raises(ApprovalError, match="no current approval"):
            _record(store, _approval(reason=reason))

    new = _approval(approved_by="grace")
    _record(store, new)
    # The changed record is discarded, not continued.
    assert load_approvals(store, "r1") == (new,)


def test_older_genuine_record_is_not_accepted_again(tmp_path, store):
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
    )

    _record(store, _approval())
    older = _record_path(tmp_path).read_bytes()
    _record(store, _approval(reason=ApprovalReason.LIMITS))
    _record_path(tmp_path).write_bytes(older)

    with pytest.raises(ApprovalInvalidError):
        current_approval(store, "r1")


def test_record_copied_from_another_run_is_refused(store):
    from maid_runner.orchestration.approval import ApprovalInvalidError, load_approvals

    _record(store, _approval())
    copied = store.read_file("r1", "approval.json")
    store.create("r2")
    with store.own("r2") as owner:
        owner.save_file("approval.json", copied)

    with pytest.raises(ApprovalInvalidError):
        load_approvals(store, "r2")


def test_amendment_cannot_swap_values_that_only_python_calls_equal(store):
    from maid_runner.orchestration.approval import ApprovalError

    def amended(sandbox, flag, reason=ApprovalReason.EXTRA_ATTEMPTS):
        first = _contract("add-limit", contract={"flag": flag})
        return _approval(
            reason=reason,
            role_settings={"sandbox": sandbox},
            contracts=(first, _contract("show-limit")),
        )

    _record(store, amended(1, 1, ApprovalReason.PLAN))

    for sandbox, flag in ((True, 1), (1.0, 1), (1, True)):
        with pytest.raises(ApprovalError, match="cannot change"):
            _record(store, amended(sandbox, flag))
    _record(store, amended(1, 1))


@pytest.mark.parametrize("call", range(1, 9))
def test_reader_never_gets_a_withdrawn_approval_while_a_driver_writes(
    tmp_path, store, call
):
    """A driver records another approval just before the reader's n-th access."""
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
        withdraw_approval,
    )
    from maid_runner.orchestration.run_store import RunStore

    _record(store, _approval())
    with store.own("r1") as owner:
        withdraw_approval(owner)
    count = 0

    class Reader(RunStore):
        def _count(self):
            nonlocal count
            count += 1
            if count == call:
                _record(store, _approval(approved_by="grace"))

        def events(self, run_id):
            self._count()
            return super().events(run_id)

        def pending_intent(self, run_id):
            self._count()
            return super().pending_intent(run_id)

        def read_file(self, run_id, name):
            self._count()
            return super().read_file(run_id, name)

    try:
        read = current_approval(Reader(tmp_path / "maid-runs"), "r1")
    except ApprovalInvalidError:
        read = None

    assert read is None or read.approved_by == "grace"


def test_withdrawn_approval_is_not_current_until_the_plan_is_approved_again(store):
    from maid_runner.orchestration.approval import (
        ApprovalError,
        current_approval,
        load_approvals,
        withdraw_approval,
    )

    first, second = _approval(), _approval(approved_by="grace")
    _record(store, first)
    with store.own("r1") as owner:
        withdraw_approval(owner)

    assert current_approval(store, "r1") is None
    assert load_approvals(store, "r1") == (first,)
    with pytest.raises(ApprovalError, match="no current approval"):
        _record(store, _approval(reason=ApprovalReason.CONTRACT_CHANGE))
    _record(store, second)
    assert current_approval(store, "r1") == second
    assert load_approvals(store, "r1") == (first, second)


def test_changed_record_is_refused_after_a_withdrawal_too(tmp_path, store):
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
        load_approvals,
        withdraw_approval,
    )

    _record(store, _approval())
    with store.own("r1") as owner:
        withdraw_approval(owner)
    path = _record_path(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"ada", b"eve"))

    for read in (current_approval, load_approvals):
        with pytest.raises(ApprovalInvalidError):
            read(store, "r1")


def test_other_steps_do_not_affect_the_approval(store):
    from maid_runner.orchestration.approval import current_approval

    _record(store, _approval())
    with store.own("r1") as owner:
        owner.record_intent("gate")
        owner.record_result("gate", {"action": "withdrawn"})
        owner.record_intent("gate")

        assert current_approval(store, "r1") == _approval()


def test_unknown_action_is_never_a_current_approval(store):
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
    )

    _record(store, _approval())
    with store.own("r1") as owner:
        owner.record_intent("approval")
        owner.record_result("approval", {"action": "paused"})

    with pytest.raises(ApprovalInvalidError, match="paused"):
        current_approval(store, "r1")
    # The person can still approve the plan again.
    new = _approval(approved_by="grace")
    _record(store, new)
    assert current_approval(store, "r1") == new


def test_abandoned_attempt_does_not_bring_a_withdrawn_approval_back(store):
    from maid_runner.orchestration.approval import (
        current_approval,
        finish_interrupted_approval,
        withdraw_approval,
    )

    _record(store, _approval())
    with store.own("r1") as owner:
        withdraw_approval(owner)
        owner.record_intent("approval", {"action": "approved", "digest": "0" * 64})
        finish_interrupted_approval(owner)

    assert current_approval(store, "r1") is None


def test_unfinished_other_step_is_not_settled_as_an_approval(store):
    from maid_runner.orchestration.approval import (
        ApprovalError,
        finish_interrupted_approval,
    )

    with store.own("r1") as owner:
        owner.record_intent("commit")
        with pytest.raises(ApprovalError, match="no approval was interrupted"):
            finish_interrupted_approval(owner)

    assert store.pending_intent("r1").step == "commit"


def test_refused_request_leaves_no_trace(store):
    from maid_runner.orchestration.approval import (
        ApprovalError,
        finish_interrupted_approval,
        record_approval,
        withdraw_approval,
    )

    with store.own("r1") as owner:
        assert owner.store is store
        with pytest.raises(ApprovalError):
            record_approval(owner, _approval(reason=ApprovalReason.LIMITS))
        with pytest.raises(ApprovalError):
            record_approval(owner, "yes")
        with pytest.raises(ApprovalError):
            withdraw_approval(owner)
        with pytest.raises(ApprovalError):
            finish_interrupted_approval(owner)
        assert store.events("r1") == ()
        record_approval(owner, _approval())
        withdraw_approval(owner)
        with pytest.raises(ApprovalError):
            withdraw_approval(owner)
    assert len(store.events("r1")) == 4


def _in_killed_driver(run_store, kill_at, act):
    """Run ``act`` in a driver that dies at its n-th file operation, if it has one."""
    pid = os.fork()
    if pid == 0:
        try:
            with run_store.own("r1") as owner:
                calls = [0]

                def arm(real):
                    def call(*args, **kwargs):
                        calls[0] += 1
                        if calls[0] == kill_at:
                            os.kill(os.getpid(), signal.SIGKILL)
                        return real(*args, **kwargs)

                    return call

                for name in ("open", "write", "fsync", "replace"):
                    setattr(os, name, arm(getattr(os, name)))
                act(owner)
        except BaseException:
            os._exit(3)
        os._exit(0)
    status = os.waitpid(pid, 0)[1]
    assert os.WIFSIGNALED(status) or os.WEXITSTATUS(status) == 0
    return os.WIFSIGNALED(status)


def _assert_interruption_is_settled(tmp_path, act, before, after):
    """Kill the driver everywhere in ``act``, then read, refuse and settle."""
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
        finish_interrupted_approval,
        load_approvals,
        record_approval,
        withdraw_approval,
    )
    from maid_runner.orchestration.run_store import RunStore

    settled = []
    for kill_at in range(1, 60):
        run_store = RunStore(tmp_path / str(kill_at))
        run_store.create("r1")
        with run_store.own("r1") as owner:
            record_approval(owner, _approval())
        killed = _in_killed_driver(run_store, kill_at, act)
        if run_store.pending_intent("r1") is not None:
            for read in (current_approval, load_approvals):
                with pytest.raises(ApprovalInvalidError, match="interrupted"):
                    read(run_store, "r1")
            with run_store.own("r1") as owner:
                count = len(run_store.events("r1"))
                for change in (
                    lambda: record_approval(owner, _approval()),
                    lambda: withdraw_approval(owner),
                ):
                    with pytest.raises(ApprovalInvalidError, match="interrupted"):
                        change()
                assert len(run_store.events("r1")) == count
                finish_interrupted_approval(owner)
            settled.append(current_approval(run_store, "r1"))
        assert run_store.pending_intent("r1") is None
        assert current_approval(run_store, "r1") in (before, after)
        if not killed:
            break
    assert not killed
    assert current_approval(run_store, "r1") == after
    return settled


def test_interrupted_amendment_is_not_current_until_it_is_settled(tmp_path):
    from maid_runner.orchestration.approval import record_approval

    amended = _amended(ApprovalReason.EXTRA_ATTEMPTS)

    settled = _assert_interruption_is_settled(
        tmp_path, lambda owner: record_approval(owner, amended), _approval(), amended
    )

    # It counts once its file is complete, and not before.
    assert settled[0] == _approval()
    assert settled[-1] == amended


def test_interrupted_withdrawal_is_completed(tmp_path):
    from maid_runner.orchestration.approval import withdraw_approval

    settled = _assert_interruption_is_settled(
        tmp_path, withdraw_approval, _approval(), None
    )

    assert set(settled) == {None}


def test_interrupted_first_approval_leaves_no_approval(store):
    from maid_runner.orchestration.approval import (
        current_approval,
        finish_interrupted_approval,
    )

    with store.own("r1") as owner:
        owner.record_intent("approval", {"action": "approved", "digest": "0" * 64})
        finish_interrupted_approval(owner)

    assert store.events("r1")[-1].data == {"action": "abandoned"}
    assert current_approval(store, "r1") is None


def test_settling_does_not_accept_a_changed_record(tmp_path, store):
    from maid_runner.orchestration.approval import (
        ApprovalInvalidError,
        current_approval,
        finish_interrupted_approval,
    )

    _record(store, _approval())
    path = _record_path(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"ada", b"eve"))
    with store.own("r1") as owner:
        owner.record_intent("approval", {"action": "approved", "digest": "0" * 64})
        finish_interrupted_approval(owner)

    with pytest.raises(ApprovalInvalidError):
        current_approval(store, "r1")


BAD_VALUES = {
    "reason": "plan",
    "plan": None,
    "limits": None,
    "commits_granted": 1,
    "approved_by": " ",
    "terminal": "",
    "approved_at": "2026-12-24T10:00:00",
    "approved_at ": "2026-12-24T10:00:00+01:00",
    " approved_at": "2026-12-24T10:00:00Z",
    " approved_at ": "2026-12-24 10:00:00+00:00",
    "role_settings": {"a": {1, 2}},
    "setup_commands": ("uv sync",),
    "setup_commands ": ((),),
    "role_settings ": {1: "a"},
    "check_commands": ((),),
    "acknowledged_paths": list(OWN_FILES),
    "acknowledged_paths ": (*OWN_FILES, 5),
    "epic": {"goal": "Epic"},
    "contracts": (),
}


@pytest.mark.parametrize(
    "value", ["HEAD", "a" * 39, "a" * 41, "A" * 40, "g" * 40, "a" * 40 + "\n", None]
)
def test_base_commit_must_be_a_full_commit_id(value):
    from maid_runner.orchestration.approval import ApprovalError

    assert _approval(base_commit="0123456789abcdef" * 4).base_commit
    with pytest.raises(ApprovalError, match="base_commit"):
        _approval(base_commit=value)


@pytest.mark.parametrize("missing", OWN_FILES)
def test_approval_must_acknowledge_the_runs_own_files(missing):
    from maid_runner.orchestration.approval import ApprovalError

    paths = tuple(path for path in OWN_FILES if path != missing)

    assert _approval(acknowledged_paths=OWN_FILES)
    with pytest.raises(ApprovalError, match=missing.rpartition("/")[2]):
        _approval(acknowledged_paths=paths)


def test_child_contract_needs_a_promoted_path():
    from maid_runner.orchestration.approval import ApprovalError

    child = _contract("add-limit", promoted_path=None)

    with pytest.raises(ApprovalError, match="promoted path"):
        _approval(contracts=(child, _contract("show-limit")))
    with pytest.raises(ApprovalError, match="promoted path"):
        _approval(epic=_contract("limits"))


@pytest.mark.parametrize("name", BAD_VALUES)
def test_incomplete_approval_cannot_be_made(name):
    from maid_runner.orchestration.approval import ApprovalError

    assert _approval() is not None
    with pytest.raises(ApprovalError):
        _approval(**{name.strip(): BAD_VALUES[name]})


def test_each_planned_child_needs_its_own_contract():
    from maid_runner.orchestration.approval import ApprovalError

    first, second = _contract("add-limit"), _contract("show-limit")
    for contracts in (
        (first,),
        (second, first),
        (first, first),
        (first, second, second),
    ):
        with pytest.raises(ApprovalError, match="contract"):
            _approval(contracts=contracts)


@pytest.mark.parametrize(
    "changes",
    [
        {"slug": " "},
        {"slug": "show-limit"},
        {"draft_path": None},
        {"draft_path": " "},
        {"promoted_path": ""},
        {"draft_path": "./manifests/drafts/add-limit.manifest.yaml"},
        {"promoted_path": "manifests/../x/add-limit.manifest.yaml"},
        {"contract": None},
        {"contract": {"a": (1, 2)}},
        {"contract": {1: "a"}},
        {"contract": {"a": float("nan")}},
        {"after_promotion": None},
    ],
)
def test_contract_copy_must_be_complete_and_plain(changes):
    from maid_runner.orchestration.approval import ApprovalError

    assert _contract("add-limit") is not None
    with pytest.raises(ApprovalError):
        replace(_contract("add-limit"), **changes)


def test_approval_acknowledges_the_runs_own_files_and_declared_sensitive_paths():
    from maid_runner.orchestration.approval import paths_to_acknowledge

    assert paths_to_acknowledge([_contract("add-limit")], _epic()) == (
        ".maid/plan-locks/add-limit.lock.json",
        "db/migrations/0001.sql",
        "manifests/add-limit.manifest.yaml",
        "manifests/drafts/add-limit.manifest.yaml",
        "manifests/drafts/limits.epic.yaml",
        "src/acl.py",
        "src/auth/session.py",
        "src/security/old.py",
    )


@pytest.mark.parametrize(
    "path",
    [
        "./src/auth.py",
        "src//limit.py",
        "../src/limit.py",
        "/src/limit.py",
        "src/limit/",
        ".",
        "src/../limit.py",
        "src\\limit.py",
        "src/limit.py ",
    ],
)
def test_declared_path_must_be_spelled_as_git_spells_it(path):
    from maid_runner.orchestration.approval import ApprovalError, paths_to_acknowledge

    contract = {"files": {"create": [{"path": path, "artifacts": []}]}}

    with pytest.raises(ApprovalError, match="add-limit"):
        paths_to_acknowledge([_contract("add-limit", contract=contract)])


def test_only_unacknowledged_paths_that_expect_a_person_are_returned():
    from maid_runner.orchestration.approval import unacknowledged_paths

    changed = [
        "src/auth/session.py",  # acknowledged
        "tests/test_auth_limit.py",  # an own new test
        "src/limit.py",
        "Makefile",  # sensitive, but does not expect a person
        "src/security/headers.py",
        "src/Auth/session.py",  # another spelling of an acknowledged path
        "manifests/add-limit.manifest.yaml",
        "db/migrations/0002.sql",
        "src\\..\\x.py",  # cannot be judged
    ]

    assert unacknowledged_paths(
        _approval(), changed, own_new_tests=["tests/test_auth_limit.py"]
    ) == (
        "db/migrations/0002.sql",
        "src/Auth/session.py",
        "src/security/headers.py",
        "src\\..\\x.py",
    )
    assert unacknowledged_paths(_approval(), [], own_new_tests=[]) == ()


def test_run_plan_survives_plain_data():
    from maid_runner.orchestration.approval import plan_from_data, plan_to_data

    data = plan_to_data(_plan())

    assert json.loads(json.dumps(data)) == data
    assert plan_from_data(data) == _plan()
    assert data["children"][1]["depends_on"] == ["add-limit"]
    broken = [
        None,
        {},
        {**data, "extra": 1},
        {**data, "children": "add-limit"},
        {**data, "children": [{"slug": "a"}]},
        {**data, "criteria": []},
        {**data, "assumptions": "None"},
        {**data, "children": [{**data["children"][0], "planned_tests": "one"}]},
    ]
    for value in broken:
        with pytest.raises(ValueError):
            plan_from_data(value)


# --- Files of a run ---------------------------------------------------------


def test_run_files_are_private_replaced_and_readable_without_ownership(tmp_path, store):
    names = ("plan.json", "sessions/001/prompt.md")
    umask = os.umask(0o022)
    try:
        with store.own("r1") as owner:
            for name in names:
                owner.save_file(name, b"old")
                owner.save_file(name, b"\xffnew")
    finally:
        os.umask(umask)

    for name in names:
        path = tmp_path / "maid-runs" / "r1" / name
        assert store.read_file("r1", name) == b"\xffnew"
        assert path.stat().st_mode & 0o777 == 0o600
        assert [
            entry.name for entry in path.parent.iterdir() if "json-" in entry.name
        ] == []
    folder = tmp_path / "maid-runs" / "r1" / "sessions"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert [entry.name for entry in (folder / "001").iterdir()] == ["prompt.md"]


def test_missing_run_file_is_told_apart_from_other_problems(store):
    from maid_runner.orchestration.run_store import (
        RunFileMissingError,
        RunNotFoundError,
        RunStoreError,
    )

    with pytest.raises(RunFileMissingError, match="plan.json"):
        store.read_file("r1", "plan.json")
    with pytest.raises(RunNotFoundError):
        store.read_file("r2", "plan.json")
    with store.own("r1") as owner:
        owner.save_file("sessions/001", b"x")
        with pytest.raises(RunStoreError):
            owner.save_file("sessions", b"x")
        with pytest.raises(RunStoreError):
            owner.save_file("sessions/001/prompt.md", b"x")
        with pytest.raises(RunStoreError):
            owner.save_file("sessions/001/a/prompt.md", b"x")
    assert store.read_file("r1", "sessions/001") == b"x"
    with pytest.raises(RunFileMissingError):
        store.read_file("r1", "sessions/001/prompt.md")


@pytest.mark.parametrize(
    "name",
    [
        *(
            "",
            ".",
            "..",
            "../r2/run.json",
            "/etc/passwd",
            "a/../run.json",
            "a//b",
            "a/",
        ),
        *(".hidden", "a/.hidden", "a\\b", "a b", "a\n", None),
        *("run.json", "events.jsonl", "driver.lock", "RUN.JSON", "run.json/x"),
    ],
)
def test_unsafe_or_reserved_file_name_is_refused(store, name):
    from maid_runner.orchestration.run_store import RunFileMissingError, RunStoreError

    before = store.load("r1")
    with store.own("r1") as owner:
        owner.save_file("safe-name_1.json", b"x")
        with pytest.raises(RunStoreError):
            owner.save_file(name, b"x")
    with pytest.raises(RunStoreError) as raised:
        store.read_file("r1", name)
    assert not isinstance(raised.value, RunFileMissingError)
    assert store.load("r1") == before


def test_run_file_needs_ownership_bytes_and_an_intact_run(tmp_path, store):
    from maid_runner.orchestration.run_store import CorruptRunError, RunStoreError

    with store.own("r1") as owner:
        with pytest.raises(RunStoreError):
            owner.save_file("plan.json", "text")
        (tmp_path / "maid-runs" / "r1" / "run.json").write_text("{}")
        with pytest.raises(CorruptRunError):
            owner.save_file("plan.json", b"x")
        with pytest.raises(CorruptRunError):
            store.read_file("r1", "plan.json")


def test_run_file_cannot_be_written_after_ownership_ends(store):
    from maid_runner.orchestration.run_store import RunStoreError

    with store.own("r1") as owner:
        owner.save_file("plan.json", b"x")
    with pytest.raises(RunStoreError):
        owner.save_file("plan.json", b"y")
    assert store.read_file("r1", "plan.json") == b"x"


def test_failed_write_keeps_the_old_file_and_leaves_nothing_behind(
    tmp_path, store, monkeypatch
):
    from maid_runner.orchestration.run_store import RunStoreError

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with store.own("r1") as owner:
        owner.save_file("plan.json", b"old")
        before = sorted(os.listdir(tmp_path / "maid-runs" / "r1"))
        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", fail)
            with pytest.raises(RunStoreError, match="disk full"):
                owner.save_file("plan.json", b"new")

    assert store.read_file("r1", "plan.json") == b"old"
    assert sorted(os.listdir(tmp_path / "maid-runs" / "r1")) == before


def test_new_file_and_its_folders_are_synced_to_disk(tmp_path, store, monkeypatch):
    synced = set()
    real = os.fsync

    def fsync(descriptor):
        synced.add(os.fstat(descriptor).st_ino)
        real(descriptor)

    monkeypatch.setattr(os, "fsync", fsync)
    with store.own("r1") as owner:
        owner.save_file("sessions/prompt.md", b"x")

    run = tmp_path / "maid-runs" / "r1"
    for path in (run, run / "sessions", run / "sessions" / "prompt.md"):
        assert path.stat().st_ino in synced
