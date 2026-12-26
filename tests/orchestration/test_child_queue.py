"""Behavioral contract for the children of an approved plan, one by one (136-15)."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from tests.orchestration.run_child import (
    LOCK,
    MAID,
    PROMOTED,
    answer,
    change_step,
    change_verdict,
    child_draft,
    code_step,
    code_verdict,
    planner_step,
    verdict_step,
)
from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_harness import (
    DRAFT,
    git,
    plan_step,
    review_step,
)
from tests.orchestration.test_changed_tests import _status
from tests.orchestration.test_run_cmd import Shell

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

FIRST, SECOND = SLUGS = ("add-limit", "show-limit")
CHILD = ["test_author", "test_reviewer", "implementer", "implementation_reviewer"]
JUDGE = {"exit": 1, "print": "E: still wrong"}


def _module(slug):
    return slug.replace("-", "_")


def _test(slug):
    return f"tests/test_{_module(slug)}.py"


def _text(slug, expected=2):
    return (
        f"def test_higher():\n    from {_module(slug)} import higher\n\n"
        f"    assert higher() == {expected}\n"
    )


def _author(slug, *unproven, files=None, **step):
    """The test author of a child. Its criterion has the number of the child."""
    name = f"C{SLUGS.index(slug)}"
    command = f"python -m pytest {_test(slug)} -q"
    links = [] if name in unproven else [(name, _test(slug), "test_higher", command)]
    draft = child_draft(slug, tests=["test_higher"])
    written = {_test(slug): _text(slug), DRAFT.format(slug): draft}
    result = answer(*unproven, links=links)
    return scripted_step(result, write=written if files is None else files, **step)


def _coder(slug, value=2, **step):
    text = f"def higher() -> int:\n    return {value}\n"
    return code_step({f"{_module(slug)}.py": text}, **step)


def _child(slug):
    """Every session of a child in which nobody finds anything."""
    return [_author(slug), verdict_step(), _coder(slug), code_verdict()]


# What follows the last commit: the sessions, the state, and all roles until then.
FINAL: list[dict] = [
    scripted_step({"summary": "Looked at the whole run", "findings": []})
]
END = "ready"
ALL = [*CHILD * 2, "implementation_reviewer"]


def _last():
    """Every session from the second child to the end of the run."""
    return [*_child(SECOND), *FINAL]


class Queue(Shell):
    """A planned run. ``answers`` changes what the stand-in for maid answers."""

    def __init__(self, tmp_path, monkeypatch, capsys) -> None:
        super().__init__(tmp_path, monkeypatch, capsys)
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        self._table = tmp_path / "answers.json"
        self.answers()
        script = tmp_path / "maid"
        script.write_text(f"#!{sys.executable}\n{MAID.format(table=str(self._table))}")
        ignored = ".maid/*\n!.maid/plan-locks/\n__pycache__/\n"
        (self.project / ".gitignore").write_text(ignored)
        git(self.project, "commit", "-qam", "ignored files")

    def answers(self, **changed):
        table = {name.replace("_", " "): value for name, value in changed.items()}
        self._table.write_text(json.dumps(table))

    def planned(self, *, commits=True, approve=True, **limits):
        """Plan two children, and approve them."""
        from maid_runner.orchestration.run_model import RunLimits

        files = {DRAFT.format(slug): child_draft(slug) for slug in SLUGS}
        self.begin(limits=RunLimits(**limits))
        self.go(plan_step(*SLUGS, files=files), review_step())
        if approve:
            assert self.approve(commits) == "approved"
        self.before = len(self.cli.calls)
        return self

    def work(self, *steps, should_stop=None):
        """Let the driver work on the children, and return the state it leaves."""
        from maid_runner.orchestration.run_control import continue_run

        self.cli.plan(*steps)
        position = continue_run(
            self.store, self.id, self.adapters, should_stop, start=True
        )
        parts = (position.state, position.block, position.stop)
        return " ".join(part.value for part in parts if part is not None)

    def finish_first(self, *steps):
        """Finish the first child, whose locked tests change on the way."""
        table = SimpleNamespace(answers={})
        _status(table)
        self.answers(**table.answers)
        done = self.work(*steps, should_stop=lambda: self.next == SECOND)
        # The stand-in for the lock knows only the first child.
        self.answers()
        return done

    def commits_of(self, slug):
        from maid_runner.orchestration.child_commit import child_commits

        return child_commits(self.store, self.id, slug)

    def read(self, name):
        return (self.tree / name).read_text()

    @property
    def next(self):
        from maid_runner.orchestration.child_queue import next_child

        return next_child(self.store, self.id)

    @property
    def roles(self):
        """The sessions after the planning."""
        calls = self.cli.calls[self.before :]
        return [call["environment"]["MAID_RUN_SESSION"] for call in calls]

    @property
    def is_clean(self):
        return git(self.tree, "status", "--porcelain") == ""


@pytest.fixture
def queue(tmp_path, monkeypatch, capsys):
    return Queue(tmp_path, monkeypatch, capsys)


@pytest.fixture
def approved(queue):
    """Two approved children. The drafts are not committed yet."""
    return queue.planned()


# --- Without the person --------------------------------------------------------


def test_two_children_are_finished_without_the_person(approved):
    assert approved.next == FIRST

    # Neither the new manifests nor the locks of the run are sensitive changes.
    assert approved.work(*_child(FIRST), *_last()) == END

    assert approved.next is None and approved.is_clean
    assert approved.roles == ALL
    subjects = [line.partition(":")[2].strip() for line in approved.commits]
    assert subjects[:2] == [f"Add {SECOND}", f"Add {FIRST}"] and len(subjects) == 3
    for slug in SLUGS:
        (commit,) = approved.commits_of(slug)
        shown = git(approved.tree, "show", "--format=", "--name-only", commit)
        assert set(shown.split()) == {
            PROMOTED.format(slug),
            DRAFT.format(slug),
            LOCK.format(slug),
            _test(slug),
            f"{_module(slug)}.py",
        }
    # Another driver finds nothing to do.
    assert approved.work() == END and approved.roles == ALL
    assert approved.go() == END


def test_children_wait_until_the_start_is_wanted(approved):
    approved.cli.plan(*_child(FIRST))

    assert approved.go() == "approved" and len(approved.commits) == 1
    assert approved.go() == "approved" and approved.roles == []

    assert approved.work(*_child(FIRST), *_last()) == END
    assert approved.next is None


def test_running_children_wait_too_without_a_start(approved):
    state = approved.work(_author(FIRST), should_stop=lambda: len(approved.roles) == 1)
    before = approved.roles

    assert state == "running" and approved.go() == "running"
    assert approved.roles == before


def test_findings_return_to_whoever_can_solve_them(approved):
    steps = [
        *(_author(FIRST), verdict_step(), _coder(FIRST, 1)),
        # The code first, then a test, which its own author changes.
        *(code_verdict("Return 2"), _coder(FIRST), code_verdict(tests=["No name"])),
        *(change_step({_test(FIRST): _text(FIRST) + "\n\n# named\n"}),),
        *(change_verdict(), code_verdict()),
    ]

    assert approved.finish_first(*steps) == "running" and approved.next == SECOND

    assert approved.roles == [
        *CHILD,
        *("implementer", "implementation_reviewer", "test_author", "test_reviewer"),
        "implementation_reviewer",
    ]
    assert "# named" in approved.read(_test(FIRST))


def test_hook_that_refuses_a_commit_returns_the_child_to_work(approved):
    approved.go()
    approved.hook(
        "pre-commit",
        "grep -q 'return 3' add_limit.py 2>/dev/null || { echo 'I want 3'; exit 1; }",
    )
    steps = [*_child(FIRST), _coder(FIRST, 3), code_verdict()]

    assert approved.work(*steps, *_last()) == END

    assert approved.next is None and "return 3" in approved.read("add_limit.py")
    assert "I want 3" in approved.cli.calls[approved.before + 4]["prompt"]


# --- With the person -----------------------------------------------------------


def test_every_commit_waits_for_the_person_without_permission(queue):
    queue.planned(commits=False)
    assert queue.work() == "awaiting_person drafts_commit"
    queue.act("accept_run")

    for slug in SLUGS:
        assert queue.work(*_child(slug)) == "awaiting_person child_commit"
        assert queue.next == slug and queue.commits_of(slug) == ()
        assert queue.act("accept_run") == "running"

    assert queue.work(*FINAL) == END
    assert queue.next is None and queue.roles == ALL


def test_refused_commit_goes_to_the_implementer(queue):
    queue.planned(commits=False)
    queue.work()
    queue.act("accept_run")
    queue.work(*_child(FIRST))
    assert queue.act("reject_run", "Return it as 1 + 1") == "running"

    state = queue.work(_coder(FIRST, "1 + 1"), code_verdict())

    assert state == "awaiting_person child_commit"
    assert "Return it as 1 + 1" in queue.cli.calls[-2]["prompt"]
    assert "1 + 1" in queue.read("add_limit.py")


def test_criterion_without_a_test_waits_and_then_goes_on(approved):
    state = approved.work(_author(FIRST, "C0"), verdict_step())
    assert state == "awaiting_person unproven_criterion"

    assert approved.act("accept_run") == "running"
    rest = [_coder(FIRST), code_verdict(), *_last()]
    assert approved.work(*rest) == END and approved.next is None


@pytest.mark.parametrize("reporter", ["test author", "implementer"])
def test_gap_is_settled_by_the_planner_and_the_person(approved, reporter):
    run = SimpleNamespace(
        owner=SimpleNamespace(store=approved.store, run_id=approved.id)
    )
    approved.go()
    own = DRAFT.format(FIRST)
    if reporter == "implementer":
        steps = [_author(FIRST), verdict_step(), code_step({}, gap="It needs a number")]
        assert approved.work(*steps) == "blocked agent_unavailable"
        own = PROMOTED.format(FIRST)
    else:
        gap = scripted_step(answer(gap="It needs a number"), write={})
        assert approved.work(gap) == "blocked agent_unavailable"
    approved.resume()
    number = "args:\n      - name: number\n        type: int\n"
    text = approved.read(own).replace("args: []\n", number)

    state = approved.work(planner_step(run, {own: text}), review_step())
    assert state == "awaiting_approval" and approved.next == FIRST
    assert approved.approve() == "approved"

    changed = _text(FIRST).replace("higher()", "higher(1)")
    code = {"add_limit.py": "def higher(number: int) -> int:\n    return 1 + number\n"}
    if reporter == "implementer":
        tests = [change_step({_test(FIRST): changed}), change_verdict()]
    else:
        draft = child_draft(FIRST, tests=["test_higher"]).replace("args: []\n", number)
        files = {_test(FIRST): changed, DRAFT.format(FIRST): draft}
        tests = [_author(FIRST, files=files), verdict_step()]
    rest = [*tests, code_step(code), code_verdict()]
    assert approved.finish_first(*rest) == "running" and approved.next == SECOND
    assert "number: int" in approved.read("add_limit.py")
    assert approved.work(*_last()) == END and approved.next is None


def test_withdrawn_change_goes_on_without_the_person(approved):
    run = SimpleNamespace(
        owner=SimpleNamespace(store=approved.store, run_id=approved.id)
    )
    approved.go()
    gap = scripted_step(answer(gap="It needs a number"), write={})
    stay = planner_step(run, reason="A number is not needed")

    assert approved.work(gap, stay, *_child(FIRST), *_last()) == END

    assert approved.next is None
    assert approved.roles == ["test_author", "planner", *ALL]


# --- Limits and faults ---------------------------------------------------------


@pytest.mark.parametrize(
    "limits, reason, detail",
    [
        ({"attempts_per_gate": 2}, "attempts_exhausted", "after 2 attempts"),
        ({"max_sessions": 4}, "budget_exhausted", "4 sessions"),
        ({"max_reported_cost": 1.0}, "budget_exhausted", "reported cost of 1.00"),
    ],
    ids=["attempts", "sessions", "cost"],
)
def test_limit_blocks_the_run_and_says_why(queue, limits, reason, detail):
    queue.planned(**limits)
    queue.answers(verify=JUDGE)
    steps = [_author(FIRST), verdict_step(), _coder(FIRST, 1), _coder(FIRST, 3)]

    assert queue.work(*steps) == f"blocked {reason}"

    assert detail in queue.detail and queue.next == FIRST
    code, output, _ = queue.run("status", queue.id)
    assert code == 0 and detail in output


def test_minutes_block_the_run_before_the_next_session(queue):
    queue.planned(max_minutes=1)
    with queue.store.own(queue.id) as owner:
        owner.record_intent("gate", {})
        owner.record_result("gate", {"duration_seconds": 61.0})

    assert queue.work(*_child(FIRST)) == "blocked budget_exhausted"

    assert "1 minutes" in queue.detail and queue.roles == []


def test_review_rounds_block_the_run(queue):
    queue.planned(review_rounds=1)
    steps = [_author(FIRST), verdict_step(), _coder(FIRST), code_verdict("Name it")]

    assert queue.work(*steps) == "blocked review_unresolved"

    assert "Name it" in queue.detail and queue.commits_of(FIRST) == ()


@pytest.mark.parametrize("way", ["stopped", "fault", "blocked"])
def test_status_offers_only_what_is_possible(queue, way):
    from maid_runner.orchestration.run_control import RunControlError
    from maid_runner.orchestration.run_view import describe_run

    queue.planned(review_rounds=1)
    if way == "stopped":
        state = queue.work(
            _author(FIRST), verdict_step(), should_stop=lambda: len(queue.roles) == 2
        )
        assert state == "running"
    elif way == "fault":
        steps = [_author(FIRST), scripted_step(outcome="unavailable")]
        assert queue.work(*steps) == "blocked agent_unavailable"
    else:
        steps = [_author(FIRST), verdict_step(), _coder(FIRST), code_verdict("Name it")]
        assert queue.work(*steps) == "blocked review_unresolved"

    offered = describe_run(queue.store, queue.id)["next"]

    assert any(f"maid run cancel {queue.id}" in line for line in offered)
    for line in offered:
        if line.startswith("maid run resume"):
            queue.resume(**({"feedback": "Go on"} if "--feedback" in line else {}))
    if not any(line.startswith("maid run resume") for line in offered):
        with pytest.raises(RunControlError, match="not available yet"):
            queue.resume()
    assert queue.commits_of(FIRST) == ()


def test_commit_that_git_refuses_blocks_the_run(approved, monkeypatch):
    from maid_runner.orchestration.run_view import describe_run

    approved.go()
    git(approved.project, "config", "--unset", "user.name")
    git(approved.project, "config", "user.useConfigOnly", "true")

    assert approved.work(*_child(FIRST)) == "blocked commit_failed"

    assert approved.next == FIRST and approved.roles == CHILD
    offered = describe_run(approved.store, approved.id)["next"]
    assert offered[0] == f"maid run resume {approved.id}"
    git(approved.project, "config", "user.name", "Test")
    approved.cli.plan(*_last())
    code, output, _ = approved.run("resume", approved.id)
    assert code == 0, output
    assert approved.next is None and approved.roles == ALL


def test_changed_record_of_the_approval_stops_the_work(approved):
    approved.go()
    with approved.store.own(approved.id) as owner:
        name = "approval.json"
        content = json.loads(approved.store.read_file(approved.id, name))
        owner.save_file(name, json.dumps([content, "more"]).encode())

    assert approved.work(*_child(FIRST)) == "blocked approval_invalid"

    assert approved.roles == [] and "cannot go on" in approved.detail


def test_approval_is_read_again_before_the_next_child(approved):
    approved.go()
    path = approved.project / f".git/maid-runs/{approved.id}/approval.json"
    content = json.loads(path.read_text())

    def change():
        if approved.next == SECOND:
            path.write_text(json.dumps([content, "more"]))
        return False

    state = approved.work(*_child(FIRST), *_last(), should_stop=change)

    assert state == "blocked approval_invalid"
    assert approved.roles == CHILD


def test_worktree_that_is_gone_blocks_as_a_fault(approved):
    approved.go()
    approved.tree.rename(approved.tree.with_name("away"))

    assert approved.work(*_child(FIRST)) == "blocked environment"

    assert approved.roles == []


# --- Stop and go on ------------------------------------------------------------


def test_stop_during_the_last_verify_repeats_only_that(approved):
    manifest = PROMOTED.format(FIRST)
    approved.go()

    def has_outcome():
        path = approved.tree / manifest
        return path.exists() and "\noutcome:" in path.read_text()

    assert approved.work(*_child(FIRST), should_stop=has_outcome) == "running"
    assert has_outcome() and approved.next == FIRST

    # The gates and the review still count, so nobody is asked again.
    assert approved.work(*_last()) == END
    assert approved.next is None and approved.roles == ALL


def test_stop_between_two_steps_starts_nothing(approved):
    from maid_runner.orchestration.child_queue import work_on_child
    from maid_runner.orchestration.run_control import _context
    from maid_runner.orchestration.run_model import RunPosition, RunState
    from maid_runner.orchestration.run_session import RunStoppedError

    approved.go()
    approved.cli.plan(*_child(FIRST))
    with approved.store.own(approved.id) as owner:
        context = _context(owner, approved.adapters, lambda: True)
        # Nothing to do in this state, also if a stop was asked for.
        assert work_on_child(context, FIRST).state is RunState.APPROVED
        owner.save_position(RunPosition(RunState.RUNNING))
        with pytest.raises(RunStoppedError):
            work_on_child(context, FIRST)

    assert approved.roles == []


def test_no_child_is_next_without_an_approval(queue):
    from maid_runner.orchestration.approval import ApprovalInvalidError

    queue.planned(approve=False)

    with pytest.raises(ApprovalInvalidError, match="no current approval"):
        queue.next
    assert queue.state == "awaiting_approval"


def test_cancel_during_the_work_ends_the_run(approved):
    def cancel():
        if len(approved.roles) == 2:
            approved.store.request_cancel(approved.id)
        return False

    assert approved.work(*_child(FIRST), should_stop=cancel) == "cancelled"

    assert approved.roles == CHILD[:2] and approved.tree.is_dir()


# --- The commands --------------------------------------------------------------


def test_approve_starts_the_work_in_the_same_terminal(queue):
    queue.planned(approve=False)
    queue.cli.plan(*_child(FIRST), *_last())

    code, output = queue.in_terminal(
        "approve", queue.id, "--allow-commits", typed="approve\n"
    )

    assert (code, queue.state, queue.next) == (0, END, None)
    for text in ("test_author ...", "implementer ...", "implementation_reviewer ..."):
        assert text in output
    for slug in SLUGS:
        assert f"- {slug}: committed as {queue.commits_of(slug)[0]}" in output
    assert "git merge " in output


def test_approve_without_a_start_leaves_the_work_to_resume(queue):
    queue.planned(approve=False)
    queue.cli.plan(*_child(FIRST), *_last())

    code, output = queue.in_terminal(
        "approve", queue.id, "--allow-commits", "--no-start", typed="approve\n"
    )

    assert (code, queue.state, len(queue.commits)) == (0, "approved", 1)
    assert queue.roles == [] and f"maid run resume {queue.id}" in output
    assert f"- {FIRST}: not begun" in output
    assert queue.run("resume", queue.id)[0] == 0
    assert queue.next is None and queue.roles == ALL


def test_status_shows_how_far_the_children_are(queue):
    from maid_runner.orchestration.run_view import describe_run

    queue.planned(approve=False)
    assert describe_run(queue.store, queue.id)["children"] == []
    assert "Children" not in queue.run("status", queue.id)[1]
    queue.approve()
    stop = {"max": 6}

    def reached():
        return len(queue.roles) >= stop["max"]

    assert queue.work(*_child(FIRST), *_last(), should_stop=reached) == "running"

    code, output, _ = queue.run("status", queue.id)
    (commit,) = queue.commits_of(FIRST)
    assert code == 0 and f"- {FIRST}: committed as {commit}" in output
    assert f"- {SECOND}: in work" in output
    children = json.loads(queue.run("status", queue.id, "--json")[1])["children"]
    assert children == [
        {"slug": FIRST, "commits": [commit], "begun": True, "reopened": False},
        {"slug": SECOND, "commits": [], "begun": True, "reopened": False},
    ]


def test_child_is_in_work_from_its_first_session_on(approved):
    run = SimpleNamespace(
        owner=SimpleNamespace(store=approved.store, run_id=approved.id)
    )
    approved.go()
    for slug in SLUGS:
        assert f"- {slug}: not begun" in approved.run("status", approved.id)[1]
    gap = code_step({}, gap="It needs a number")
    own = PROMOTED.format(FIRST)

    assert approved.work(_author(FIRST), verdict_step(), gap) == (
        "blocked agent_unavailable"
    )
    approved.resume()
    number = "args:\n      - name: number\n        type: int\n"
    text = approved.read(own).replace("args: []\n", number)
    state = approved.work(planner_step(run, {own: text}), review_step())
    assert state == "awaiting_approval"
    code, output = approved.in_terminal(
        "approve", approved.id, "--no-start", typed="approve\n"
    )

    assert (code, approved.state) == (0, "approved")
    assert f"- {FIRST}: in work" in output and f"- {SECOND}: not begun" in output


def test_stopped_work_ends_with_an_error_code(queue):
    queue.planned(approve=False)
    queue.cli.plan(scripted_step(hang=True))

    code, _ = queue.in_terminal(
        *("approve", queue.id, "--allow-commits"),
        typed="approve\n",
        until=lambda: queue.cli.is_hanging,
        send=15,
    )

    assert (code, queue.state) == (1, "running")
    assert queue.cli.end_detached_child() is False
