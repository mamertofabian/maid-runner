"""Behavioral contract for the Outcome of one child and its final verify (136-14)."""

from __future__ import annotations

import json
import shlex
import sys
from dataclasses import replace

import pytest

from tests.orchestration.run_child import (
    LOCK,
    PROMOTED,
    SLUG,
    TEST,
    ChildRun,
    answer,
    author_step,
    child_draft,
    code_step,
    code_verdict,
    verdict_step,
)
from tests.orchestration.run_harness import DRAFT, git, open_run

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

CODE = "add_limit.py"
GOOD = {CODE: "def higher() -> int:\n    return 2\n"}
# A constant could be a hollow implementation, says the installed maid.
REAL = {CODE: "def higher() -> int:\n    return sum([1, 1])\n"}
MANIFEST = PROMOTED.format(SLUG)
# Fails only for the final verify, which reads no cache.
FINAL = 'case "$(tail -n 1 {log})" in *--no-cache*) {then};; esac'


def _open(tmp_path, monkeypatch, *, real=False, **steps):
    """The code of the first child passed its gates and its review."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for harness in open_run(tmp_path, monkeypatch):
        run = ChildRun(harness, tmp_path)
        run.answers["real"] = real
        run.log = tmp_path / "answers.json.log"
        if real:
            run.write(DRAFT.format("foreign"), child_draft("foreign"))
        run.start(criteria=[("C0", SLUG), ("C1", SLUG), ("C2", "show-limit")])
        links = answer()["links"]
        links = [tuple(link.values()) for link in links]
        links += [("C1", *link[1:]) for link in links]
        run.harden(author_step(links=links), steps.pop("tests", verdict_step()))
        _implement(run, code_step(REAL if real else GOOD), **steps)
        yield run


@pytest.fixture
def run(tmp_path, monkeypatch):
    yield from _open(tmp_path, monkeypatch)


def _implement(run, *steps, verdict=None):
    from maid_runner.orchestration.code_review import review_code
    from maid_runner.orchestration.implementation import implement_child

    run.cli.plan(*steps, verdict or code_verdict())
    assert implement_child(run.context(), SLUG).state.value == "running"
    assert review_code(run.context(), SLUG) is True


def _finish(run, **options):
    from maid_runner.orchestration.child_outcome import record_outcome

    return record_outcome(run.context(**options), SLUG)


def _blocked(run, **options):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as caught:
        _finish(run, **options)
    return caught.value.reason.value, caught.value.detail


def _record(run):
    from maid_runner.orchestration.child_outcome import load_outcome

    return load_outcome(run.owner.store, "r1", SLUG)


def _work(run):
    from maid_runner.orchestration.implementation import load_implementation

    return load_implementation(run.owner.store, "r1", SLUG)


def _reviewed(run):
    from maid_runner.orchestration.code_review import code_reviewed

    return code_reviewed(run.context(), SLUG)


def _verified(run):
    from maid_runner.orchestration.child_outcome import outcome_verified

    return outcome_verified(run.context(), SLUG)


def _take_back(run):
    from maid_runner.orchestration.child_outcome import take_back_outcome

    take_back_outcome(run.context(), SLUG)


def _outcome(run):
    from maid_runner.orchestration.contract_comparison import read_contract

    return read_contract(run.path / MANIFEST).get("outcome")


def _final(run, then):
    """Let the final verify do something else. Other calls pass."""
    script = FINAL.format(log=shlex.quote(str(run.log)), then=then)
    run.answers["verify"] = {"sh": script}


# --- The way through -----------------------------------------------------------


def test_outcome_holds_with_the_installed_maid(tmp_path, monkeypatch):
    from maid_runner.core.manifest import load_manifest

    for run in _open(tmp_path, monkeypatch, real=True):
        before, lock = run.read(MANIFEST), run.read(LOCK.format(SLUG))

        assert _finish(run) is True

        assert run.read(MANIFEST).startswith(f"{before}outcome:\n  status: completed\n")
        assert load_manifest(run.path / MANIFEST).outcome is not None
        assert run.read(LOCK.format(SLUG)) == lock
        calls = run.log.read_text().splitlines()
        last = [call.split()[0] for call in calls[-3:]]
        assert last == ["learn", "assess", "verify"] and "--no-cache" in calls[-1]
        assert "--require-red-evidence" in calls[-1] or "--profile" in calls[-1]
        assert SLUG in run.read(".maid/outcomes.json")
        assert _record(run).index_problem == ""


def test_verified_files_are_not_checked_again(run):
    from maid_runner.orchestration.child_outcome import OutcomeRecord

    assert _record(run) == OutcomeRecord(SLUG)
    assert _verified(run) is False

    assert _finish(run) is True and _verified(run) is True
    count = len(run.commands)
    assert _finish(run) is True

    assert len(run.commands) == count
    record = _record(run)
    assert (record.slug, record.failures, record.problems) == (SLUG, 0, "")
    assert record.given_up is None and record.verified != ""
    assert record.others not in ("", record.verified)
    assert record.outcome == _outcome(run)
    assert record.contract == {
        key: value
        for key, value in _manifest(run).items()
        if key != "outcome"  # What the approval and the lock know.
    }
    run.write(CODE, "def higher() -> int:\n    return 3\n")
    assert _verified(run) is False


def test_feedback_after_the_verify_must_be_read_first(run):
    from maid_runner.orchestration.child_outcome import take_back_outcome
    from maid_runner.orchestration.implementation import tell_implementer

    assert _finish(run) is True

    tell_implementer(run.owner, SLUG, "Name the number")

    assert _verified(run) is False
    with pytest.raises(ValueError, match="was not reviewed"):
        _finish(run)
    take_back_outcome(run.context(), SLUG)
    _implement(run, code_step({}))
    assert "Name the number" in run.prompts[-2]
    assert _finish(run) is True and _verified(run) is True


def _manifest(run):
    from maid_runner.orchestration.contract_comparison import read_contract

    return read_contract(run.path / MANIFEST)


def test_outcome_says_what_the_run_recorded(tmp_path, monkeypatch):
    tests = verdict_step(remarks=["Name it better"])
    verdict = code_verdict(remarks=["Use a constant"])
    for run in _open(tmp_path, monkeypatch, tests=tests, verdict=verdict):
        _finish(run)

        outcome = _outcome(run)
        assert "run r1" in outcome["summary"]
        for text in ("C0: C0 holds (proven by test_higher)", "C1: C1 holds"):
            assert text in outcome["summary"]
        assert "C2" not in outcome["summary"]  # It belongs to another child.
        notes = {
            (item["source"], item["severity"]): item["summary"]
            for item in outcome["review_notes"]
        }
        assert "Use a constant" in notes["code review", "advisory"]
        assert "Name it better" in notes["test review", "advisory"]
        assert "nothing that blocks" in notes["code review", "info"]
        commands = [item["command"] for item in outcome["validation"]]
        assert commands and all(isinstance(command, list) for command in commands)
        assert ["test", "--manifest", MANIFEST] in [item[-3:] for item in commands]
        assert not any("--packet" in item for item in commands)
        assert {item["status"] for item in outcome["validation"]} == {"passed"}
        assert outcome["lessons"] == []
        assert outcome["completed_at"].endswith("+00:00")


def test_commands_of_the_outcome_are_the_gates(run):
    from maid_runner.orchestration.code_review import passed_gates

    _finish(run)

    recorded = [shlex.join(item["command"]) for item in _outcome(run)["validation"]]
    assert recorded == passed_gates(run.context())


def test_folder_of_the_installed_maid_is_not_recorded(run):
    """It is in the home of the person, and the Outcome gets into the history of git."""
    from maid_runner.orchestration.code_review import passed_gates
    from maid_runner.orchestration.driver_commands import DriverSettings, maid_command

    settings = DriverSettings()
    words = maid_command(settings, "test")
    assert words[0].startswith("/")
    context = replace(run.context(), driver=settings)
    for command in (words, (f"{words[0]}-more", "test")):
        run.owner.record_intent("command", {"purpose": f"gate {shlex.join(command)}"})
        run.owner.record_result("command", {"outcome": "completed", "exit_code": 0})

    assert passed_gates(context)[-2:] == ["maid test", f"{words[0]}-more test"]


def test_settled_changes_become_lessons_and_accepted_criteria_are_named(run):
    from maid_runner.orchestration import contract_change, hardening, locked_tests

    owner = run.owner
    kind = locked_tests.ChangeKind.TIGHTENED
    changed = locked_tests.ChangedTest(TEST, kind, "It missed zero", "@@ x")
    contract = contract_change.ContractChangeRecord(
        SLUG, settled=("It needs a number",), remarks=("Say why",)
    )
    tests = locked_tests.LockedTestsRecord(
        SLUG, settled=(changed,), remarks=("Too long",)
    )
    contract_change._save(owner, contract)
    locked_tests._save(owner, tests)
    record = run.record()
    links = tuple(link for link in record.links if link.criterion == "C0")
    hardening.save_hardening(owner, replace(record, links=links, accepted=("C1",)))

    _finish(run)

    outcome = _outcome(run)
    assert "C1: C1 holds (accepted without a test)" in outcome["summary"]
    assert outcome["lessons"] == [
        {"lesson_type": "contract-gap", "summary": "It needs a number"},
        {
            "lesson_type": "locked-test-tightened",
            "summary": "It missed zero",
            "paths": [TEST],
        },
    ]
    notes = [(item["source"], item["summary"]) for item in outcome["review_notes"]]
    assert ("contract review", "Say why") in notes
    assert ("test review", "Too long") in notes


def test_outcome_with_everything_in_it_is_valid(run):
    """Otherwise the final verify fails for ever, and nobody could help."""
    from maid_runner.core.manifest import validate_manifest_schema
    from maid_runner.orchestration import contract_change, implementation, locked_tests
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import AgentSettings

    owner = run.owner
    kind = locked_tests.ChangeKind.EQUIVALENT
    changed = locked_tests.ChangedTest(TEST, kind, " ", "@@ x")
    record = locked_tests.LockedTestsRecord(SLUG, settled=(changed,), remarks=("",))
    locked_tests._save(owner, record)
    contract = contract_change.ContractChangeRecord(SLUG, settled=("One\x85two",))
    contract_change._save(owner, contract)
    notes = ("One\x85two \u2028 three\x1b", "")
    implementation._save(owner, replace(_work(run), notes=notes))
    roles = dict(run.context().agents.roles)
    role = AgentRole.IMPLEMENTER
    roles[role] = replace(roles[role], model="model-1", effort="high")

    assert _finish(run, agents=AgentSettings(roles)) is True

    manifest = _manifest(run)
    assert validate_manifest_schema(manifest) == []
    texts = [item["summary"] for item in manifest["outcome"]["lessons"]]
    assert texts == ["One two", "The reviewer gave no reason."]


def test_model_that_nobody_chose_is_not_named(run):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import AgentSettings, RoleSettings

    roles = {role: RoleSettings("scripted") for role in AgentRole}

    _finish(run, agents=AgentSettings(roles))

    assert "agent" not in _outcome(run)


def test_notes_and_the_model_of_the_implementer_are_named(run):
    from maid_runner.orchestration import implementation
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import AgentSettings

    # An agent can answer with half of a character, which no file can hold.
    notes = ("Zero is \udc00 allowed", " ")
    implementation._save(run.owner, replace(_work(run), notes=notes))
    roles = dict(run.context().agents.roles)
    role = AgentRole.IMPLEMENTER
    roles[role] = replace(roles[role], model="model-1", effort="high")

    assert _finish(run, agents=AgentSettings(roles)) is True

    outcome = _outcome(run)
    said = [i["summary"] for i in outcome["review_notes"] if i["source"] == role.value]
    assert said == ["Zero is ? allowed"]
    assert outcome["agent"] == {
        "model": "model-1",
        "client": roles[role].agent,
        "reasoning_effort": "high",
    }


@pytest.mark.parametrize("end", ["", "# the end", "\n\n"])
def test_outcome_fits_behind_every_end_of_a_manifest(run, end):
    text = run.read(MANIFEST).rstrip("\n") + end
    run.write(MANIFEST, text)
    _judged_again(run)

    assert _finish(run) is True

    assert run.read(MANIFEST).startswith(text) and _outcome(run) is not None
    _take_back(run)
    assert run.read(MANIFEST) == text


def test_manifest_without_room_for_an_outcome_is_left_alone(run):
    text = json.dumps(_manifest(run))
    run.write(MANIFEST, text)
    _judged_again(run)

    reason, detail = _blocked(run)

    assert reason == "environment" and MANIFEST in detail
    assert run.read(MANIFEST) == text and _verified(run) is False
    assert (_record(run).contract, _record(run).others) == (None, "")

    # It says so again, and accuses nobody of a change.
    assert _blocked(run) == (reason, detail)


def _judged_again(run):
    from maid_runner.orchestration.code_review import review_code
    from maid_runner.orchestration.implementation import implement_child

    run.cli.plan(code_verdict())
    implement_child(run.context(), SLUG)
    review_code(run.context(), SLUG)


# --- The final verify fails ----------------------------------------------------


def test_failed_verify_returns_to_the_implementer_without_the_outcome(run):
    before = run.read(MANIFEST)
    run.answers["verify"] = {
        "sh": FINAL.format(log=shlex.quote(str(run.log)), then="exit 1"),
        "packet": '{"diagnostics": ["E999 the lock is stale"]}',
    }

    assert _finish(run) is False

    assert run.read(MANIFEST) == before and _verified(run) is False
    assert "E999 the lock is stale" in _work(run).problems
    record = _record(run)
    assert (record.failures, record.outcome, record.plain) == (1, None, "")
    assert record.problems == _work(run).problems
    # Everything starts again with the next answer, and the new Outcome is another one.
    del run.answers["verify"]
    _implement(run, code_step({CODE: f"{GOOD[CODE]}# more\n"}))
    assert _finish(run) is True and _outcome(run) is not None
    assert _record(run).failures == 1 and _record(run).problems == ""


@pytest.mark.parametrize("command", ["learn", "verify"])
def test_command_that_writes_files_makes_the_end_fail(run, command):
    _final(run, f"echo '# more' >> {CODE}")
    if command == "learn":
        run.answers["learn"] = run.answers.pop("verify")
        run.answers["learn"]["sh"] = f"echo '# more' >> {CODE}"

    assert _finish(run) is False

    assert "changed files" in _work(run).problems and _outcome(run) is None


def test_end_that_fails_again_and_again_needs_the_person(run):
    from maid_runner.orchestration.child_outcome import grant_ends

    _final(run, "echo broken; exit 1")
    limits = {"attempts_per_gate": 2}
    assert _finish(run, limits=limits) is False
    _implement(run, code_step({}))

    reason, detail = _blocked(run, limits=limits)

    assert reason == "attempts_exhausted" and "2 times" in detail
    assert _outcome(run) is None and _record(run).given_up is not None
    assert _blocked(run, limits=limits)[0] == "attempts_exhausted"
    grant_ends(run.owner, SLUG)
    record = _record(run)
    assert (record.failures, record.given_up) == (0, None)
    _implement(run, code_step({}))
    assert _finish(run, limits=limits) is False


def test_failed_end_without_words_lets_the_gates_judge_first(run):
    """For example after a hook that formatted the code."""
    from maid_runner.orchestration.child_outcome import send_back

    assert _finish(run) is True
    run.write(CODE, f"{GOOD[CODE]}# formatted\n")

    send_back(run.context(), SLUG, "")

    assert _outcome(run) is None and _record(run).failures == 1
    sessions = len(run.roles)
    _judged_again(run)
    assert run.roles[sessions:] == ["implementation_reviewer"]
    assert _finish(run) is True


def test_failed_end_can_be_about_a_test(run):
    from maid_runner.orchestration.child_outcome import send_back

    _finish(run)

    send_back(run.context(), SLUG, "Zero is lost", "The test has no type")

    work = _work(run)
    assert (work.problems, work.test_claim) == ("Zero is lost", "The test has no type")
    problems = _record(run).problems
    assert "Zero is lost" in problems and "The test has no type" in problems


def test_other_format_of_the_manifest_is_verified_once_more(run):
    from maid_runner.orchestration.child_outcome import verify_format

    assert verify_format(run.context(), SLUG) is False
    plain = run.read(MANIFEST)
    _finish(run)
    written = run.read(MANIFEST)
    run.write(MANIFEST, json.dumps(_manifest(run)))
    assert _verified(run) is False

    assert verify_format(run.context(), SLUG) is True

    assert _verified(run) is True and _finish(run) is True
    # The lock is also a file that a formatter may write in another way.
    path = LOCK.format(SLUG)
    lock = run.read(path)
    run.write(path, json.dumps(json.loads(lock), indent=1))
    assert verify_format(run.context(), SLUG) is True and _verified(run) is True
    for text in (json.dumps({**json.loads(lock), "more": 1}), "{"):
        run.write(path, text)
        assert verify_format(run.context(), SLUG) is False
    run.write(path, lock)
    _final(run, "exit 1")
    assert verify_format(run.context(), SLUG) is False
    _final(run, f"echo '# more' >> {CODE}")
    assert verify_format(run.context(), SLUG) is False
    run.write(CODE, GOOD[CODE])
    del run.answers["verify"]
    for text in (written.replace("goal: ", "goal: Not "), "goal: ["):
        run.write(MANIFEST, text)
        assert verify_format(run.context(), SLUG) is False
    assert _verified(run) is False
    run.write(MANIFEST, written)
    _take_back(run)
    assert run.read(MANIFEST) == plain


@pytest.mark.parametrize("change", ["code", "new file", "feedback"])
def test_format_does_not_excuse_what_nobody_judged(run, change):
    from maid_runner.orchestration.child_outcome import verify_format
    from maid_runner.orchestration.implementation import tell_implementer

    _finish(run)
    run.write(MANIFEST, json.dumps(_manifest(run)))
    if change == "feedback":
        tell_implementer(run.owner, SLUG, "Name the number")
    else:
        path = CODE if change == "code" else "more.py"
        run.write(path, "def higher() -> int:\n    return 3\n")
    count = len(run.commands)

    assert verify_format(run.context(), SLUG) is False

    assert _verified(run) is False and len(run.commands) == count


# --- Interruptions -------------------------------------------------------------


def test_verify_that_cannot_judge_is_repeated(run):
    before = run.read(MANIFEST)
    _final(run, "exit 7")

    reason, _ = _blocked(run)

    assert reason == "environment" and _record(run).failures == 0
    first = _outcome(run)
    assert first is not None and _verified(run) is False
    del run.answers["verify"]
    assert _finish(run) is True
    # It was written again, and not a second time below the first.
    assert run.read(MANIFEST).count("\noutcome:") == 1
    _take_back(run)
    assert run.read(MANIFEST) == before and _reviewed(run) is True
    assert _record(run).verified == ""


@pytest.mark.parametrize("moment", ["before", "after"])
def test_kill_leaves_an_outcome_that_can_be_taken_back(run, monkeypatch, moment):
    from maid_runner.orchestration import child_outcome

    def killed(*_):
        raise KeyboardInterrupt

    before = run.read(MANIFEST)
    with monkeypatch.context() as patch:
        # Before or after the manifest is written.
        name = "read_contract" if moment == "after" else "Path.write_bytes"
        real, calls = child_outcome.read_contract, []

        def second(path):
            calls.append(path)
            return real(path) if len(calls) == 1 else killed()

        if moment == "after":
            patch.setattr(child_outcome, name, second)
        else:
            patch.setattr("pathlib.Path.write_bytes", killed)
        with pytest.raises(KeyboardInterrupt):
            _finish(run)
    assert (_outcome(run) is not None) is (moment == "after")

    _take_back(run)

    assert run.read(MANIFEST) == before and _reviewed(run) is True
    assert _finish(run) is True


def test_outcome_is_known_before_it_is_in_the_manifest(run, monkeypatch):
    from maid_runner.orchestration import child_outcome

    def killed(owner, record):
        if record.outcome is not None:
            raise KeyboardInterrupt

    before = run.read(MANIFEST)
    monkeypatch.setattr(child_outcome, "_save", killed)

    with pytest.raises(KeyboardInterrupt):
        _finish(run)

    assert run.read(MANIFEST) == before


def test_change_of_the_manifest_below_an_outcome_is_not_lost(run):
    _finish(run)
    changed = run.read(MANIFEST).replace("goal: ", "goal: Not ")
    run.write(MANIFEST, changed)

    reason, detail = _blocked(run)

    assert reason == "scope_violation" and MANIFEST in detail
    assert run.read(MANIFEST) == changed
    run.write(MANIFEST, "goal: [")
    assert _blocked(run)[0] == "scope_violation"
    # Without an Outcome there is nothing to take back.
    run.write(MANIFEST, "goal: Another\n")
    _take_back(run)
    assert run.read(MANIFEST) == "goal: Another\n"


# --- The index -----------------------------------------------------------------


def test_index_that_git_would_see_is_not_refreshed(run):
    run.answers["learn"] = {"write": {".maid/outcomes.json": "{}"}}
    run.write(".gitignore", ".maid/plan-locks/\n__pycache__/\n")
    git(run.path, "add", ".gitignore")
    git(run.path, "commit", "-q", "-m", "less ignored", "--", ".gitignore")
    _judged_again(run)

    assert _finish(run) is True

    assert "does not ignore" in _record(run).index_problem
    assert run.read(".maid/outcomes.json") is None


def test_index_that_git_would_see_is_gone_after_a_stop(run):
    from maid_runner.orchestration.run_session import RunStoppedError

    index = run.path / ".maid/outcomes.json"
    run.answers["learn"] = {"sh": "echo '{}' > .maid/outcomes.json; sleep 20"}
    run.write(".gitignore", ".maid/plan-locks/\n__pycache__/\n")
    git(run.path, "add", ".gitignore")
    git(run.path, "commit", "-q", "-m", "less ignored", "--", ".gitignore")
    _judged_again(run)

    with pytest.raises(RunStoppedError):
        _finish(run, should_stop=index.exists)

    assert not index.exists()


def test_index_whose_processes_may_still_run_blocks(run, monkeypatch):
    from maid_runner.orchestration import child_outcome
    from maid_runner.orchestration.run_model import BlockReason
    from maid_runner.orchestration.run_session import RunBlockedError

    def left(context, *_):
        context.owner.record_intent("command", {})
        raise RunBlockedError(BlockReason.ENVIRONMENT, "processes may still run")

    monkeypatch.setattr(child_outcome, "run_command", left)

    assert _blocked(run) == ("environment", "processes may still run")


@pytest.mark.parametrize("way", ["fails", "takes too long"])
def test_index_that_cannot_be_refreshed_is_only_reported(run, monkeypatch, way):
    from maid_runner.orchestration import child_outcome
    from maid_runner.orchestration.run_model import BlockReason
    from maid_runner.orchestration.run_session import RunBlockedError

    def timed_out(*_):
        raise RunBlockedError(BlockReason.ENVIRONMENT, "no index today")

    if way == "fails":
        run.answers["learn"] = {"exit": 1, "print": "no index today"}
    else:
        monkeypatch.setattr(child_outcome, "run_command", timed_out)

    assert _finish(run) is True

    record = _record(run)
    assert "no index today" in record.index_problem


def test_stop_during_the_index_is_no_problem_of_the_index(run):
    from maid_runner.orchestration.run_session import RunStoppedError

    run.answers["learn"] = {"sh": "sleep 20"}
    with pytest.raises(RunStoppedError):
        _finish(run, should_stop=lambda: True)

    del run.answers["learn"]
    assert _record(run).index_problem == "" and _finish(run) is True


def test_limit_of_the_run_counts_for_the_index_too(run, monkeypatch):
    from maid_runner.orchestration import child_outcome
    from maid_runner.orchestration.run_model import BlockReason
    from maid_runner.orchestration.run_session import RunBlockedError

    def refused(*_):
        raise RunBlockedError(BlockReason.BUDGET_EXHAUSTED, "too long")

    monkeypatch.setattr(child_outcome, "run_command", refused)

    assert _blocked(run)[0] == "budget_exhausted"


# --- What it refuses -----------------------------------------------------------


def test_only_reviewed_code_of_a_running_child_gets_an_outcome(run):
    from maid_runner.orchestration.run_model import RunPosition, RunState
    from maid_runner.orchestration.run_store import RunStoreError

    before = run.read(MANIFEST)
    run.write(CODE, "def higher() -> int:\n    return 3\n")
    with pytest.raises(ValueError, match="not reviewed"):
        _finish(run)
    run.write(CODE, GOOD[CODE])
    intent = run.owner.record_intent("session", {})
    with pytest.raises(RunStoreError, match="session"):
        _finish(run)
    run.owner.record_result(intent.step, {})
    run.owner.save_position(RunPosition(RunState.DRAFTING))
    with pytest.raises(ValueError, match="not running"):
        _finish(run)
    assert run.read(MANIFEST) == before


def test_damaged_record_is_an_error(run):
    from maid_runner.orchestration.child_outcome import load_outcome
    from maid_runner.orchestration.run_store import RunStoreError

    run.owner.save_file(f"outcome/{SLUG}.json", b'{"slug": "x"}')

    with pytest.raises(RunStoreError, match="outcome"):
        load_outcome(run.owner.store, "r1", SLUG)


def test_final_verify_says_what_failed(run):
    from maid_runner.orchestration.implementation import verify_afresh

    assert verify_afresh(run.context()) is None
    _final(run, "echo it is broken; exit 1")

    assert "it is broken" in verify_afresh(run.context())
