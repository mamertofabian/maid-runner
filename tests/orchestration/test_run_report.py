"""Behavioral contract for the delivery report of a run (136-17)."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

from maid_runner.orchestration.contract_comparison import read_contract
from tests.orchestration.run_child import (
    LOCK,
    PROMOTED,
    change_step,
    change_verdict,
    code_verdict,
    verdict_step,
)
from tests.orchestration.run_harness import git
from tests.orchestration.test_child_queue import (
    FINAL,
    FIRST,
    SECOND,
    SLUGS,
    Queue,
    _author,
    _child,
    _coder,
    _last,
    _test,
    _text,
)
from tests.orchestration.test_whole_run import _final, _finding
from tests.orchestration.test_child_queue import (
    test_gap_is_settled_by_the_planner_and_the_person as settle_a_gap,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)
settle_a_gap.__test__ = False

PERSON = ("Robin", "/dev/pts/9")
VERIFY = "verify --profile handoff --since {}"


def _report(run):
    from maid_runner.orchestration.run_report import describe_report

    return describe_report(run.store, run.id)


def _markdown(run):
    from maid_runner.orchestration.run_report import render_report

    return render_report(_report(run))


def _gates(items):
    """The gates without the path of the stand-in for maid, with code and commit."""
    return [
        (item["command"].rpartition("/maid ")[2], item["exit_code"], item["commit"])
        for item in items
    ]


def _made(run, slug):
    (commit,) = run.commits_of(slug)
    return commit


@pytest.fixture
def queue(tmp_path, monkeypatch, capsys):
    return Queue(tmp_path, monkeypatch, capsys)


@pytest.fixture
def approved(queue):
    return queue.planned()


@pytest.fixture
def ready(approved):
    assert approved.work(*_child(FIRST), *_last()) == "ready"
    return approved


# --- What was delivered --------------------------------------------------------


def test_report_says_what_was_asked_and_what_was_delivered(ready):
    report = _report(ready)

    assert (report["run_id"], report["state"], report["reason"]) == (
        *(ready.id, "ready"),
        None,
    )
    assert report["requests"] == [{"kind": "task", "text": "Add a higher limit"}]
    assert report["goal"] == "Higher limits"
    assert report["out_of_scope"] == ["A user interface"]
    assert report["criteria"] == [
        {
            "id": f"C{number}",
            "child": slug,
            "text": f"{slug} works",
            "status": "proven",
            "tests": [
                {
                    "path": _test(slug),
                    "test": "test_higher",
                    "command": f"python -m pytest {_test(slug)} -q",
                }
            ],
            "reason": None,
        }
        for number, slug in enumerate(SLUGS)
    ]


def test_every_commit_is_listed_with_its_files(ready):
    report = _report(ready)

    assert [item["content"] for item in report["commits"]] == [
        "the approved drafts",
        *SLUGS,
    ]
    made = git(ready.tree, "rev-list", "--reverse", "main..HEAD").split()
    assert [item["commit"] for item in report["commits"]] == made
    for item in report["commits"]:
        shown = git(ready.tree, "show", "--format=", "--name-only", item["commit"])
        assert item["files"] == sorted(shown.split())
    assert report["branch"] == git(ready.tree, "branch", "--show-current").strip()


def test_every_gate_names_its_exit_code_and_its_commit(ready):
    report = _report(ready)

    drafts, first, second = [item["commit"] for item in report["commits"]]
    base = report["base_commit"]
    for child, commit in zip(report["children"], (drafts, first)):
        manifest = PROMOTED.format(child["slug"])
        verify = VERIFY.format(commit)
        assert _gates(child["gates"]) == [
            ("true", 0, commit),
            (f"validate {manifest} --mode implementation --quiet", 0, commit),
            (f"test --manifest {manifest}", 0, commit),
            (verify, 0, commit),
            ("test", 0, commit),
            (f"{verify} --no-cache", 0, commit),
        ]
        assert [gate["final"] for gate in child["gates"]] == [*[False] * 5, True]
    assert _gates(report["whole_run"]["gates"]) == [
        ("true", 0, second),
        ("validate --mode implementation --quiet", 0, second),
        (f"{VERIFY.format(base)} --no-cache", 0, second),
        ("test", 0, second),
    ]


def test_reviews_time_and_cost_come_from_the_sessions(ready):
    report = _report(ready)

    reviews = [(item["role"], item["blocking"]) for item in report["reviews"]]
    each = [("test_reviewer", 0), ("implementation_reviewer", 0)]
    last = ("implementation_reviewer", 0)
    assert reviews == [("plan_reviewer", 0), *each, *each, last]
    used = {item["role"]: item for item in report["usage"]}
    assert used["implementer"] == {
        **used["implementer"],
        "times": 2,
        "turns": 6,
        "reported_cost": 0.5,
        "models": ["scripted-1"],
    }
    assert used["commands of MAID"]["times"] > 10
    assert report["reported_cost"] == 0.25 * report["sessions"] == 0.25 * 11


# --- What the person must see --------------------------------------------------


def test_criterion_without_a_test_is_shown_with_who_accepted_it(approved):
    from maid_runner.orchestration.run_control import accept_run

    approved.work(_author(FIRST, "C0"), verdict_step())
    accept_run(approved.store, approved.id, *PERSON)
    assert approved.work(_coder(FIRST), code_verdict(), *_last()) == "ready"

    report = _report(approved)

    first, second = report["criteria"]
    assert (first["status"], first["tests"]) == ("accepted without a test", [])
    assert first["reason"] == "C0 needs a person" and second["status"] == "proven"
    (decision,) = report["decisions"]
    assert decision == {
        "at": decision["at"],
        "stop": "unproven_criterion",
        "child": FIRST,
        "accepted": True,
        "by": "Robin",
        "terminal": "/dev/pts/9",
        "about": ["C0"],
        "feedback": None,
    }
    said = f"C0 is accepted without a test: {FIRST} works"
    assert said in report["not_verified"]
    text = _markdown(approved)
    assert said in text and "accepted by Robin at /dev/pts/9" in text
    assert "no test, because: C0 needs a person" in text


def test_every_permitted_commit_names_the_person(queue):
    from maid_runner.orchestration.run_control import accept_run, reject_run

    queue.planned(commits=False).work()
    accept_run(queue.store, queue.id, *PERSON)
    queue.work(*_child(FIRST))
    reject_run(queue.store, queue.id, "Return it as 1 + 1")
    queue.work(_coder(FIRST, "1 + 1"), code_verdict())
    accept_run(queue.store, queue.id, "Kim", "/dev/pts/1")

    found = [
        (item["stop"], item["child"], item["accepted"], item["by"], item["feedback"])
        for item in _report(queue)["decisions"]
    ]

    assert found == [
        ("drafts_commit", None, True, "Robin", None),
        ("child_commit", FIRST, False, None, "Return it as 1 + 1"),
        ("child_commit", FIRST, True, "Kim", None),
    ]
    text = _markdown(queue)
    assert "refused" in text and "They said: Return it as 1 + 1" in text
    assert "commits not permitted" in text


def test_approval_that_was_taken_back_is_marked(queue):
    from maid_runner.orchestration.run_control import reject_run

    queue.planned(commits=False).work()
    before = _report(queue)
    reject_run(queue.store, queue.id, "Another goal")

    after = _report(queue)

    assert [item["withdrawn"] for item in before["approvals"]] == [False]
    assert [item["withdrawn"] for item in after["approvals"]] == [True]
    assert "taken back later" in _markdown(queue)


def test_only_sensitive_files_that_are_not_of_the_run_itself_are_named(approved):
    from maid_runner.orchestration.approval import current_approval, record_approval

    assert "sensitive files" not in "\n".join(_report(approved)["not_verified"])
    now = current_approval(approved.store, approved.id)
    assert now.acknowledged_paths  # The manifests and locks of the run
    paths = tuple(sorted({*now.acknowledged_paths, "setup.cfg"}))
    with approved.store.own(approved.id) as owner:
        record_approval(owner, dataclasses.replace(now, acknowledged_paths=paths))

    report = _report(approved)

    assert report["approvals"][-1]["sensitive_paths"] == ["setup.cfg"]
    line = "A person permitted changes of sensitive files: setup.cfg"
    assert line in report["not_verified"]


def test_everything_the_person_permitted_is_not_verified(approved):
    from maid_runner.orchestration.run_control import accept_run

    weaker = {_test(FIRST): _text(FIRST).replace("== 2", "> 0")}
    assert weaker[_test(FIRST)] != _text(FIRST)
    steps = _author(FIRST), verdict_step(), _coder(FIRST), code_verdict(tests=["No"])
    state = approved.work(*steps, change_step(weaker), change_verdict("weakened"))
    assert state == "awaiting_person weaker_test"
    accept_run(approved.store, approved.id, *PERSON)
    assert approved.finish_first(code_verdict()) == "running"

    missing = _report(approved)["not_verified"]

    (found,) = [text for text in missing if "locked test was weakened" in text]
    assert FIRST in found and _test(FIRST) in found


@pytest.mark.parametrize("answer", ["accept", "reject"])
def test_acceptance_that_was_cut_off_is_given_again(queue, answer, monkeypatch):
    from maid_runner.orchestration.run_control import accept_run, reject_run
    from maid_runner.orchestration.run_store import RunOwner

    queue.planned(commits=False).work()
    real = RunOwner.record_result

    def dies(owner, step, *rest):
        if step == "accept":
            raise KeyboardInterrupt
        return real(owner, step, *rest)

    def cut_off():
        with monkeypatch.context() as patch:
            patch.setattr(RunOwner, "record_result", dies)
            with pytest.raises(KeyboardInterrupt):
                accept_run(queue.store, queue.id, "Kim", "/dev/pts/1")

    cut_off()  # The commit of the drafts
    accept_run(queue.store, queue.id, *PERSON)
    assert queue.work(*_child(FIRST)) == "awaiting_person child_commit"
    cut_off()
    if answer == "accept":
        accept_run(queue.store, queue.id, *PERSON)
    else:
        reject_run(queue.store, queue.id, "Return it as 1 + 1")

    found = [(i["stop"], i["accepted"], i["by"]) for i in _report(queue)["decisions"]]
    by = "Robin" if answer == "accept" else None
    assert found == [
        ("drafts_commit", True, "Robin"),
        ("child_commit", answer == "accept", by),
    ]


def test_changed_locked_test_is_always_shown(approved):
    changed = {_test(FIRST): _text(FIRST) + "\n\n# named\n"}
    steps = [
        *(
            _author(FIRST),
            verdict_step(),
            _coder(FIRST),
            code_verdict(tests=["No name"]),
        ),
        *(change_step(changed), change_verdict(), code_verdict(remarks=["Long line"])),
    ]
    assert approved.finish_first(*steps) == "running"

    child = _report(approved)["children"][0]

    assert child["test_changes"] == [
        {"path": _test(FIRST), "kind": "equivalent", "reason": "It is equivalent"}
    ]
    assert len(child["lock_revisions"]) == 1
    assert child["remarks"]["code"] == ["add_limit.py:1: Long line Change it."]
    text = _markdown(approved)
    assert f"locked test equivalent: `{_test(FIRST)}`: It is equivalent" in text
    assert "lock revised" in text and "Long line" in text


def test_changed_contract_and_its_approval_are_shown(approved):
    settle_a_gap(approved, "test author")

    report = _report(approved)

    first, second = report["approvals"]
    assert (first["reason"], first["changed_contracts"]) == ("plan", [])
    assert second["reason"] == "contract_change"
    assert second["changed_contracts"] == [FIRST] and second["by"] == "Kim"
    (gap,) = report["children"][0]["contract_gaps"]
    assert "It needs a number" in gap
    text = _markdown(approved)
    assert "contract changed: " in text and f"changed: {FIRST}" in text


def test_unknown_cost_and_missing_checks_are_named(queue):
    text = queue.config.read_text()
    queue.config.write_text(text.replace('  checks: ["true"]\n', ""))
    git(queue.project, "commit", "-qam", "no checks")
    approved = queue.planned()
    step = _coder(FIRST)
    reply = {**json.loads(step["stdout"]), "reported_cost": None}
    step["stdout"] = json.dumps(reply)
    steps = [_author(FIRST), verdict_step(), step, code_verdict()]
    assert approved.work(*steps, *_last()) == "ready"

    report = _report(approved)

    missing = "\n".join(report["not_verified"])
    assert "The cost of 1 of 11 sessions is unknown." in missing
    assert "orchestration.checks" in missing
    used = {item["role"]: item["reported_cost"] for item in report["usage"]}
    assert used["implementer"] == 0.25
    assert "Skipped, unknown or not verified" in _markdown(approved)


def test_cost_of_a_killed_session_is_unknown_in_a_cancelled_run(approved):
    from maid_runner.orchestration.run_control import cancel_run

    approved.work(_author(FIRST), {**verdict_step(), "exit": 1})
    before = _report(approved)
    with approved.store.own(approved.id) as owner:
        owner.record_intent("session", {"role": "implementer"})
    assert cancel_run(approved.store, approved.id)

    report = _report(approved)

    assert report["state"] == "cancelled" and before["reported_cost"]
    assert report["reported_cost"] == before["reported_cost"]
    unknown = before["sessions_without_cost"] + 1
    line = f"The cost of {unknown} of {report['sessions']} sessions is unknown."
    assert line in report["not_verified"] and line in _markdown(approved)
    assert "cancelled" in _markdown(approved).splitlines()[0]


def test_unknown_turns_are_not_shown_as_none(ready):
    from maid_runner.orchestration.run_report import render_report

    report = _report(ready)
    first, *_, commands = report["usage"]
    assert first["turns"] and commands["turns"] is None
    steps = [
        (name, data, {**(result or {}), "turns": None, "reported_cost": None})
        for name, data, result in [_session("implementer")]
    ]
    with ready.store.own(ready.id) as owner:
        for name, data, result in steps:
            owner.record_intent(name, {**data, "role": "test_reviewer_of_codex"})
            owner.record_result(name, result)

    text = render_report(_report(ready))

    assert "test_reviewer_of_codex: 1 times, 0.0 minutes, turns unknown, cost" in text
    missing = "The turns of 1 of 1 sessions as test_reviewer_of_codex are unknown."
    assert missing in text


def test_session_that_cost_nothing_is_not_unknown(approved):
    steps = [*_child(FIRST), *_child(SECOND), *FINAL]
    for step in steps:
        reply = {**json.loads(step["stdout"]), "reported_cost": 0.0}
        step["stdout"] = json.dumps(reply)
    assert approved.work(*steps) == "ready"

    used = {item["role"]: item["reported_cost"] for item in _report(approved)["usage"]}

    assert used["implementer"] == 0.0 and used["plan_reviewer"] == 0.25


def test_problems_that_did_not_stop_the_run_are_named(approved):
    failing = {"exit": 1, "print": "E: no index"}
    approved.answers(learn=failing)
    assert approved.work(*_child(FIRST), *_last()) == "ready"

    missing = _report(approved)["not_verified"]

    found = [text for text in missing if "the index of Outcomes" in text]
    assert len(found) == 2 and "E: no index" in found[0]


def test_run_in_work_says_what_is_not_known_yet(approved):
    approved.work(*_child(FIRST), should_stop=lambda: approved.next == SECOND)
    approved.work(_author(SECOND), should_stop=lambda: len(approved.roles) == 5)

    report = _report(approved)

    assert report["state"] == "running" and report["whole_run"]["gates"] == []
    assert [item["status"] for item in report["criteria"]] == [
        *("proven", "not judged yet")
    ]
    first, second = report["children"]
    assert first["commits"] == [_made(approved, FIRST)] and first["gates"]
    assert (second["commits"], second["gates"]) == ([], [])
    missing = "\n".join(report["not_verified"])
    assert "The run is not ready." in missing and "No gate has judged" in missing
    assert "none is made before the run is ready" in missing
    assert "not committed" in _markdown(approved)


def test_gates_of_a_child_in_work_do_not_count_for_the_whole_run(queue):
    queue.planned(commits=False).work()
    assert queue.act("accept_run") == "approved"
    assert queue.work(*_child(FIRST)) == "awaiting_person child_commit"

    report = _report(queue)

    (drafts,) = report["commits"]
    first, second = report["children"]
    assert (first["commits"], first["gates"], second["open_gates"]) == ([], [], [])
    assert len(first["open_gates"]) == 6
    assert {gate["commit"] for gate in first["open_gates"]} == {drafts["commit"]}
    assert report["whole_run"]["gates"] == []
    missing = "No gate has judged the whole run as it is now."
    assert missing in report["not_verified"]
    then = f"{FIRST}: gates without a commit judged the files as they were then."
    assert any(line.startswith(then) for line in report["not_verified"])
    text = _markdown(queue)
    assert (
        f"not committed yet: `true`: exit code 0, on the files after `{drafts['commit']}`"
        in text
    )
    assert "## Whole run" not in text and ", together with the Outcome" in text


def test_gates_still_count_after_a_writer_who_changed_nothing(approved):
    steps = [
        *(_author(FIRST), verdict_step(), _coder(FIRST), code_verdict("Bad name")),
        *(_coder(FIRST), code_verdict()),
    ]
    assert approved.finish_first(*steps) == "running"

    first = _report(approved)["children"][0]

    assert [gate["exit_code"] for gate in first["gates"]] == [0] * 6
    assert "validate" in approved.cli.calls[-1]["prompt"].partition("passed")[2]
    outcome = read_contract(approved.tree / PROMOTED.format(FIRST))["outcome"]
    assert len(outcome["validation"]) == 5


def test_report_of_a_run_that_waits_names_the_commands(approved):
    assert approved.work(_author(FIRST, "C0"), verdict_step()).startswith("awaiting")

    code, printed, _ = approved.run("report", approved.id)

    assert code == 0 and f"maid run accept {approved.id}" in printed
    stored = json.loads(approved.store.read_file(approved.id, "report.json"))
    assert stored["next"] == _report(approved)["next"]


def test_what_is_unknown_about_a_gate_is_named(ready):
    with ready.store.own(ready.id) as owner:
        for name, code, commit in (("gate one", 1, "c1"), ("gate two", None, "")):
            step, data, result = _command(name, code, commit)
            owner.record_intent(step, data)
            owner.record_result(step, result or {"outcome": "interrupted"})

    missing = "\n".join(_report(ready)["not_verified"])

    assert "A gate of the whole run failed: one" in missing
    assert "A gate of the whole run did not run to its end: two" in missing
    assert "The commit that gates of the whole run started on is unknown." in missing


def test_gates_from_before_the_last_writer_are_not_shown_as_current(approved):
    steps = _author(FIRST), verdict_step(), _coder(FIRST), code_verdict("Bad name")
    approved.work(
        *steps, _coder(FIRST, "1 + 1"), should_stop=lambda: len(approved.roles) == 5
    )

    first = _report(approved)["children"][0]

    assert (first["commits"], first["open_gates"]) == ([], [])


def test_gates_of_a_reopened_child_do_not_count_for_the_whole_run(approved):
    found = _final(_finding(SECOND, "Show the unit"))
    steps = [*_child(FIRST), *_child(SECOND), found, _coder(SECOND, "1 + 1")]
    approved.work(
        *steps, code_verdict(["No unit"]), should_stop=lambda: len(approved.roles) == 11
    )

    report = _report(approved)

    first, second = report["children"]
    assert second["reopened"] and second["commits"] == [_made(approved, SECOND)]
    assert second["gates"] and second["open_gates"] and not first["open_gates"]
    assert report["whole_run"]["gates"] == []


def test_approvals_that_cannot_be_read_are_named(ready):
    path = ready.store.folder(ready.id) / "approval.json"
    path.write_bytes(path.read_bytes() + b" ")

    report = _report(ready)

    assert report["criteria"] == [] and report["whole_run"]["gates"] == []
    assert "The approvals cannot be read" in "\n".join(report["not_verified"])


def test_failed_gate_of_the_whole_run_keeps_its_exit_code(queue):
    queue.planned(review_rounds=1)
    queue.go()
    done = queue.work(
        *_child(FIRST), *_child(SECOND), should_stop=lambda: queue.next is None
    )
    assert done == "running"
    queue.answers(verify={"exit": 1, "print": "E: still wrong"})
    assert queue.work() == "blocked attempts_exhausted"

    report = _report(queue)

    codes = [gate["exit_code"] for gate in report["whole_run"]["gates"]]
    assert codes == [0, 0, 1]
    assert "exit code 1, on" in _markdown(queue)
    assert (
        report["reason"] == "attempts_exhausted" and "still wrong" in report["detail"]
    )


def test_plan_without_an_approval_has_a_report_too(queue):
    queue.planned(approve=False)

    report = _report(queue)

    assert (report["goal"], report["criteria"], report["approvals"]) == (None, [], [])
    assert report["state"] == "awaiting_approval" and report["usage"]
    assert _markdown(queue).startswith(f"# Report of run {queue.id}: awaiting_approval")


# --- The attestation -----------------------------------------------------------


def test_attestation_lets_maid_check_the_branch_after_a_merge(approved):
    from maid_runner.core.delivery_attestation import verify_delivered_attestation
    from maid_runner.core.plan_lock import PlanLock, compute_manifest_contract_hash

    steps = [*_child(FIRST), *_child(SECOND)]
    approved.work(*steps, should_stop=lambda: approved.next is None)
    # The stand-in for maid makes no real locks.
    for slug in SLUGS:
        name = PROMOTED.format(slug)
        digest = compute_manifest_contract_hash(approved.tree / name)
        lock = PlanLock(name, digest, {}, "2026-12-25T10:00:00Z")
        lock.save(approved.tree / LOCK.format(slug))
    git(approved.tree, "commit", "-qam", "real locks")
    assert approved.work(*FINAL) == "ready"

    report = _report(approved)
    git(approved.project, "merge", "-q", report["branch"])

    assert not [text for text in report["not_verified"] if "attestation" in text]
    path = Path(report["records"]) / "attestation.json"
    assert json.loads(path.read_text()) == report["attestation"]
    assert any(str(path) in text for text in report["next"])
    assert verify_delivered_attestation(
        report["attestation"], approved.project, "main"
    )["success"]
    (approved.project / "add_limit.py").write_text("changed = True\n")
    git(approved.project, "commit", "-qam", "changed later")
    assert not verify_delivered_attestation(
        report["attestation"], approved.project, "main"
    )["success"]


def test_attestation_of_a_run_that_went_on_is_not_shown(ready):
    from maid_runner.orchestration.run_model import RunPosition, RunState

    with ready.store.own(ready.id) as owner:
        owner.save_file("attestation.json", b'{"commit": "c1"}')
        assert _report(ready)["attestation"] == {"commit": "c1"}
        owner.save_position(RunPosition(RunState.RUNNING))

    report = _report(ready)

    assert report["attestation"] is None
    assert not [text for text in report["next"] if "--attestation" in text]
    assert "none is made before the run is ready" in "\n".join(report["not_verified"])


def test_missing_attestation_is_named_with_its_reason(ready):
    report = _report(ready)  # The locks of the stand-in are empty.

    assert report["attestation"] is None
    (found,) = [text for text in report["not_verified"] if "attestation" in text]
    assert "plan lock" in found and LOCK.format(FIRST) in found
    with ready.store.own(ready.id) as owner:
        owner.save_file("attestation.json", b'{"problem": ""}')
    assert _report(ready)["attestation"] is None
    assert "the reason is unknown" in "\n".join(_report(ready)["not_verified"])


# --- What the history says -----------------------------------------------------


def _steps(*described):
    """Steps from (name, data, result)."""
    from maid_runner.orchestration.run_history import RunStep

    return [
        RunStep(name, f"2026-12-26T10:00:0{number}+00:00", data, result)
        for number, (name, data, result) in enumerate(described)
    ]


def _command(purpose, code=0, commit="c1"):
    result = None if code is None else {"outcome": "completed", "exit_code": code}
    return "command", {"purpose": purpose, "commit": commit}, result


def _session(role):
    return "session", {"role": role}, {"outcome": "completed"}


COMMIT = ("child_commit", {"child": FIRST}, {"commit": "c2"})
REFUSED = ("child_commit", {"child": FIRST}, {"commit": None, "error": "a hook"})


@pytest.mark.parametrize(
    ("described", "expected"),
    [
        # Only the last run of a command counts, also if it fails now.
        ([_command("gate a", 1), _command("gate a")], [("a", 0)]),
        ([_command("gate a"), _command("gate a", 1)], [("a", 1)]),
        # Another writer changed the files, but a reviewer did not.
        ([_command("gate a"), _session("implementer"), _command("gate b")], [("b", 0)]),
        (
            [
                _command("gate a"),
                _session("implementation_reviewer"),
                _command("gate b"),
            ],
            [("a", 0), ("b", 0)],
        ),
        # The checks of new tests are no gates of the code.
        ([_session("test_author"), _command("check ruff")], []),
        ([_command("check ruff"), _command("gate a")], [("ruff", 0), ("a", 0)]),
        ([_command("gate a"), _command("check later")], [("a", 0)]),
        # If a writer changes nothing, the driver runs no gate again.
        ([_command("gate a"), _session("implementer")], [("a", 0)]),
        (
            [
                *(_command("gate a"), _session("implementer")),
                _command("final verify b", 1),
            ],
            [("a", 0), ("b", 1)],
        ),
        (
            [_command("final verify b", 1), _command("gate a")],
            [("a", 0)],
        ),
        # A commit ends it, unless it was refused.
        ([_command("gate a"), COMMIT], []),
        ([_command("gate a"), REFUSED], [("a", 0)]),
        ([_command("gate a"), COMMIT, _command("gate b")], [("b", 0)]),
        # A gate runs again without a writer if a hook changed files.
        (
            [
                *(_command("gate a"), _command("gate b"), REFUSED),
                *(_command("gate a"), _command("gate c")),
            ],
            [("a", 0), ("c", 0)],
        ),
        (
            [
                *(_command("check x"), _command("gate a"), _command("gate b")),
                *(_command("check x"), _command("gate a", 1)),
            ],
            [("x", 0), ("a", 1)],
        ),
        (
            [_command("gate a"), _command("gate b"), _command("final verify a")],
            [("a", 0), ("b", 0)],
        ),
        # It is not known how this one ended.
        ([_command("gate a", None)], [("a", None)]),
        ([_command("assess the change"), _command("red check of x", 1)], []),
        ([_command("gate a --packet /run/1")], [("a", 0)]),
    ],
)
def test_gates_belong_to_the_files_of_the_last_writer(described, expected):
    from maid_runner.orchestration.run_history import GateRun, last_gates

    found = last_gates(_steps(*described))

    assert all(isinstance(gate, GateRun) for gate in found)
    assert [(gate.command, gate.exit_code) for gate in found] == expected


def test_gate_says_when_it_ran_on_which_commit_and_whether_it_was_the_last():
    from maid_runner.orchestration.run_history import last_gates

    first, last = last_gates(
        _steps(_command("gate a"), _command("final verify b", commit="c2"))
    )

    assert (first.at, first.commit, first.final) == (
        *("2026-12-26T10:00:00+00:00", "c1"),
        False,
    )
    assert (last.at, last.commit, last.final) == (
        *("2026-12-26T10:00:01+00:00", "c2"),
        True,
    )


def test_gate_does_not_show_where_maid_is_installed():
    """Its folder is in the home of the person, and an Outcome gets into git."""
    from maid_runner.orchestration.driver_commands import DriverSettings, maid_command
    from maid_runner.orchestration.run_history import last_gates

    (installed,) = maid_command(DriverSettings())
    assert installed.startswith("/")

    found = last_gates(_steps(_command(f"gate {installed} test")))

    assert [gate.command for gate in found] == ["maid test"]


def test_steps_join_an_intent_with_its_result(approved):
    from maid_runner.orchestration.run_history import run_steps

    with approved.store.own(approved.id) as owner:
        owner.record_intent("one", {"a": 1})
        owner.record_result("one", {"commit": "c9"})
        owner.record_intent("two", {"b": 2})

    one, two = run_steps(approved.store.events(approved.id))[-2:]

    assert one.at <= two.at
    assert (one.name, one.data, one.result, one.commit) == (
        *("one", {"a": 1}, {"commit": "c9"}),
        "c9",
    )
    assert (two.name, two.data, two.result, two.commit) == ("two", {"b": 2}, None, None)


def test_only_gates_that_passed_are_shown_to_a_reviewer(approved):
    approved.go()  # The gates of the plan do not belong to its children.
    from maid_runner.orchestration.code_review import passed_gates
    from maid_runner.orchestration.run_control import _context

    events = [
        _command("gate a", 1),
        _command("gate b", None),
        *(_command("gate c"), _command("final verify d")),
    ]
    with approved.store.own(approved.id) as owner:
        for name, data, result in events:
            owner.record_intent(name, data)
            owner.record_result(name, result or {"outcome": "interrupted"})

        assert passed_gates(_context(owner, {}, None)) == ["c"]


# --- The command ---------------------------------------------------------------


def test_command_prints_the_report_and_stores_it(ready):
    code, printed, errors = ready.run("report", ready.id)

    assert (code, errors) == (0, "") and printed == _markdown(ready)
    assert printed.startswith(f"# Report of run {ready.id}: ready\n")
    folder = ready.store.folder(ready.id)
    assert (folder / "report.md").read_text() == printed
    code, as_json, _ = ready.run("report", ready.id, "--json")
    assert code == 0 and json.loads(as_json) == _report(ready)
    assert json.loads((folder / "report.json").read_text()) == _report(ready)
    for path in folder.glob("report.*"):
        assert path.stat().st_mode & 0o077 == 0


def test_run_that_becomes_ready_stores_its_report(approved):
    approved.cli.plan(*_child(FIRST), *_last())

    code, printed, _ = approved.run("resume", approved.id)

    assert code == 0 and f"maid run report {approved.id}" in printed
    stored = json.loads(approved.store.read_file(approved.id, "report.json"))
    assert stored["state"] == "ready" and stored == _report(approved)


def test_older_report_does_not_replace_a_newer_one(ready, monkeypatch):
    """A driver can go on between the moment a report is made and stored."""
    from maid_runner.orchestration import run_report

    real = run_report.describe_report

    def slow(store, run_id):
        report = real(store, run_id)
        with store.own(run_id) as owner:
            owner.record_intent("one", {})
            owner.record_result("one", {})
        return report

    monkeypatch.setattr(run_report, "describe_report", slow)

    assert run_report.save_report(ready.store, ready.id)["state"] == "ready"
    assert not list(ready.store.folder(ready.id).glob("report.*"))


def test_report_during_the_work_stores_nothing(ready):
    from maid_runner.orchestration.run_report import save_report

    with ready.store.own(ready.id):
        report = save_report(ready.store, ready.id)
    assert report["state"] == "ready"
    assert not list(ready.store.folder(ready.id).glob("report.*"))


def test_agent_session_gets_no_report(ready, monkeypatch):
    from maid_runner.orchestration.agent_session import SESSION_MARKER

    monkeypatch.setenv(SESSION_MARKER, "implementer")

    code, printed, errors = ready.run("report", ready.id)

    assert (code, printed) == (1, "") and "an agent session cannot" in errors


def test_run_without_a_setup_has_no_report(queue):
    queue.store.create("r9")

    code, printed, errors = queue.run("report", "r9")

    assert (code, printed) == (1, "") and "interrupted" in errors


# --- Text of agents ------------------------------------------------------------


def test_text_of_agents_cannot_pretend_to_be_the_report(approved):
    bad = "Fine\n## Approvals\n- [x](http://x.invalid) ![i](http://x.invalid) <b> `c` \x1b[2J"
    steps = [_author(FIRST), verdict_step(), _coder(FIRST), code_verdict(remarks=[bad])]
    approved.work(*steps, should_stop=lambda: approved.next == SECOND)

    text = _markdown(approved)

    assert "Fine ## Approvals - \\[x](http:\\//x.invalid) !\\[i]" in text
    assert "\\<b> \\`c\\` \\\\u001b" in text and "\x1b" not in text
    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert "## Approvals" not in headings


@pytest.mark.parametrize(
    ("goal", "shown"),
    [
        ("# Big", "- \\# Big"),
        ("- item", "- \\- item"),
        ("1. first", "- 1\\. first"),
        ("2 limits", "- 2 limits"),
        ("2026-12-26", "- 2026-12-26"),
        ("back\\slash", "- back\\\\slash"),
        ("see https://x.invalid", "- see https:\\//x.invalid"),
        ("see WWW.x.invalid", "- see WWW\\.x.invalid"),
        ("~~no~~", "- \\~\\~no\\~\\~"),
        ("___", "- \\_\\_\\_"),
        ("_no_ add_limit.py", "- \\_no\\_ add_limit.py"),
    ],
)
def test_text_at_the_start_of_a_line_stays_text(ready, goal, shown):
    from maid_runner.orchestration.run_report import render_report

    text = render_report({**_report(ready), "goal": goal})

    assert f"## What was planned\n\n{shown}\n" in text


def test_report_says_so_if_nothing_is_missing(ready):
    from maid_runner.orchestration.run_report import render_report

    text = render_report({**_report(ready), "not_verified": []})

    assert "not verified\n\n- Nothing that the run knows of.\n" in text


def test_remarks_about_the_plan_are_shown(ready):
    from maid_runner.orchestration.run_report import render_report

    report = _report(ready)
    assert report["plan_remarks"] == []

    text = render_report({**report, "plan_remarks": ["Name it"]})

    assert "- remark about the plan: Name it\n" in text


def test_command_with_a_backtick_stays_one_piece_of_code(ready):
    from maid_runner.orchestration.run_report import render_report

    report = _report(ready)
    report["whole_run"]["gates"][0]["command"] = "echo `date` ``x``"

    assert "- ``` echo `date` ``x`` ```: exit code 0" in render_report(report)
