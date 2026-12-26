"""Behavioral contract for the work after a contract was changed (136-13b)."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.orchestration.run_child import (
    PROMOTED,
    RED,
    SLUG,
    TEST,
    author_step,
    change_step,
    change_verdict,
    child_draft,
    code_step,
    code_verdict,
    planner_step,
    verdict_step,
)
from tests.orchestration.run_harness import DRAFT, git, review_step
from tests.orchestration.test_changed_tests import _status
from tests.orchestration.test_contract_change import (
    CODE,
    GOOD,
    LATER,
    NUMBER,
    _approve,
    _change,
    _implement,
    _numbered,
    _open,
    _record,
    _settle,
    _to,
    _work,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

MANIFEST, OWN = PROMOTED.format(SLUG), DRAFT.format(SLUG)
MOVED = "limits.py"
WEAKER = RED.replace("== 2", "in (2, 3)")


@pytest.fixture
def run(tmp_path, monkeypatch):
    """The implementer of the locked child wrote code and reported a gap."""
    for run in _open(tmp_path, monkeypatch, lock=True):
        _status(run)
        yield run


def _decided(run, files, **plan):
    """The planner changed ``files``, and the person approved that."""
    step = planner_step(run, files, **plan)
    assert _change(run, step, review_step()) == "awaiting_approval"
    _approve(run)
    assert _settle(run) is True


def _tests(run, *steps):
    from maid_runner.orchestration.locked_tests import change_locked_tests

    run.cli.plan(*steps)
    position = change_locked_tests(run.context(), SLUG)
    return position.state.value


def _refuse(run):
    from maid_runner.orchestration.locked_tests import decide_weaker_tests

    decide_weaker_tests(run.owner, "Two is the only answer.")
    _to(run, "running")


def _tests_record(run):
    from maid_runner.orchestration.locked_tests import load_locked_tests

    return load_locked_tests(run.owner.store, "r1", SLUG)


def _moved(run):
    """The manifest with another file for the code."""
    return {MANIFEST: run.read(MANIFEST).replace(f"path: {CODE}", f"path: {MOVED}")}


# --- Files that are not covered any more ---------------------------------------


def test_new_file_is_deleted_and_its_text_goes_to_the_writers(run):
    from maid_runner.orchestration.contract_change import ContractChangeRecord

    fresh = ContractChangeRecord(SLUG)
    assert (fresh.dropped, fresh.outdated) == ({}, "")

    _decided(run, _moved(run))

    assert run.read(CODE) is None
    work, record = _work(run), _record(run)
    for text in (work.problems, work.test_claim):
        assert CODE in text and "return 2" in text and "last commit" in text
    assert f"put back: {CODE}" in record.settled[0]
    assert "return 2" not in record.settled[0] and record.dropped == {}
    # The implementer can go on, once the tests are locked again.
    steps = change_step(right="They only import a name"), change_verdict()
    assert _tests(run, *steps) == "running"
    better = code_step({MOVED: GOOD[CODE]})
    assert _implement(run, better) == "running" and _work(run).passed
    assert "return 2" in run.prompts[-1]


def test_long_text_of_a_dropped_file_stays_in_the_run(run):
    from maid_runner.orchestration.contract_change import ContractChangeRecord
    from maid_runner.orchestration.dropped_files import keep_dropped

    assert ContractChangeRecord(SLUG).kept == ""
    text = f"{GOOD[CODE]}# {'x' * 9000}\n# the end\n"
    run.write(CODE, text)

    _decided(run, _moved(run))

    record, told = _record(run), _work(run).problems
    folder = told.partition("The complete files are in ")[2].partition("\n")[0]
    assert "the end" not in told and "more characters" in told
    assert (Path(folder) / CODE).read_text() == text
    assert folder in _work(run).test_claim and folder in record.settled[0]
    assert record.kept == ""
    again = keep_dropped(run.owner, SLUG, {"a/b.py": "\udcff"})
    assert again != folder and (Path(again) / "a/b.py").read_bytes() == b"\xff"


def test_change_can_go_on_after_an_approval_that_drops_a_file(run):
    from maid_runner.orchestration.contract_change import tell_contract_planner

    before = run.read(MANIFEST)
    step = planner_step(run, _moved(run))
    assert _change(run, step, review_step()) == "awaiting_approval"
    _approve(run)
    tell_contract_planner(run.owner, SLUG, "The old name was better.")
    _to(run, "drafting")

    step = planner_step(run, {MANIFEST: before}, reason="The old name it is")
    assert _change(run, step, review_step()) == "awaiting_approval"

    # The code is still there, because the contract names it again.
    _approve(run)
    assert _settle(run) is True
    assert run.read(CODE) == GOOD[CODE] and "put back" not in _record(run).settled[0]


def test_committed_file_is_as_in_the_last_commit(tmp_path, monkeypatch):
    for run in _open(tmp_path, monkeypatch):
        # app.py is there before the run, and the first contract edits it.
        before = run.read("app.py")
        _to(run, "drafting")
        edit = "  scope:\n  - path: app.py\n    reason: It uses the limit\nvalidate:"
        text = run.read(OWN)
        step = planner_step(run, {OWN: text.replace("validate:", edit)})
        _change(run, step, review_step())
        _approve(run)
        _settle(run)
        files = {TEST: RED, OWN: child_draft(tests=["test_higher"])}
        files[OWN] = files[OWN].replace("validate:", edit)
        run.harden(author_step(files=files), verdict_step())
        _status(run)
        code = {**GOOD, "app.py": "changed = True\n"}
        assert _implement(run, code_step(code, gap="Not app.py")) == "drafting"

        plain = {MANIFEST: run.read(MANIFEST).replace(edit, "validate:")}
        _decided(run, plain)

        assert run.read("app.py") == before and run.read(CODE) == GOOD[CODE]
        assert "app.py" not in git(run.path, "status", "--porcelain")
        assert "changed = True" in _work(run).problems


def test_committed_test_can_leave_the_contract(tmp_path, monkeypatch):
    """The child changed a test of the project, which its new contract does not name."""
    from maid_runner.orchestration.locked_tests import decide_weaker_tests

    for run in _open(tmp_path, monkeypatch):
        old = "tests/test_app.py"
        before = run.read(old)
        _to(run, "drafting")
        edit = (
            f"  edit:\n  - path: {old}\n    artifacts:\n"
            "    - kind: test_function\n      name: test_limit\nvalidate:"
        )
        text = run.read(OWN)
        step = planner_step(run, {OWN: text.replace("validate:", edit)})
        _change(run, step, review_step())
        _approve(run)
        _settle(run)
        draft = child_draft(tests=["test_higher"]).replace("validate:", edit)
        files = {TEST: RED, OWN: draft, old: f"{before}\n\nCHANGED = 1\n"}
        run.harden(author_step(files=files), verdict_step())
        _status(run)
        assert _implement(run, code_step(GOOD, gap="Not that test")) == "drafting"

        # The planner cannot put the file back itself, and need not.
        _decided(run, {MANIFEST: run.read(MANIFEST).replace(edit, "validate:")})

        assert run.read(old) == before and "CHANGED = 1" in _work(run).problems
        steps = change_step(right="The others fit"), change_verdict("removed")
        assert _tests(run, *steps) == "awaiting_person"
        decide_weaker_tests(run.owner)
        _to(run, "running")
        assert _tests(run) == "running" and _work(run).test_claim == ""
        assert run.read(old) == before


def test_other_test_that_the_new_contract_does_not_allow_is_a_problem(run):
    """Nobody allowed it before, so nobody puts it back."""
    from maid_runner.orchestration.child_contract import changed_child, contract_changes
    from maid_runner.orchestration.contract_comparison import read_contract

    run.write("tests/conftest.py", "x = 1\n")
    contract = read_contract(run.path / MANIFEST)
    child = changed_child(run.context(), SLUG, {**contract, "goal": "Other"})

    assert child.contract["goal"] == "Other" and TEST in child.test_files
    created = run.record().created
    found = contract_changes(run.context(), child, MANIFEST, created)
    assert "tests/conftest.py was changed without" in "".join(found)
    names = ["tests/conftest.py"]
    kept = contract_changes(run.context(), child, MANIFEST, created, dropped=names)
    assert "conftest" not in "".join(kept)


def test_files_that_nobody_allowed_are_not_touched(run):
    from maid_runner.orchestration.dropped_files import dropped_files

    run.write("notes.txt", "mine\n")
    run.write(LATER, "x\n")

    assert dropped_files(run.context(), SLUG) == {}


def test_deleted_file_comes_back(run):
    from maid_runner.orchestration.dropped_files import (
        describe_dropped,
        dropped_files,
        put_back,
    )

    git(run.path, "add", CODE)
    git(run.path, "commit", "-q", "-m", "code")
    (run.path / CODE).unlink()
    run.write(MANIFEST, _moved(run)[MANIFEST])
    _approve(run)

    dropped = dropped_files(run.context(), SLUG)
    put_back(run.context(), SLUG, dropped)

    assert dropped == {CODE: ""} and run.read(CODE) == GOOD[CODE]
    assert "empty or deleted" in describe_dropped(dropped)
    assert describe_dropped({}) == ""
    long = describe_dropped({"a.py": "x" * 50}, shown=10)
    assert "x" * 10 in long and "x" * 11 not in long and "40 more" in long


def test_staged_changes_do_not_survive(run):
    from maid_runner.orchestration.dropped_files import dropped_files, put_back

    git(run.path, "add", CODE)
    git(run.path, "commit", "-q", "-m", "code")
    git(run.path, "rm", "-q", CODE)
    run.write(MANIFEST, _moved(run)[MANIFEST])
    _approve(run)

    put_back(run.context(), SLUG, dropped_files(run.context(), SLUG))

    assert run.read(CODE) == GOOD[CODE]
    assert dropped_files(run.context(), SLUG) == {}
    run.write("new.py", "x = 1\n")
    git(run.path, "add", "new.py")
    put_back(run.context(), SLUG, ["new.py"])
    assert run.read("new.py") is None
    assert git(run.path, "status", "--porcelain", "new.py") == ""


def test_bytes_that_are_no_text_stay_out_of_the_prompts(run):
    from maid_runner.orchestration.dropped_files import describe_dropped, dropped_files

    (run.path / CODE).write_bytes(b"\x00\xff = 1\n")
    run.write(MANIFEST, _moved(run)[MANIFEST])
    _approve(run)

    dropped = dropped_files(run.context(), SLUG)

    assert dropped[CODE].encode(errors="surrogateescape") == b"\x00\xff = 1\n"
    told = describe_dropped(dropped)
    assert " = 1" in told and "\0" not in told and told.encode()


def test_test_that_moved_leaves_no_old_copy(run):
    _decided(run, {MANIFEST: run.read(MANIFEST).replace(TEST, "tests/test_limits.py")})

    assert run.read(TEST) is None and run.read(CODE) == GOOD[CODE]
    assert TEST in _work(run).test_claim and "higher() == 2" in _work(run).test_claim


@pytest.mark.parametrize("way", ["file", "folder", "linked folder", "file as folder"])
def test_only_a_regular_place_is_read_or_written(run, tmp_path, way):
    from maid_runner.orchestration.dropped_files import put_back, require_regular
    from maid_runner.orchestration.run_session import RunBlockedError

    place = run.path / "new"
    if way == "linked folder":
        place.symlink_to(tmp_path)
    elif way == "file as folder":
        place.write_text("")
    else:
        (place / "file.py" if way == "folder" else place).mkdir(parents=True)
    if way == "file":
        assert require_regular(run.path, ["new/file.py", "new/other/file.py"]) is None
        # A file that is gone already is as it should be.
        put_back(run.context(), SLUG, ["new/file.py"])
        return

    with pytest.raises(RunBlockedError, match="new/file.py") as caught:
        require_regular(run.path, ["new/file.py"])

    assert caught.value.reason.value == "recovery_ambiguous"


def test_link_in_the_place_of_a_file_is_not_followed(run, tmp_path):
    from maid_runner.orchestration.dropped_files import dropped_files, require_regular
    from maid_runner.orchestration.run_session import RunBlockedError

    outside = tmp_path / "outside.py"
    outside.write_text("mine\n")
    (run.path / CODE).unlink()
    (run.path / CODE).symlink_to(outside)
    run.write(MANIFEST, _moved(run)[MANIFEST])
    _approve(run)

    with pytest.raises(RunBlockedError) as caught:
        dropped_files(run.context(), SLUG)

    assert caught.value.reason.value == "recovery_ambiguous"
    assert CODE in caught.value.detail and outside.read_text() == "mine\n"
    require_regular(run.path, [TEST, "new/file.py"])


def test_text_of_dropped_files_survives_a_kill(run, monkeypatch):
    from maid_runner.orchestration import contract_change

    def killed(*_):
        raise KeyboardInterrupt

    step = planner_step(run, _moved(run))
    _change(run, step, review_step())
    _approve(run)
    with monkeypatch.context() as patch:
        # The files are back, but the writers were not told.
        patch.setattr(contract_change, "return_findings", killed)
        with pytest.raises(KeyboardInterrupt):
            _settle(run)
    assert run.read(CODE) is None

    assert _settle(run) is True

    assert "return 2" in _work(run).problems


def test_text_survives_a_kill_between_two_files(run, monkeypatch):
    from maid_runner.orchestration import contract_change

    real = contract_change.put_back

    def killed(context, slug, paths):
        real(context, slug, sorted(paths)[:1])
        raise KeyboardInterrupt

    text = _moved(run)[MANIFEST].replace(TEST, "tests/test_limits.py")
    _change(run, planner_step(run, {MANIFEST: text}), review_step())
    _approve(run)
    with monkeypatch.context() as patch:
        patch.setattr(contract_change, "put_back", killed)
        with pytest.raises(KeyboardInterrupt):
            _settle(run)
    assert (run.read(CODE), run.read(TEST)) == (None, RED)

    assert _settle(run) is True

    assert (run.read(CODE), run.read(TEST)) == (None, None)
    problems = _work(run).problems
    assert "return 2" in problems and "higher() == 2" in problems


def test_child_that_a_later_approval_added_has_no_earlier_ones(run):
    from maid_runner.orchestration.approval import (
        ApprovalReason,
        ApprovedContract,
        current_approval,
        paths_to_acknowledge,
        record_approval,
        withdraw_approval,
    )
    from maid_runner.orchestration.child_contract import earlier_children
    from maid_runner.orchestration.contract_comparison import read_contract
    from maid_runner.orchestration.run_session import RunBlockedError

    old = current_approval(run.owner.store, "r1")
    draft = DRAFT.format("third")
    run.write(draft, child_draft("third"))
    third = ApprovedContract(
        "third", draft, PROMOTED.format("third"), read_contract(run.path / draft)
    )
    child = replace(old.plan.children[-1], slug="third", depends_on=())
    contracts = (*old.contracts, third)
    new = replace(
        old,
        reason=ApprovalReason.CONTRACT_CHANGE,
        plan=replace(old.plan, children=(*old.plan.children, child)),
        contracts=contracts,
        acknowledged_paths=paths_to_acknowledge(contracts),
    )
    record_approval(run.owner, new)

    (only,) = earlier_children(run.context(), "third")

    assert only.contract == third.contract
    assert len(earlier_children(run.context(), SLUG)) == 2
    withdraw_approval(run.owner)
    with pytest.raises(RunBlockedError) as caught:
        earlier_children(run.context(), SLUG)
    assert caught.value.reason.value == "approval_invalid"


def test_every_approval_of_a_child_is_known(run):
    from maid_runner.orchestration.child_contract import earlier_children, load_child

    _decided(run, _moved(run))

    first, second = earlier_children(run.context(), SLUG)

    assert second == load_child(run.context(), SLUG)
    paths = [child.contract["files"]["create"][0]["path"] for child in (first, second)]
    assert paths == [CODE, MOVED]


# --- Drafts that changed with the contract -------------------------------------


def test_approved_drafts_are_in_nobodys_way(run):
    from maid_runner.orchestration.code_review import review_code

    _decided(run, {**_numbered(run, MANIFEST), **_numbered(run, LATER)})
    steps = change_step(right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running"
    better = {CODE: "def higher(number: int) -> int:\n    return 2\n"}

    assert _implement(run, code_step(better)) == "running" and _work(run).passed

    run.cli.plan(code_verdict())
    assert review_code(run.context(), SLUG) is True
    assert (
        f"- {LATER} (changed with the contract; it needs no other approval)"
        in run.prompts[-1]
    )
    run.write(LATER, run.read(LATER).replace("number", "count"))
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError, match=LATER):
        _implement(run)


def test_draft_with_a_permitted_change_is_in_nobodys_way(run):
    more = run.read(LATER).replace("validate:\n", "  read:\n  - app.py\nvalidate:\n")
    assert _change(run, planner_step(run, {LATER: more}), review_step()) == "running"

    assert _implement(run, code_step(GOOD)) == "running" and _work(run).passed

    from maid_runner.orchestration.child_contract import approved_drafts

    assert approved_drafts(run.context()) == {LATER}
    (run.path / LATER).unlink()
    assert approved_drafts(run.context()) == frozenset()


def test_approved_draft_does_not_stop_the_test_author(tmp_path, monkeypatch):
    for run in _open(tmp_path, monkeypatch):
        _decided(run, {**_numbered(run, OWN), **_numbered(run, LATER)})
        draft = child_draft(tests=["test_higher"]).replace("args: []\n", NUMBER)
        files = {TEST: RED, OWN: draft}

        assert run.harden(author_step(files=files), verdict_step()) == "running"

        assert run.record().created is not None


# --- Tests after a change of the contract --------------------------------------


def test_tests_that_stay_are_reviewed_and_locked_again(run):
    before = run.record()
    _decided(run, _numbered(run, MANIFEST))

    steps = change_step(right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running"

    assert run.roles[-2:] == ["test_author", "test_reviewer"]
    record, after = _tests_record(run), run.record()
    assert record.relock is True and record.started != ""
    assert [item.path for item in record.settled] == [MANIFEST]
    assert after.basis != before.basis and _work(run).test_claim == ""
    assert "the contract was changed" in run.prompts[-2]
    assert "or the contract that they belong to" in run.prompts[-1]
    # A claim that has nothing to do with it is judged as before.
    from maid_runner.orchestration.implementation import return_findings

    return_findings(run.owner, SLUG, "", "A test is missing", "")
    assert _tests(run, change_step(right="It is not promised")) == "running"
    assert _tests_record(run).relock is False and run.roles[-1] == "test_author"


def test_changed_criterion_is_looked_at_although_the_manifest_is_the_same(run):
    from maid_runner.orchestration.hardening import save_hardening

    # The person had accepted that no test proves it.
    save_hardening(run.owner, replace(run.record(), accepted=("C0",)))
    criteria = [
        {"id": "C0", "text": "C0 holds for zero", "child": SLUG},
        {"id": "C1", "text": "C1 holds", "child": "show-limit"},
    ]

    _decided(run, {}, criteria=criteria)

    assert "C0 holds for zero" in _work(run).test_claim
    # That was another criterion.
    step = change_step(right="None can", links=[], unproven=["C0"])
    assert _tests(run, step, change_verdict()) == "awaiting_person"
    assert "C0 has no test any more" in _tests_record(run).changes[-1].reason


def test_decisions_about_criteria_count_only_for_the_same_contract(run):
    from maid_runner.orchestration.child_contract import load_child
    from maid_runner.orchestration.hardening import for_contract

    child = load_child(run.context(), SLUG)
    record = replace(run.record(), accepted=("C0",), refused=("C9",))
    assert for_contract(child, record) == record
    other = replace(child, criteria={"C0": "C0 holds for zero"})

    changed = for_contract(other, record)

    assert (changed.accepted, changed.refused) == ((), ())
    assert "C0 holds for zero" in changed.problems and changed.basis != record.basis


def test_wrong_words_about_unchanged_tests_go_back_to_the_author(run):
    _decided(run, _numbered(run, MANIFEST))
    silent = change_step()
    changed = change_step({TEST: f"{RED}# more\n"}, right="They fit")
    good = change_step({TEST: f"{RED}# even more\n"}), change_verdict("equivalent")

    assert _tests(run, silent, changed, *good) == "running"

    assert "Nothing was changed" in run.prompts[-3]
    assert "but you changed them" in run.prompts[-2]


def test_files_of_a_killed_author_are_no_empty_answer(run, monkeypatch):
    from maid_runner.orchestration import locked_tests

    def killed(*_):
        run.write(TEST, f"{RED}# more\n")
        raise KeyboardInterrupt

    _decided(run, _numbered(run, MANIFEST))
    with monkeypatch.context() as patch:
        patch.setattr(locked_tests, "run_session", killed)
        with pytest.raises(KeyboardInterrupt):
            _tests(run, change_step())

    steps = change_step(), change_verdict("equivalent")
    assert _tests(run, *steps) == "running" and run.read(TEST) == f"{RED}# more\n"


def test_added_temptation_needs_new_evidence_but_no_person(run):
    """The lock holds the whole manifest, and the approval permits such a change."""
    from maid_runner.orchestration.child_lock import lock_problem

    # The stand-in for maid remembers the files that it sees first.
    assert not lock_problem(run.context(), SLUG)
    text = run.read(MANIFEST)
    more = f"{text}temptations:\n- risk: Return a constant.\n  instead: Add them.\n"
    assert _change(run, planner_step(run, {MANIFEST: more}), review_step()) == (
        "running"
    )

    assert "Read the manifest again" in _work(run).test_claim
    steps = change_step({TEST: WEAKER}), change_verdict("weakened")
    assert _tests(run, *steps) == "awaiting_person" and _tests_record(run).relock
    _refuse(run)
    steps = change_step({TEST: RED}, right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running" and run.read(MANIFEST) == more
    events = run.owner.store.events("r1")
    reason = [e.data["reason"] for e in events if e.step == "lock_revision"][-1]
    assert reason.startswith("contract and tests changed or judged after the lock")


def test_refused_tests_go_back_although_only_a_criterion_changed(run):
    criteria = [
        {"id": "C0", "text": "C0 holds for zero", "child": SLUG},
        {"id": "C1", "text": "C1 holds", "child": "show-limit"},
    ]
    _decided(run, {}, criteria=criteria)
    steps = change_step({TEST: WEAKER}), change_verdict("weakened")
    assert _tests(run, *steps) == "awaiting_person"
    assert _tests_record(run).rounds == 1
    _refuse(run)

    steps = change_step({TEST: RED}, right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running" and _tests_record(run).rounds == 1


def test_lost_session_does_not_hide_that_the_contract_changed(run):
    from maid_runner.orchestration.run_session import RunBlockedError

    before = run.record().basis
    _decided(run, _numbered(run, MANIFEST))

    with pytest.raises(RunBlockedError):
        _tests(run, change_step(exit_code=1))

    assert run.record().session is None and run.record().basis == before
    steps = change_step(right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running" and run.record().basis != before


def test_refused_weaker_tests_go_back_to_their_author(run):
    from maid_runner.orchestration.run_view import describe_run

    _decided(run, _numbered(run, MANIFEST))
    manifest = run.read(MANIFEST)
    steps = change_step({TEST: WEAKER}), change_verdict("weakened")
    assert _tests(run, *steps) == "awaiting_person"
    detail = describe_run(run.owner.store, "r1")["detail"]
    assert "back to their author" in detail and "brings all" not in detail
    _refuse(run)

    steps = change_step({TEST: RED}, right="They fit"), change_verdict("equivalent")
    assert _tests(run, *steps) == "running"

    # The old manifest would contradict the approval.
    assert run.read(MANIFEST) == manifest and run.read(TEST) == RED
    assert "Two is the only answer." in run.prompts[-2]
    record = _tests_record(run)
    assert record.refused == "" and record.feedback == ("Two is the only answer.",)
    assert _work(run).feedback == ()


def test_answer_that_the_contract_stays_makes_no_new_lock_necessary(run):
    """The author had changed the manifest too, but only to declare a test."""
    from maid_runner.orchestration.child_lock import lock_problem
    from maid_runner.orchestration.contract_change import lock_is_outdated
    from maid_runner.orchestration.implementation import return_findings
    from maid_runner.orchestration.run_view import describe_run

    assert not lock_problem(run.context(), SLUG)
    before = f"{run.read(MANIFEST)}temptations:\n- risk: A.\n  instead: B.\n"
    step = planner_step(run, {MANIFEST: before})
    assert _change(run, step, review_step()) == "running"
    assert lock_is_outdated(run.context(), SLUG) is True
    assert _record(run).outdated != ""
    assert _tests(run, change_step(right="They fit"), change_verdict()) == "running"
    assert lock_is_outdated(run.context(), SLUG) is False
    name = "      name: test_higher\n"
    declared = before.replace(
        name, f"{name}    - kind: test_function\n      name: test_zero\n"
    )
    assert declared != before
    files = {TEST: WEAKER, MANIFEST: declared}
    return_findings(run.owner, SLUG, "", "The test asks too much", "")
    assert _tests(run, change_step(files, gap="What about zero?")) == "drafting"
    stays = planner_step(run, {}, needed=False, reason="Zero is no limit")
    assert _change(run, stays) == "running"

    # The author reads the answer, and what it did before counts as its work.
    assert _tests(run, change_step(), change_verdict("weakened", "added")) == (
        "awaiting_person"
    )

    assert "Zero is no limit" in run.prompts[-2]
    assert _tests_record(run).relock is False
    detail = describe_run(run.owner.store, "r1")["detail"]
    assert "brings all" in detail and "was changed" not in detail
    _refuse(run)
    assert _tests(run) == "running"
    assert run.read(TEST) == RED and run.read(MANIFEST) == before


# --- Follow-ups of the review of the code --------------------------------------


def test_new_lock_that_was_never_made_is_not_reported(run, monkeypatch):
    from maid_runner.orchestration.implementation import return_findings
    from maid_runner.orchestration.locked_tests import decide_weaker_tests

    return_findings(run.owner, SLUG, "", "The test asks too much", "")
    _to(run, "running")
    step = change_step({TEST: WEAKER})
    assert _tests(run, step, change_verdict("weakened")) == "awaiting_person"
    decide_weaker_tests(run.owner)
    _to(run, "running")

    def killed(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("maid_runner.orchestration.locked_tests.revise_lock", killed)
        with pytest.raises(KeyboardInterrupt):
            _tests(run)
    # Somebody puts the locked test back.
    run.write(TEST, RED)

    assert _tests(run, change_step(right="It was right")) == "running"

    record = _tests_record(run)
    assert record.settled == () and "It was right" in _work(run).problems


def test_older_review_does_not_count_after_a_killed_one(run, monkeypatch):
    from maid_runner.orchestration import code_review
    from maid_runner.orchestration.contract_change import change_contract

    run.cli.plan(planner_step(run))
    change_contract(run.context(), SLUG)
    assert _implement(run, code_step(GOOD)) == "running"
    run.cli.plan(code_verdict())
    assert code_review.review_code(run.context(), SLUG) is True
    other = {CODE: f"{GOOD[CODE]}# more\n"}
    from maid_runner.orchestration.implementation import tell_implementer

    tell_implementer(run.owner, SLUG, "Say more")
    _implement(run, code_step(other))
    real = code_review.return_findings

    def killed(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(code_review, "return_findings", killed)
        run.cli.plan(code_verdict("Too much"))
        with pytest.raises(KeyboardInterrupt):
            code_review.review_code(run.context(), SLUG)

    record = code_review.load_code_review(run.owner.store, "r1", SLUG)
    assert record.reviewed == ""


def test_check_after_the_gates_is_no_proof_for_the_reviewer(run):
    from maid_runner.orchestration.code_review import review_code
    from maid_runner.orchestration.contract_change import change_contract
    from maid_runner.orchestration.run_session import run_command

    run.cli.plan(planner_step(run))
    change_contract(run.context(), SLUG)
    _implement(run, code_step(GOOD))
    run_command(run.context(), "check a stray one", ("true",))
    run.cli.plan(code_verdict())

    review_code(run.context(), SLUG)

    assert "a stray one" not in run.prompts[-1]
