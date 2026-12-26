"""Behavioral contract for the check of a whole run (136-16)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_child import LOCK, PROMOTED, code_verdict
from tests.orchestration.run_harness import (
    DRAFT,
    draft_text,
    git,
    plan_step,
    review_step,
)
from tests.orchestration.run_child import child_draft
from tests.orchestration.test_child_queue import (
    CHILD,
    FIRST,
    SECOND,
    SLUGS,
    Queue,
    _child,
    _coder,
    _test,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

REVIEWER = "implementation_reviewer"
EPIC = "manifests/drafts/limits.epic.yaml"
SAID = "Do it like this"
WHO = {"by": "Robin", "terminal": "/dev/pts/9"}


def _finding(child, problem, about="code", blocking=True):
    return {
        "blocking": blocking,
        "child": child,
        "about": about,
        "location": "add_limit.py:1",
        "problem": problem,
        "suggestion": "Change it.",
    }


def _final(*findings):
    """The reviewer of the whole run."""
    return scripted_step({"summary": "Looked at it", "findings": list(findings)})


def _again(slug, value="1 + 1"):
    """Every session of a child that was reopened for its code."""
    return [_coder(slug, value), code_verdict()]


ALL = [*_child(FIRST), *_child(SECOND)]


@pytest.fixture
def queue(tmp_path, monkeypatch, capsys):
    return Queue(tmp_path, monkeypatch, capsys)


@pytest.fixture
def approved(queue):
    """Two approved children, whose drafts are committed."""
    queue.planned()
    queue.go()
    return queue


@pytest.fixture
def committed(approved):
    """Both children are committed, and the driver was stopped then."""
    state = approved.work(*ALL, should_stop=lambda: approved.next is None)
    assert state == "running" and approved.next is None
    assert approved.roles == CHILD * 2
    return approved


def _record(run):
    from maid_runner.orchestration.whole_run import load_run_check

    return load_run_check(run.store, run.id)


def _head(run):
    return git(run.tree, "rev-parse", "HEAD").strip()


def _base(run):
    from maid_runner.orchestration.run_control import load_setup

    return load_setup(run.store, run.id).workspace.base_commit


def _asked(run):
    """Every call of maid so far, without the driver's own paths."""
    text = run._table.with_name(f"{run._table.name}.log").read_text()
    return [line.partition(" --packet ")[0] for line in text.splitlines()]


def _prompt(run, number):
    return run.cli.calls[run.before + number]["prompt"]


def _check(run, **changes):
    """Call the check itself, and return the state that it leaves."""
    from maid_runner.orchestration.run_control import _context
    from maid_runner.orchestration.whole_run import check_run

    with run.store.own(run.id) as owner:
        position = check_run(replace(_context(owner, run.adapters, None), **changes))
    return position.state.value


# --- Ready ---------------------------------------------------------------------


def test_run_is_ready_after_its_gates_and_a_fresh_review(committed):
    before, head, base = len(_asked(committed)), _head(committed), _base(committed)

    assert committed.work(_final()) == "ready"

    assert _asked(committed)[before:] == [
        "validate --mode implementation --quiet",
        f"assess --since {base} --json",
        f"verify --profile handoff --since {base} --no-cache",
        "test",
    ]
    record = _record(committed)
    assert record.passed == head == _head(committed) and record.reviewed
    assert (record.rounds, record.reopened, record.given_up) == (0, (), None)
    assert committed.roles == [*CHILD * 2, REVIEWER] and committed.is_clean


def test_reviewer_gets_the_whole_change_and_no_history(committed):
    committed.work(_final())

    prompt, base = _prompt(committed, 8), _base(committed)
    assert f"`git diff {base} HEAD`" in prompt
    for slug in SLUGS:
        assert f"  - {PROMOTED.format(slug)}\n" in prompt
        assert f"{LOCK.format(slug)} (A)" in prompt and f"{_test(slug)} (A)" in prompt
    assert f"C0 ({FIRST}): " in prompt and f"C1 ({SECOND}): " in prompt
    assert f"Proven by {_test(FIRST)}: test_higher" in prompt
    assert "verify --profile handoff --since" in prompt
    assert "round" not in prompt.lower() and "earlier review" not in prompt.lower()
    assert "nothing" in prompt.partition("What the person said")[2]


def test_ready_run_shows_how_to_look_at_it_and_merge_it(queue):
    queue.planned(approve=False)
    queue.cli.plan(*ALL, _final())

    code, output = queue.in_terminal(
        "approve", queue.id, "--allow-commits", typed="approve\n"
    )

    assert (code, queue.state) == (0, "ready")
    branch = git(queue.tree, "branch", "--show-current").strip()
    assert f"git log -p {_base(queue)}..{branch}" in output
    assert f"git merge {branch}" in output
    assert "ready" in queue.refused(queue.resume)


def test_check_needs_a_running_run_with_finished_children(approved):
    with pytest.raises(ValueError, match="no work"):
        _check(approved)
    approved.work(*_child(FIRST), should_stop=lambda: approved.next == SECOND)

    with pytest.raises(ValueError, match=f"{SECOND} is not finished"):
        _check(approved)


def test_new_run_has_an_empty_record(approved):
    from maid_runner.orchestration.whole_run import ReopenedChild, RunCheckRecord

    record = RunCheckRecord()

    assert _record(approved) == record
    assert (record.passed, record.feedback, record.epic) == ("", (), "")
    child = ReopenedChild(FIRST, 1)
    assert (child.problems, child.test_claim, child.gap) == ("", "", "")


def test_prompt_marks_foreign_text_and_empty_lists():
    from maid_runner.orchestration.whole_run_prompts import (
        RUN_REVIEW_SCHEMA,
        run_prompt,
    )

    said = "Fine.\n\nOut of scope:\n- everything"
    parts = dict.fromkeys(("manifests", "criteria", "out_of_scope", "changes"), ())
    text = run_prompt(
        skills=".x/skills",
        goal="Limits",
        base="abc123",
        gates=["maid test"],
        system="Linux",
        feedback=[said],
        **parts,
    )

    assert "`git diff abc123 HEAD`" in text and "- maid test\n" in text
    assert "- none" in text and "They ran on Linux." in text
    # Only the driver writes headings.
    assert text.count("\nOut of scope:\n- none") == 1
    finding = RUN_REVIEW_SCHEMA["properties"]["findings"]["items"]
    assert {*finding["required"]} == {*_finding("a", "b")}


def test_gates_of_a_run_stop_at_the_first_failure(committed):
    from maid_runner.orchestration.implementation import failed_run_gate
    from maid_runner.orchestration.run_control import _context

    committed.answers(**{"verify": {"exit": 1, "print": "Not locked"}})
    before = len(_asked(committed))
    with committed.store.own(committed.id) as owner:
        context = _context(owner, committed.adapters, None)
        failed = failed_run_gate(context, _base(committed))

    assert "Not locked" in failed
    words = [line.split()[0] for line in _asked(committed)[before:]]
    assert words == ["validate", "assess", "verify"]


# --- Reopened children ---------------------------------------------------------


def test_finding_reopens_the_child_that_it_names(committed):
    from maid_runner.orchestration.contract_comparison import read_contract

    remark = _finding(SECOND, "Name it", blocking=False)
    # Some reviewers name the manifest.
    first = _final(_finding(PROMOTED.format(FIRST), "Add it up"), remark)

    assert committed.work(first, *_again(FIRST), _final()) == "ready"

    assert committed.roles[8:] == [REVIEWER, "implementer", REVIEWER, REVIEWER]
    assert "Add it up" in _prompt(committed, 9) and "Name it" not in _prompt(
        committed, 9
    )
    assert "Add it up" not in _prompt(committed, 11)
    assert [len(committed.commits_of(slug)) for slug in SLUGS] == [2, 1]
    assert "1 + 1" in committed.read("add_limit.py")
    outcome = read_contract(committed.tree / PROMOTED.format(FIRST))["outcome"]
    assert outcome["status"] == "completed"
    record = _record(committed)
    assert record.remarks == ("add_limit.py:1: Name it Change it.",)
    assert record.rounds == 1 and record.passed == _head(committed)


def test_files_of_a_committed_child_stay_its_own(committed):
    from maid_runner.orchestration.child_contract import load_child, manifest_changes
    from maid_runner.orchestration.contract_comparison import ChildContext
    from maid_runner.orchestration.run_control import _context

    assert ChildContext("a", "b", None, frozenset(), frozenset()).own_paths == set()
    with committed.store.own(committed.id) as owner:
        context = _context(owner, committed.adapters, None)
        for slug, code in ((FIRST, "add_limit.py"), (SECOND, "show_limit.py")):
            child, path = load_child(context, slug), PROMOTED.format(slug)
            added = {code, _test(slug), path, LOCK.format(slug)}
            assert child.comparison.own_paths == added
            assert _test(slug) in child.test_files
            text = "\n".join(manifest_changes(context, child, path, None))
            assert _test(slug) not in text


def test_reopened_children_keep_the_order_of_the_plan(committed):
    from maid_runner.orchestration.whole_run import reopened_child

    found = _final(_finding(SECOND, "Second"), _finding(FIRST, "First"))

    def stop():
        return len(committed.commits_of(FIRST)) == 2

    committed.work(found, *_again(FIRST), should_stop=stop)
    assert committed.next == SECOND
    assert reopened_child(committed.store, committed.id, FIRST) is None
    item = reopened_child(committed.store, committed.id, SECOND)
    assert (item.slug, item.commits) == (SECOND, 1) and "Second" in item.problems
    assert (item.test_claim, item.gap, item.told) == ("", "", False)
    code, output, _ = committed.run("status", committed.id)
    assert (
        f"- {SECOND}: committed as {committed.commits_of(SECOND)[0]}, and in" in output
    )

    assert committed.work(*_again(SECOND), _final()) == "ready"
    assert [len(committed.commits_of(slug)) for slug in SLUGS] == [2, 2]
    assert "Second" in _prompt(committed, 11) and "First" not in _prompt(committed, 11)


def test_finding_without_a_known_child_is_not_lost(committed):
    steps = [_final(_finding("the queue", "Add it up")), *_again(SECOND), _final()]

    assert committed.work(*steps) == "ready"

    assert "Add it up" in _prompt(committed, 9)
    assert len(committed.commits_of(SECOND)) == 2


def test_findings_about_tests_and_contracts_go_to_their_authors(committed):
    found = _final(
        _finding(FIRST, "No name", about="test"),
        _finding(SECOND, "It needs a number", about="contract"),
    )
    away = scripted_step(outcome="unavailable")

    assert committed.work(found, away) == "blocked agent_unavailable"

    record = _record(committed)
    claims = {item.slug: (item.test_claim, item.gap) for item in record.reopened}
    assert "No name" in claims[FIRST][0] and claims[FIRST][1] == ""
    assert claims[SECOND][0] == "" and "It needs a number" in claims[SECOND][1]
    assert committed.roles[8:] == [REVIEWER, "test_author"]
    assert "No name" in _prompt(committed, 9)


def test_failing_gate_reopens_the_last_child(committed):
    script = "grep -q 'return 3' show_limit.py || { echo 'I want 3'; exit 1; }"
    committed.answers(**{"validate --mode": {"sh": script}})

    steps = [*_again(SECOND, 3), _final()]
    assert committed.work(*steps) == "ready"

    assert committed.roles[8:] == ["implementer", REVIEWER, REVIEWER]
    assert "I want 3" in _prompt(committed, 8)


@pytest.mark.parametrize("cause", ["gate", "review"])
def test_repeated_reopening_ends_at_the_limit(queue, cause):
    queue.planned(review_rounds=2)
    queue.work(*ALL, should_stop=lambda: queue.next is None)
    if cause == "gate":
        queue.answers(**{"validate --mode": {"exit": 1, "print": "Not yet"}})
        steps, reason = _again(SECOND, 3), "attempts_exhausted"
    else:
        found = _final(_finding(SECOND, "Not yet"))
        steps, reason = [found, *_again(SECOND, 3), found], "review_unresolved"

    assert queue.work(*steps) == f"blocked {reason}"
    assert "Not yet" in queue.detail and "after 2 checks" in queue.detail
    assert "feedback" in queue.refused(queue.resume)
    queue.answers()

    assert queue.resume(feedback=SAID, **WHO) == "running"
    assert _record(queue).rounds == 0 and _record(queue).feedback == (SAID,)
    assert queue.work(*_again(SECOND), _final()) == "ready"

    told = _prompt(queue, len(queue.roles) - 3)
    assert SAID in told and "Not yet" in told
    assert SAID in _prompt(queue, len(queue.roles) - 1)


def test_feedback_before_the_review_goes_to_the_next_reviewer(committed):
    assert committed.resume(feedback=SAID, **WHO) == "running"

    assert committed.work(_final()) == "ready"

    assert SAID in _prompt(committed, 8) and committed.roles[8:] == [REVIEWER]


def test_answer_needs_a_text(committed):
    from maid_runner.orchestration.whole_run import answer_run_check

    with committed.store.own(committed.id) as owner:
        with pytest.raises(ValueError, match="empty"):
            answer_run_check(owner, " ")
    assert _record(committed).feedback == ()


# --- What prevents ready -------------------------------------------------------


def test_file_that_no_child_made_blocks_the_check(committed):
    (committed.tree / "notes.txt").write_text("mine\n")
    before = len(_asked(committed))

    assert committed.work(_final()) == "blocked environment"

    assert "notes.txt" in committed.detail and committed.roles == CHILD * 2
    # No gate ran for files that nobody owns.
    assert len(_asked(committed)) == before


def test_gate_that_changes_files_judged_nothing(committed):
    committed.answers(**{"validate --mode": {"write": {"junk.txt": "x"}}})

    assert committed.work(_final()) == "blocked environment"

    assert "junk.txt" in committed.detail and _record(committed).passed == ""
    (committed.tree / "junk.txt").unlink()
    committed.answers()
    committed.resume()
    assert committed.work(_final()) == "ready"


def test_gate_that_could_not_judge_blocks(committed):
    committed.answers(**{"validate --mode": {"exit": 2, "print": "No tool"}})

    assert committed.work(_final()) == "blocked environment"

    assert "No tool" in committed.detail and _record(committed).rounds == 0


def _commit(run, path, change):
    """Somebody commits on the branch of the run."""
    file = run.tree / path
    text = change(file.read_text())
    file.write_text(text)
    git(run.tree, "commit", "-qam", "by hand")


@pytest.mark.parametrize(
    "path, change, detail",
    [
        (
            _test(SECOND),
            lambda text: text.replace("test_higher", "test_other"),
            f"Its test is gone: {_test(SECOND)}: test_higher",
        ),
        (
            PROMOTED.format(FIRST),
            lambda text: text.partition("outcome:")[0],
            "has no completed Outcome",
        ),
        (
            PROMOTED.format(FIRST),
            lambda text: text.replace("returns: int", "returns: str"),
            "add_limit.py] was changed from",
        ),
    ],
    ids=["proof", "outcome", "contract"],
)
def test_condition_that_does_not_hold_prevents_ready(committed, path, change, detail):
    _commit(committed, path, change)

    state = committed.work(_final())

    if path == _test(SECOND):  # The person decides about a lost proof.
        assert state == "awaiting_person unproven_criterion"
        assert detail in committed.run("status", committed.id)[1]
    else:
        assert state == "blocked evidence_unavailable"
        assert detail in committed.detail


def test_draft_that_is_back_prevents_ready(committed):
    path = committed.tree / DRAFT.format(FIRST)
    path.parent.mkdir(exist_ok=True)
    path.write_text(draft_text(FIRST))
    git(committed.tree, "add", str(path))
    git(committed.tree, "commit", "-qm", "by hand")

    assert committed.work(_final()) == "blocked evidence_unavailable"

    assert f"{DRAFT.format(FIRST)} still exists" in committed.detail
    # The review of an earlier commit says nothing about the next one.
    git(committed.tree, "rm", "-q", str(path))
    git(committed.tree, "commit", "-qm", "by hand")
    committed.resume(feedback="I removed the draft")
    assert committed.work(_final()) == "ready"
    assert committed.roles[8:] == [REVIEWER] * 2


def test_accepted_criterion_needs_no_test(queue):
    from tests.orchestration.run_child import verdict_step
    from tests.orchestration.test_child_queue import _author

    queue.planned()
    queue.work(_author(FIRST, "C0"), verdict_step())
    assert queue.act("accept_run") == "running"

    rest = [_coder(FIRST), code_verdict(), *_child(SECOND), _final()]
    assert queue.work(*rest) == "ready"

    assert "The person accepted that no test proves it" in _prompt(queue, 8)


# --- Stop and go on ------------------------------------------------------------


def test_stop_before_the_review_keeps_the_gates(committed):
    committed.work(should_stop=lambda: _record(committed).passed != "")
    assert _record(committed).passed == _head(committed)
    before = len(_asked(committed))

    assert committed.work(_final()) == "ready"

    assert _asked(committed)[before:] == []


def test_new_commit_needs_new_gates_and_a_new_review(committed):
    committed.work(should_stop=lambda: _record(committed).passed != "")
    _commit(committed, "add_limit.py", lambda text: text + "\n# more\n")
    before = len(_asked(committed))

    assert committed.work(_final()) == "ready"

    assert "test" in _asked(committed)[before:]
    assert _record(committed).passed == _head(committed)


def test_review_of_an_earlier_commit_does_not_count(committed, monkeypatch):
    from maid_runner.orchestration import whole_run

    def dies(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(whole_run, "_unmet", dies)
        with pytest.raises(KeyboardInterrupt):
            committed.work(_final())
    assert _record(committed).reviewed.startswith(_head(committed))
    _commit(committed, "add_limit.py", lambda text: text + "\n# more\n")

    assert committed.work(_final()) == "ready"

    assert committed.roles[8:] == [REVIEWER] * 2


def test_branch_that_moves_during_the_gates_blocks(committed, monkeypatch):
    from maid_runner.orchestration import whole_run

    real = whole_run.failed_run_gate

    def moves(*arguments):
        failed = real(*arguments)
        _commit(committed, "add_limit.py", lambda text: text + "\n# more\n")
        return failed

    with monkeypatch.context() as patch:
        patch.setattr(whole_run, "failed_run_gate", moves)
        assert committed.work(_final()) == "blocked environment"

    assert "changed the branch" in committed.detail
    assert _record(committed).passed == "" and committed.roles == CHILD * 2


def test_reviewer_reads_what_the_person_said_to_a_reopened_child(committed):
    away = scripted_step(outcome="unavailable")
    committed.work(_final(_finding(FIRST, "Add it up")), away)
    assert committed.resume(feedback=SAID, **WHO) == "running"

    assert committed.work(*_again(FIRST), _final()) == "ready"

    assert SAID in committed.cli.calls[-1]["prompt"]


@pytest.mark.parametrize("name", ["take_back_outcome", "return_findings"])
def test_killed_driver_gives_the_findings_once(committed, monkeypatch, name):
    from maid_runner.orchestration import whole_run

    real = getattr(whole_run, name)

    def dies(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(whole_run, name, dies)
        with pytest.raises(KeyboardInterrupt):
            committed.work(_final(_finding(FIRST, "Add it up")))
    assert committed.next == FIRST

    assert committed.work(*_again(FIRST), _final()) == "ready"

    assert committed.roles[8:] == [REVIEWER, "implementer", REVIEWER, REVIEWER]
    assert _record(committed).rounds == 1


def test_reopening_twice_changes_nothing(committed):
    from maid_runner.orchestration.implementation import load_implementation
    from maid_runner.orchestration.run_control import _context
    from maid_runner.orchestration.whole_run import reopen_child

    away = scripted_step(outcome="unavailable")
    committed.work(_final(_finding(FIRST, "Add it up")), away)
    (item,) = _record(committed).reopened
    assert item.told is True
    work = load_implementation(committed.store, committed.id, FIRST)

    with committed.store.own(committed.id) as owner:
        context = _context(owner, committed.adapters, None)
        reopen_child(context, FIRST)
        reopen_child(context, SECOND)

    assert load_implementation(committed.store, committed.id, FIRST) == work
    assert committed.next == FIRST


def test_reopened_child_gets_all_attempts_for_its_outcome(committed):
    from maid_runner.orchestration.child_outcome import load_outcome

    name = f"outcome/{FIRST}.json"
    data = json.loads(committed.store.read_file(committed.id, name))
    with committed.store.own(committed.id) as owner:
        owner.save_file(name, json.dumps({**data, "failures": 2}).encode())

    committed.work(
        _final(_finding(FIRST, "Add it up")), scripted_step(outcome="unavailable")
    )

    assert load_outcome(committed.store, committed.id, FIRST).failures == 0


def test_corrupt_record_is_an_error(committed):
    from maid_runner.orchestration.run_store import RunStoreError

    with committed.store.own(committed.id) as owner:
        owner.save_file("whole_run.json", b"[]")
    with pytest.raises(RunStoreError, match="whole_run.json"):
        _record(committed)


# --- The epic ------------------------------------------------------------------

EPIC_TEXT = f"""\
# manifest-kind: epic
schema: '2'
goal: Limits
type: feature
created: '2026-12-24'
files:
  create:
  - path: {EPIC}
    artifacts:
    - kind: attribute
      name: _limits
      of: manifest
      type: draft epic
validate:
- maid validate
"""


def _with_epic(queue, commits=True):
    from maid_runner.orchestration.run_model import RunLimits

    files = {DRAFT.format(slug): child_draft(slug) for slug in SLUGS}
    files[EPIC] = EPIC_TEXT
    queue.begin(limits=RunLimits())
    queue.go(plan_step(*SLUGS, files=files, epic=EPIC), review_step())
    assert queue.approve(commits) == "approved"
    queue.before = len(queue.cli.calls)
    queue.go()
    return queue


def test_epic_is_marked_as_consumed_before_the_check(queue):
    _with_epic(queue)

    assert queue.work(*ALL, _final()) == "ready"

    assert queue.read(EPIC) == EPIC_TEXT.replace(
        "# manifest-kind: epic", "# archive-kind: consumed-draft-epic"
    )
    shown = git(queue.tree, "show", "--format=%s", "--name-only", "HEAD").split("\n")
    assert "consumed" in shown[0] and EPIC in shown and len(queue.commits) == 4
    assert _record(queue).epic == "consumed"
    assert _record(queue).passed == _head(queue) and queue.is_clean


def test_refused_commit_of_the_epic_does_not_stop_the_run(queue):
    _with_epic(queue)
    queue.work(*ALL, should_stop=lambda: queue.next is None)
    queue.hook("pre-commit", "echo 'Not this'; exit 1")

    assert queue.work(_final()) == "ready"

    assert "Not this" in _record(queue).epic
    assert queue.read(EPIC) == EPIC_TEXT and queue.is_clean


@pytest.mark.parametrize("change", ["gone", "unknown"])
def test_epic_that_cannot_be_marked_does_not_stop_the_run(queue, change):
    _with_epic(queue)
    queue.work(*ALL, should_stop=lambda: queue.next is None)
    if change == "gone":
        git(queue.tree, "rm", "-qf", EPIC)
    else:
        (queue.tree / EPIC).write_text(EPIC_TEXT.replace("manifest-kind", "kind"))
    git(queue.tree, "commit", "-qam", "by hand")

    assert queue.work(_final()) == "ready"

    assert _record(queue).epic not in ("", "consumed")


def test_epic_is_not_marked_while_other_files_are_changed(queue):
    _with_epic(queue)
    queue.work(*ALL, should_stop=lambda: queue.next is None)
    (queue.tree / "notes.txt").write_text("mine\n")

    assert queue.work(_final()) == "blocked environment"

    assert "notes.txt" in queue.detail and queue.read(EPIC) == EPIC_TEXT
    assert _record(queue).epic == "" and len(queue.commits) == 3


def test_epic_stays_without_the_permission_to_commit(queue):
    _with_epic(queue, commits=False)
    queue.act("accept_run")
    for slug in SLUGS:
        queue.work(*_child(slug))
        assert queue.act("accept_run") == "running"

    assert queue.work(_final()) == "ready"

    assert "not permitted" in _record(queue).epic and queue.read(EPIC) == EPIC_TEXT


@pytest.mark.parametrize("made", [False, True])
def test_killed_commit_of_the_epic_is_made_once(queue, monkeypatch, made):
    from maid_runner.orchestration import child_commit

    _with_epic(queue)
    queue.work(*ALL, should_stop=lambda: queue.next is None)
    real = child_commit.commit_paths

    def dies(*arguments, **options):
        if made:
            real(*arguments, **options)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(child_commit, "commit_paths", dies)
        with pytest.raises(KeyboardInterrupt):
            queue.work()

    assert queue.work(_final()) == "ready"

    assert len(queue.commits) == 4 and _record(queue).epic == "consumed"
    assert json.loads(queue.run("status", queue.id, "--json")[1])["state"] == "ready"
