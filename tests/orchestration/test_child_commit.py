"""Behavioral contract for the commit of one finished child (136-14a)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace

import pytest

from tests.orchestration.run_child import (
    LOCK,
    PROMOTED,
    RED,
    SLUG,
    TEST,
    ChildRun,
    author_step,
    change_step,
    change_verdict,
    child_draft,
    code_step,
    code_verdict,
    verdict_step,
)
from tests.orchestration.run_harness import DRAFT, git, open_run
from tests.orchestration.test_changed_tests import _status

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

CODE = "add_limit.py"
GOOD = {CODE: "def higher() -> int:\n    return 2\n"}
MANIFEST, OWN, LOCKED = PROMOTED.format(SLUG), DRAFT.format(SLUG), LOCK.format(SLUG)
LATER = DRAFT.format("show-limit")
FILES = {MANIFEST, OWN, LOCKED, TEST, CODE}
AUTH = "auth.py"


def _open(tmp_path, monkeypatch, *, real=False, granted=True, code=CODE, hide=False):
    """The code of the first child passed its gates and its review."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for harness in open_run(tmp_path, monkeypatch):
        run = ChildRun(harness, tmp_path)
        run.answers["real"] = real
        if not hide:
            run.write(".gitignore", ".maid/*\n!.maid/plan-locks/\n__pycache__/\n")
        if real:
            run.write(DRAFT.format("foreign"), child_draft("foreign"))
        drafts = {
            SLUG: child_draft(SLUG).replace(CODE, code, 1),
            "show-limit": child_draft("show-limit"),
        }
        run.start(drafts=drafts, criteria=[("C0", SLUG), ("C1", "show-limit")])
        _amend(run, commits_granted=granted)
        draft = child_draft(tests=["test_higher"]).replace(CODE, code, 1)
        run.harden(author_step(files={TEST: RED, OWN: draft}), verdict_step())
        run.code = code
        text = "    return sum([1, 1])\n" if real else "    return 2\n"
        _implement(run, code_step({code: f"def higher() -> int:\n{text}"}))
        yield run


@pytest.fixture
def run(tmp_path, monkeypatch):
    """MAID may commit."""
    yield from _open(tmp_path, monkeypatch)


@pytest.fixture
def asking(tmp_path, monkeypatch):
    """The person wants to be asked before every commit, and is asked now."""
    for run in _open(tmp_path, monkeypatch, granted=False):
        assert _finish(run) == "awaiting_person child_commit"
        yield run


@pytest.fixture
def critical(tmp_path, monkeypatch):
    """The child changes a sensitive file that the approval does not name."""
    for run in _open(tmp_path, monkeypatch, code=AUTH):
        assert _finish(run) == "awaiting_person critical_change"
        yield run


def _approval(run):
    from maid_runner.orchestration.approval import current_approval

    return current_approval(run.owner.store, "r1")


def _amend(run, **changes):
    """Record the approval with other facts, and without sensitive files of the code."""
    from maid_runner.orchestration.approval import ApprovalReason, record_approval

    old = _approval(run)
    paths = tuple(path for path in old.acknowledged_paths if path != AUTH)
    values = {"acknowledged_paths": paths, **changes}
    record_approval(run.owner, replace(old, reason=ApprovalReason.PLAN, **values))


def _implement(run, *steps, verdict=None):
    from maid_runner.orchestration.code_review import review_code
    from maid_runner.orchestration.implementation import implement_child

    run.cli.plan(*steps, verdict or code_verdict())
    assert implement_child(run.context(), SLUG).state.value == "running"
    assert review_code(run.context(), SLUG) is True


def _finish(run, **options):
    from maid_runner.orchestration.child_commit import finish_child

    position = finish_child(run.context(**options), SLUG)
    assert position == run.owner.store.load("r1").position
    return position.state.value + (f" {position.stop.value}" if position.stop else "")


def _blocked(run, **options):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as caught:
        _finish(run, **options)
    return caught.value.reason.value, caught.value.detail


def _record(run):
    from maid_runner.orchestration.child_commit import load_commit

    return load_commit(run.owner.store, "r1", SLUG)


def _commits(run):
    from maid_runner.orchestration.child_commit import child_commits

    return child_commits(run.owner.store, "r1", SLUG)


def _work(run):
    from maid_runner.orchestration.implementation import load_implementation

    return load_implementation(run.owner.store, "r1", SLUG)


def _to(run, state):
    from maid_runner.orchestration.run_model import RunPosition, RunState

    run.owner.save_position(RunPosition(RunState(state)))


def _clean(run):
    return git(run.path, "status", "--porcelain") == ""


def _staged(run):
    return git(run.path, "diff", "--cached", "--name-only")


def _hook(run, text, name="pre-commit"):
    path = run.path / git(run.path, "rev-parse", "--git-path", "hooks").strip() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


def _outcome(run):
    from maid_runner.orchestration.contract_comparison import read_contract

    return read_contract(run.path / MANIFEST).get("outcome")


# --- The commit ----------------------------------------------------------------


@pytest.mark.parametrize("real", [False, True], ids=["scripted", "installed-maid"])
def test_commit_holds_exactly_the_changed_files(tmp_path, monkeypatch, real):
    for run in _open(tmp_path, monkeypatch, real=real):
        head = git(run.path, "rev-parse", "HEAD").strip()

        assert _finish(run) == "running"

        (commit,) = _commits(run)
        assert git(run.path, "rev-parse", "HEAD").strip() == commit
        assert git(run.path, "rev-parse", "HEAD^").strip() == head
        shown = git(run.path, "show", "--format=", "--name-status", "HEAD").split()
        assert set(shown[1::2]) == FILES
        assert shown[shown.index(OWN) - 1] == "D" and _clean(run)
        assert "status: completed" in run.read(MANIFEST)
        record = _record(run)
        assert record.hidden == ""
        # Another call has nothing to do.
        assert _finish(run) == "running" and _commits(run) == (commit,)


def test_message_names_the_manifest_and_no_agent(run):
    _finish(run)

    message = git(run.path, "log", "-1", "--format=%B")
    title, empty, *rest = message.splitlines()
    kind, _, goal = title.partition(": ")
    assert kind in ("feat", "fix", "refactor", "chore") and empty == ""
    assert goal in run.read(MANIFEST) and f"Manifest: {SLUG}" in rest
    assert "MAID run: r1" in rest
    assert "scripted" not in message and "o-authored" not in message


def test_long_goal_is_in_the_body(tmp_path, monkeypatch):
    from maid_runner.orchestration.child_commit import finish_child
    from maid_runner.orchestration.contract_comparison import read_contract

    goal = "Let the limit be higher than it was before, " * 4
    for run in _open(tmp_path, monkeypatch):
        old = _approval(run)
        text = run.read(MANIFEST)
        own = read_contract(run.path / MANIFEST)["goal"]
        run.write(MANIFEST, text.replace(f"goal: {own}", f"goal: {goal.strip()}"))
        contracts = [
            replace(item, contract={**item.contract, "goal": goal.strip()})
            for item in old.contracts[:1]
        ]
        _amend(run, contracts=(*contracts, *old.contracts[1:]))
        _implement(run)

        finish_child(run.context(), SLUG)

        title, _, body = git(run.path, "log", "-1", "--format=%B").split("\n", 2)
        assert len(title) <= 72 and title.endswith("…")
        assert body.startswith(goal.strip())


def test_approved_later_draft_is_committed_too(run):
    text = run.read(LATER).replace("goal: ", "goal: Really ")
    run.write(LATER, text)
    old = _approval(run)
    later = old.contracts[1]
    goal = f"Really {later.contract['goal']}"
    later = replace(later, contract={**later.contract, "goal": goal})
    _amend(run, contracts=(old.contracts[0], later))
    _implement(run)

    assert _finish(run) == "running"

    assert _clean(run) and git(run.path, "show", f"HEAD:{LATER}") == text


def test_plan_lock_that_git_ignores_is_named(tmp_path, monkeypatch):
    for run in _open(tmp_path, monkeypatch, hide=True):
        assert _finish(run) == "running"

        assert _record(run).hidden == LOCKED and _clean(run)
        assert LOCKED not in git(run.path, "show", "--format=", "--name-only", "HEAD")


def test_failing_verify_leads_back_to_work(run):
    run.answers["verify"] = {"exit": 1, "print": "stale"}

    assert _finish(run) == "running"

    assert _commits(run) == () and "stale" in _work(run).problems


def test_unreviewed_code_is_not_committed(run):
    run.write(CODE, "def higher() -> int:\n    return 3\n")

    with pytest.raises(ValueError, match="not reviewed"):
        _finish(run)

    assert _commits(run) == () and _staged(run) == ""
    _to(run, "drafting")
    with pytest.raises(ValueError, match="no work"):
        _finish(run)


# --- Permission ----------------------------------------------------------------


def test_nothing_is_committed_without_permission(asking):
    from maid_runner.orchestration.child_commit import permit_commit, waiting_commit

    record = waiting_commit(asking.owner.store, "r1")
    assert set(record.paths) == FILES and record.critical == ()
    assert record.asked != "" and record.accepted == "" and record.slug == SLUG
    # git diff shows only the draft, which was committed.
    assert set(record.new) == FILES - {OWN}
    assert _commits(asking) == () and _staged(asking) == ""

    permit_commit(asking.owner)
    _to(asking, "running")

    verifies = asking.commands.count("verify --profile")
    assert _finish(asking) == "running" and len(_commits(asking)) == 1
    # The person looked at files that are verified already.
    assert asking.commands.count("verify --profile") == verifies
    decided = [i for i in asking.owner.store.events("r1") if i.step == "decision"]
    assert decided[-1].data["accepted"] is True
    assert set(decided[-1].data["paths"]) == FILES
    assert decided[-1].data["stop"] == "child_commit"
    with pytest.raises(ValueError, match="waits"):
        permit_commit(asking.owner)


def test_permission_holds_only_for_the_files_that_the_person_saw(asking):
    from maid_runner.orchestration.child_commit import permit_commit

    permit_commit(asking.owner)
    _to(asking, "running")
    asking.write(CODE, "def higher() -> int:\n    return 1 + 1\n")
    from maid_runner.orchestration.child_outcome import take_back_outcome

    take_back_outcome(asking.context(), SLUG)
    _implement(asking)

    assert _finish(asking) == "awaiting_person child_commit"

    assert _commits(asking) == ()


def test_refused_commit_goes_to_the_implementer_without_the_outcome(asking):
    from maid_runner.orchestration.child_commit import refuse_commit

    with pytest.raises(ValueError, match="empty"):
        refuse_commit(asking.context(), " ")
    refuse_commit(asking.context(), "Name it better.")
    _to(asking, "running")

    assert _outcome(asking) is None and _work(asking).feedback == ("Name it better.",)
    decided = [i for i in asking.owner.store.events("r1") if i.step == "decision"]
    assert decided[-1].data["accepted"] is False
    assert decided[-1].data["feedback"] == "Name it better."
    better = code_step({CODE: "def higher() -> int:\n    return 1 + 1\n"})
    _implement(asking, better)
    assert "Name it better." in asking.prompts[-2]
    assert _finish(asking) == "awaiting_person child_commit"


# --- Sensitive files -----------------------------------------------------------


def test_sensitive_file_waits_until_the_person_accepts_it(critical):
    from maid_runner.orchestration.child_commit import permit_commit, waiting_commit

    assert waiting_commit(critical.owner.store, "r1").critical == (AUTH,)
    assert _commits(critical) == ()

    permit_commit(critical.owner, "Kim K.", "/dev/pts/7")
    _to(critical, "running")

    approval = _approval(critical)
    assert AUTH in approval.acknowledged_paths
    assert approval.reason.value == "critical_paths"
    assert (approval.approved_by, approval.terminal) == ("Kim K.", "/dev/pts/7")
    assert _finish(critical) == "running" and len(_commits(critical)) == 1
    assert _record(critical).critical == ()


def test_sensitive_file_is_no_permission_to_commit(critical):
    from maid_runner.orchestration.child_commit import permit_commit

    _amend(critical, commits_granted=False)
    permit_commit(critical.owner)
    _to(critical, "running")
    assert _approval(critical).approved_by == "Kim"

    assert _finish(critical) == "awaiting_person child_commit"

    assert _record(critical).critical == () and _commits(critical) == ()


def test_sensitive_files_come_before_the_permission_to_commit(tmp_path, monkeypatch):
    for run in _open(tmp_path, monkeypatch, code=AUTH, granted=False):
        assert _finish(run) == "awaiting_person critical_change"
        assert _record(run).critical == (AUTH,) and _record(run).accepted == ""


@pytest.mark.parametrize("interrupted", [False, True])
def test_refused_sensitive_file_is_a_gap_in_the_contract(critical, interrupted):
    from maid_runner.orchestration.child_commit import permit_commit, refuse_commit

    if interrupted:
        # The driver died before it could store the new position.
        permit_commit(critical.owner)

    refuse_commit(critical.context(), "Keep it out of there.")

    (gap,) = _work(critical).gaps
    assert AUTH in gap and "Keep it out of there." in gap
    assert _outcome(critical) is None and _work(critical).feedback == ()
    assert AUTH not in _approval(critical).acknowledged_paths


# --- Hooks ---------------------------------------------------------------------


def test_failing_hook_leaves_nothing_staged_and_repeats_everything(run):
    hook = _hook(run, "echo the name is too short; exit 1")
    head = git(run.path, "rev-parse", "HEAD")

    assert _finish(run) == "running"

    assert git(run.path, "rev-parse", "HEAD") == head and _staged(run) == ""
    assert "the name is too short" in _work(run).problems
    assert _commits(run) == () and _outcome(run) is None
    hook.unlink()
    _implement(run, code_step({CODE: "def higher() -> int:\n    return 1 + 1\n"}))
    assert _finish(run) == "running" and len(_commits(run)) == 1
    assert _outcome(run) is not None


def test_hook_that_formats_code_is_judged_by_the_gates_first(run):
    _hook(run, f"echo '# formatted' >> {CODE}; exit 1")

    assert _finish(run) == "running"

    assert _work(run).problems == "" and _staged(run) == ""
    assert run.read(CODE).endswith("# formatted\n") and _outcome(run) is None
    roles = len(run.roles)
    _hook(run, "exit 0")
    _implement(run)
    assert run.roles[roles:] == ["implementation_reviewer"]
    assert _finish(run) == "running" and len(_commits(run)) == 1


@pytest.mark.parametrize("adds", [False, True], ids=["fails", "commits it"])
def test_other_format_of_manifest_and_lock_is_verified_and_committed(run, adds):
    """Like prettier. What the files say stays the same."""
    _status(run)
    lock = run.read(LOCKED)
    more = f"echo ' ' >> {LOCKED}\n"
    _hook(
        run,
        f"grep -q pretty {MANIFEST} && exit 0\necho '# pretty' >> {MANIFEST}\n{more}"
        + (f"git add {MANIFEST} {LOCKED}" if adds else "exit 1"),
    )
    del run.answers["plan status"], run.answers["plan revise"]
    roles = len(run.roles)

    assert _finish(run) == "running"

    assert len(_commits(run)) == 1 and _clean(run) and len(run.roles) == roles
    assert run.read(MANIFEST).endswith("# pretty\n")
    assert run.read(LOCKED) == f"{lock} \n"


def test_child_with_a_formatted_lock_can_go_back_to_its_tests(run):
    """One hook formats the lock, and another one refuses the commit."""
    from maid_runner.orchestration.lock_revision import remember_format, restore_locked
    from maid_runner.orchestration.run_session import RunBlockedError

    lock = run.read(LOCKED)
    _hook(run, f"grep -q ' ' {LOCKED} || echo ' ' >> {LOCKED}; echo too short; exit 1")

    assert _finish(run) == "running"

    assert "too short" in _work(run).problems and run.read(LOCKED) == f"{lock} \n"
    run.write(TEST, "x = 1\n")
    restore_locked(run.context(), SLUG)
    assert run.read(TEST) == RED
    for text in ('{"more": 1}', "{"):
        run.write(LOCKED, text)
        remember_format(run.context(), SLUG)
        with pytest.raises(RunBlockedError, match="is not the lock"):
            restore_locked(run.context(), SLUG)


def test_hook_that_changes_what_the_manifest_says_blocks(run):
    _hook(run, f"grep -q '^more' {MANIFEST} || echo 'more: x' >> {MANIFEST}")

    reason, detail = _blocked(run)

    assert (reason, MANIFEST in detail) == ("scope_violation", True)
    assert _commits(run) == () and _staged(run) == ""


def test_hook_that_never_leaves_the_manifest_alone_ends_at_the_limit(run):
    _hook(run, f"echo '# x' >> {MANIFEST}; exit 1")
    lock = run.read(LOCKED)

    reason, detail = _blocked(run, limits={"attempts_per_gate": 1})

    assert reason == "attempts_exhausted" and "commit hook" in detail
    assert _outcome(run) is None and run.read(LOCKED) == lock
    assert "# x" not in run.read(MANIFEST) and _commits(run) == ()


def test_lock_in_another_format_comes_back_if_the_child_does(run):
    lock = run.read(LOCKED)
    _hook(run, f"echo '{{ }}' > {LOCKED}; echo '# more' >> {CODE}; exit 1")

    assert _finish(run) == "running"

    assert run.read(LOCKED) == lock and "# more" in run.read(CODE)


def test_hook_that_changes_a_test_leads_to_its_author(run):
    _status(run)
    from maid_runner.orchestration.implementation import implement_child
    from maid_runner.orchestration.locked_tests import change_locked_tests

    formatted = f"{RED}# formatted\n"
    hook = f"grep -q formatted {TEST} && exit 0; echo '# formatted' >> {TEST}; exit 1"
    _hook(run, hook)

    assert _finish(run) == "running"

    assert run.read(TEST) == RED and _outcome(run) is None
    claim = _work(run).test_claim
    assert "commit hook" in claim and "+# formatted" in claim
    run.cli.plan(change_step({TEST: formatted}), change_verdict("equivalent"))
    assert change_locked_tests(run.context(), SLUG).state.value == "running"
    assert implement_child(run.context(), SLUG).state.value == "running"
    _implement(run)
    assert _finish(run) == "running" and len(_commits(run)) == 1
    assert git(run.path, "show", f"HEAD:{TEST}") == formatted


def test_git_that_refuses_for_another_reason_needs_the_person(run):
    git(run.path, "config", "user.useConfigOnly", "true")
    git(run.path, "config", "--unset", "user.email")

    reason, detail = _blocked(run)

    assert reason == "commit_failed" and "email" in detail
    # Nothing is lost, and the commit is tried again.
    assert _outcome(run) is not None and _staged(run) == ""
    git(run.path, "config", "user.email", "test@example.com")
    assert _finish(run) == "running" and len(_commits(run)) == 1


def test_refusal_says_whether_a_hook_caused_it(run):
    from maid_runner.orchestration.workspace import CommitRefusedError, commit_paths

    def refused():
        with pytest.raises(CommitRefusedError) as caught:
            commit_paths(run.harness.workspace, [CODE], "x\n")
        return caught.value.by_hook

    assert CommitRefusedError("no").by_hook is False
    _hook(run, "exit 9")
    assert refused() is True
    _hook(run, f"echo more >> {TEST}")
    assert refused() is True
    _hook(run, f"git add {TEST}")
    assert refused() is True
    _hook(run, "exit 0").unlink()
    _hook(run, f"git add {TEST}", "post-commit")
    assert refused() is True


# --- Interruptions -------------------------------------------------------------


def test_stop_during_the_commit_leaves_the_child_ready_for_it(run, tmp_path):
    from maid_runner.orchestration.child_outcome import record_outcome
    from maid_runner.orchestration.run_session import RunStoppedError

    record_outcome(run.context(), SLUG)
    begun = tmp_path / "begun"
    _hook(run, f"touch {begun}; sleep 20")

    with pytest.raises(RunStoppedError, match="during a commit"):
        _finish(run, should_stop=begun.exists)

    assert _staged(run) == "" and _commits(run) == ()
    _hook(run, "exit 0")
    assert _finish(run) == "running" and len(_commits(run)) == 1


def test_nothing_new_begins_after_a_stop_was_asked_for(run, tmp_path):
    """The last process ended before it noticed the stop, and its result counts."""
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.child_outcome import record_outcome
    from maid_runner.orchestration.run_session import (
        RunStoppedError,
        SessionTask,
        run_command,
        run_session,
        stop_if_asked,
    )

    record_outcome(run.context(), SLUG)
    begun = tmp_path / "begun"
    _hook(run, f"touch {begun}")
    stopping = run.context(should_stop=lambda: True)
    calls = len(run.cli.calls)
    run.cli.plan(code_step({}))

    with pytest.raises(RunStoppedError):
        _finish(run, should_stop=lambda: True)
    # The commit was not even started.
    assert "child_commit" not in [i.step for i in run.owner.store.events("r1")]
    with pytest.raises(RunStoppedError):
        run_command(stopping, "a check", ("touch", str(begun)))
    with pytest.raises(RunStoppedError):
        run_session(stopping, SessionTask(AgentRole.IMPLEMENTER, "Work", {}))

    assert not begun.exists() and len(run.cli.calls) == calls
    assert _commits(run) == () and run.owner.store.pending_intent("r1") is None
    with pytest.raises(RunStoppedError):
        stop_if_asked(stopping)
    assert stop_if_asked(run.context(should_stop=lambda: False)) is None
    assert stop_if_asked(run.context()) is None
    assert _finish(run) == "running" and len(_commits(run)) == 1


def _killed(run, monkeypatch, commit):
    """The driver dies during the commit, before or after git made it."""
    from maid_runner.orchestration import child_commit

    real = child_commit.commit_paths

    def dies(*arguments, **options):
        if commit:
            real(*arguments, **options)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(child_commit, "commit_paths", dies)
        with pytest.raises(KeyboardInterrupt):
            _finish(run)
    assert run.owner.store.pending_intent("r1").step == child_commit.CHILD_COMMIT


@pytest.mark.parametrize("made", [False, True])
def test_interrupted_commit_is_made_once(run, monkeypatch, made):
    _killed(run, monkeypatch, made)
    head = git(run.path, "rev-parse", "HEAD")

    assert _finish(run) == "running"

    assert len(_commits(run)) == 1 and _clean(run)
    assert (git(run.path, "rev-parse", "HEAD") == head) is made


@pytest.mark.parametrize(
    "way", ["staged", "another commit", "one more", "dirty", "two commits"]
)
def test_commit_that_nobody_can_classify_blocks(run, monkeypatch, way):
    from maid_runner.orchestration.child_commit import settle_child_commit
    from maid_runner.orchestration.run_session import RunBlockedError

    _killed(run, monkeypatch, way in ("dirty", "two commits"))
    if way == "staged":
        git(run.path, "add", CODE)
    elif way == "another commit":
        git(run.path, "add", CODE)
        git(run.path, "commit", "-q", "-m", "mine")
    elif way == "one more":
        run.write("notes.txt", "mine\n")
        git(run.path, "add", "-A")
        git(run.path, "commit", "-q", "-m", "mine")
    elif way == "dirty":
        run.write(CODE, "changed\n")
    else:
        git(run.path, "commit", "-q", "--allow-empty", "-m", "mine")

    with pytest.raises(RunBlockedError) as caught:
        settle_child_commit(run.context())

    assert caught.value.reason.value == "recovery_ambiguous"
    assert SLUG in caught.value.detail
    assert run.owner.store.pending_intent("r1") is not None


def test_killed_commit_that_a_hook_changed_was_never_judged(run, monkeypatch):
    """The hook ends well, and the driver dies before it compares the commit."""
    from maid_runner.orchestration.child_commit import settle_child_commit
    from maid_runner.orchestration.run_session import RunBlockedError

    _killed(run, monkeypatch, False)
    before = git(run.path, "rev-parse", "HEAD").strip()
    _hook(run, f"echo '# formatted' >> {CODE}; git add {CODE}")
    git(run.path, "add", "-A")
    git(run.path, "commit", "-q", "-m", "mine")
    assert _clean(run)

    with pytest.raises(RunBlockedError, match=f"reset {before}"):
        settle_child_commit(run.context())

    assert _commits(run) == ()
    # What the text says leads back to work, and the gates judge the new files.
    git(run.path, "reset", "-q", before)
    settle_child_commit(run.context())
    from maid_runner.orchestration.child_outcome import outcome_verified

    assert outcome_verified(run.context(), SLUG) is False


def test_only_a_running_run_ends_a_child(run):
    assert _finish(run) == "running" and len(_commits(run)) == 1
    _to(run, "drafting")

    with pytest.raises(ValueError, match="drafting"):
        _finish(run)


def test_steps_of_others_are_left_alone(run):
    from maid_runner.orchestration.child_commit import settle_child_commit
    from maid_runner.orchestration.run_store import RunStoreError

    settle_child_commit(run.context())
    run.owner.record_intent("session", {})
    settle_child_commit(run.context())
    assert run.owner.store.pending_intent("r1").step == "session"

    with pytest.raises(RunStoreError, match="session"):
        _finish(run)


def test_unknown_result_keeps_the_step_open(run, monkeypatch):
    from maid_runner.orchestration import child_commit
    from maid_runner.orchestration.run_session import RunBlockedError
    from maid_runner.orchestration.workspace import WorkspaceError

    def lost(*_, **__):
        raise WorkspaceError("a hook may still run")

    monkeypatch.setattr(child_commit, "commit_paths", lost)

    with pytest.raises(RunBlockedError, match="may still run") as caught:
        child_commit.commit_step(run.context(), "step", {}, [CODE], "x")

    assert caught.value.reason.value == "recovery_ambiguous"
    assert run.owner.store.pending_intent("r1").step == "step"


def test_damaged_record_and_missing_question_are_errors(run):
    from maid_runner.orchestration.child_commit import (
        CommitRecord,
        load_commit,
        waiting_commit,
    )
    from maid_runner.orchestration.run_store import RunStoreError

    assert _record(run) == CommitRecord(SLUG)
    with pytest.raises(ValueError, match="waits"):
        waiting_commit(run.owner.store, "r1")
    run.owner.save_file(f"commit/{SLUG}.json", b"{}")
    with pytest.raises(RunStoreError, match="commit"):
        load_commit(run.owner.store, "r1", SLUG)


# --- The commands of the person ------------------------------------------------


@pytest.fixture
def stopped(request, tmp_path, monkeypatch):
    """The run waits, and its setup is as after a start."""
    from maid_runner.orchestration import run_control

    code = AUTH if request.param == "critical" else CODE
    opened = _open(tmp_path, monkeypatch, granted=code == AUTH, code=code)
    run = next(opened)
    _finish(run)
    run.close = opened.close
    context = run.context()
    setup = run_control.RunSetup(
        context.workspace, context.agents, context.driver, context.limits, True
    )
    run_control._save_setup(run.owner, setup)
    run.owner.record_intent("drafts_commit", {})
    run.owner.record_result("drafts_commit", {"commit": "made by the harness"})
    return run


def _block(run, reason):
    from maid_runner.orchestration.run_model import BlockReason, RunPosition, RunState

    position = RunPosition(
        RunState.BLOCKED, block=BlockReason(reason), blocked_from=RunState.RUNNING
    )
    run.owner.save_position(position)


def _control(run, action, *arguments):
    """The driver has ended, and the person types a command."""
    from maid_runner.orchestration import run_control

    run.close()
    return getattr(run_control, action)(run.owner.store, "r1", *arguments)


@pytest.mark.parametrize("stopped", ["commit"], indirect=True)
def test_person_reads_what_would_be_committed(stopped):
    from maid_runner.orchestration.run_view import describe_run

    stopped.close()
    data = describe_run(stopped.owner.store, "r1")

    assert data["reason"] == "child_commit"
    lines = data["detail"].splitlines()
    for path in FILES:
        assert f"- {path}{'' if path == OWN else ' (new)'}" in lines
    assert "diff HEAD" in data["detail"] and SLUG in data["detail"]
    assert any("accept" in step for step in data["next"])
    assert any("reject" in step for step in data["next"])


@pytest.mark.parametrize("stopped", ["commit", "critical"], indirect=True)
def test_accepting_lets_the_run_commit(stopped):
    from maid_runner.orchestration.run_control import accept_run

    stopped.close()
    position = accept_run(stopped.owner.store, "r1", "Kim K.", "/dev/pts/7")

    assert position.state.value == "running"
    with stopped.owner.store.own("r1") as owner:
        stopped.owner = stopped.harness.owner = owner
        assert _finish(stopped) == "running" and len(_commits(stopped)) == 1


@pytest.mark.parametrize("stopped", ["commit", "critical"], indirect=True)
def test_each_rejection_follows_the_state_table(stopped, request):
    from maid_runner.orchestration.run_view import describe_run

    waits = stopped.owner.store.load("r1").position.stop.value
    if waits == "critical_change":
        detail = describe_run(stopped.owner.store, "r1")["detail"]
        assert f"- {AUTH}" in detail and "sensitive" in detail
        assert f"- {TEST}" not in detail

    position = _control(stopped, "reject_run", "Not like this.")

    work = _work(stopped)
    if waits == "critical_change":
        assert position.state.value == "drafting"
        assert "Not like this." in work.gaps[0]
    else:
        assert position.state.value == "running"
        assert work.feedback == ("Not like this.",) and work.gaps == ()
    assert _outcome(stopped) is None


@pytest.mark.parametrize("stopped", ["commit"], indirect=True)
def test_interrupted_commit_is_settled_when_the_run_is_resumed(stopped, monkeypatch):
    from maid_runner.orchestration.child_commit import permit_commit

    permit_commit(stopped.owner)
    _to(stopped, "running")
    _killed(stopped, monkeypatch, True)
    _block(stopped, "recovery_ambiguous")

    assert _control(stopped, "resume_run").state.value == "running"

    assert len(_commits(stopped)) == 1
    assert stopped.owner.store.pending_intent("r1") is None


@pytest.mark.parametrize("stopped", ["commit"], indirect=True)
def test_failed_commit_is_tried_again_only_if_nothing_is_staged(stopped):
    from maid_runner.orchestration.run_control import RunControlError

    _block(stopped, "commit_failed")
    git(stopped.path, "add", CODE)

    with pytest.raises(RunControlError, match="staged"):
        _control(stopped, "resume_run")

    git(stopped.path, "reset", "-q")
    assert _control(stopped, "resume_run").state.value == "running"


def test_schema_of_the_questions(asking):
    data = json.loads(asking.owner.store.read_file("r1", "waiting_commit.json"))

    assert set(data) == {
        *("slug", "critical", "asked", "paths", "new", "accepted", "hidden")
    }
