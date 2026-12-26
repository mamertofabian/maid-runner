"""Behavioral contract for the actions of a person on a run (136-09a).

The agent is scripted and ``maid`` is a stand-in, but git, the run store and the
processes are real.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from dataclasses import FrozenInstanceError, replace

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_harness import (
    DRAFT,
    draft_text,
    git,
    plan_answer,
    plan_step,
    review_step,
)
from tests.orchestration.run_person import Person

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)


@pytest.fixture
def person(tmp_path, monkeypatch):
    return Person(tmp_path, monkeypatch)


@pytest.fixture
def planned(person):
    """A run whose plan waits for approval."""
    person.begin()
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    return person


# --- Start -------------------------------------------------------------------


def test_new_run_is_planned_in_its_own_worktree(person):
    from maid_runner.orchestration.planning import load_planning

    run_id = person.begin("Add a higher limit")

    assert person.store.load(run_id).position.state.value == "drafting"
    assert person.cli.calls == []
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert load_planning(person.store, run_id).inputs[0].text == "Add a higher limit"
    assert (person.tree / DRAFT.format("add-limit")).is_file()
    assert git(person.project, "status", "--porcelain") == ""
    assert git(person.tree, "branch", "--show-current").strip() == f"maid-run/{run_id}"
    assert person.commits == []


def test_run_keeps_the_settings_from_its_start(person):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.run_control import RunSetup, begin_run, load_setup
    from maid_runner.orchestration.run_model import RunLimits

    limits = RunLimits(max_sessions=9, max_reported_cost=2.5)
    person.id = begin_run(person.project, "Do it", limits, person.adapters)
    person.config.write_text("orchestration: {checks: ['false']}\n")

    setup = load_setup(person.store, person.id)

    assert isinstance(setup, RunSetup)
    assert setup.limits == limits
    assert setup.agents.roles[AgentRole.PLANNER].model == "scripted-model"
    assert setup.driver.checks == (("true",),)
    assert (
        setup.workspace.base_commit == git(person.project, "rev-parse", "HEAD").strip()
    )
    assert setup.base_checked is False
    with pytest.raises(FrozenInstanceError):
        setup.base_checked = True


@pytest.mark.parametrize(
    ("task", "config", "reason"),
    [
        (" \n", None, "describe"),
        ("Do it", "orchestration: {roles: {default: {agent: other}}}", "other"),
        ("Do it", "orchestration: {checks: 3}", "checks"),
    ],
)
def test_unusable_start_leaves_no_run(person, task, config, reason):
    from maid_runner.orchestration.run_control import RunControlError

    if config:
        person.config.write_text(config)

    with pytest.raises(RunControlError, match=reason):
        person.begin(task)

    assert person.store.list_runs() == ()


def test_run_without_a_worktree_is_cancelled(person):
    from maid_runner.orchestration.run_control import RunControlError

    person.config.write_text(
        person.config.read_text() + "  worktree_directory: inside\n"
    )

    with pytest.raises(RunControlError, match="inside"):
        person.begin()

    (run_id,) = person.store.list_runs()
    assert person.store.load(run_id).position.state.value == "cancelled"


def test_claude_is_a_known_agent():
    from maid_runner.orchestration.run_control import ADAPTERS

    assert ADAPTERS["claude"].name == "claude"


def test_interrupted_start_can_only_be_cancelled(person):
    from maid_runner.orchestration.run_control import cancel_run

    person.id = person.store.create().run_id

    for action in (person.go, person.resume):
        assert "start again" in person.refused(action)
    assert cancel_run(person.store, person.id) is True
    assert "cancelled" in person.refused(person.resume)


# --- Preflight ---------------------------------------------------------------


def test_failing_base_blocks_before_any_agent_and_can_be_repaired(person):
    person.maid_fails.touch()
    person.begin()

    assert person.go(plan_step("add-limit"), review_step()) == "blocked environment"

    assert person.cli.calls == []
    assert "validate" in person.detail and str(person.tree) in person.detail
    assert "validate" in person.refused(person.resume)
    # The person repairs the base with a commit on the branch of the run.
    (person.tree / "app.py").write_text("def limit():\n    return 3\n")
    git(person.tree, "commit", "-q", "-a", "-m", "repair")
    person.maid_fails.unlink()
    assert person.resume() == "drafting"
    assert person.detail is None
    assert person.go() == "awaiting_approval"
    assert (
        person.approval().base_commit == git(person.tree, "rev-parse", "HEAD").strip()
    )


def test_stop_during_preflight_is_not_a_failure(person):
    slow = person.maid_log.with_name("maid.log.slow")
    slow.touch()
    person.begin()

    assert person.go(should_stop=person.maid_log.exists) == "drafting"

    slow.unlink()
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


def test_base_is_checked_only_once(planned):
    planned.act("reject_run", "Use 5")
    planned.go(plan_step("add-limit"), review_step())

    commands = planned.maid_log.read_text().splitlines()

    assert commands.count("validate --allow-empty") == commands.count("test") == 1


# --- Questions, feedback and approval ----------------------------------------


def test_repair_before_the_first_check_gives_the_run_a_new_base(person):
    """A draft that the repair removed is no foreign draft any more."""
    person.begin()
    git(person.tree, "rm", "-q", DRAFT.format("foreign"))
    git(person.tree, "commit", "-q", "-m", "repaired")

    assert person.go(plan_step("foreign"), review_step()) == "awaiting_approval"


def test_answer_continues_the_planning(person):
    from maid_runner.orchestration.run_control import answer_questions

    person.begin()
    assert person.go(plan_step(questions=["Which limit?"])) == "needs_input"

    assert "empty" in person.refused(answer_questions, person.store, person.id, " ")
    assert "answer" in person.refused(person.approve)
    assert person.act("answer_questions", "Ten") == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert "Ten" in person.cli.calls[1]["prompt"]


def test_rejected_plan_goes_back_with_the_feedback(planned):
    assert planned.act("reject_run", "Use 5 instead") == "drafting"

    assert planned.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert "Use 5 instead" in planned.cli.calls[2]["prompt"]


def test_approval_covers_what_was_planned(planned):
    from maid_runner.orchestration.approval import current_approval
    from maid_runner.orchestration.planning import load_planning
    from maid_runner.orchestration.run_control import load_setup

    assert planned.approve(commits=False) == "approved"

    approval = current_approval(planned.store, planned.id)
    setup = load_setup(planned.store, planned.id)
    assert approval.plan == load_planning(planned.store, planned.id).plan
    assert [item.slug for item in approval.contracts] == ["add-limit"]
    assert approval.contracts[0].contract["goal"] == "Add add-limit"
    assert approval.contracts[0].promoted_path == "manifests/add-limit.manifest.yaml"
    assert approval.epic is None
    assert approval.base_commit == setup.workspace.base_commit
    assert (approval.limits, approval.check_commands) == (setup.limits, (("true",),))
    assert approval.role_settings["roles"]["planner"]["agent"] == "scripted"
    assert DRAFT.format("add-limit") in approval.acknowledged_paths
    assert (approval.approved_by, approval.terminal) == ("Kim", "/dev/pts/1")
    assert approval.commits_granted is False


def test_plan_that_changed_while_it_was_read_is_not_approved(planned):
    from maid_runner.orchestration.run_control import approve_run

    read = planned.approval()
    (planned.tree / DRAFT.format("add-limit")).write_text(
        draft_text("add-limit").replace("int", "str")
    )

    reason = planned.refused(approve_run, planned.store, planned.id, read)
    assert "resume" in reason and "resume" in planned.refused(planned.approval)
    assert planned.resume() == "drafting"
    assert planned.go(review_step()) == "awaiting_approval"
    assert planned.cli.calls[-1]["environment"]["MAID_RUN_SESSION"] == "plan_reviewer"
    assert planned.approve() == "approved"


def test_interrupted_approval_can_be_given_again(planned):
    with planned.store.own(planned.id) as owner:
        data = {"action": "approved", "reason": "plan", "digest": "never written"}
        owner.record_intent("approval", data)

    assert planned.approve() == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


def test_interrupted_rejection_of_the_commit_can_be_given_again(planned):
    planned.approve(commits=False)
    planned.go()
    with planned.store.own(planned.id) as owner:
        owner.record_intent("approval", {"action": "withdrawn"})

    assert planned.act("reject_run", "Smaller steps") == "drafting"
    assert planned.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


@pytest.mark.parametrize("ending", ["reject", "edit"])
@pytest.mark.parametrize("complete", [False, True])
def test_approval_that_was_recorded_before_a_kill_does_not_outlive_the_plan(
    planned, monkeypatch, ending, complete
):
    """The driver can die after the record and before the state."""
    from maid_runner.orchestration.approval import current_approval, record_approval
    from maid_runner.orchestration.run_store import RunOwner

    def die(*_):
        raise KeyboardInterrupt

    with planned.store.own(planned.id) as owner, monkeypatch.context() as patch:
        if complete:
            record_approval(owner, planned.approval())
        else:
            patch.setattr(RunOwner, "record_result", die)
            with pytest.raises(KeyboardInterrupt):
                record_approval(owner, planned.approval())

    if ending == "reject":
        assert planned.act("reject_run", "Use 5") == "drafting"
    else:
        (planned.tree / DRAFT.format("add-limit")).write_text(draft_text() + "# x\n")
        assert planned.resume() == "drafting"

    assert current_approval(planned.store, planned.id) is None


@pytest.mark.parametrize("complete", [False, True])
def test_commit_is_not_accepted_after_an_interrupted_rejection(planned, complete):
    from maid_runner.orchestration.approval import withdraw_approval
    from maid_runner.orchestration.run_control import accept_run

    planned.approve(commits=False)
    planned.go()
    with planned.store.own(planned.id) as owner:
        if complete:
            withdraw_approval(owner)
        else:
            owner.record_intent("approval", {"action": "withdrawn"})

    assert "reject" in planned.refused(accept_run, planned.store, planned.id)
    assert planned.act("reject_run", "Smaller steps") == "drafting"


def test_commit_is_not_accepted_after_a_rejection_that_was_killed(planned, monkeypatch):
    from maid_runner.orchestration import run_control

    planned.approve(commits=False)
    planned.go()

    def die(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run_control, "tell_planner", die)
        with pytest.raises(KeyboardInterrupt):
            planned.act("reject_run", "Smaller steps")

    accept = run_control.accept_run
    assert "reject" in planned.refused(accept, planned.store, planned.id)
    assert "empty" in planned.refused(
        run_control.reject_run, planned.store, planned.id, " "
    )
    assert planned.act("reject_run", "Smaller steps") == "drafting"


def test_rejection_of_a_plan_that_was_killed_goes_on(planned, monkeypatch):
    from maid_runner.orchestration import run_control

    def die(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run_control, "advance", die)
        with pytest.raises(KeyboardInterrupt):
            planned.act("reject_run", "Smaller steps")

    assert planned.resume() == "drafting"
    assert planned.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert "Smaller steps" in planned.cli.calls[2]["prompt"]


def test_another_permission_than_the_confirmed_one_is_not_recorded(planned):
    from maid_runner.orchestration.run_control import approve_run
    from maid_runner.orchestration.run_model import RunLimits

    forged = replace(planned.approval(), limits=RunLimits(attempts_per_gate=99))

    reason = planned.refused(approve_run, planned.store, planned.id, forged)
    assert "read it again" in reason


def test_agent_session_cannot_decide_anything(planned, monkeypatch):
    from maid_runner.orchestration.run_control import (
        accept_run,
        answer_questions,
        cancel_run,
        reject_run,
    )

    run = planned.store, planned.id
    monkeypatch.setenv("MAID_RUN_SESSION", "planner")
    for action in (
        planned.approve,
        planned.begin,
        planned.resume,
        planned.go,
        lambda: answer_questions(*run, "Ten"),
        lambda: reject_run(*run, "No"),
        lambda: cancel_run(*run),
    ):
        assert "agent session" in planned.refused(action)
    assert len(planned.store.list_runs()) == 1
    monkeypatch.delenv("MAID_RUN_SESSION")
    planned.approve(commits=False)
    planned.go()
    monkeypatch.setenv("MAID_RUN_SESSION", "planner")
    assert "agent" in planned.refused(accept_run, planned.store, planned.id)


# --- The commit of the drafts ------------------------------------------------


def test_permitted_commit_holds_exactly_the_approved_drafts(person):
    from maid_runner.orchestration.run_control import drafts_commit

    epic = "manifests/drafts/limits.epic.yaml"
    text = "# manifest-kind: epic\n" + draft_text("limits").replace("limits.py", epic)
    person.begin()
    person.go(plan_step("add-limit", files={epic: text}, epic=epic), review_step())
    person.approve()
    assert drafts_commit(person.store, person.id) is None

    assert person.go() == "approved"

    (subject,) = person.commits
    assert person.id in subject
    assert "Co-Authored" not in git(person.tree, "log", "-1", "--format=%B")
    changed = git(person.tree, "diff", "--name-only", "main", "HEAD").split()
    assert changed == [DRAFT.format("add-limit"), epic]
    assert git(person.tree, "status", "--porcelain") == ""
    head = git(person.tree, "rev-parse", "HEAD").strip()
    assert drafts_commit(person.store, person.id) == head
    assert person.go() == "approved" and len(person.commits) == 1


def test_commit_without_permission_waits_for_the_person(planned):
    planned.approve(commits=False)

    assert planned.go() == "awaiting_person drafts_commit"
    assert planned.commits == []
    assert planned.act("accept_run") == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


def test_rejected_commit_withdraws_the_approval(planned):
    from maid_runner.orchestration.approval import current_approval

    planned.approve(commits=False)
    planned.go()

    assert planned.act("reject_run", "Smaller steps") == "drafting"

    assert current_approval(planned.store, planned.id) is None
    assert planned.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert planned.commits == []
    assert "Smaller steps" in planned.cli.calls[2]["prompt"]


def _change_approval_record(planned):
    from maid_runner.orchestration.run_store import find_run_root

    record = find_run_root(planned.project) / planned.id / "approval.json"
    record.write_text(record.read_text().replace("Kim", "Sam"))


def test_changed_approval_needs_a_new_one_and_a_new_permission(planned):
    planned.approve(commits=False)
    planned.go()
    planned.act("accept_run")
    _change_approval_record(planned)

    assert planned.go() == "blocked approval_invalid"
    assert planned.resume() == "awaiting_approval"
    assert planned.approve(commits=False) == "approved"
    assert planned.go() == "awaiting_person drafts_commit"
    assert planned.commits == []


@pytest.mark.parametrize("problem", ["hook", "edited", "foreign", "staged", "commits"])
def test_commit_that_is_not_possible_blocks_until_it_is(planned, problem):
    planned.approve()
    draft = planned.tree / DRAFT.format("add-limit")
    if problem == "hook":
        hook = planned.hook("pre-commit", "echo refused by the hook", "exit 1")
    elif problem == "commits":
        git(planned.tree, "commit", "-q", "--allow-empty", "-m", "by somebody")
    elif problem == "edited":
        draft.write_text(draft_text("add-limit").replace("int", "str"))
    elif problem == "foreign":
        (planned.tree / "extra.py").write_text("x = 1\n")
    else:
        git(planned.tree, "add", ".")

    assert planned.go() == "blocked commit_failed"

    expected = {
        "hook": "refused by the hook",
        "edited": "add-limit",
        "foreign": "extra.py",
        "staged": "staged",
        "commits": "commits",
    }
    assert expected[problem] in planned.detail
    assert planned.commits == (["by somebody"] if problem == "commits" else [])
    if problem == "hook":
        hook.unlink()
    else:
        assert expected[problem] in planned.refused(planned.resume)
        draft.write_text(draft_text("add-limit"))
        git(planned.tree, "reset", "-q", "main")
        (planned.tree / "extra.py").unlink(missing_ok=True)
    assert planned.resume() == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


@pytest.mark.parametrize("made", [False, True])
def test_interrupted_commit_is_finished_exactly_once(planned, made):
    planned.approve()
    with planned.store.own(planned.id) as owner:
        owner.record_intent("drafts_commit")
    if made:
        git(planned.tree, "add", ".")
        git(planned.tree, "commit", "-q", "-m", "made before the driver died")

    assert planned.go() == "approved"

    assert len(planned.commits) == 1
    assert git(planned.tree, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    "left", ["staged", "more files", "edited draft", "foreign parent", "leftover"]
)
def test_unclear_commit_waits_until_the_person_cleared_it(planned, left):
    planned.approve()
    draft = planned.tree / DRAFT.format("add-limit")
    with planned.store.own(planned.id) as owner:
        owner.record_intent("drafts_commit")
    if left == "more files":
        (planned.tree / "extra.py").write_text("x = 1\n")
    elif left == "edited draft":
        draft.write_text(draft_text("add-limit").replace("int", "str"))
    elif left == "foreign parent":
        git(planned.tree, "commit", "-q", "--allow-empty", "-m", "by somebody")
    git(planned.tree, "add", ".")
    if left != "staged":
        git(planned.tree, "commit", "-q", "-m", "the drafts")
    if left == "leftover":
        (planned.tree / "extra.py").write_text("x = 1\n")

    assert planned.go() == "blocked recovery_ambiguous"
    assert "git reset" in planned.refused(planned.resume)
    git(planned.tree, "reset", "-q", "main")
    draft.write_text(draft_text("add-limit"))
    (planned.tree / "extra.py").unlink(missing_ok=True)

    assert planned.resume() == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


def test_interrupted_commit_of_a_changed_approval_can_be_cleared(planned):
    planned.approve()
    with planned.store.own(planned.id) as owner:
        owner.record_intent("drafts_commit")
    git(planned.tree, "add", ".")
    git(planned.tree, "commit", "-q", "-m", "made before the driver died")
    _change_approval_record(planned)

    assert planned.go() == "blocked recovery_ambiguous"
    git(planned.tree, "reset", "-q", "main")
    assert planned.resume() == "approved"
    assert planned.go() == "blocked approval_invalid"
    assert planned.resume() == "awaiting_approval"

    assert planned.approve() == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


def test_commit_that_could_not_be_undone_is_found_again(planned):
    planned.approve()
    lock = planned.project / f".git/worktrees/{planned.id}/index.lock"
    hook = planned.hook("post-commit", f"touch extra.py {lock}")

    assert planned.go() == "blocked recovery_ambiguous"

    assert len(planned.commits) == 1
    for path in (hook, lock, planned.tree / "extra.py"):
        path.unlink()
    assert planned.resume() == "approved"
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


def test_made_commit_is_not_lost_if_git_cannot_answer_at_first(planned):
    from maid_runner.orchestration.run_control import drafts_commit

    planned.approve()
    with planned.store.own(planned.id) as owner:
        owner.record_intent("drafts_commit")
    git(planned.tree, "add", ".")
    git(planned.tree, "commit", "-q", "-m", "made before the driver died")
    git(planned.tree, "checkout", "-q", "--detach")

    assert planned.go() == "blocked commit_failed"
    assert "branch" in planned.refused(planned.resume)
    git(planned.tree, "checkout", "-q", f"maid-run/{planned.id}")

    assert planned.resume() == "approved"
    assert planned.go() == "approved"
    head = git(planned.tree, "rev-parse", "HEAD").strip()
    assert drafts_commit(planned.store, planned.id) == head
    assert len(planned.commits) == 1


def test_commit_without_supervision_blocks(planned, monkeypatch):
    from maid_runner.core.command_supervision import SupervisionUnavailableError
    from maid_runner.orchestration import child_commit

    def unavailable(*_, **__):
        raise SupervisionUnavailableError("no supervision here")

    planned.approve()
    with monkeypatch.context() as patch:
        patch.setattr(child_commit, "commit_paths", unavailable)
        assert planned.go() == "blocked commit_failed"

    assert "no supervision" in planned.detail
    assert planned.resume() == "approved"
    assert planned.go() == "approved" and len(planned.commits) == 1


def test_stop_during_the_commit_is_not_a_failure(planned):
    planned.approve()
    hook = planned.hook("pre-commit", "sleep 60")
    log = planned.maid_log.with_name("hook.log")

    assert planned.go(should_stop=log.exists) == "approved"

    assert log.exists() and planned.commits == []
    hook.unlink()
    assert planned.go() == "approved"
    assert len(planned.commits) == 1


# --- Blocked planning --------------------------------------------------------


def test_guarded_change_blocks_until_it_is_reverted(person):
    person.begin()
    bad = plan_step("add-limit") | {"run": [["git", "add", "."]]}

    assert person.go(bad) == "blocked scope_violation"

    assert "index" in person.refused(person.resume)
    git(person.tree, "reset", "-q")
    assert person.resume() == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


def test_forbidden_change_blocks_until_it_is_reverted(person):
    person.begin()
    bad = plan_step("add-limit", files={"app.py": "x = 1\n"})

    assert person.go(bad, plan_step("add-limit")) == "blocked scope_violation"

    assert "app.py" in person.refused(person.resume)
    git(person.tree, "checkout", "-q", "app.py")
    assert person.resume() == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


@pytest.mark.parametrize("approved", [False, True])
def test_file_of_the_person_blocks_only_until_it_is_gone(planned, approved):
    """The approval came after the last session, which is not to blame for it."""
    if approved:
        planned.approve(commits=False)
        planned.go()
    (planned.tree / "notes.txt").write_text("mine\n")
    planned.act("reject_run", "Smaller steps")

    assert planned.go() == "blocked scope_violation"
    assert "notes.txt" in planned.refused(planned.resume)
    (planned.tree / "notes.txt").unlink()

    assert planned.resume() == "drafting"
    assert planned.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


@pytest.mark.skipif(not os.geteuid(), reason="root can read every file")
def test_unreadable_draft_blocks_instead_of_ending_the_driver(planned):
    planned.act("reject_run", "Use 5")
    draft = planned.tree / DRAFT.format("add-limit")
    draft.chmod(0)

    assert planned.go(plan_step("add-limit"), review_step()) == "blocked environment"

    assert "add-limit" in planned.detail
    draft.chmod(0o600)
    assert planned.resume() == "drafting"
    assert planned.go() == "awaiting_approval"


def test_planning_without_progress_needs_feedback(person):
    person.begin()
    empty = scripted_step(plan_answer("add-limit"))

    assert person.go(empty, empty) == "blocked no_progress"

    assert "feedback" in person.refused(person.resume)
    assert "feedback" in person.refused(person.resume, feedback=" ")
    assert person.resume(feedback="Write the file") == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"
    assert "Write the file" in person.cli.calls[2]["prompt"]


def test_reached_limit_needs_a_higher_one(person):
    from maid_runner.orchestration.run_model import RunLimits

    person.begin(limits=RunLimits(max_sessions=1))

    assert (
        person.go(plan_step("add-limit"), review_step()) == "blocked budget_exhausted"
    )

    assert "limit" in person.refused(person.resume)
    assert "limit" in person.refused(person.resume, limits=RunLimits(max_sessions=1))
    more = RunLimits(max_sessions=5)
    assert "empty" in person.refused(person.resume, feedback=" ", limits=more)
    assert person.resume(limits=RunLimits(max_sessions=2)) == "drafting"
    assert person.go() == "awaiting_approval"
    assert person.approval().limits.max_sessions == 2


def test_resume_that_was_killed_can_be_given_again(person, monkeypatch):
    from maid_runner.orchestration import run_control
    from maid_runner.orchestration.run_model import RunLimits

    person.begin(limits=RunLimits(max_sessions=1))
    person.go(plan_step("add-limit"), review_step())
    more = RunLimits(max_sessions=2)

    def die(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run_control, "advance", die)
        with pytest.raises(KeyboardInterrupt):
            person.resume(limits=more)

    assert person.resume(limits=more) == "drafting"
    assert person.go() == "awaiting_approval"


def test_failed_agent_is_tried_again(person):
    person.begin()

    assert (
        person.go(scripted_step(outcome="usage_limit")) == "blocked agent_unavailable"
    )
    assert person.resume() == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


def test_feedback_and_limits_are_refused_once_the_plan_is_approved(planned):
    from maid_runner.orchestration.run_model import RunLimits

    planned.approve(commits=False)

    planned.refused(planned.resume, feedback="Do more")
    planned.refused(planned.resume, limits=RunLimits(max_sessions=2))
    planned.go()
    assert "accept" in planned.refused(planned.resume)


@pytest.mark.parametrize("problem", ["draft", "worktree"])
def test_plan_that_cannot_be_read_is_a_refusal(planned, problem):
    path = planned.tree
    if problem == "draft":
        path = path / DRAFT.format("add-limit")
        path.chmod(0)
    else:
        path.rename(path.with_name("moved"))

    for action in (planned.resume, planned.approval):
        assert planned.refused(action)

    if problem == "draft":
        path.chmod(0o600)
    else:
        path.with_name("moved").rename(path)
    assert planned.approve() == "approved"


def test_run_that_waits_for_a_decision_is_not_resumed(planned):
    assert "approve" in planned.refused(planned.resume)


# --- Stop, interruption and cancel -------------------------------------------


def test_stopped_run_goes_on_later(person):
    person.begin()

    assert person.go(plan_step("add-limit"), should_stop=lambda: True) == "drafting"
    assert person.cli.calls == []

    asked = []
    person.cli.plan(scripted_step(hang=True))
    assert (
        person.go(should_stop=lambda: person.cli.is_hanging or asked.append(1))
        == "drafting"
    )
    assert person.cli.end_detached_child() is False
    assert person.resume() == "drafting"
    assert person.go(plan_step("add-limit"), review_step()) == "awaiting_approval"


@pytest.mark.parametrize("forbidden", ["", "app.py", "index"])
def test_killed_driver_leaves_a_run_that_can_be_resumed(person, forbidden):
    person.begin()
    draft = "manifests/drafts/mine.manifest.yaml"
    left = {
        "": {},
        "app.py": {"write": {"app.py": "x = 1\n"}},
        "index": {"write": {draft: "x\n"}, "run": [["git", "add", draft]]},
    }
    driver = person.driver(scripted_step(hang=True, **left[forbidden]))
    os.kill(driver, signal.SIGKILL)
    os.waitpid(driver, 0)
    # The agent ends with the driver, a moment later.
    deadline = time.monotonic() + 20
    while person.store.is_owned(person.id) or person.cli.detached_child_runs:
        assert time.monotonic() < deadline
        time.sleep(0.05)

    steps = plan_step("add-limit"), review_step()
    if forbidden:
        assert person.go(*steps) == "blocked scope_violation"
        assert forbidden in person.refused(person.resume)
        git(person.tree, "reset", "-q", "--hard")
    assert person.resume() == "drafting"
    assert person.go(*steps) == "awaiting_approval"


def test_cancelled_run_keeps_its_worktree_and_branch(planned):
    from maid_runner.orchestration.run_control import cancel_run

    assert cancel_run(planned.store, planned.id) is True

    assert planned.store.load(planned.id).position.state.value == "cancelled"
    assert (planned.tree / DRAFT.format("add-limit")).is_file()
    assert f"maid-run/{planned.id}" in git(planned.project, "branch")
    assert "cancelled" in planned.refused(cancel_run, planned.store, planned.id)
    assert "nothing" in planned.refused(planned.approve)


def test_finished_run_allows_nothing(planned):
    from maid_runner.orchestration.run_control import (
        RunControlError,
        accept_run,
        answer_questions,
        approve_run,
        block_detail,
        cancel_run,
        continue_run,
        drafts_commit,
        propose_approval,
        reject_run,
        resume_run,
    )

    approval = planned.approval()
    run = planned.store, planned.id
    cancel_run(*run)

    for action in (
        lambda: answer_questions(*run, "Ten"),
        lambda: reject_run(*run, "No"),
        lambda: propose_approval(*run, commits_granted=True, by="Kim", terminal="x"),
        lambda: approve_run(*run, approval),
        lambda: accept_run(*run),
        lambda: resume_run(*run, adapters=planned.adapters),
        lambda: cancel_run(*run),
    ):
        with pytest.raises(RunControlError, match="cancelled"):
            action()
    assert (block_detail(*run), drafts_commit(*run)) == (None, None)
    position = continue_run(*run, planned.adapters)
    assert position == planned.store.load(planned.id).position


def test_cancel_ends_a_live_driver_and_its_agent(person):
    from maid_runner.orchestration.run_control import cancel_run

    person.begin()
    driver = person.driver(scripted_step(hang=True))

    assert cancel_run(person.store, person.id) is True

    os.waitpid(driver, 0)
    assert person.store.load(person.id).position.state.value == "cancelled"
    assert person.cli.end_detached_child() is False


def test_second_driver_is_refused(person):
    from maid_runner.orchestration.run_store import RunOwnedError

    person.begin()

    with person.store.own(person.id), pytest.raises(RunOwnedError):
        person.go(plan_step("add-limit"))

    assert person.cli.calls == []


def test_driver_that_stops_late_cancels_the_run_itself(person):
    from maid_runner.orchestration.run_control import cancel_run

    person.begin()
    with person.store.own(person.id):
        assert cancel_run(person.store, person.id, patience=0.0) is False
        assert person.store.load(person.id).position.state.value == "drafting"

    assert person.go(plan_step("add-limit")) == "cancelled"
    assert person.cli.calls == []


def test_cancel_during_the_preflight_of_a_resume_ends_the_run(person):
    person.begin()
    person.maid_fails.touch()
    assert person.go() == "blocked environment"
    person.maid_fails.rename(person.maid_fails.with_suffix(".slow"))

    def ask():
        person.store.request_cancel(person.id)
        return False

    start = time.monotonic()
    assert person.resume(should_stop=ask) == "cancelled"
    assert time.monotonic() - start < 30


def test_run_that_is_cancelled_while_it_plans_ends_cancelled(person, monkeypatch):
    """The request can come when the driver has nothing left to stop."""
    from maid_runner.orchestration import run_control

    plan = run_control.run_planning

    def planning(context):
        position = plan(context)
        person.store.request_cancel(person.id)
        return position

    monkeypatch.setattr(run_control, "run_planning", planning)
    person.begin()

    assert person.go(plan_step("add-limit"), review_step()) == "cancelled"


def test_cancel_request_is_seen_without_ownership(person):
    from maid_runner.orchestration.run_store import RunStore, RunStoreError

    assert isinstance(person.store, RunStore)
    person.id = person.store.create().run_id
    with person.store.own(person.id) as owner:
        assert person.store.cancel_requested(person.id) is False
        person.store.request_cancel(person.id)
        person.store.request_cancel(person.id)
        assert person.store.cancel_requested(person.id) is True
        with pytest.raises(RunStoreError):
            owner.save_file("cancel", b"")
    with pytest.raises(RunStoreError):
        person.store.request_cancel("unknown")
