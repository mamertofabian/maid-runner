"""Behavioral contract for what happens between two steps of a run (136-18).

The reviews of the earlier children named these gaps.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.orchestration.run_child import (
    LOCK,
    change_step,
    change_verdict,
    code_step,
    verdict_step,
)
from tests.orchestration.run_harness import make_project, open_run
from tests.orchestration.test_changed_tests import CLAIM, _changed, _status
from tests.orchestration.test_child_queue import (
    CHILD,
    FIRST,
    SECOND,
    Queue,
    _author,
    _child,
    _coder,
)
from tests.orchestration import test_lock_revision as revisions
from tests.orchestration.test_recovery import DiesAt, Driven
from tests.orchestration.test_whole_run import _final, _finding

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)


locked = revisions.run  # A fixture: a child that the installed maid has locked


def _limits(run):
    from maid_runner.orchestration.run_control import load_setup

    return load_setup(run.store, run.id).limits


@pytest.mark.parametrize("grant", ["limits", "extra_attempts"])
def test_person_can_grant_more_after_a_kill(tmp_path, monkeypatch, capsys, grant):
    from maid_runner.orchestration.approval import load_approvals

    run = Driven(tmp_path, monkeypatch, capsys).planned()
    run.answer_by_role(tmp_path)
    assert run.driver(DiesAt("verify")) == 9
    assert run.store.pending_intent(run.id) is not None
    limits = _limits(run)
    given = {"feedback": "Use a constant."}
    if grant == "limits":
        limits = replace(limits, review_rounds=9)
        given = {"limits": limits}

    assert run.resume(**given, by="Robin", terminal="/dev/pts/9") == "running"

    assert _limits(run) == limits
    last = load_approvals(run.store, run.id)[-1]
    assert (last.reason.value, last.approved_by) == (grant, "Robin")
    assert run.driver() == 0 and run.state == "ready", run.left


def test_stop_request_starts_no_other_step(tmp_path, monkeypatch):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.run_session import (
        Allowance,
        RunStoppedError,
        SessionTask,
        run_command,
        run_session,
    )
    from tests.orchestration.agent_contract import SCHEMA

    for harness in open_run(tmp_path, monkeypatch):
        context = harness.context(should_stop=lambda: True)
        task = SessionTask(AgentRole.IMPLEMENTER, "Do it", SCHEMA, Allowance())

        with pytest.raises(RunStoppedError):
            run_session(context, task)
        with pytest.raises(RunStoppedError):
            run_command(context, "check", ("true",))

        # Without the first look, both would record a step before they notice it.
        assert list(harness.owner.store.events("r1")) == []


def test_hook_that_takes_too_long_is_named_with_the_limit(tmp_path, monkeypatch):
    from maid_runner.orchestration.workspace import (
        CommitRefusedError,
        commit_paths,
        create_workspace,
    )

    project = make_project(tmp_path, monkeypatch)
    workspace = create_workspace(project, "r1")
    hook = project / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho checking app >&2\nsleep 60\n")
    hook.chmod(0o755)
    (workspace.path / "app.py").write_text("changed = True\n")

    with pytest.raises(CommitRefusedError) as raised:
        commit_paths(workspace, ["app.py"], "message\n", timeout=1)

    assert "hooks of the project" in str(raised.value)
    assert "checking app" in str(raised.value)
    assert "within 1 seconds" in str(raised.value) and not raised.value.by_hook


def test_feedback_reaches_the_implementer_while_a_claim_ends(
    tmp_path, monkeypatch, capsys
):
    """The person refused weaker tests, and the driver stopped before it went on."""
    run = Queue(tmp_path, monkeypatch, capsys).planned()
    table = SimpleNamespace(answers={})
    _status(table)
    run.answers(**table.answers)
    steps = [_author(FIRST), verdict_step(), code_step({}, claim=CLAIM)]
    weaker = change_step(_changed()), change_verdict("weakened")
    assert run.work(*steps, *weaker) == "awaiting_person weaker_test"
    assert run.act("reject_run", "Two is the only answer.") == "running"

    assert run.resume(feedback="Use a constant.") == "running"

    done = [*CHILD[:3], "test_author", "test_reviewer"]
    run.work(_coder(FIRST), should_stop=lambda: len(run.roles) == len(done) + 1)
    assert run.roles == [*done, "implementer"]
    told = run.cli.calls[-1]["prompt"]
    assert "Use a constant." in told and "Two is the only answer." in told


def test_revision_that_nobody_left_open_is_not_touched(tmp_path, monkeypatch, capsys):
    from maid_runner.orchestration.lock_revision import settle_revision
    from maid_runner.orchestration.run_control import _context

    run = Queue(tmp_path, monkeypatch, capsys).planned()
    run.work(*_child(FIRST), should_stop=lambda: len(run.roles) == 3)
    lock, events = run.read(LOCK.format(FIRST)), run.store.events(run.id)

    with run.store.own(run.id) as owner:
        settle_revision(_context(owner, run.adapters, None), FIRST)

    assert run.read(LOCK.format(FIRST)) == lock
    assert run.store.events(run.id) == events


def test_failed_revision_leaves_nothing_open(locked):
    """A driver that lives puts the files back itself. Nobody may do it later again."""
    from maid_runner.orchestration.lock_revision import settle_revision

    locked.write(revisions.CODE, revisions.GOOD)
    locked.write(revisions.TEST, revisions.STRICTER)
    locked.answers["plan revise"] = {"exit": 1, "print": "no evidence"}
    assert revisions._blocked(locked)[0] == "evidence_unavailable"
    locked.write(revisions.CODE, "corrected = True\n")
    locked.write(revisions.MANIFEST, locked.read(revisions.MANIFEST) + "# later\n")
    before = revisions._files(locked)

    settle_revision(locked.context(), revisions.SLUG)

    assert revisions._files(locked) == before


@pytest.mark.parametrize("reopened", [False, True])
def test_child_of_a_cancelled_run_is_not_in_work(
    tmp_path, monkeypatch, capsys, reopened
):
    run = Queue(tmp_path, monkeypatch, capsys).planned()
    slug, work = FIRST, "in work"
    if reopened:
        slug, work = SECOND, "in work again"
        found = _final(_finding(SECOND, "Show the unit"))
        steps = [*_child(FIRST), *_child(SECOND), found]
        run.work(*steps, should_stop=lambda: len(run.roles) == 9 and run.next == SECOND)
    else:
        run.work(*_child(FIRST), should_stop=lambda: len(run.roles) == 2)
    (shown,) = _about(run, slug)
    assert work in shown

    assert run.run("cancel", run.id)[0] == 0

    (shown,) = _about(run, slug)
    assert "not finished" in shown and "in work" not in shown


def _about(run, slug):
    lines = run.run("status", run.id)[1].splitlines()
    return [line for line in lines if line.startswith(f"- {slug}: ")]
