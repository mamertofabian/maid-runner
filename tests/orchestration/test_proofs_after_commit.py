"""Behavioral contract for tests of committed code and lost proofs (136-16a)."""

from __future__ import annotations

import json
import sys

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_child import (
    COMMAND,
    LOCK,
    PROMOTED,
    RED,
    SLUG,
    TEST,
    change_step,
    change_verdict,
    code_step,
    code_verdict,
)
from tests.orchestration.run_harness import git
from tests.orchestration.test_changed_tests import ADDED, CLAIM, CODE, _changed, _claim
from tests.orchestration.test_child_commit import (
    _commits,
    _finish,
    _implement,
    _open,
    _outcome,
    _work,
)
from tests.orchestration.test_child_queue import CHILD, FIRST, SECOND, Queue
from tests.orchestration.test_whole_run import (
    ALL,
    REVIEWER,
    _commit,
    _final,
    _finding,
    _prompt,
)
from tests.orchestration.test_whole_run import _record as _run_record
from tests.orchestration.test_whole_run import _test as _test_of

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

MANIFEST, LOCKED = PROMOTED.format(SLUG), LOCK.format(SLUG)
STOP = "awaiting_person unproven_criterion"
WANTED = "Do test the type."
# Only the new test proves the criterion, says the author.
NEW = [("C0", TEST, "test_type", COMMAND)]
OLD = [("C0", TEST, "test_higher", COMMAND)]
BOTH = [*OLD, *NEW]


def _passing(*codes):
    """What maid test answers if the commands end with these codes."""
    results = [
        {"command": ["pytest", "x"], "exit_code": code, "stdout_tail": "1 in 1s"}
        for code in codes
    ]
    text = json.dumps({"chain_errors": [], "results": results})
    return {"exit": int(any(codes)), "print": text}


def _answers():
    """The stand-in for maid notices the new test, and it passes."""
    status = (
        '{"locked": true, "red_evidence_valid": true, "test_files": {"T": {"match": %s}},'
        ' "red_evidence": {"commands": [{"command": "pytest x", "exit_code": 1,'
        ' "output_tail": "1 failed in 1s"}]}}'
    ).replace('"T"', f'"{TEST}"')
    changed = f"grep -q test_type {TEST}"
    no, ok = status % "false", status % "true"
    return {
        "plan status": {"sh": f"{changed} && {{ echo '{no}'; exit 1; }}; echo '{ok}'"},
        "test --manifest": _passing(0),
    }


def _take_back(run):
    from maid_runner.orchestration.child_outcome import take_back_outcome

    take_back_outcome(run.context(), SLUG)


def _change(run, *steps):
    from maid_runner.orchestration.locked_tests import change_locked_tests

    run.cli.plan(*steps)
    return change_locked_tests(run.context(), SLUG).state.value


def _tests(run):
    from maid_runner.orchestration.locked_tests import load_locked_tests

    return load_locked_tests(run.owner.store, "r1", SLUG)


@pytest.fixture
def delivered(tmp_path, monkeypatch):
    """The first child is committed, and somebody asks for one more test."""
    for run in _open(tmp_path, monkeypatch):
        assert _finish(run) == "running" and len(_commits(run)) == 1
        _take_back(run)
        run.answers.update(_answers())
        _claim(run, CLAIM)
        yield run


@pytest.fixture
def committed(tmp_path, monkeypatch, capsys):
    """Both children are committed, and only the check of the run is left."""
    run = Queue(tmp_path, monkeypatch, capsys)
    run.planned()
    run.go()
    state = run.work(*ALL, should_stop=lambda: run.next is None)
    assert state == "running" and run.roles == CHILD * 2
    run.answers(**_answers())
    return run


# --- The installed maid --------------------------------------------------------


@pytest.mark.parametrize("passes", [True, False], ids=["passes", "fails"])
def test_new_test_of_committed_code_with_the_installed_maid(
    tmp_path, monkeypatch, passes
):
    from maid_runner.orchestration.child_lock import lock_problem

    for run in _open(tmp_path, monkeypatch, real=True):
        assert _finish(run) == "running"
        _take_back(run)
        plain, lock = run.read(MANIFEST), run.read(LOCKED)
        _claim(run, CLAIM)
        old = "name: test_higher\n"
        assert plain.count(old) == 1
        new = f"{old}    - kind: test_function\n      name: test_type\n"
        text = ADDED if passes else ADDED.replace("is int", "is float")
        files = {TEST: text, MANIFEST: plain.replace(old, new)}

        steps = change_step(files, links=BOTH), change_verdict("added")
        assert _change(run, *steps) == "running"

        assert _work(run).test_claim == "" and lock_problem(run.context(), SLUG) is None
        forms = [
            event.data["form"]
            for event in run.owner.store.events("r1")
            if event.step == "lock_revision"
        ]
        if passes:
            assert (run.read(TEST), run.read(LOCKED)) == (RED, lock) and not forms
            assert run.read(MANIFEST) == plain
            _implement(run)
        else:
            # Locked before the fix, and nothing had to be put aside for it.
            assert set(forms) == {"plain"} and run.read(LOCKED) != lock
            fixed = {CODE: "def higher() -> int:\n    return float(sum([1, 1]))\n"}
            _implement(run, code_step(fixed))
        assert _finish(run) == "running" and len(_commits(run)) == 2
        shown = git(run.path, "show", "--format=", "--name-only", "HEAD").split()
        assert (shown == [MANIFEST]) is passes and (TEST in shown) is not passes


# --- A test that passes already ------------------------------------------------


def test_new_test_of_a_child_without_a_commit_blocks(tmp_path, monkeypatch):
    from maid_runner.orchestration.run_session import RunBlockedError

    for run in _open(tmp_path, monkeypatch):
        (run.path / CODE).unlink()  # Nothing is there that could differ.
        assert not _commits(run)
        run.answers.update(_answers())
        run.answers["plan revise"] = {"exit": 1, "print": "no evidence"}
        _claim(run, CLAIM)

        with pytest.raises(RunBlockedError) as caught:
            _change(run, change_step(_changed(), links=BOTH), change_verdict("added"))

        assert caught.value.reason.value == "evidence_unavailable"
        assert _tests(run).untestable == () and run.read(TEST) == ADDED


def test_what_was_asked_for_is_kept_for_the_person(delivered):
    assert _tests(delivered).untestable == () and _tests(delivered).left_out is None
    steps = change_step(_changed(), links=BOTH), change_verdict("added")

    assert _change(delivered, *steps) == "running"

    record = _tests(delivered)
    assert (record.wanted, record.given_up, record.left_out) == ("", None, None)
    assert record.settled == () and record.changes == ()
    item = record.untestable[0]
    assert (item.path, item.kind.value, item.reason) == (TEST, "added", CLAIM)
    assert "+def test_type():" in item.difference
    assert delivered.read(TEST) == RED and delivered.record().unproven == ()
    _implement(delivered)
    assert _finish(delivered) == "running" and len(_commits(delivered)) == 2
    notes = [
        note["summary"]
        for note in _outcome(delivered)["review_notes"]
        if note["source"] == "test author"
    ]
    assert len(notes) == 1 and CLAIM in notes[0] and "passes the new ones" in notes[0]


def test_other_findings_of_the_review_reach_the_implementer(delivered):
    from maid_runner.orchestration.implementation import return_findings

    return_findings(delivered.owner, SLUG, "- Zero is lost", CLAIM, "")
    steps = change_step(_changed(), links=BOTH), change_verdict("added")

    assert _change(delivered, *steps) == "running"

    assert _work(delivered).problems == "- Zero is lost"


@pytest.mark.parametrize("way", ["code", "another failure", "contract"])
def test_without_a_run_on_the_committed_code_the_person_must_help(
    delivered, way, monkeypatch
):
    from maid_runner.orchestration import locked_tests
    from maid_runner.orchestration.run_session import RunBlockedError

    if way == "code":
        delivered.write(CODE, "def higher() -> int:\n    return 1 + 1\n")
        delivered.answers["plan revise"] = {"exit": 1, "print": "no evidence"}
    elif way == "contract":  # The locked tests belong to another contract.
        monkeypatch.setattr(locked_tests, "lock_is_outdated", lambda *_: True)
        delivered.answers["plan revise"] = {"exit": 1, "print": "no evidence"}
    else:
        delivered.answers["test --manifest"] = _passing(0, 2)

    with pytest.raises(RunBlockedError) as caught:
        _change(delivered, change_step(_changed(), links=BOTH), change_verdict("added"))

    assert caught.value.reason.value == "evidence_unavailable"
    assert _tests(delivered).untestable == () and delivered.read(TEST) == ADDED


@pytest.mark.parametrize(
    "name", ["restore_locked", "lose_proofs", "return_to_implementer"]
)
def test_killed_driver_leaves_the_test_out_once(delivered, monkeypatch, name):
    from maid_runner.orchestration import locked_tests

    real = getattr(locked_tests, name)

    def dies(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(locked_tests, name, dies)
        with pytest.raises(KeyboardInterrupt):
            _change(
                delivered, change_step(_changed(), links=NEW), change_verdict("added")
            )

    assert _change(delivered) == "running"

    assert len({item.difference for item in _tests(delivered).untestable}) == len(
        _tests(delivered).untestable
    )
    assert delivered.read(TEST) == RED and _work(delivered).test_claim == ""
    assert _tests(delivered).left_out is None
    assert [item.criterion for item in delivered.record().unproven] == ["C0"]


def test_red_check_says_whether_everything_passes(delivered):
    from maid_runner.orchestration.child_lock import RedCheck, check_red

    assert RedCheck((), "").passing is False
    for codes, passing in [((0,), True), ((0, 0), True), ((0, 1), False), ((), False)]:
        delivered.answers["test --manifest"] = _passing(*codes)
        assert check_red(delivered.context(), SLUG).passing is passing


# --- A criterion that loses its proof ------------------------------------------


def _question(run):
    from maid_runner.orchestration.run_view import describe_run

    return describe_run(run.store, run.id)["detail"]


def _ask(run, links):
    """The last reviewer wants one more test, and it passes already."""
    found = _final(_finding(FIRST, "No type", about="test"))
    return run.work(
        found,
        change_step(_changed(), links=links),
        change_verdict("added"),
        code_verdict(),
        _final(),
    )


def test_next_reviewer_knows_what_cannot_be_locked(committed):
    assert _ask(committed, BOTH) == "ready"

    roles = ["test_author", "test_reviewer", REVIEWER, REVIEWER]
    assert committed.roles[8:] == [REVIEWER, *roles]
    told = _prompt(committed, 12)
    assert "cannot lock them" in told and "No type" in told
    assert "No type" not in _prompt(committed, 8)
    assert committed.read(TEST) == RED and committed.is_clean


def test_criterion_that_only_the_new_test_proves_needs_the_person(committed):
    assert _ask(committed, NEW) == STOP

    detail = _question(committed)
    assert "C0" in detail and "passes that test already" in detail
    assert committed.act("accept_run") == "running"
    assert committed.work(code_verdict(), _final()) == "ready"
    from maid_runner.orchestration.contract_comparison import read_contract

    outcome = read_contract(committed.tree / MANIFEST)["outcome"]
    assert "accepted without a test" in outcome["summary"]


def test_locked_test_that_the_author_names_is_the_proof_again(committed):
    from maid_runner.orchestration.contract_comparison import read_contract

    _ask(committed, NEW)
    assert committed.act("reject_run", WANTED) == "running"

    right = change_step(right="It proves C0 already", links=OLD)
    done = [code_step({}), code_verdict(), _final()]
    assert committed.work(right, *done) == "ready"

    outcome = read_contract(committed.tree / MANIFEST)["outcome"]
    assert "(proven by test_higher)" in outcome["summary"]
    prompt = committed.cli.calls[-1]["prompt"]
    assert prompt.count("Proven by") == 2 and "No test is known" not in prompt


def test_refused_criterion_goes_to_the_test_author_again(committed):
    _ask(committed, NEW)
    assert committed.act("reject_run", WANTED) == "running"

    right = change_step(right="test_higher is enough", links=[], unproven=["C0"])
    rest = [
        code_step({"add_limit.py": "def higher() -> int:\n    return 1 + 1\n"}),
        code_verdict(),
        _final(),
    ]
    assert committed.work(right) == STOP

    asked = _prompt(committed, 11)
    assert "The person wants a test" in asked and "C0" in asked and WANTED in asked
    # The author did not find one, so the person decides again before the next commit.
    assert len(committed.commits_of(FIRST)) == 1
    assert committed.act("accept_run") == "running"
    assert committed.work(*rest) == "ready"


@pytest.mark.parametrize("links", [NEW, []], ids=["left out", "nothing"])
def test_answer_that_settles_nothing_goes_back_to_the_author(committed, links):
    _ask(committed, NEW)
    assert committed.act("reject_run", WANTED) == "running"

    wrong = change_step(right="It is proven", links=links)
    right = change_step(right="No test can show it", links=[], unproven=["C0"])
    assert committed.work(wrong, right) == STOP

    assert committed.roles[-2:] == ["test_author"] * 2
    told = "has no test 'test_type'" if links else "C0 has neither a test nor a reason"
    assert told in _prompt(committed, 12)
    assert len(committed.commits_of(FIRST)) == 1


def test_new_test_beside_the_proof_that_the_author_names(committed):
    """The criterion was refused, and its author wants the old proof and a new test."""
    _ask(committed, NEW)
    assert committed.act("reject_run", WANTED) == "running"

    added = change_step(_changed(), links=BOTH), change_verdict("added")
    assert committed.work(*added, code_verdict(), _final()) == "ready"

    prompt = committed.cli.calls[-1]["prompt"]
    assert prompt.count("Proven by") == 2 and "No test is known" not in prompt


@pytest.mark.parametrize("answer", ["none", "another"])
def test_every_refusal_grants_new_rounds(committed, answer):
    _ask(committed, NEW)
    steps = [change_step(right="No test can show it", links=[], unproven=["C0"])]
    if answer == "another":
        steps = [change_step(_changed(), links=NEW), change_verdict("added")]

    for _ in range(6):
        assert committed.act("reject_run", WANTED) == "running"
        assert committed.work(*steps) == STOP


def test_rounds_are_granted_for_one_child(delivered):
    from maid_runner.orchestration.locked_tests import grant_rounds

    added = change_step(_changed(), links=BOTH), change_verdict("added")
    assert _change(delivered, *added) == "running"
    assert _tests(delivered).rounds == 1

    for slug in ("show-limit", SLUG):
        grant_rounds(delivered.owner, slug)
        assert _tests(delivered).rounds == int(slug != SLUG)


@pytest.mark.parametrize("permitted", [True, False])
def test_decision_about_a_weaker_answer_settles_the_lost_proof(committed, permitted):
    """A new test passes already, and its author calls the criterion unproven."""
    from maid_runner.orchestration.contract_comparison import read_contract

    _ask(committed, NEW)
    committed.act("reject_run", WANTED)
    answer = change_step(_changed(), links=[], unproven=["C0"])
    asks = "awaiting_person weaker_test"
    assert committed.work(answer, change_verdict("added")) == asks
    rest = code_verdict(), _final()

    if permitted:
        assert committed.act("accept_run") == "running"
    else:
        assert committed.act("reject_run", "Keep them") == "running"
        # Nobody named a proof, so that is asked before anything is committed.
        assert committed.work() == STOP and "C0" in _question(committed)
        assert len(committed.commits_of(FIRST)) == 1
        assert committed.act("accept_run") == "running"
        rest = code_step({}), *rest

    assert committed.work(*rest) == "ready"
    outcome = read_contract(committed.tree / MANIFEST)["outcome"]
    assert "accepted without a test" in outcome["summary"]
    assert committed.read(TEST) == RED


def test_accepted_criterion_is_not_asked_about_again(committed):
    _ask(committed, NEW)
    assert committed.act("accept_run") == "running"

    found = _final(_finding(FIRST, "No type", about="test"))
    added = change_step(_changed(), links=NEW), change_verdict("added")
    steps = code_verdict(), found, *added, code_verdict(), _final()

    assert committed.work(*steps) == "ready"


def test_proof_that_is_gone_needs_the_person(committed):
    path = _test_of(SECOND)
    _commit(committed, path, lambda text: text.replace("test_higher", "test_other"))

    assert committed.work(_final()) == STOP

    detail = _question(committed)
    assert "C1" in detail and f"{path}: test_higher" in detail
    assert committed.act("accept_run") == "running"
    # The gates and the review of this commit still count.
    assert committed.work() == "ready"
    assert committed.roles[8:] == [REVIEWER]


def test_refused_loss_reopens_the_committed_child(committed):
    path = _test_of(SECOND)
    _commit(committed, path, lambda text: text.replace("test_higher", "test_other"))
    committed.work(_final())

    assert committed.act("reject_run", WANTED) == "running"

    assert committed.next == SECOND
    (item,) = _run_record(committed).reopened
    assert (item.slug, item.commits, item.problems, item.gap) == (SECOND, 1, "", "")
    assert "C1: Its test is gone" in item.test_claim
    away = scripted_step(outcome="unavailable")
    assert committed.work(away) == "blocked agent_unavailable"
    assert committed.roles[8:] == [REVIEWER, "test_author"]
    assert WANTED in _prompt(committed, 9) and "C1" in _prompt(committed, 9)


def test_proofs_are_lost_once_and_only_after_the_lock(delivered):
    from maid_runner.orchestration.hardening import (
        ask_about_proofs,
        load_hardening,
        lose_proofs,
        waiting_child,
    )

    context, store = delivered.context(), delivered.owner.store
    assert ask_about_proofs(context, SLUG) is None
    for _ in range(2):
        lose_proofs(delivered.owner, SLUG, {"C0": "It is gone"})
    record = delivered.record()
    assert [(i.criterion, i.reason) for i in record.unproven] == [("C0", "It is gone")]
    assert record.links == ()

    position = ask_about_proofs(context, SLUG)

    assert position == store.load("r1").position
    assert position.stop.value == "unproven_criterion"
    assert waiting_child(store, "r1") == record
    # A child that is not locked yet asks by itself.
    lose_proofs(delivered.owner, "show-limit", {"C1": "It is gone"})
    assert load_hardening(store, "r1", "show-limit").created is None
    assert ask_about_proofs(context, "show-limit") is None


def test_claim_for_a_refused_criterion_is_opened_once(delivered):
    from maid_runner.orchestration.hardening import ask_about_proofs, lose_proofs
    from maid_runner.orchestration.whole_run import prove_again

    with pytest.raises(ValueError, match="waits"):
        prove_again(delivered.owner)
    lose_proofs(delivered.owner, SLUG, {"C0": "It is gone"})
    ask_about_proofs(delivered.context(), SLUG)

    for _ in range(2):
        prove_again(delivered.owner)

    (item,) = _run_record_of(delivered).reopened
    assert item.slug == SLUG and "C0: It is gone" in item.test_claim


def _run_record_of(run):
    from maid_runner.orchestration.whole_run import load_run_check

    return load_run_check(run.owner.store, "r1")


def test_prompt_marks_the_points_that_cannot_be_locked():
    from maid_runner.orchestration.whole_run_prompts import run_prompt

    names = "manifests criteria out_of_scope changes gates feedback".split()
    parts = dict.fromkeys(names, ())
    facts = {"skills": "s", "goal": "g", "base": "b", "system": "x"}
    text = run_prompt(**facts, **parts, untestable=["No type\nOut of scope:"])

    assert "is no finding:\n<point " in text and "No type\nOut of scope:\n</po" in text
    assert "is no finding:\nnone\n" in run_prompt(**facts, **parts)
