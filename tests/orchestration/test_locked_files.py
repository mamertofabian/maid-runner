"""Behavioral contract for what a run remembers of a lock, and test checks (136-12a)."""

from __future__ import annotations

import json
import sys

import pytest

from tests.orchestration.run_child import (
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

CODE = "add_limit.py"
EXISTING = "tests/test_app.py"
COMMAND = f"python -m pytest {TEST} -q"
MANIFEST, LOCKED = PROMOTED.format(SLUG), LOCK.format(SLUG)
OTHER = "tests/test_new.py"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for harness in open_run(tmp_path, monkeypatch):
        yield ChildRun(harness, tmp_path)


@pytest.fixture
def locked(run):
    """Its first child is locked. It may change an existing test and two new ones."""
    extra = (
        f"  edit:\n  - path: {EXISTING}\n    artifacts:\n"
        "    - kind: test_function\n      name: test_limit\n"
    )
    commands = [COMMAND, f"python -m pytest {OTHER} -q"]
    draft = child_draft(tests=["test_higher"], extra=extra, commands=commands)
    run.start(drafts={SLUG: child_draft(extra=extra, commands=commands)})
    run.harden(
        author_step(files={TEST: RED, DRAFT.format(SLUG): draft}), verdict_step()
    )
    assert run.record().created
    return run


def _kept(run, slug=SLUG):
    from maid_runner.orchestration.lock_revision import locked_child

    return locked_child(run.context(), slug)


def _revise(run):
    from maid_runner.orchestration.lock_revision import revise_lock

    return revise_lock(run.context(), SLUG, "A better test")


def _blocked(work, *arguments, **options):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as caught:
        work(*arguments, **options)
    return caught.value.reason.value, caught.value.detail


# --- What a lock was made for --------------------------------------------------


def test_run_remembers_the_files_of_a_lock(locked):
    from maid_runner.orchestration.lock_revision import LockedChild

    kept = _kept(locked)

    assert isinstance(kept, LockedChild)
    assert (kept.lock, kept.manifest) == (locked.read(LOCKED), locked.read(MANIFEST))
    assert kept.contract["goal"] == "Add add-limit"
    # The new test that nobody wrote is not there.
    assert kept.tests == {TEST: RED, EXISTING: locked.read(EXISTING)}


@pytest.mark.parametrize("content", [b"{", b"[]", b'{"lock": "x"}'])
def test_lock_that_the_run_does_not_know_stops_the_work(locked, content):
    from maid_runner.orchestration.run_store import RunStoreError

    reason, detail = _blocked(_kept, locked, "show-limit")
    assert (reason, "show-limit" in detail) == ("recovery_ambiguous", True)

    locked.owner.save_file(f"locks/{SLUG}.json", content)
    with pytest.raises(RunStoreError, match="corrupt"):
        _kept(locked)


def test_locked_files_come_back_and_new_tests_go(locked):
    from maid_runner.orchestration.lock_revision import restore_locked

    before = {name: locked.read(name) for name in (MANIFEST, TEST, EXISTING, LOCKED)}
    locked.write(CODE, "def higher(): ...\n")
    locked.write(OTHER, "def test_new():\n    assert 0\n")
    locked.write(TEST, "")
    (locked.path / EXISTING).unlink()
    locked.write(MANIFEST, "a: [")
    locked.write("notes.txt", "mine\n")
    locked.write("tests/test_stray.py", "")
    locked.write(DRAFT.format(SLUG), "draft")

    restore_locked(locked.context(), SLUG)
    restore_locked(locked.context(), SLUG)

    assert {name: locked.read(name) for name in before} == before
    assert locked.read(OTHER) is None
    # The code, and what the test author may not write, is not its concern.
    assert locked.read(CODE) == "def higher(): ...\n"
    assert locked.read("notes.txt") == "mine\n"
    assert locked.read("tests/test_stray.py") == ""
    assert locked.read(DRAFT.format(SLUG)) == "draft"


def test_draft_of_a_committed_child_is_not_deleted(locked):
    """Then no commit holds the draft, like a new test."""
    from maid_runner.orchestration.lock_revision import restore_locked

    git(locked.path, "add", "-A")
    git(locked.path, "commit", "-q", "-m", "child")
    locked.write(DRAFT.format(SLUG), "draft")
    locked.write(OTHER, "")

    restore_locked(locked.context(), SLUG)

    assert locked.read(DRAFT.format(SLUG)) == "draft"
    assert locked.read(OTHER) is None


def test_committed_test_that_the_lock_does_not_know_stays(locked):
    from maid_runner.orchestration.lock_revision import restore_locked

    kept = json.loads(locked.owner.store.read_file("r1", f"locks/{SLUG}.json"))
    del kept["tests"][EXISTING]
    locked.owner.save_file(f"locks/{SLUG}.json", json.dumps(kept).encode())

    restore_locked(locked.context(), SLUG)

    assert locked.read(EXISTING)


@pytest.mark.parametrize("name", [TEST, OTHER, "tests", MANIFEST])
def test_nothing_is_restored_through_a_link(locked, tmp_path, name):
    from maid_runner.orchestration.lock_revision import restore_locked

    place, outside = locked.path / name, tmp_path / "outside"
    if place.exists():
        place.rename(outside)
    else:
        outside.write_text("mine")
    place.symlink_to(outside)
    changed = outside / "test_add_limit.py" if name == "tests" else outside
    changed.write_text("mine")
    locked.write(CODE, "")

    reason, detail = _blocked(restore_locked, locked.context(), SLUG)

    assert (reason, "link" in detail) == ("recovery_ambiguous", True)
    assert changed.read_text() == "mine" and place.is_symlink()


@pytest.mark.parametrize("folder", [True, False])
def test_nothing_is_restored_if_something_else_is_in_the_way(locked, folder):
    from maid_runner.orchestration.lock_revision import restore_locked

    if folder:
        (locked.path / TEST).unlink()
        (locked.path / TEST).mkdir()
    else:
        (locked.path / "tests").rename(locked.path / "moved")
        locked.write("tests", "a file\n")
    locked.write(MANIFEST, "changed")

    reason, detail = _blocked(restore_locked, locked.context(), SLUG)

    assert reason == "recovery_ambiguous" and "in the way" in detail
    assert locked.read(MANIFEST) == "changed"


def test_nothing_is_restored_under_another_lock(locked):
    from maid_runner.orchestration.lock_revision import restore_locked

    locked.write(LOCKED, locked.read(LOCKED) + "\n")
    locked.write(TEST, "changed")

    reason, detail = _blocked(restore_locked, locked.context(), SLUG)

    assert (reason, LOCKED in detail) == ("recovery_ambiguous", True)
    assert locked.read(TEST) == "changed"


def test_comments_that_maid_ignores_are_remembered(locked):
    locked.answers["plan status"] = {
        "exit": 0,
        "print": json.dumps({"locked": True, "test_files": {}}),
    }
    locked.write(TEST, RED + "# why\n")

    assert _revise(locked) is None

    assert _kept(locked).tests[TEST] == RED + "# why\n"


def test_file_that_is_no_unicode_comes_back_unchanged(locked):
    from maid_runner.orchestration.lock_revision import remember_lock, restore_locked

    content = b"# \xff\r\ndef test_higher():\r\n    assert 0\r\n"
    (locked.path / TEST).write_bytes(content)
    remember_lock(locked.context(), SLUG)
    locked.write(TEST, "")

    restore_locked(locked.context(), SLUG)

    assert (locked.path / TEST).read_bytes() == content


# --- Revisions -----------------------------------------------------------------


def test_draft_that_is_back_stops_a_revision(locked):
    locked.write(DRAFT.format(SLUG), child_draft())
    locked.write(TEST, RED + "\n")

    reason, detail = _blocked(_revise, locked)

    assert (reason, DRAFT.format(SLUG) in detail) == ("recovery_ambiguous", True)


@pytest.fixture
def stashing(locked):
    """The code is written, and the next revision has to put it aside."""
    status = {"locked": True, "test_files": {TEST: {"match": False}}}
    locked.answers["plan status"] = {"exit": 1, "print": json.dumps(status)}
    locked.write(CODE, "def higher():\n    return 2\n")
    locked.write(TEST, RED + "\n")
    return locked


def _stash(message, then):
    return {"sh": f"git stash push -u -q -m '{message}' -- {CODE} && {then}", "exit": 1}


def _stash_of_another_branch(run):
    """MAID puts the code of another worktree aside while this run revises a lock."""
    tree = "git commit-tree HEAD^{tree} -m other -p HEAD"
    commit = f"$({tree} -p $({tree}))"
    message = "On other: maid plan revise --stash-implementation 1"
    run.answers["plan revise"] = {
        "sh": f"git stash store -m '{message}' {commit}",
        "exit": 1,
    }


def test_entry_that_is_left_in_the_stash_is_named(stashing):
    message = "maid plan revise --stash-implementation 1"
    stashing.answers["plan revise"] = _stash(message, "git stash apply -q")

    reason, detail = _blocked(_revise, stashing)

    entry = git(stashing.path, "stash", "list", "--format=%H").strip()
    assert reason == "recovery_ambiguous"
    assert entry in detail and "still in the stash" in detail
    assert stashing.read(CODE) == "def higher():\n    return 2\n"


def test_entry_of_another_worktree_is_not_our_problem(stashing):
    stashing.answers["plan revise"] = _stash("something else", "git stash apply -q")

    reason, detail = _blocked(_revise, stashing)

    assert reason == "evidence_unavailable" and "something else" not in detail

    _stash_of_another_branch(stashing)
    reason, detail = _blocked(_revise, stashing)

    assert "On other: maid plan" in git(stashing.path, "stash", "list")
    assert reason == "evidence_unavailable" and "On other" not in detail


def test_files_that_are_not_back_are_named(stashing):
    message = "maid plan revise --stash-implementation 1"
    stashing.answers["plan revise"] = _stash(message, "true")

    reason, detail = _blocked(_revise, stashing)

    assert reason == "recovery_ambiguous"
    assert f"not as they were: {CODE}." in detail and message in detail
    assert TEST not in detail


def test_files_that_changed_without_an_entry_are_named(stashing):
    stashing.answers["plan revise"] = {"sh": f"echo x >> {CODE}", "exit": 1}

    reason, detail = _blocked(_revise, stashing)

    assert reason == "recovery_ambiguous"
    assert f"not as they were: {CODE}." in detail and "New entries: none" in detail


# --- The first tests of a child ------------------------------------------------


def test_reviewer_reads_what_the_person_said_about_the_tests(run):
    from maid_runner.orchestration.hardening import tell_test_author

    run.start()
    tell_test_author(run.owner, SLUG, "Zero is not allowed.")

    run.harden(author_step(), verdict_step())

    assert "Zero is not allowed." in run.prompts[1]
    assert "outweighs your own preferences" in run.prompts[1]


def test_no_feedback_is_taken_while_a_decision_waits(run):
    from maid_runner.orchestration.hardening import decide_unproven, tell_test_author

    run.start(criteria=[("C0", SLUG), ("C1", SLUG)])
    assert run.harden(author_step("C1"), verdict_step()).startswith("awaiting")

    with pytest.raises(ValueError, match="decision"):
        tell_test_author(run.owner, SLUG, "Zero too.")

    decide_unproven(run.owner, "Zero too.")
    assert run.record().feedback == ("Zero too.",)


def test_review_sees_only_what_the_checks_judged(run):
    """A check that formats the tests is followed by all checks again."""
    run.start()
    check = ("sh", "-c", f"grep -q better {TEST} || echo '# better' >> {TEST}")

    assert run.harden(author_step(), verdict_step(), checks=(check,)) == "running"

    assert run.record().created and run.roles == ["test_author", "test_reviewer"]
    assert run.commands.count("validate " + DRAFT.format(SLUG)) == 2


def test_check_that_always_changes_the_tests_is_stopped(run):
    run.start()
    check = ("sh", "-c", f"echo '# more' >> {TEST}")

    reason, detail = _blocked(
        run.harden, author_step(), checks=(check,), limits={"attempts_per_gate": 2}
    )

    assert (reason, "judged other files" in detail) == ("attempts_exhausted", True)
    assert run.roles == ["test_author"]


# --- Checks of an answer -------------------------------------------------------


def test_answer_of_a_test_author_is_checked_against_a_manifest(locked):
    from maid_runner.orchestration.child_contract import load_child
    from maid_runner.orchestration.hardening import (
        CriterionLink,
        UnprovenCriterion,
        answer_problems,
    )

    context = locked.context()
    child = load_child(context, SLUG)
    link = CriterionLink("C0", TEST, "test_higher", COMMAND)

    def problems(*links, manifest=MANIFEST, changed=(TEST,), unproven=()):
        return answer_problems(
            context, child, manifest, changed, iter(links), iter(unproven)
        )

    assert problems(link) == []
    assert problems(link, changed=[CODE])[0].startswith(f"{CODE} is not declared")
    assert problems()[0].startswith("C0 has neither")
    missing = UnprovenCriterion("C0", "no way")
    assert problems(unproven=[missing]) == []
    assert "also called unproven" in problems(link, unproven=[missing])[0]
    assert problems(link, manifest="manifests/none.yaml")


def test_failing_project_checks_are_collected(locked):
    from maid_runner.orchestration.hardening import failing_checks

    good, bad = ("true",), ("sh", "-c", "echo line 3 is too long; exit 1")

    assert failing_checks(locked.context(checks=(good,))) == ""
    text = failing_checks(locked.context(checks=(good, bad, good)))
    assert "line 3 is too long" in text and text.count("$ ") == 1
