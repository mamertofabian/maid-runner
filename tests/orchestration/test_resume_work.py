"""Behavioral contract for resuming the work on the children of a run (136-15a)."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_child import (
    PROMOTED,
    answer,
    change_step,
    change_verdict,
    code_verdict,
    planner_step,
    verdict_step,
)
from tests.orchestration.run_harness import git
from tests.orchestration.test_child_queue import (
    ALL,
    END,
    FIRST,
    JUDGE,
    SECOND,
    Queue,
    _author,
    _child,
    _coder,
    _last,
    _test,
    _text,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

SAID = "Do it like this"
WHO = {"by": "Robin", "terminal": "/dev/pts/9"}


@pytest.fixture
def queue(tmp_path, monkeypatch, capsys):
    return Queue(tmp_path, monkeypatch, capsys)


@pytest.fixture
def approved(queue):
    """Two approved children, whose drafts are committed."""
    queue.planned()
    queue.go()
    return queue


def _reasons(run):
    from maid_runner.orchestration.approval import load_approvals

    return [item.reason.value for item in load_approvals(run.store, run.id)]


def _current(run):
    from maid_runner.orchestration.approval import current_approval

    return current_approval(run.store, run.id)


def _done(run):
    return run.next is None and run.is_clean


# --- Feedback ------------------------------------------------------------------


def test_feedback_goes_to_the_test_author_before_the_lock(queue):
    queue.planned(review_rounds=1)
    steps = [_author(FIRST), verdict_step("Test 3 too")]
    assert queue.work(*steps) == "blocked review_unresolved"
    assert "feedback" in queue.refused(queue.resume)

    assert queue.resume(feedback=SAID, **WHO) == "running"

    again = {_test(FIRST): _text(FIRST) + "\n\n# 3\n"}
    steps = [_author(FIRST, files=again), verdict_step()]
    rest = [_coder(FIRST), code_verdict(), *_last()]
    assert queue.work(*steps, *rest) == END and _done(queue)
    assert SAID in queue.cli.calls[queue.before + 2]["prompt"]


def test_feedback_goes_to_the_implementer_after_failed_gates(queue):
    queue.planned(attempts_per_gate=1)
    queue.answers(verify=JUDGE)
    steps = [_author(FIRST), verdict_step(), _coder(FIRST, 1)]
    assert queue.work(*steps) == "blocked attempts_exhausted"
    queue.answers()

    assert queue.resume(feedback=SAID, **WHO) == "running"

    rest = [_coder(FIRST), code_verdict(), *_last()]
    assert queue.work(*rest) == END and _done(queue)
    assert SAID in queue.cli.calls[queue.before + 3]["prompt"]


def test_feedback_about_a_review_grants_new_rounds(queue):
    queue.planned(review_rounds=1)
    steps = [_author(FIRST), verdict_step(), _coder(FIRST), code_verdict("Name it")]
    assert queue.work(*steps) == "blocked review_unresolved"

    assert queue.resume(feedback=SAID, **WHO) == "running"

    rest = [_coder(FIRST, "1 + 1"), code_verdict(), *_last()]
    assert queue.work(*rest) == END and _done(queue)
    implementer, reviewer = (
        queue.cli.calls[queue.before + number]["prompt"] for number in (4, 5)
    )
    assert SAID in implementer and "Name it" in implementer and SAID in reviewer


def test_feedback_about_a_claim_goes_to_its_author(queue):
    """The review limit is reached by a finding about a test."""
    queue.planned(review_rounds=1)
    steps = [_author(FIRST), verdict_step(), _coder(FIRST)]
    finding = code_verdict(tests=["No name"])
    assert queue.work(*steps, finding) == "blocked review_unresolved"

    assert queue.resume(feedback=SAID, **WHO) == "running"

    named = change_step({_test(FIRST): _text(FIRST) + "\n\n# named\n"})
    # The implementer reads the feedback too, before a new reviewer does.
    rest = [named, change_verdict(), _coder(FIRST, "1 + 1"), code_verdict()]
    assert queue.finish_first(*rest) == "running" and queue.next == SECOND
    author = queue.cli.calls[queue.before + 4]
    assert author["environment"]["MAID_RUN_SESSION"] == "test_author"
    assert SAID in author["prompt"] and "No name" in author["prompt"]


def test_feedback_after_too_many_failed_ends_lets_the_child_end(queue):
    queue.planned(attempts_per_gate=1)
    queue.go()
    hook = queue.hook("pre-commit", "echo 'I want 3'; exit 1")
    assert queue.work(*_child(FIRST)) == "blocked attempts_exhausted"
    assert "I want 3" in queue.detail
    hook.unlink()

    assert queue.resume(feedback=SAID, **WHO) == "running"

    rest = [_coder(FIRST, 3), code_verdict(), *_last()]
    assert queue.work(*rest) == END and _done(queue)
    assert SAID in queue.cli.calls[queue.before + 4]["prompt"]


def test_feedback_to_a_stopped_run_reopens_a_finished_child(approved):
    """The Outcome is there, but the person has something to say."""
    manifest = approved.tree / PROMOTED.format(FIRST)

    def has_outcome():
        return manifest.exists() and "\noutcome:" in manifest.read_text()

    approved.work(*_child(FIRST), should_stop=has_outcome)
    assert has_outcome()

    assert approved.resume(feedback=SAID, **WHO) == "running"

    assert not has_outcome()
    rest = [_coder(FIRST, "1 + 1"), code_verdict(), *_last()]
    assert approved.work(*rest) == END and _done(approved)
    assert "1 + 1" in approved.read("add_limit.py")
    assert SAID in approved.cli.calls[approved.before + 4]["prompt"]


def test_feedback_during_a_changed_contract_goes_to_the_planner(approved):
    run = SimpleNamespace(
        owner=SimpleNamespace(store=approved.store, run_id=approved.id)
    )
    gap = scripted_step(answer(gap="It needs a number"), write={})
    unavailable = scripted_step(outcome="unavailable")
    assert approved.work(gap, unavailable) == "blocked agent_unavailable"

    assert approved.resume(feedback=SAID, **WHO) == "drafting"

    stay = planner_step(run, reason="It is not needed")
    assert approved.work(stay, *_child(FIRST), *_last()) == END
    assert _done(approved) and _reasons(approved) == ["plan", "extra_attempts"]
    assert SAID in approved.cli.calls[approved.before + 2]["prompt"]


def test_feedback_is_recorded_as_a_grant_of_the_person(approved):
    before = _current(approved)
    away = scripted_step(outcome="unavailable")
    approved.work(_author(FIRST), verdict_step(), away)

    assert approved.resume(feedback=SAID, **WHO) == "running"

    now = _current(approved)
    assert _reasons(approved) == ["plan", "extra_attempts"]
    assert (now.approved_by, now.terminal) == ("Robin", "/dev/pts/9")
    assert now.approved_at > before.approved_at
    assert (now.contracts, now.limits) == (before.contracts, before.limits)


def test_feedback_without_a_child_is_refused(approved):
    approved.work(*_child(FIRST), *_last())
    assert _done(approved)

    # The run is ready, and its last reviewer has finished.
    assert "ready" in approved.refused(approved.resume, feedback=SAID)
    assert "empty" in approved.refused(approved.resume, feedback=" ")
    assert "ready" in approved.refused(approved.resume)
    assert _reasons(approved) == ["plan"]


def test_child_refuses_empty_feedback_after_the_lock(approved):
    from maid_runner.orchestration.child_queue import tell_child
    from maid_runner.orchestration.run_control import _context

    approved.work(_author(FIRST), verdict_step(), scripted_step(outcome="unavailable"))
    with approved.store.own(approved.id) as owner:
        context = _context(owner, approved.adapters, None)
        with pytest.raises(ValueError, match="empty"):
            tell_child(context, FIRST, " \n")


# --- Limits --------------------------------------------------------------------


def test_higher_limit_continues_the_work_and_is_approved(queue):
    from maid_runner.orchestration.run_control import load_setup
    from maid_runner.orchestration.run_model import RunLimits

    queue.planned(max_sessions=5)
    assert queue.work(*_child(FIRST)) == "blocked budget_exhausted"
    higher, lower = RunLimits(max_sessions=20), RunLimits(max_sessions=4)
    assert "higher limit" in queue.refused(queue.resume)
    assert "max_sessions 4" in queue.refused(queue.resume, limits=lower)
    # A limit where there was none is lower too.
    both = RunLimits(max_sessions=20, max_minutes=90)
    assert "max_minutes 90" in queue.refused(queue.resume, limits=both)
    assert _reasons(queue) == ["plan"]

    assert queue.resume(limits=higher, **WHO) == "running"

    now = _current(queue)
    assert _reasons(queue) == ["plan", "limits"] and now.limits == higher
    assert (now.approved_by, now.terminal) == ("Robin", "/dev/pts/9")
    assert load_setup(queue.store, queue.id).limits == higher
    rest = _child(FIRST)[len(queue.roles) :]
    assert queue.work(*rest, *_last()) == END and _done(queue)


def test_status_offers_the_higher_limit(queue):
    queue.planned(max_sessions=3)
    assert queue.work(_author(FIRST), verdict_step()) == "blocked budget_exhausted"

    output = queue.run("status", queue.id)[1]

    assert f"maid run resume {queue.id} with a higher --max-sessions" in output


# --- Faults --------------------------------------------------------------------


def test_forbidden_change_must_be_gone(approved):
    spoiled = {"notes.txt": "mine\n"}
    steps = [_author(FIRST), verdict_step(), _coder(FIRST)]
    steps[0]["write"] = {**steps[0]["write"], **spoiled}
    assert approved.work(*steps) == "blocked scope_violation"
    assert "notes.txt" in approved.refused(approved.resume)
    (approved.tree / "notes.txt").unlink()

    assert approved.resume() == "running"

    # The tests are there already, and the author is asked again.
    assert approved.work(*_child(FIRST), *_last()) == END
    assert _done(approved)


def test_commit_is_tried_again_once_nothing_is_staged(approved):
    git(approved.project, "config", "--unset", "user.name")
    git(approved.project, "config", "user.useConfigOnly", "true")
    assert approved.work(*_child(FIRST)) == "blocked commit_failed"
    git(approved.project, "config", "user.name", "Test")
    git(approved.tree, "add", "add_limit.py")
    assert "staged" in approved.refused(approved.resume)
    git(approved.tree, "reset", "-q")

    assert approved.resume() == "running"

    assert approved.work(*_last()) == END and _done(approved)
    assert approved.roles == ALL and _reasons(approved) == ["plan"]


def test_agent_that_was_away_is_asked_again(approved):
    from maid_runner.orchestration.run_control import resume_run

    away = scripted_step(outcome="unavailable")
    steps = [_author(FIRST), verdict_step(), away]
    assert approved.work(*steps) == "blocked agent_unavailable"

    position = resume_run(approved.store, approved.id, adapters=approved.adapters)
    assert position.state.value == "running" and position.block is None

    rest = [_coder(FIRST), code_verdict(), *_last()]
    assert approved.work(*rest) == END and _done(approved)


# --- The commands --------------------------------------------------------------


def test_resume_goes_on_after_a_stop_without_a_terminal(approved):
    approved.work(_author(FIRST), should_stop=lambda: len(approved.roles) == 1)
    assert approved.state == "running"
    approved.cli.plan(verdict_step(), *_child(FIRST)[2:], *_last())

    code, output, _ = approved.run("resume", approved.id)

    assert code == 0 and _done(approved)
    assert f"- {SECOND}: committed as" in output


def test_feedback_and_limits_need_the_terminal_of_the_person(queue):
    queue.planned(attempts_per_gate=1, max_sessions=50)
    queue.answers(verify=JUDGE)
    queue.work(_author(FIRST), verdict_step(), _coder(FIRST, 1))
    queue.answers()
    for option in (("--feedback", SAID), ("--max-sessions", "90")):
        code, _, errors = queue.run("resume", queue.id, *option)
        assert (code, "terminal" in errors) == (1, True)
    assert _reasons(queue) == ["plan"] and queue.state == "blocked"
    queue.cli.plan(_coder(FIRST), code_verdict(), *_last())

    code, _ = queue.in_terminal(
        *("resume", queue.id, "--feedback", SAID, "--max-sessions", "90")
    )

    assert code == 0 and _done(queue)
    assert _reasons(queue) == ["plan", "extra_attempts", "limits"]
    now = _current(queue)
    assert now.limits.max_sessions == 90 and now.limits.attempts_per_gate == 1
    assert now.terminal.startswith("/dev/pts/") and now.approved_by != "Kim"
