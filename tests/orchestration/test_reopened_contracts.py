"""Behavioral contract for the changed contract of a committed child (136-16b)."""

from __future__ import annotations

import json
import sys

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_child import (
    LOCK,
    PROMOTED,
    TEST,
    change_step,
    change_verdict,
    child_draft,
    code_step,
    code_verdict,
    planner_step,
)
from tests.orchestration.run_harness import (
    DRAFT,
    plan_answer,
    plan_step,
    review_step,
)
from tests.orchestration.test_child_queue import (
    CHILD,
    FIRST,
    SECOND,
    SLUGS,
    Queue,
    _coder,
)
from tests.orchestration.test_whole_run import (
    ALL,
    REVIEWER,
    _final,
    _finding,
    _prompt,
    _record,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

MANIFEST, OTHER = PROMOTED.format(FIRST), PROMOTED.format(SECOND)
GAP = "It needs a number"
WIDER = {"add_limit.py": "def higher(by: int = 1) -> int:\n    return 1 + by\n"}
STRICTER = (
    "def test_higher():\n    from add_limit import higher\n\n"
    "    assert higher(by=2) == 3\n"
)


def _lock_again(run):
    """The stand-in for maid locks a changed test again, once for each content."""
    red = (
        '{"locked": true, "red_evidence_valid": true, "test_files": {"T": {"match": %s}},'
        ' "red_evidence": {"commands": [{"command": "pytest x", "exit_code": 1,'
        ' "output_tail": "1 failed in 1s"}]}}'
    ).replace('"T"', f'"{TEST}"')
    lock = LOCK.format(FIRST)
    ok, no = red % "true", red % "false"
    run.answers(
        **{
            "plan status": {
                "sh": f"grep -q by=2 {TEST} && ! grep -q new {lock} && "
                f"{{ echo '{no}'; exit 1; }}; echo '{ok}'"
            },
            "plan revise": {"sh": f"""echo '{{"new": 1}}' > {lock}"""},
        }
    )


@pytest.fixture
def committed(tmp_path, monkeypatch, capsys):
    """Both children are committed, and the second one depends on the first one."""
    run = Queue(tmp_path, monkeypatch, capsys)
    run.planned()
    run.go()
    state = run.work(*ALL, should_stop=lambda: run.next is None)
    assert state == "running" and run.roles == CHILD * 2
    _lock_again(run)
    return run


def _wider(text):
    """The manifest of the first child with one more argument."""
    old = "      args: []\n"
    assert text.count(old) == 1
    return text.replace(
        old, "      args:\n      - name: by\n        type: int\n        default: '1'\n"
    )


def _planner(files=None, *, needed=True, **plan):
    result = {**plan_answer(*SLUGS), **plan}
    del result["questions"], result["epic"]
    result |= {"change_needed": needed, "reason": "The caller chooses the number"}
    return scripted_step(result, write=files or {})


def _reported(run, *steps):
    """The last reviewer says that the first contract is wrong, and the planner works."""
    return run.work(_final(_finding(FIRST, GAP, about="contract")), *steps)


def _plain(run):
    """The first manifest without its Outcome, as the planner finds it."""
    return run.read(MANIFEST).partition("outcome:")[0]


@pytest.fixture
def waiting(committed):
    """The person must decide on the wider contract of the first child."""
    files = {MANIFEST: _wider(_plain(committed))}
    assert _reported(committed, _planner(files), review_step()) == "awaiting_approval"
    return committed


CHANGED = [
    change_step({TEST: STRICTER}),
    change_verdict("tightened"),
    code_step(WIDER),
    code_verdict(),
]


def test_dependent_child_follows_the_changed_contract(waiting):
    assert waiting.next == FIRST and waiting.approve() == "approved"

    steps = [*CHANGED, _coder(SECOND, "1 + 1"), code_verdict(), _final()]
    assert waiting.work(*steps) == "ready"

    assert waiting.roles[8:] == [
        *[REVIEWER, "planner", "plan_reviewer", "test_author", "test_reviewer"],
        *["implementer", REVIEWER, "implementer", REVIEWER, REVIEWER],
    ]
    assert [len(waiting.commits_of(slug)) for slug in SLUGS] == [2, 2]
    assert GAP in _prompt(waiting, 9)
    told = _prompt(waiting, 15)
    assert f"The contract of {FIRST}" in told and MANIFEST in told and GAP not in told
    first, second = (
        waiting.commits.index(line) for line in (waiting.commits[1], waiting.commits[0])
    )
    assert f"Add {FIRST}" in waiting.commits[first]
    assert f"Add {SECOND}" in waiting.commits[second]
    assert "1 + by" in waiting.read("add_limit.py") and waiting.is_clean
    assert _record(waiting).rounds == 1


def test_dependent_child_may_leave_everything_as_it_is(waiting):
    waiting.approve()

    assert waiting.work(*CHANGED, code_step({}), code_verdict(), _final()) == "ready"

    assert [len(waiting.commits_of(slug)) for slug in SLUGS] == [2, 2]


def test_child_that_does_not_depend_on_it_stays_finished(tmp_path, monkeypatch, capsys):
    from maid_runner.orchestration.run_model import RunLimits

    children = [{**i, "depends_on": []} for i in plan_answer(*SLUGS)["children"]]
    run = Queue(tmp_path, monkeypatch, capsys)
    run.begin(limits=RunLimits())
    files = {DRAFT.format(slug): child_draft(slug) for slug in SLUGS}
    run.go(plan_step(*SLUGS, files=files, children=children), review_step())
    run.approve(True)
    run.before = len(run.cli.calls)
    run.go()
    run.work(*ALL, should_stop=lambda: run.next is None)
    _lock_again(run)
    wider = {MANIFEST: _wider(_plain(run))}
    _reported(run, _planner(wider, children=children), review_step())
    assert run.approve() == "approved"

    assert run.work(*CHANGED, _final()) == "ready"

    assert [len(run.commits_of(slug)) for slug in SLUGS] == [2, 1]


def test_person_sees_and_approves_only_the_reopened_contract(waiting):
    from maid_runner.orchestration.approval import current_approval

    before = current_approval(waiting.store, waiting.id)
    shown = waiting.run("show", waiting.id)[1]
    assert "name: by" in shown and GAP in shown and OTHER not in shown
    assert "outcome" not in shown

    waiting.approve()

    now = current_approval(waiting.store, waiting.id)
    assert now.reason.value == "contract_change"
    assert now.contracts[1] == before.contracts[1]
    assert now.contracts[0].after_promotion is True
    assert "outcome" not in now.contracts[0].contract


def test_planner_cannot_change_another_finished_child(committed):
    first, second = _wider(_plain(committed)), _wider(committed.read(OTHER))
    outside = _planner({MANIFEST: first, OTHER: second})

    assert _reported(committed, outside) == "blocked scope_violation"

    assert OTHER in committed.detail
    asked = _prompt(committed, 9)
    # The drafts of finished children do not exist any more.
    assert MANIFEST in asked and DRAFT.format(SECOND) not in asked


def test_plan_of_another_finished_child_must_stay(committed):
    files = {MANIFEST: _wider(_plain(committed))}
    criteria = plan_answer(*SLUGS)["criteria"]
    criteria[1] = {**criteria[1], "text": "Something else"}

    steps = [_planner(files, criteria=criteria), _planner(files), review_step()]
    assert _reported(committed, *steps) == "awaiting_approval"

    told = _prompt(committed, 10)
    assert f"{SECOND} is finished" in told


def test_changed_test_that_is_only_in_scope_is_a_problem(tmp_path, monkeypatch):
    """The person had approved the change of a test, and a scope entry permits none."""
    from tests.orchestration import test_contract_change as change

    path = "tests/test_app.py"
    edit = (
        f"  edit:\n  - path: {path}\n    artifacts:\n"
        "    - kind: test_function\n      name: test_limit\n"
    )
    scope = f"  scope:\n  - path: {path}\n    reason: It may change\n"
    for run in change._open(tmp_path, monkeypatch):
        run.write(change.OWN, child_draft(extra=edit))
        change._approve(run)
        change._to(run, "drafting")
        run.write(path, run.read(path) + "\n# More\n")
        step = planner_step(run, {change.OWN: child_draft(extra=scope)})

        reason, detail = change._blocked(run, step, limits={"attempts_per_gate": 1})

        assert reason == "attempts_exhausted"
        assert f"{path} was changed without an approved declaration" in detail


def test_contract_that_stays_reopens_nobody_else(committed):
    steps = [
        _planner(needed=False),
        code_step({}),
        code_verdict(),
        _final(),
    ]

    assert _reported(committed, *steps) == "ready"

    assert [len(committed.commits_of(slug)) for slug in SLUGS] == [2, 1]


def test_rejected_change_reopens_nobody_else(waiting):
    from maid_runner.orchestration.whole_run import reopened_child

    assert waiting.act("reject_run", "Leave it") == "drafting"

    plain = _plain(waiting).replace(
        "      args:\n      - name: by\n        type: int\n        default: '1'\n",
        "      args: []\n",
    )
    steps = [_planner({MANIFEST: plain}, needed=False), code_step({}), code_verdict()]
    assert waiting.work(*steps, _final()) == "ready"
    assert reopened_child(waiting.store, waiting.id, SECOND) is None
    assert [len(waiting.commits_of(slug)) for slug in SLUGS] == [2, 1]


def test_findings_of_the_same_check_are_not_lost(committed):
    files = {MANIFEST: _wider(_plain(committed))}
    found = _final(
        _finding(FIRST, GAP, about="contract"), _finding(SECOND, "Show the unit")
    )
    assert committed.work(found, _planner(files), review_step()) == "awaiting_approval"
    committed.approve()

    steps = [*CHANGED, _coder(SECOND, "1 + 1"), code_verdict(), _final()]
    assert committed.work(*steps) == "ready"

    told = _prompt(committed, 15)
    assert "Show the unit" in told and f"The contract of {FIRST}" in told


@pytest.mark.parametrize("name", ["_reopen_dependents", "settle_contract"])
def test_killed_driver_reopens_the_dependent_child_once(waiting, monkeypatch, name):
    from maid_runner.orchestration import child_queue, whole_run

    module = whole_run if name == "_reopen_dependents" else child_queue
    real = getattr(module, name)

    def dies(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    waiting.approve()
    with monkeypatch.context() as patch:
        patch.setattr(module, name, dies)
        with pytest.raises(KeyboardInterrupt):
            waiting.work(*CHANGED)

    steps = [*CHANGED, _coder(SECOND, "1 + 1"), code_verdict(), _final()]
    assert waiting.work(*steps) == "ready"

    assert [len(waiting.commits_of(slug)) for slug in SLUGS] == [2, 2]
    assert _prompt(waiting, 15).count(f"The contract of {FIRST}") == 1
    state = json.loads(waiting.run("status", waiting.id, "--json")[1])["state"]
    assert state == "ready"
