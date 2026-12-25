"""Behavioral contract for sessions and commands of a run (136-08)."""

from __future__ import annotations

import json
import sys

import pytest

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_harness import git, open_run

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

SCHEMA = {"type": "object", "properties": {"ok": {"const": True}}, "required": ["ok"]}
GOOD = {"ok": True}


@pytest.fixture
def run(tmp_path, monkeypatch):
    yield from open_run(tmp_path, monkeypatch)


def test_task_allows_nothing_and_starts_afresh_unless_told(run):
    from dataclasses import FrozenInstanceError

    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.run_session import RunContext, SessionTask
    from maid_runner.orchestration.session_changes import Allowance

    task = SessionTask(role=AgentRole.PLANNER, prompt="Plan.", result_schema=SCHEMA)
    context = RunContext(
        owner=run.owner,
        workspace=run.workspace,
        agents=run.context().agents,
        adapters={},
        driver=run.context().driver,
        limits=run.context().limits,
    )

    assert task.allowance == Allowance()
    assert (task.resume_session, task.active_manifest) == (None, None)
    assert context.should_stop is None
    with pytest.raises(FrozenInstanceError):
        task.prompt = "x"


def _session(run, *steps, role="IMPLEMENTER", allowed=("app.py",), **options):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.run_session import SessionTask, run_session
    from maid_runner.orchestration.session_changes import Allowance

    run.cli.plan(*steps)
    task = SessionTask(
        AgentRole[role],
        "Do the step.",
        SCHEMA,
        Allowance(frozenset(allowed)),
        active_manifest="manifests/a.manifest.yaml",
    )
    return run_session(run.context(**options), task)


def _blocked(run, *steps, **options):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as raised:
        _session(run, *steps, **options)
    assert raised.value.detail in str(raised.value)
    return raised.value.reason.value, raised.value.detail


def _events(run, kind=None):
    events = run.owner.store.events("r1")
    return [event for event in events if kind in (None, event.kind.value)]


def test_session_with_allowed_changes_is_returned_and_recorded(run):
    session = _session(run, scripted_step(GOOD, write={"app.py": "two\n"}))

    assert (session.outcome.value, session.result) == ("completed", GOOD)
    (call,) = run.cli.calls
    assert (call["directory"], call["prompt"]) == (str(run.path), "Do the step.")
    assert "implementer-model" in call["arguments"]
    assert call["environment"]["MAID_ACTIVE_MANIFEST"] == "manifests/a.manifest.yaml"
    intent, result = _events(run)
    assert (intent.step, intent.data) == (
        "session",
        {
            "role": "implementer",
            "agent": "scripted",
            "requested_model": "implementer-model",
            "requested_effort": None,
            "resumes": None,
        },
    )
    expected = {
        "outcome": "completed",
        "error": None,
        "result": GOOD,
        "session_id": "session-1",
        "reported_model": "scripted-1",
        "turns": 3,
        "reported_cost": 0.25,
        "changed": ["app.py"],
        "forbidden": [],
        "guarded": [],
    }
    assert {key: result.data[key] for key in expected} == expected
    assert result.data["duration_seconds"] > 0
    prompt = run.owner.store.read_file("r1", f"sessions/{intent.sequence:04}/prompt.md")
    assert prompt == b"Do the step."


@pytest.mark.parametrize("can_resume", [True, False])
def test_forbidden_change_goes_back_to_the_writer_once(run, can_resume):
    first = scripted_step(GOOD, write={"app.py": "two\n", "extra.py": "x\n"})
    second = scripted_step(GOOD, delete=["extra.py"])

    session = _session(run, first, second, can_resume=can_resume)

    assert session.result == GOOD
    assert (run.path / "app.py").read_text() == "two\n"
    correction = run.cli.calls[1]
    assert "extra.py" in correction["prompt"] and "app.py" not in correction["prompt"]
    resumed = [event.data["resumes"] for event in _events(run, "intent")]
    assert resumed == [None, "session-1" if can_resume else None]
    # Without resuming, the new session must be told the step again.
    assert ("session-1" in correction["arguments"]) is can_resume
    assert ("Do the step." in correction["prompt"]) is not can_resume


def test_repeated_violation_blocks_and_nothing_is_repaired(run):
    first = scripted_step(GOOD, write={"extra.py": "x\n"})

    reason, detail = _blocked(run, first, scripted_step(GOOD))

    assert (reason, "extra.py" in detail) == ("scope_violation", True)
    assert (run.path / "extra.py").exists()
    assert len(run.cli.calls) == len(_events(run, "result")) == 2


def test_change_by_a_reviewer_blocks_at_once(run):
    step = scripted_step(GOOD, write={"app.py": "two\n"})

    # Also if the caller allowed it by mistake.
    reason, detail = _blocked(run, step, role="PLAN_REVIEWER", allowed=("app.py",))

    assert (reason, "app.py" in detail) == ("scope_violation", True)
    assert len(run.cli.calls) == 1


@pytest.mark.parametrize("outcome", ["completed", "failed"])
def test_guarded_change_blocks_at_once(run, outcome):
    step = scripted_step(GOOD, outcome=outcome, run=[["git", "add", "app.py"]])
    step["write"] = {"app.py": "two\n"}

    reason, detail = _blocked(run, step)

    assert (reason, "index" in detail) == ("scope_violation", True)
    assert _events(run)[-1].data["guarded"] == ["index"]
    assert len(run.cli.calls) == 1


def test_forbidden_change_of_a_failed_session_is_not_lost(run):
    step = scripted_step(outcome="usage_limit", write={"extra.py": "x\n"})

    reason, detail = _blocked(run, step)

    assert (reason, "extra.py" in detail) == ("scope_violation", True)
    assert len(_events(run, "result")) == 1


def test_changed_approval_record_blocks(run):
    run.owner.save_file("approval.json", b"{}")
    record = run.path.parent.parent / "project/.git/maid-runs/r1/approval.json"
    assert record.read_bytes() == b"{}"

    reason, detail = _blocked(run, scripted_step(GOOD, write={str(record): "x"}))

    assert (reason, "approval" in detail) == ("scope_violation", True)


def test_invalid_result_is_asked_for_again_once(run):
    bad = scripted_step({"ok": False})

    assert _session(run, bad, scripted_step(GOOD)).result == GOOD
    reason, detail = _blocked(run, bad, bad)

    assert reason == "agent_unavailable"
    assert "result" in detail
    assert len(run.cli.calls) == 4


@pytest.mark.parametrize("can_resume", [True, False])
def test_reviewer_is_asked_again_in_a_fresh_session(run, can_resume):
    steps = scripted_step({"ok": False}), scripted_step(GOOD)

    session = _session(
        run, *steps, role="PLAN_REVIEWER", allowed=(), can_resume=can_resume
    )

    assert session.result == GOOD
    second = run.cli.calls[1]
    assert "--resume" not in second["arguments"] and "Do the step." in second["prompt"]
    # A reviewer has nothing to undo.
    assert "Undo" not in second["prompt"]


def test_a_wrong_result_and_a_wrong_change_are_each_corrected(run):
    steps = (
        scripted_step({"ok": False}),
        scripted_step(GOOD, write={"extra.py": "x\n"}),
        scripted_step(GOOD, delete=["extra.py"]),
    )

    assert _session(run, *steps).result == GOOD


@pytest.mark.parametrize("outcome", ["usage_limit", "unavailable", "failed"])
def test_agent_that_cannot_work_blocks(run, outcome):
    step = scripted_step(outcome=outcome)

    reason, detail = _blocked(run, step)

    assert (reason, outcome in detail) == ("agent_unavailable", True)


def test_session_over_its_time_blocks(run):
    reason, detail = _blocked(run, scripted_step(hang=True), minutes=0.02)

    assert (reason, "timed_out" in detail) == ("agent_unavailable", True)
    assert not run.cli.end_detached_child()


def test_text_that_is_not_unicode_does_not_stop_the_driver(run):
    name = "odd-\udcff.py"  # How Python spells the byte 0xff in a file name.
    bad = {**GOOD, "note": "half a pair \ud800"}

    session = _session(
        run,
        scripted_step(GOOD, run=[["touch", name]]),
        scripted_step(bad, delete=[name]),
        scripted_step(GOOD),
    )

    assert session.result == GOOD
    prompts = [call["prompt"] for call in run.cli.calls]
    assert "odd-\\udcff.py" in prompts[1]
    assert "Unicode" in prompts[2]

    step = scripted_step(GOOD, run=[["touch", name]])
    reason, detail = _blocked(run, step, step)
    assert (reason, "odd-\\udcff.py" in detail) == ("scope_violation", True)


def test_values_of_a_cli_that_cannot_be_used_are_dropped(run):
    step = scripted_step(GOOD)
    step["stdout"] = (
        step["stdout"].replace('"session-1"', '"-x"').replace("0.25", "NaN")
    )

    session = _session(run, step)

    assert (session.session_id, session.reported_cost) == (None, None)
    assert _events(run)[-1].data["reported_cost"] is None


def test_unknown_agent_blocks(run):
    reason, detail = _blocked(run, adapters={})

    assert (reason, "scripted" in detail) == ("agent_unavailable", True)
    assert _events(run) == []


def test_session_whose_end_is_not_proven_leaves_its_step_open(run):
    reason, detail = _blocked(run, scripted_step(GOOD, kill_supervisor=True))

    assert (reason, "may still run" in detail) == ("environment", True)
    assert str(run.path) in detail and "End them" in detail
    assert run.owner.store.pending_intent("r1").step == "session"


def test_nothing_starts_while_a_step_is_open(run):
    from maid_runner.orchestration.run_store import RunStoreError

    _blocked(run, scripted_step(GOOD, kill_supervisor=True))

    with pytest.raises(RunStoreError, match="session"):
        _session(run, scripted_step(GOOD))
    with pytest.raises(RunStoreError, match="session"):
        _command(run, "echo ran > ran.txt")
    assert len(run.cli.calls) == 1 and not (run.path / "ran.txt").exists()

    run.owner.record_result("session", {"outcome": "interrupted"})
    assert _session(run, scripted_step(GOOD)).result == GOOD


def test_worktree_that_cannot_be_read_blocks_before_a_session(run):
    (run.path / ".git").rename(run.path / "moved")

    reason, _ = _blocked(run, scripted_step(GOOD))

    assert (reason, run.cli.calls, _events(run)) == ("environment", [], [])


def test_stop_request_is_not_a_block(run):
    from maid_runner.orchestration.run_session import RunStoppedError

    with pytest.raises(RunStoppedError):
        _session(run, scripted_step(hang=True), should_stop=lambda: run.cli.is_hanging)

    assert _events(run)[-1].data["outcome"] == "stopped"
    assert run.state == "drafting"


@pytest.mark.parametrize(
    "limits, shown",
    [
        ({"max_sessions": 2}, "2 sessions"),
        ({"max_reported_cost": 0.5}, "0.50"),
    ],
)
def test_limit_blocks_before_the_next_session(run, limits, shown):
    for _ in range(2):
        _session(run, scripted_step(GOOD), limits=limits)

    reason, detail = _blocked(run, scripted_step(GOOD), limits=limits)

    assert (reason, shown in detail) == ("budget_exhausted", True)
    assert len(run.cli.calls) == 2


def test_limits_count_corrections_and_unknown_cost_is_not_a_number(run):
    first = scripted_step(GOOD, write={"extra.py": "x\n"})
    unknown = json.loads(first["stdout"])
    unknown["reported_cost"] = None
    first["stdout"] = json.dumps(unknown)

    reason, _ = _blocked(run, first, limits={"max_sessions": 1})

    assert reason == "budget_exhausted"
    assert len(run.cli.calls) == 1


def test_time_limit_counts_only_the_time_of_steps(run):
    limits = {"max_minutes": 20}
    # An interrupted step has no duration, and the person can be away for days.
    for step, result in (
        ("command", {"duration_seconds": 660.0}),
        ("session", {"outcome": "interrupted"}),
        ("preflight", {"duration_seconds": 539.0}),
    ):
        run.owner.record_intent(step)
        run.owner.record_result(step, result)
    _command(run, "sleep 1.1", limits=limits)

    reason, detail = _blocked(run, scripted_step(GOOD), limits=limits)

    assert (reason, "20 minutes" in detail) == ("budget_exhausted", True)
    assert run.cli.calls == []


# --- Commands ----------------------------------------------------------------


def _command(run, source, **options):
    from maid_runner.orchestration.run_session import run_command

    return run_command(run.context(**options), "check it", ("sh", "-c", source))


def test_command_runs_in_the_worktree_and_is_recorded(run):
    record, output = _command(run, "pwd; echo wrong >&2; exit 3")

    assert (record.exit_code, record.passed) == (3, False)
    assert output == f"{run.path}\nwrong\n"
    intent, result = _events(run)
    assert (intent.step, intent.data["purpose"]) == ("command", "check it")
    assert intent.data["command"] == ["sh", "-c", "pwd; echo wrong >&2; exit 3"]
    assert (result.data["outcome"], result.data["exit_code"]) == ("completed", 3)
    kept = run.owner.store.read_file("r1", f"gates/{intent.sequence:04}/output.txt")
    assert kept.decode() == f"{run.path}\n"


def test_command_that_does_not_finish_is_not_a_failed_check(run):
    from maid_runner.orchestration.driver_commands import DriverSettings
    from maid_runner.orchestration.run_session import (
        RunBlockedError,
        RunStoppedError,
        run_command,
    )

    with pytest.raises(RunBlockedError, match="timed_out") as raised:
        _command(run, "sleep 60", driver=DriverSettings(command_minutes=0.005))
    assert raised.value.reason.value == "environment"
    with pytest.raises(RunBlockedError, match="missing-tool"):
        run_command(run.context(), "check it", ("missing-tool",))
    with pytest.raises(RunStoppedError):
        _command(run, "sleep 60", should_stop=lambda: True)


def test_command_whose_end_is_not_proven_leaves_its_step_open(run):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError, match="may still run") as raised:
        _command(run, "sleep 1 & kill -9 $PPID")

    assert raised.value.reason.value == "environment"
    assert str(run.path) in raised.value.detail
    assert run.owner.store.pending_intent("r1").step == "command"


def test_command_that_locks_its_output_blocks(run):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError, match="environment: the output"):
        _command(run, "echo out; chmod 000 /proc/self/fd/1")

    assert _events(run)[-1].data["exit_code"] == 0


def test_limit_blocks_a_command_too(run):
    from maid_runner.orchestration.run_session import RunBlockedError

    _session(run, scripted_step(GOOD))

    with pytest.raises(RunBlockedError, match="budget_exhausted"):
        _command(run, "echo ran > ran.txt", limits={"max_sessions": 1})
    assert not (run.path / "ran.txt").exists()


# --- After an interruption ----------------------------------------------------


def test_changes_of_the_last_session_can_be_found_later(run):
    from maid_runner.orchestration.run_session import last_session_changes

    context = run.context()
    assert last_session_changes(context) is None
    _blocked(
        run,
        scripted_step(GOOD, write={"app.py": "two\n", "extra.py": "x\n"}),
        scripted_step(GOOD),
    )
    git(run.path, "add", "app.py")

    changes = last_session_changes(context)

    assert (changes.changed, changes.forbidden) == (
        ("app.py", "extra.py"),
        ("extra.py",),
    )
    assert [item.value for item in changes.guarded] == ["index"]
    git(run.path, "reset", "-q")
    (run.path / "extra.py").unlink()
    after = last_session_changes(context)
    assert (after.forbidden, after.guarded) == ((), ())


def test_later_comparison_starts_from_the_last_session(run):
    from maid_runner.orchestration.run_session import last_session_changes

    first = scripted_step(GOOD, write={"app.py": "two\n"})
    second = scripted_step(GOOD, write={"tests/a.py": "x\n"})
    _session(run, first)
    _session(run, second, allowed=["tests/a.py"])

    changes = last_session_changes(run.context())

    assert (changes.changed, changes.forbidden) == (("tests/a.py",), ())


def test_violation_that_was_not_corrected_blocks_the_next_session(run):
    bad = scripted_step(GOOD, write={"app.py": "two\n", "extra.py": "x\n"})

    # The limit ends the run before the correction, and hides why it was needed.
    reason, _ = _blocked(run, bad, limits={"max_sessions": 1})
    assert reason == "budget_exhausted"

    for _ in range(2):
        reason, detail = _blocked(run, scripted_step(GOOD))
        assert (reason, "extra.py" in detail) == ("scope_violation", True)
        assert "app.py" not in detail
    assert len(run.cli.calls) == 1
    (run.path / "extra.py").unlink()
    (run.path / "app.py").write_text("by the person\n")
    assert _session(run, scripted_step(GOOD)).result == GOOD


def test_guarded_change_blocks_until_it_is_taken_back(run):
    step = scripted_step(GOOD, write={"app.py": "two\n"}, run=[["git", "add", "."]])
    _blocked(run, step)

    reason, detail = _blocked(run, scripted_step(GOOD))

    assert (reason, "index" in detail) == ("scope_violation", True)
    git(run.path, "reset", "-q")
    assert _session(run, scripted_step(GOOD)).result == GOOD


def test_violation_is_known_if_the_correction_never_started(run):
    from maid_runner.orchestration.run_session import last_session_changes

    bad = scripted_step(GOOD, write={"extra.py": "x\n"})
    _blocked(run, bad, limits={"max_sessions": 1})
    run.owner.record_intent("session", {})

    assert last_session_changes(run.context()).forbidden == ("extra.py",)


def test_state_before_a_session_is_stored_before_its_agent_starts(run):
    from maid_runner.orchestration.run_session import last_session_changes

    _blocked(run, scripted_step(GOOD, write={"extra.py": "x\n"}, kill_supervisor=True))

    assert last_session_changes(run.context()).forbidden == ("extra.py",)


@pytest.mark.parametrize("content", [b"x", b"[]", b"{}", b'{"files": {}}'])
def test_damaged_state_is_reported(run, content):
    from maid_runner.orchestration.run_session import last_session_changes
    from maid_runner.orchestration.run_store import RunStoreError

    _session(run, scripted_step(GOOD))
    sequence = _events(run, "intent")[-1].sequence
    run.owner.save_file(f"sessions/{sequence:04}/before.json", content)

    with pytest.raises(RunStoreError, match="before.json"):
        last_session_changes(run.context())


def test_session_that_never_started_has_no_changes(run):
    from maid_runner.orchestration.run_session import last_session_changes

    _session(run, scripted_step(GOOD))
    (run.path / "extra.py").write_text("by the person\n")
    run.owner.record_intent("session", {})

    assert last_session_changes(run.context()) is None


def test_new_draft_stays_allowed_when_changes_are_found_later(run):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.run_session import (
        SessionTask,
        last_session_changes,
        run_session,
    )
    from maid_runner.orchestration.session_changes import (
        WriteStep,
        allowed_changes,
    )

    draft = "manifests/drafts/new.manifest.yaml"
    run.cli.plan(scripted_step(GOOD, write={draft: "x\n"}))
    task = SessionTask(
        AgentRole.PLANNER, "Plan.", SCHEMA, allowed_changes(WriteStep.PLANNING)
    )
    run_session(run.context(), task)

    changes = last_session_changes(run.context())

    assert (changes.changed, changes.forbidden) == ((draft,), ())


# --- Folders in the run store --------------------------------------------------


def test_new_folder_is_private_and_used_once(run):
    from maid_runner.orchestration.run_store import RunOwner, RunStoreError

    assert isinstance(run.owner, RunOwner)
    folder = run.owner.new_folder("gates/0007")

    assert folder.is_dir() and folder.stat().st_mode & 0o077 == 0
    assert folder.parent.stat().st_mode & 0o077 == 0
    (folder / "output.txt").write_text("x")
    assert run.owner.store.read_file("r1", "gates/0007/output.txt") == b"x"
    for name in ("gates/0007", "../x", "events.jsonl/x", "a//b"):
        with pytest.raises(RunStoreError):
            run.owner.new_folder(name)


def test_folder_needs_ownership(tmp_path, monkeypatch):
    from maid_runner.orchestration.run_store import RunStore, RunStoreError

    store = RunStore(tmp_path / "runs")
    store.create("r2")
    with store.own("r2") as owner:
        pass
    with pytest.raises(RunStoreError):
        owner.new_folder("sessions/1")
