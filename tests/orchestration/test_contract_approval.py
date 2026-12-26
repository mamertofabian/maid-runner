"""Behavioral contract for a person's decision on a changed contract (136-13a)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.orchestration.run_child import child_draft, planner_step
from tests.orchestration.run_harness import (
    DRAFT,
    draft_text,
    git,
    plan_step,
    review_step,
)
from tests.orchestration.test_run_cmd import Shell

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

SLUGS = ("add-limit", "show-limit", "log-limit")
FIRST, SLUG, LAST = SLUGS
OWN, PROMOTED = DRAFT.format(SLUG), f"manifests/{SLUG}.manifest.yaml"
EPIC = "manifests/drafts/limits.epic.yaml"
GAP = "higher needs a number"
NUMBER = "args:\n      - name: number\n        type: int\n"


class Changing(Shell):
    """A run whose second child has a gap in its contract."""

    def write(self, name, text):
        path = self.tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name):
        return (self.tree / name).read_text()

    def to(self, state, stop=None):
        from maid_runner.orchestration.run_model import (
            RunPosition,
            RunState,
            StopReason,
        )

        with self.store.own(self.id) as owner:
            reason = stop and StopReason(stop)
            owner.save_position(RunPosition(RunState(state), stop=reason))

    def report(self, gap=GAP):
        """What harden_child does if the test author reports a gap."""
        from maid_runner.orchestration.hardening import load_hardening, save_hardening

        with self.store.own(self.id) as owner:
            record = load_hardening(self.store, self.id, SLUG)
            save_hardening(owner, replace(record, gaps=(gap,)))
        self.to("drafting")

    def lock(self):
        """What the lock of the child leaves, with its gap in the implementation."""
        from maid_runner.orchestration.hardening import load_hardening, save_hardening
        from maid_runner.orchestration.implementation import return_findings
        from maid_runner.orchestration.lock_revision import remember_lock
        from maid_runner.orchestration.run_control import load_setup
        from maid_runner.orchestration.run_model import RunLimits
        from maid_runner.orchestration.run_session import RunContext

        created = "2026-12-25T09:00:00Z"
        text = self.read(OWN).replace("2026-12-24T00:00:00Z", created)
        self.write(PROMOTED, text)
        (self.tree / OWN).unlink()
        self.write(f".maid/plan-locks/{SLUG}.lock.json", "{}")
        setup = load_setup(self.store, self.id)
        with self.store.own(self.id) as owner:
            record = load_hardening(self.store, self.id, SLUG)
            save_hardening(owner, replace(record, created=created))
            return_findings(owner, SLUG, "", "", GAP)
            context = RunContext(
                owner=owner,
                workspace=setup.workspace,
                agents=setup.agents,
                adapters=self.adapters,
                driver=setup.driver,
                limits=RunLimits(),
            )
            remember_lock(context, SLUG)
        self.to("drafting")

    def amend(self, reason, **changes):
        """An earlier decision of the person that changed the approval."""
        from maid_runner.orchestration.approval import ApprovalReason, record_approval

        with self.store.own(self.id) as owner:
            reason = ApprovalReason(reason)
            record_approval(owner, replace(self.current, reason=reason, **changes))

    def step(self, files=None, **options):
        # The step reads the current approval.
        run = SimpleNamespace(owner=SimpleNamespace(store=self.store, run_id=self.id))
        return planner_step(run, files, **options)

    def numbered(self, path=OWN):
        return {path: self.read(path).replace("args: []\n", NUMBER)}

    @property
    def current(self):
        from maid_runner.orchestration.approval import current_approval

        return current_approval(self.store, self.id)

    @property
    def change(self):
        from maid_runner.orchestration.contract_change import open_change

        return open_change(self.store, self.id)

    @property
    def next(self):
        from maid_runner.orchestration.run_view import describe_run

        return describe_run(self.store, self.id)["next"]

    @property
    def gaps(self):
        from maid_runner.orchestration.hardening import load_hardening

        return load_hardening(self.store, self.id, SLUG).gaps


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """The plan is approved and its drafts are committed. Nothing is reported yet."""
    shell = Changing(tmp_path, monkeypatch, capsys)
    shell.begin()
    drafts = {DRAFT.format(slug): child_draft(slug) for slug in SLUGS}
    drafts[EPIC] = "# manifest-kind: epic\n" + draft_text("limits")
    shell.go(plan_step(*SLUGS, files=drafts, epic=EPIC), review_step())
    shell.approve()
    assert shell.go() == "approved" and len(shell.commits) == 1
    return shell


@pytest.fixture
def changed(run):
    """The planner changed the draft of the second child, and the person is asked."""
    run.report()
    assert run.go(run.step(run.numbered()), review_step()) == "awaiting_approval"
    return run


# --- Which change is open ------------------------------------------------------


def test_open_change_is_known_from_the_report_to_the_end(run):
    assert run.change is None

    run.report()

    change = run.change
    assert (change.slug, change.gaps, change.reviewed) == (SLUG, (GAP,), "")
    run.go(run.step(run.numbered()), review_step())
    assert run.change.reason == "It needs a number"


def test_change_is_reviewed_only_as_it_was_reviewed(changed):
    from maid_runner.orchestration.contract_change import (
        is_reviewed,
        tell_contract_planner,
    )

    def reviewed():
        return is_reviewed(changed.store, changed.id, changed.tree, SLUG)

    assert reviewed() is True
    before = changed.read(OWN)
    changed.write(OWN, before + "# more\n")
    assert reviewed() is False
    changed.write(OWN, before)
    # Also if somebody commits the change of a manifest that the planner left alone.
    later = DRAFT.format("log-limit")
    changed.write(later, changed.read(later) + "# more\n")
    git(changed.tree, "add", later)
    git(changed.tree, "commit", "-qm", "by hand")
    assert reviewed() is False
    git(changed.tree, "reset", "-q", "--hard", "HEAD~1")
    changed.write(OWN, before)
    assert reviewed() is True
    with changed.store.own(changed.id) as owner:
        tell_contract_planner(owner, SLUG, "No.")
    assert reviewed() is False

    changed.act("reject_run", "No.")
    changed.go(changed.step({OWN: child_draft(SLUG)}, needed=False))
    # Settled, so there is nothing to approve.
    assert changed.gaps == () and reviewed() is False


# --- Approval ------------------------------------------------------------------


def test_approved_change_replaces_only_what_was_changed(changed):
    # The person has acknowledged a path before that no manifest names.
    paths = (*changed.current.acknowledged_paths, "auth/login.py")
    changed.amend("critical_paths", acknowledged_paths=paths)
    before = changed.current
    files = before.contracts[1].contract["files"]["create"][0]
    assert files["artifacts"][0]["args"] == []

    approval = replace(changed.approval(commits=False), approved_by="Bo")
    assert changed.act("approve_run", approval) == "approved"

    after = changed.current
    assert after.reason.value == "contract_change" and after.commits_granted is True
    assert after.contracts[0] == before.contracts[0]
    assert after.contracts[2] == before.contracts[2]
    files = after.contracts[1].contract["files"]["create"][0]
    assert files["artifacts"][0]["args"] == [{"name": "number", "type": "int"}]
    assert after.contracts[1].after_promotion is False
    assert (after.plan, after.epic) == (before.plan, before.epic)
    assert (before.approved_by, after.approved_by) == ("Kim", "Bo")
    assert "auth/login.py" in after.acknowledged_paths
    # The drafts are not committed again, and the work can go on.
    assert changed.go() == "approved" and len(changed.commits) == 1


def test_promoted_contract_is_approved_as_it_is_after_the_promotion(run):
    # The first child is finished, so its draft is gone.
    git(run.tree, "rm", "-q", DRAFT.format(FIRST))
    git(run.tree, "commit", "-q", "-m", "first child")
    run.lock()
    later = DRAFT.format(LAST)
    epic = {EPIC: run.read(EPIC).replace("goal: ", "goal: Now ")}
    files = {**run.numbered(PROMOTED), **run.numbered(later), **epic}
    criteria = [
        {"id": f"C{n}", "text": f"{slug} works{' now' * (n == 1)}", "child": slug}
        for n, slug in enumerate(SLUGS)
    ]
    assert run.go(run.step(files, criteria=criteria), review_step()) == (
        "awaiting_approval"
    )

    assert run.approve() == "approved"

    approval = run.current
    middle, last = approval.contracts[1:]
    assert middle.after_promotion is True and last.after_promotion is False
    assert middle.contract["created"].startswith("2026-12-25")
    for item in (middle, last):
        artifact = item.contract["files"]["create"][0]["artifacts"][0]
        assert artifact["args"][0]["name"] == "number"
    assert approval.plan.criteria[1].text == "show-limit works now"
    assert approval.epic.contract["goal"].startswith("Now ")


def test_change_cannot_permit_commits(run):
    from maid_runner.orchestration.run_control import propose_approval

    run.amend("plan", commits_granted=False)
    run.report()
    run.go(run.step(run.numbered()), review_step())

    assert "commits" in run.refused(run.approval, commits=True)

    options = {"by": "Kim", "terminal": "/dev/pts/1"}
    approval = propose_approval(run.store, run.id, commits_granted=False, **options)
    assert approval.commits_granted is False


def test_change_that_was_edited_after_the_review_is_checked_again(changed):
    approval = changed.approval()
    before = changed.read(LATER := DRAFT.format(LAST))
    changed.write(LATER, before + "# more\n")
    assert "review" in changed.refused(changed.approval)
    changed.write(LATER, before)
    assert changed.approval().contracts == approval.contracts
    changed.write(OWN, changed.read(OWN) + "# more\n")

    assert "review" in changed.refused(changed.approval)
    assert "review" in changed.refused(changed.act, "approve_run", approval)
    assert changed.resume() == "drafting"
    # The approval of the plan stays, unlike before the drafts were committed.
    assert changed.current is not None
    assert changed.go(review_step()) == "awaiting_approval"


def test_change_that_waits_is_not_resumed(changed):
    assert "approve or reject" in changed.refused(changed.resume)


# --- Rejection and feedback ----------------------------------------------------


def test_rejected_change_goes_back_to_the_planner_and_keeps_the_approval(changed):
    before = changed.current

    assert changed.act("reject_run", "Use a constant.") == "drafting"

    assert changed.current == before
    back = {OWN: child_draft(SLUG)}
    step = changed.step(back, needed=False, reason="A constant is enough")
    assert changed.go(step) == "running"
    assert "Use a constant." in changed.cli.calls[-1]["prompt"]
    assert changed.gaps == () and changed.change is None


def test_rejection_that_was_interrupted_can_be_given_again(changed, monkeypatch):
    from maid_runner.orchestration import run_control

    def die(*_, **__):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run_control, "_move", die)
        with pytest.raises(KeyboardInterrupt):
            changed.act("reject_run", "No.")

    assert "interrupted" in changed.refused(changed.approval)
    assert changed.act("reject_run", "No.") == "drafting"


@pytest.mark.parametrize("name", ["save_file", "record_result", "save_position"])
@pytest.mark.parametrize("then", ["reject", "approve", "resume"])
def test_person_can_decide_again_after_an_interrupted_approval(
    changed, monkeypatch, name, then
):
    from maid_runner.orchestration.run_store import RunOwner

    def die(*_, **__):
        raise KeyboardInterrupt

    before, approval = changed.current, changed.approval()
    with monkeypatch.context() as patch:
        patch.setattr(RunOwner, name, die)
        with pytest.raises(KeyboardInterrupt):
            changed.act("approve_run", approval)

    # Nothing is lost, so status offers the decision again.
    assert changed.next == [
        f"maid run {step}"
        for step in (
            f"show {changed.id}",
            f"approve {changed.id}",
            f'reject {changed.id} --feedback "..."',
        )
    ]
    if then == "approve":
        assert changed.approve() == "approved"
        assert changed.current.reason.value == "contract_change"
        return
    if then == "resume":
        assert "approve or reject" in changed.refused(changed.resume)
    # The last word of the person counts, also if it is said twice.
    monkeypatch.setattr(RunOwner, "save_position", lambda *_: None)
    for _ in range(2):
        changed.act("reject_run", "No.")
        after = changed.current
        assert (after.contracts, after.plan) == (before.contracts, before.plan)
        assert after.commits_granted is True and changed.change.feedback[-1] == "No."


def test_feedback_for_a_blocked_change_reaches_the_planner(run):
    from maid_runner.orchestration.run_view import describe_run

    run.report()
    step = run.step(needed=True)
    assert run.go(step, step) == "blocked no_progress"

    assert "nothing was changed" in describe_run(run.store, run.id)["detail"]
    assert "feedback" in run.refused(run.resume)
    from maid_runner.orchestration.run_model import RunLimits

    limits = RunLimits(max_sessions=9)
    assert "limits" in run.refused(run.resume, feedback="Go on", limits=limits)
    assert run.resume(feedback="Say that it stays.") == "drafting"
    assert run.go(run.step()) == "running"
    assert "Say that it stays." in run.cli.calls[-1]["prompt"]


def test_feedback_before_the_planner_began_is_refused_with_a_reason(run):
    run.report()

    assert "without feedback first" in run.refused(run.resume, feedback="Go on")

    assert run.resume() == "drafting" and run.go(run.step()) == "running"


def test_foreign_file_blocks_a_change_until_it_is_gone(run):
    run.report()
    run.write("notes.txt", "mine\n")
    assert run.go() == "blocked scope_violation"
    assert "notes.txt" in run.detail

    # Code of the child is no foreign file.
    (run.tree / "notes.txt").unlink()
    run.write("show_limit.py", "x = 1\n")

    assert run.resume() == "drafting"
    assert run.go(run.step()) == "running"


# --- The driver ----------------------------------------------------------------


def test_change_that_was_settled_before_a_kill_goes_on(run):
    run.to("drafting")

    assert run.go() == "running"

    assert run.cli.calls[2:] == []


def test_changed_approval_ends_the_work_on_a_contract(run):
    run.report()
    path = run.project / f".git/maid-runs/{run.id}/approval.json"
    path.write_text(path.read_text().replace("Kim", "Bob"))

    assert run.go() == "blocked approval_invalid"

    assert "cannot go on" in run.detail and run.change is None
    assert "cannot go on" in run.refused(run.resume)
    assert "cannot go on" in run.refused(run.resume, feedback="Go on")
    assert "cannot go on" in run.refused(run.act, "reject_run", "No.")
    for command in ("show", "approve"):
        code, output = run.in_terminal(command, run.id, typed="approve\n")
        assert code == 1 and "cannot go on" in output
    assert run.next == [f"maid run cancel {run.id}"]
    run.to("awaiting_person", stop="weaker_test")
    assert "cannot go on" in run.refused(run.act, "accept_run")


def test_changed_approval_is_told_while_a_change_waits(changed):
    path = changed.project / f".git/maid-runs/{changed.id}/approval.json"
    path.write_text(path.read_text().replace("Kim", "Bob"))

    assert "cannot go on" in changed.refused(changed.approval)
    assert "cannot go on" in changed.refused(changed.act, "reject_run", "No.")
    for command in ("show", "approve"):
        code, output = changed.in_terminal(command, changed.id, typed="approve\n")
        assert code == 1 and "cannot go on" in output
    assert changed.next == [f"maid run cancel {changed.id}"]


def test_changed_approval_before_the_first_commit_is_given_again(
    tmp_path, monkeypatch, capsys
):
    shell = Changing(tmp_path, monkeypatch, capsys)
    shell.begin()
    draft = {DRAFT.format(FIRST): child_draft(FIRST)}
    shell.go(plan_step(FIRST, files=draft), review_step())
    shell.approve()
    path = shell.project / f".git/maid-runs/{shell.id}/approval.json"
    path.write_text(path.read_text().replace("Kim", "Bob"))
    assert shell.go() == "blocked approval_invalid"
    assert shell.resume() == "awaiting_approval"

    code, output, _ = shell.run("show", shell.id)

    assert code == 0 and "Planned tests" in output
    code, output = shell.in_terminal("approve", shell.id, typed="approve\n")
    assert code == 0 and "Approved." in output


def test_limit_of_an_approved_plan_offers_only_what_works(run):
    from maid_runner.orchestration.run_control import approval_problem
    from maid_runner.orchestration.run_model import BlockReason, RunPosition, RunState

    assert approval_problem(run.store, run.id) == ""
    refused = {"limits": replace(run.current.limits, max_sessions=9)}
    with run.store.own(run.id) as owner:
        owner.save_position(
            RunPosition(
                RunState.BLOCKED,
                block=BlockReason.BUDGET_EXHAUSTED,
                blocked_from=RunState.DRAFTING,
            )
        )

    # This run had no limit, so that every limit would be a lower one.
    assert "higher --max-sessions" in run.next[0]
    assert "can only be raised" in run.refused(run.resume, **refused)


# --- What the person reads -----------------------------------------------------


def test_person_reads_and_approves_only_the_difference(changed):
    code, output, _ = changed.run("show", changed.id)

    assert code == 0
    for text in (SLUG, GAP, "It needs a number", "name: number", "Everything else"):
        assert text in output
    assert "Planned tests" not in output
    code, output, _ = changed.run("show", changed.id, "--json")
    data = json.loads(output)
    assert data["child"] == SLUG and data["reported"] == [GAP]
    assert list(data["contracts"]) == [OWN] and data["plan"] == []
    code, output = changed.in_terminal(
        "approve", changed.id, "--no-start", typed="approve\n"
    )
    assert code == 0 and "It needs a number" in output and "Approved." in output
    assert "Planned tests" not in output
    assert changed.current.reason.value == "contract_change"
    # Afterwards the whole plan is shown, as it is now.
    code, output, _ = changed.run("show", changed.id)
    assert "Planned tests" in output and "number: int" in output


def test_new_sensitive_path_is_named_before_it_is_approved(run):
    run.report()
    scope = (
        "  scope:\n  - path: auth/login.py\n    reason: It needs the name\nvalidate:"
    )
    before = run.read(OWN)
    files = {OWN: before.replace("validate:", scope)}
    run.go(run.step(files), review_step())
    assert run.current.acknowledged_paths.count("auth/login.py") == 0

    _, output, _ = run.run("show", run.id)
    data = json.loads(run.run("show", run.id, "--json")[1])

    assert "New sensitive paths" in output and "- auth/login.py" in output
    assert data["sensitive_paths"] == ["auth/login.py"]
    run.approve()
    assert run.current.acknowledged_paths.count("auth/login.py") == 1
    # The permission ends with the declaration, so that the path would be new again.
    run.go()
    run.report("It is not needed")
    run.go(run.step({OWN: before}), review_step())
    run.approve()
    assert run.current.acknowledged_paths.count("auth/login.py") == 0


def test_approval_from_before_a_change_must_still_be_there(changed):
    from maid_runner.orchestration.approval import ApprovalInvalidError
    from maid_runner.orchestration.contract_change import (
        ContractChangeRecord,
        approval_before,
    )

    first, store = changed.current, changed.store
    changed.amend("limits", approved_at="2030-01-01T00:00:00+00:00")
    later = changed.current
    record = ContractChangeRecord(SLUG, approvals=1, approved_at=first.approved_at)

    assert approval_before(store, changed.id, record) == first != later
    # Before the work on a gap the current one counts.
    new = replace(record, approvals=0, approved_at="")
    assert approval_before(store, changed.id, new) == later
    more = replace(record, approvals=3, approved_at=later.approved_at)
    with pytest.raises(ApprovalInvalidError, match="is gone"):
        approval_before(store, changed.id, more)


def test_status_says_what_the_run_is_about(run):
    from maid_runner.orchestration.run_view import describe_run

    run.report("higher needs\na number")
    run.go(run.step(run.numbered()), review_step())

    detail = describe_run(run.store, run.id)["detail"]

    assert SLUG in detail and detail.endswith(GAP)
    code, output, _ = run.run("status", run.id)
    assert code == 0 and "maid run approve" in output


def test_person_reads_everything_that_an_approval_would_cover(run):
    """Also what is long, what is in the epic, and what needs no approval."""
    run.report()
    long = "".join(f"Rule {n} holds.\n    " for n in range(400))
    text = run.read(OWN).replace(
        "\nfiles:", f"\ndescription: |\n    {long}The end\nfiles:"
    )
    text = text.replace("validate:", "  read:\n  - app.py\nvalidate:")
    files = {OWN: text, EPIC: run.read(EPIC).replace("goal: ", "goal: Now ")}
    goal = "Limits " * 900 + "for ever"
    assert run.go(run.step(files, goal=goal), review_step()) == "awaiting_approval"

    _, output, _ = run.run("show", run.id)

    for part in (
        "Rule 399 holds.",
        "The end",
        "+  - app.py",
        "+goal: Now ",
        "for ever",
    ):
        assert part in output
    data = json.loads(run.run("show", run.id, "--json")[1])
    assert list(data["contracts"]) == [OWN, EPIC] and len(data["plan"]) == 1
    assert "The end" in data["contracts"][OWN] and data["plan"][0] in output


def test_person_reads_the_change_again_after_an_interrupted_approval(run, monkeypatch):
    from maid_runner.orchestration.run_store import RunOwner

    run.report()
    scope = "  scope:\n  - path: auth/login.py\n    reason: The name\nvalidate:"
    run.go(run.step({OWN: run.read(OWN).replace("validate:", scope)}), review_step())
    _, before, _ = run.run("show", run.id)

    def die(*_, **__):
        raise KeyboardInterrupt

    approval = run.approval()
    with monkeypatch.context() as patch:
        patch.setattr(RunOwner, "save_position", die)
        with pytest.raises(KeyboardInterrupt):
            run.act("approve_run", approval)

    _, output, _ = run.run("show", run.id)

    assert output == before and "- auth/login.py" in output
    # What the person decided about something else meanwhile stays.
    paths = (*run.current.acknowledged_paths, "auth/other.py")
    run.amend("critical_paths", acknowledged_paths=paths)
    limits = replace(run.current.limits, max_sessions=99)
    run.amend("limits", limits=limits)
    run.act("reject_run", "No.")
    assert run.current.limits == limits
    paths = run.current.acknowledged_paths
    assert "auth/other.py" in paths and "auth/login.py" not in paths


def test_rejection_brings_back_a_path_that_the_change_had_removed(run, monkeypatch):
    from maid_runner.orchestration.run_store import RunOwner

    def die(*_, **__):
        raise KeyboardInterrupt

    scope = "  scope:\n  - path: auth/login.py\n    reason: The name\nvalidate:"
    plain = run.read(OWN)
    run.report()
    run.go(run.step({OWN: plain.replace("validate:", scope)}), review_step())
    run.approve()
    first = run.current
    assert "auth/login.py" in first.acknowledged_paths
    run.to("drafting")
    assert run.go() == "running"
    run.report("higher does not need the login")
    run.go(run.step({OWN: plain}), review_step())
    approval = run.approval()
    with monkeypatch.context() as patch:
        patch.setattr(RunOwner, "save_position", die)
        with pytest.raises(KeyboardInterrupt):
            run.act("approve_run", approval)
    assert "auth/login.py" not in run.current.acknowledged_paths

    run.act("reject_run", "No.")

    assert run.current.contracts == first.contracts
    assert run.current.acknowledged_paths == first.acknowledged_paths


def test_rejected_change_leaves_an_earlier_one_approved(changed, monkeypatch):
    from maid_runner.orchestration.run_store import RunOwner

    changed.approve()
    first = changed.current
    changed.to("drafting")
    assert changed.go() == "running" and changed.gaps == ()
    changed.report("higher needs a better name")
    files = {OWN: changed.read(OWN).replace("name: number", "name: count")}
    changed.go(changed.step(files), review_step())
    approval = changed.approval()

    def die(*_, **__):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(RunOwner, "save_position", die)
        with pytest.raises(KeyboardInterrupt):
            changed.act("approve_run", approval)
    assert changed.current.contracts != first.contracts

    changed.act("reject_run", "No.")

    assert changed.current.contracts == first.contracts


def test_every_difference_names_its_place(run):
    """Also if the name of the artifact is far above the line that changes."""
    from maid_runner.orchestration.contract_change import ContractChangeRecord
    from maid_runner.orchestration.run_view import describe_change, render_change

    def contract(returns, kind="str"):
        arguments = [{"name": name, "type": "str"} for name in "abcdef"]
        arguments[4]["type"] = kind
        artifacts = [
            {"kind": "function", "name": name, "args": arguments, "returns": "int"}
            for name in ("first", "second", "third")
        ]
        artifacts[1] = {**artifacts[1], "of": "Limits", "returns": returns}
        entry = {"path": "limits.py", "artifacts": artifacts}
        return {"goal": "Limits", "files": {"edit": [entry]}, "validate": ["true"]}

    def approval(value):
        child = replace(run.current.contracts[0], contract=value)
        return replace(run.current, contracts=(child, *run.current.contracts[1:]))

    before, now = approval(contract("int")), approval(contract("bool"))
    change = ContractChangeRecord(FIRST, gaps=(GAP,), reason="Because")

    data = describe_change(change, before, now)

    (text,) = data["contracts"].values()
    lines = text.splitlines()
    place = "files > edit > limits.py > artifacts > function Limits second > returns"
    assert lines[lines.index("-      returns: int") - 1] == f"@@ {place} @@"
    assert lines[lines.index("-      returns: int") + 1] == "+      returns: bool"
    shown = render_change(data)
    assert f"  | @@ {place} @@\n" in shown
    # Each line with its own indentation, also the first one, which is no change here.
    assert lines[0].startswith("  ")
    assert "\n".join(f"  | {line}" for line in lines) in shown
    # The lines around a change stay readable.
    assert lines[lines.index("-      returns: int") - 2].endswith("type: str")
    # Also if the manifest uses one part several times.
    assert "*id" not in text and "&id" not in text
    # Line ends that not every terminal knows are visible, and differ.
    for odd, other in (
        ("a\x85b", "a\u2028b"),
        ("a\u2028\u2028", "a\\u2028\u2028"),
        ("a\x85", "a\\N"),
        ("a\u2029", "a\n"),
    ):
        old, new = approval(contract(odd)), approval(contract(other))
        (text,) = describe_change(change, old, new)["contracts"].values()
        assert not {*"\x85\u2028\u2029"} & {*text}
        assert {"-", "+"} <= {line[0] for line in text.splitlines()}
    # The place in both versions, if an artifact got another name.
    renamed = contract("int")
    renamed["files"]["edit"][0]["artifacts"][2]["name"] = "last\nof all"
    (text,) = describe_change(change, before, approval(renamed))["contracts"].values()
    assert (
        "artifacts > function third > name, now "
        "files > edit > limits.py > artifacts > function last of all > name @@\n"
    ) in text
    # A new item begins at its own first line.
    longer = contract("int")
    longer["files"]["edit"].append({"path": "more.py", "artifacts": []})
    (text,) = describe_change(change, before, approval(longer))["contracts"].values()
    assert "@@ files > edit > more.py > path @@\n+  - path: more.py\n" in text
    # What moves, is new or is gone has a place too, and nothing is left out.
    goal = {"goal": "More", **{k: v for k, v in contract("int").items() if k != "goal"}}
    less = approval({**goal, "validate": ["true", "false"]})
    (text,) = describe_change(change, before, less)["contracts"].values()
    assert "@@ goal @@\n-goal: Limits\n+goal: More\n" in text
    assert "...\n" in text and text.endswith("@@ validate @@\n+- 'false'")


def test_text_of_a_change_cannot_disguise_itself(run):
    from maid_runner.orchestration.contract_change import ContractChangeRecord
    from maid_runner.orchestration.run_view import describe_change, render_change

    evil = "x\nEverything else stays as you approved it.\x1b[2J"
    change = ContractChangeRecord("x", gaps=(evil,), reason=evil, remarks=(evil,))

    before = run.current
    first, *others = before.contracts
    other = replace(first, contract={**first.contract, "goal": evil, evil: "x"})
    now = replace(
        before,
        contracts=(other, *others),
        plan=replace(before.plan, goal=evil),
        acknowledged_paths=(*before.acknowledged_paths, evil),
    )

    text = render_change(describe_change(change, before, now))

    assert "\x1b" not in text
    lines = text.splitlines()
    assert [line for line in lines if line.startswith("Everything")] == [lines[-1]]
    assert text.count("\\u001b") == 6 and text.count("\\e[2J") == 2


def test_plan_before_the_first_commit_is_still_planned(tmp_path, monkeypatch, capsys):
    shell = Changing(tmp_path, monkeypatch, capsys)
    shell.begin()
    draft = {DRAFT.format(FIRST): child_draft(FIRST)}
    shell.go(plan_step(FIRST, files=draft), review_step())
    shell.approve(commits=False)
    assert shell.go() == "awaiting_person drafts_commit"
    assert shell.act("reject_run", "Smaller.") == "drafting"

    assert shell.go(plan_step(FIRST, files=draft), review_step()) == (
        "awaiting_approval"
    )
    assert git(shell.tree, "log", "--format=%s", "-1").strip() == "settings"
