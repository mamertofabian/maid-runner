"""Behavioral contract for safe revisions of a lock (136-10c)."""

from __future__ import annotations

import json
import sys

import pytest

from tests.orchestration.run_child import (
    COMMAND,
    LOCK,
    PROMOTED,
    RED,
    SLUG,
    TEST,
    ChildRun,
    author_step,
    child_draft,
    verdict_step,
)
from tests.orchestration.run_harness import DRAFT, git, open_run

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.orchestration.lock_revision import RevisionForm
except ModuleNotFoundError:
    pass

MODULE = "maid_runner.orchestration.lock_revision"
CODE = "add_limit.py"
GOOD = "def higher() -> int:\n    return 2\n"
MANIFEST, LOCKED = PROMOTED.format(SLUG), LOCK.format(SLUG)
LATER = DRAFT.format("show-limit")
STRICTER = f"{RED}\n\ndef test_type():\n    from add_limit import higher\n\n    assert type(higher()) is int\n"


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A run whose first child is locked by the installed maid."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for harness in open_run(tmp_path, monkeypatch):
        run = ChildRun(harness, tmp_path)
        run.answers["real"] = True
        run.write(DRAFT.format("foreign"), child_draft("foreign"))
        run.start()
        run.harden(author_step(), verdict_step())
        assert run.record().created
        yield run


def _revise(run, reason="A better test", drafts=(LATER,), **options):
    from maid_runner.orchestration.lock_revision import revise_lock

    return revise_lock(run.context(**options), SLUG, reason, drafts)


def _blocked(run, **options):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as caught:
        _revise(run, **options)
    return caught.value.reason.value, caught.value.detail


def _files(run):
    return {name: run.read(name) for name in (LOCKED, MANIFEST, TEST, CODE)}


def _lock(run):
    return json.loads(run.read(LOCKED))


def _problem(run):
    from maid_runner.orchestration.child_lock import lock_problem

    return lock_problem(run.context(), SLUG)


def _change_manifest(run, old, new):
    text = run.read(MANIFEST)
    assert old in text
    run.write(MANIFEST, text.replace(old, new, 1))


# --- The three forms -----------------------------------------------------------


def test_lock_that_still_matches_is_left_alone(run):
    before = _files(run)
    run.write(CODE, GOOD)

    assert _revise(run) is None

    assert _files(run) == {**before, CODE: GOOD}
    assert "plan revise" not in run.commands


@pytest.mark.parametrize("implemented", [False, True])
def test_change_of_context_keeps_the_evidence(run, implemented):
    from maid_runner.orchestration.lock_revision import LockRevision

    before = _lock(run)
    if implemented:
        run.write(CODE, GOOD)
    _change_manifest(run, "validate:", "  read:\n  - app.py\nvalidate:")

    assert _revise(run) == LockRevision(RevisionForm.PRESERVE, ())

    after = _lock(run)
    assert after["red_evidence"] == before["red_evidence"]
    assert after["revision"] == before["revision"] + 1
    assert _problem(run) is None


def test_changed_test_without_code_gets_new_evidence(run):
    run.write(TEST, RED.replace("== 2", "== 3"))

    revision = _revise(run)

    assert (revision.form, revision.tolerated) == (RevisionForm.PLAIN, ())
    lock = _lock(run)
    assert lock["revisions"][-1]["reason"] == "A better test"
    assert lock["red_evidence"]["red"] is True and _problem(run) is None
    # The new lock is the one that the next revision starts from.
    run.write(TEST, STRICTER)
    assert _revise(run).form is RevisionForm.PLAIN


def test_code_is_put_aside_and_comes_back(run):
    from maid_runner.orchestration.lock_revision import LockRevision

    run.write(CODE, GOOD)
    run.write(TEST, STRICTER)
    _change_manifest(
        run,
        "name: test_higher\n",
        "name: test_higher\n    - kind: test_function\n      name: test_type\n",
    )

    assert _revise(run) == LockRevision(RevisionForm.STASH, ())

    assert run.read(CODE) == GOOD and run.read(TEST) == STRICTER
    assert git(run.path, "stash", "list") == "" and _problem(run) is None
    evidence = _lock(run)["red_evidence"]["commands"][0]
    assert "No module named 'add_limit'" in evidence["output_tail"]


def test_changed_later_draft_is_tolerated_and_recorded(run):
    from maid_runner.orchestration.lock_revision import LockRevision

    run.write(CODE, GOOD)
    run.write(TEST, STRICTER)
    changed = child_draft("show-limit").replace("Add show-limit", "Show it")
    run.write(LATER, changed)

    assert _revise(run) == LockRevision(RevisionForm.STASH, (LATER,))

    assert run.read(LATER) == changed and run.read(CODE) == GOOD
    events = [
        event
        for event in run.owner.store.events("r1")
        if event.step == "lock_revision" and event.kind == "result"
    ]
    assert [event.data for event in events] == [
        {
            "child": SLUG,
            "reason": "A better test",
            "form": "stash",
            "tolerated": [LATER],
        }
    ]


@pytest.mark.parametrize(
    "old, new",
    [
        ("returns: int", "returns: float"),
        (f"- {COMMAND}\n", f"- {COMMAND}\n- python -m pytest {TEST} -v\n"),
    ],
    ids=["artifact", "command"],
)
def test_changed_promise_needs_new_evidence(run, old, new):
    run.write(CODE, GOOD)
    _change_manifest(run, old, new)

    assert _revise(run).form is RevisionForm.STASH
    assert run.read(CODE) == GOOD and _problem(run) is None


def test_forms_have_readable_names():
    """The history and the report of a run show them."""
    assert RevisionForm.PRESERVE.value == "preserve"
    assert RevisionForm.STASH.value == "stash"
    assert RevisionForm.PLAIN.value == "plain"


# --- Without valid evidence ----------------------------------------------------


@pytest.mark.parametrize("committed", [True, False])
def test_test_that_proves_nothing_does_not_replace_the_lock(run, committed):
    run.write(CODE, GOOD)
    if committed:
        git(run.path, "add", CODE)
        git(run.path, "commit", "-q", "-m", "code")
    # Passes with the code, or without it.
    run.write(TEST, STRICTER if committed else "def test_higher():\n    assert True\n")
    before = _files(run)

    reason, detail = _blocked(run)

    assert (reason, _files(run)) == ("evidence_unavailable", before)
    assert git(run.path, "stash", "list") == "" and detail.strip()


def test_tests_run_before_the_plain_form_saves_anything(run):
    run.write(TEST, "def test_higher():\n    assert True\n")

    assert _blocked(run)[0] == "evidence_unavailable"

    assert "plan revise" not in run.commands


@pytest.mark.parametrize("implemented", [True, False])
def test_evidence_that_is_cut_off_counts_only_after_a_red_check(run, implemented):
    noise = "import atexit, os\n\natexit.register(os.write, 2, b'busy\\n' * 30)\n\n\n"
    run.write(TEST, noise + STRICTER)
    if not implemented:
        assert _revise(run).form is RevisionForm.PLAIN
        return
    run.write(CODE, GOOD)
    before = _files(run)

    assert _blocked(run)[0] == "evidence_unavailable"
    assert _files(run) == before


def test_failed_command_changes_nothing(run):
    run.write(TEST, STRICTER)
    before = _files(run)
    run.answers["plan revise"] = {
        "write": {MANIFEST: "a: b\n", LOCKED: "{}"},
        "exit": 1,
        "print": "no evidence",
    }

    reason, detail = _blocked(run)

    assert (reason, "no evidence" in detail) == ("evidence_unavailable", True)
    assert _files(run) == before


def test_command_that_only_seems_to_work_changes_nothing(run):
    run.write(TEST, STRICTER)
    before = _files(run)
    run.answers["plan revise"] = {"exit": 0}

    reason, detail = _blocked(run)

    assert (reason, "does not match" in detail) == ("evidence_unavailable", True)
    assert _files(run) == before


def test_unreadable_manifest_changes_nothing(run):
    run.write(MANIFEST, "a: [")
    before = _files(run)

    assert _blocked(run)[0] == "evidence_unavailable"
    assert _files(run) == before and "plan revise" not in run.commands


# --- Files of others -----------------------------------------------------------


@pytest.mark.parametrize("name", ["notes.txt", LATER])
def test_foreign_change_is_not_put_aside(run, name):
    run.write(CODE, GOOD)
    run.write(TEST, STRICTER)
    run.write(name, "mine\n")
    before = _files(run)

    reason, detail = _blocked(run, drafts=())

    assert (reason, name in detail) == ("scope_violation", True)
    assert _files(run) == before and "plan revise" not in run.commands


@pytest.mark.parametrize("name", [LOCKED, MANIFEST])
def test_lock_that_somebody_else_changed_is_not_replaced(run, name):
    if name == LOCKED:
        run.write(name, run.read(name) + "\n")
    else:
        (run.path / name).unlink()
    run.write(TEST, STRICTER)
    before = _files(run)

    reason, detail = _blocked(run)

    assert (reason, name in detail) == ("recovery_ambiguous", True)
    assert _files(run) == before


def test_code_that_does_not_come_back_is_reported(run):
    run.write(CODE, GOOD)
    run.write(TEST, STRICTER)
    message = "maid plan revise --stash-implementation 1"
    run.answers["plan revise"] = {
        "sh": f"git stash push -u -q -m '{message}' -- {CODE}; echo x > {LOCKED}",
        "exit": 1,
    }

    reason, detail = _blocked(run)

    entry = git(run.path, "stash", "list", "--format=%H").strip()
    assert reason == "recovery_ambiguous" and entry in detail and message in detail
    # Nothing else is touched. The person has to look at it.
    assert run.read(LOCKED) == "x\n" and run.read(CODE) is None


# --- Interruptions -------------------------------------------------------------


@pytest.mark.parametrize("implemented", [True, False])
def test_stop_waits_until_the_code_is_back(run, implemented):
    from maid_runner.orchestration.run_session import RunStoppedError

    if implemented:
        run.write(CODE, GOOD)
    run.write(TEST, STRICTER)
    before = _files(run)
    started, ended = run.path / ".maid/started", run.path / ".maid/ended"
    run.answers["plan revise"] = {
        "sh": f"touch {started}; sleep 1; touch {ended}",
        "exit": 0,
    }

    with pytest.raises(RunStoppedError):
        _revise(run, should_stop=started.exists)

    assert ended.exists() is implemented
    assert _files(run) == before


def test_interruption_changes_nothing(run, monkeypatch):
    def interrupted(context, slug, checked):
        raise KeyboardInterrupt

    run.write(TEST, STRICTER)
    before = _files(run)
    monkeypatch.setattr(f"{MODULE}.lock_problem", interrupted)

    with pytest.raises(KeyboardInterrupt):
        _revise(run)

    assert _files(run) == before


def test_open_step_keeps_the_files_for_recovery(run, monkeypatch):
    from maid_runner.orchestration.run_model import BlockReason
    from maid_runner.orchestration.run_session import RunBlockedError, run_command

    def unproven(context, purpose, command):
        if "revise" not in command:
            return run_command(context, purpose, command)
        run.write(LOCKED, "half")
        context.owner.record_intent("command", {"purpose": purpose})
        raise RunBlockedError(BlockReason.ENVIRONMENT, "may still run")

    monkeypatch.setattr(f"{MODULE}.run_command", unproven)
    run.write(TEST, STRICTER)

    assert _blocked(run)[0] == "environment"
    assert run.read(LOCKED) == "half"


def test_unusable_status_is_a_fault_of_the_environment(run):
    run.answers["plan status"] = {"exit": 2, "print": "Traceback"}

    reason, detail = _blocked(run)

    assert (reason, "Traceback" in detail) == ("environment", True)


def test_revision_needs_a_reason(run):
    with pytest.raises(ValueError, match="reason"):
        _revise(run, reason=" ")


def test_only_a_lock_that_was_remembered_can_be_revised(run):
    from maid_runner.orchestration.lock_revision import remember_lock

    run.write(LOCKED, run.read(LOCKED) + "\n")
    assert _blocked(run)[0] == "recovery_ambiguous"

    remember_lock(run.context(), SLUG)

    assert _revise(run) is None
