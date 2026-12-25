"""Behavioral contract for agent sessions, shown with the scripted agent (136-04)."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from .agent_contract import (
    RESULT,
    SCHEMA,
    AgentAdapterContract,
    FakeCli,
    ScriptedAgent,
    scripted_step,
)

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.orchestration.agent_session import AgentOutcome, AgentRole
except ModuleNotFoundError:
    pass

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="supervision needs Linux"
)


class TestScriptedAgent(AgentAdapterContract):
    executable = "scripted"

    def adapter(self):
        return ScriptedAgent()

    def step(self, behaviour, result=None):
        return {
            "success": lambda: scripted_step(result),
            "no_json": lambda: {"stdout": "I am done."},
            "usage_limit": lambda: scripted_step(
                outcome="usage_limit", exit_code=1, stderr="limit"
            ),
            "signed_out": lambda: scripted_step(outcome="unavailable", exit_code=1),
            "crash": lambda: {"stderr": "Traceback", "exit_code": 2},
        }[behaviour]()


def _request(**changes):
    from maid_runner.orchestration.agent_session import AgentRequest

    request = AgentRequest(
        role=AgentRole.IMPLEMENTER,
        prompt="Do it",
        working_directory=Path("."),
        result_schema=SCHEMA,
        timeout_seconds=30,
        model=None,
        effort=None,
        resume_session=None,
        active_manifest=None,
    )
    return replace(request, **changes)


@pytest.fixture
def cli(tmp_path, monkeypatch):
    return FakeCli(tmp_path, "scripted", monkeypatch)


def _run(tmp_path, adapter=None, record="record", **changes):
    from maid_runner.orchestration.agent_session import run_agent

    directory = tmp_path / record
    directory.mkdir()
    request = _request(working_directory=tmp_path, **changes)
    return run_agent(adapter or ScriptedAgent(), request, directory)


@linux_only
def test_session_keeps_what_the_agent_reported(tmp_path, cli):
    from maid_runner.orchestration.agent_session import AgentSession

    cli.plan(scripted_step(RESULT))

    session = _run(tmp_path, role=AgentRole.TEST_AUTHOR, model="big", effort="low")

    assert isinstance(session, AgentSession)
    assert session.role is AgentRole.TEST_AUTHOR
    assert (session.requested_model, session.requested_effort) == ("big", "low")
    assert session.outcome is AgentOutcome.COMPLETED
    assert (session.agent, session.turns) == ("scripted", 3)
    assert (session.reported_cost, session.reported_model) == (0.25, "scripted-1")
    assert session.duration_seconds > 0
    with pytest.raises(FrozenInstanceError):
        session.result = None


@linux_only
def test_unreported_values_stay_unknown(tmp_path, cli):
    cli.plan({"stdout": json.dumps({"outcome": "completed", "result": RESULT})})

    session = _run(tmp_path, model="wanted")

    assert session.outcome is AgentOutcome.COMPLETED
    assert session.session_id is session.reported_model is None
    assert session.turns is session.reported_cost is None


@linux_only
def test_relative_record_folder_is_that_of_the_caller(tmp_path, cli, monkeypatch):
    from maid_runner.orchestration.agent_session import run_agent

    caller = tmp_path / "caller"
    (caller / "record").mkdir(parents=True)
    monkeypatch.chdir(caller)
    cli.plan(scripted_step(RESULT))

    session = run_agent(
        ScriptedAgent(), _request(working_directory=tmp_path), Path("record")
    )

    assert session.outcome is AgentOutcome.COMPLETED
    # The CLI runs in another folder, so it needs the whole path of the schema.
    schema = str(caller / "record" / "schema.json")
    assert cli.calls[0]["arguments"] == ["--schema", schema]
    assert (caller / "record" / "stdout.txt").read_text()


@linux_only
def test_prompt_schema_and_output_are_kept_privately(tmp_path, cli):
    cli.plan(scripted_step(RESULT, stderr="warning\n"))

    umask = os.umask(0o022)
    try:
        _run(tmp_path, prompt="Long prompt\n")
    finally:
        os.umask(umask)

    record = tmp_path / "record"
    assert sorted(path.name for path in record.iterdir()) == [
        "prompt.md",
        "schema.json",
        "stderr.txt",
        "stdout.txt",
    ]
    assert (record / "prompt.md").read_text() == "Long prompt\n"
    assert json.loads((record / "schema.json").read_text()) == SCHEMA
    assert json.loads((record / "stdout.txt").read_text())["result"] == RESULT
    assert (record / "stderr.txt").read_text() == "warning\n"
    assert {path.stat().st_mode & 0o777 for path in record.iterdir()} == {0o600}
    assert cli.calls[0]["arguments"][:2] == ["--schema", str(record / "schema.json")]


@linux_only
def test_record_of_an_earlier_session_is_never_overwritten(tmp_path, cli):
    from maid_runner.orchestration.agent_session import run_agent

    cli.plan(scripted_step(RESULT), scripted_step(RESULT))
    _run(tmp_path, prompt="First")

    with pytest.raises(FileExistsError):
        run_agent(
            ScriptedAgent(),
            _request(prompt="Second", working_directory=tmp_path),
            tmp_path / "record",
        )

    assert (tmp_path / "record" / "prompt.md").read_text() == "First"
    assert len(cli.calls) == 1


@linux_only
def test_session_id_survives_a_timeout(tmp_path, cli):
    cli.plan(scripted_step(RESULT, hang=True))

    session = _run(tmp_path, timeout_seconds=3)

    assert cli.end_detached_child() is False
    assert session.outcome is AgentOutcome.TIMED_OUT
    assert (session.session_id, session.result) == ("session-1", None)
    assert "3 seconds" in session.error


@linux_only
def test_session_is_marked_and_only_writers_get_the_manifest(
    tmp_path, cli, monkeypatch
):
    from maid_runner.orchestration.agent_session import SESSION_MARKER

    monkeypatch.setenv("MAID_ACTIVE_MANIFEST", "manifests/inherited.manifest.yaml")
    manifest = "manifests/add-limit.manifest.yaml"
    cli.plan(*[scripted_step(RESULT)] * 3)

    _run(tmp_path, record="1", active_manifest=manifest)
    _run(tmp_path, record="2", active_manifest=manifest, role=AgentRole.TEST_REVIEWER)
    _run(tmp_path, record="3")

    seen = [
        (env.get(SESSION_MARKER), env.get("MAID_ACTIVE_MANIFEST"))
        for env in (call["environment"] for call in cli.calls)
    ]
    assert SESSION_MARKER == "MAID_RUN_SESSION"
    assert seen == [
        ("implementer", manifest),
        ("test_reviewer", None),
        ("implementer", None),
    ]


@linux_only
def test_adapter_can_change_the_environment_but_not_the_marker(
    tmp_path, cli, monkeypatch
):
    from maid_runner.orchestration.agent_session import AgentCommand

    class Changing(ScriptedAgent):
        def command(self, request, schema_path):
            return AgentCommand(
                arguments=("scripted",),
                environment={"ADDED": "1", "MAID_RUN_SESSION": "no"},
                removed_environment=("NESTED",),
            )

    monkeypatch.setenv("NESTED", "1")
    cli.plan(scripted_step(RESULT))

    _run(tmp_path, adapter=Changing())

    environment = cli.calls[0]["environment"]
    assert environment["ADDED"] == "1"
    assert "NESTED" not in environment
    assert environment["MAID_RUN_SESSION"] == "implementer"
    assert AgentCommand(("a",)).environment == {}
    assert AgentCommand(("a",)).removed_environment == ()


def test_unsupported_platform_makes_the_agent_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")

    session = _run(tmp_path)

    assert session.outcome is AgentOutcome.UNAVAILABLE
    assert "darwin" in session.error


@linux_only
@pytest.mark.parametrize(
    "reported, exit_code, expected",
    [
        ("completed", 1, "failed"),
        ("usage_limit", 1, "usage_limit"),
        ("usage_limit", 0, "usage_limit"),
        ("unavailable", 1, "unavailable"),
        ("invalid_result", 1, "invalid_result"),
    ],
)
def test_exit_code_only_overrules_a_completed_reply(
    tmp_path, cli, reported, exit_code, expected
):
    cli.plan(scripted_step(RESULT, outcome=reported, exit_code=exit_code))

    session = _run(tmp_path)

    assert session.outcome is AgentOutcome(expected)
    assert session.result is None


@linux_only
def test_timeout_overrules_what_the_agent_reported(tmp_path, cli):
    cli.plan(scripted_step(outcome="usage_limit", hang=True))

    session = _run(tmp_path, timeout_seconds=3)

    assert cli.end_detached_child() is False
    assert session.outcome is AgentOutcome.TIMED_OUT


@linux_only
def test_adapter_that_cannot_resume_refuses_before_it_starts(tmp_path, cli):
    adapter = ScriptedAgent(can_resume=False)
    cli.plan(scripted_step(RESULT), scripted_step(RESULT))

    with pytest.raises(ValueError, match="resume"):
        _run(tmp_path, adapter=adapter, resume_session="s1")

    assert cli.calls == []
    assert list((tmp_path / "record").iterdir()) == []
    session = _run(tmp_path, adapter=adapter, record="fresh")
    assert session.outcome is AgentOutcome.COMPLETED


@linux_only
def test_failure_without_a_reason_still_has_an_error(tmp_path, cli):
    cli.plan(scripted_step(outcome="usage_limit"))

    session = _run(tmp_path)

    assert session.outcome is AgentOutcome.USAGE_LIMIT
    assert session.error


def test_only_writing_roles_may_write_and_resume():
    writers = {AgentRole.PLANNER, AgentRole.TEST_AUTHOR, AgentRole.IMPLEMENTER}
    reviewers = {
        AgentRole.PLAN_REVIEWER,
        AgentRole.TEST_REVIEWER,
        AgentRole.IMPLEMENTATION_REVIEWER,
    }

    assert {role for role in AgentRole if role.may_write} == writers
    assert set(AgentRole) == writers | reviewers
    for role in AgentRole:
        assert _request(role=role).resume_session is None
        if role in writers:
            assert _request(role=role, resume_session="s1").resume_session == "s1"
        else:
            with pytest.raises(ValueError, match="fresh"):
                _request(role=role, resume_session="s1")


@pytest.mark.parametrize(
    "changes",
    [
        {"role": "implementer"},
        {"prompt": " \n"},
        {"prompt": None},
        {"model": "--dangerously-skip-permissions"},
        {"model": ""},
        {"effort": "-c"},
        {"effort": 3},
        {"resume_session": "--last"},
        {"resume_session": "a\0b"},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("inf")},
        {"result_schema": {"type": "no-such-type"}},
    ],
)
def test_unusable_request_is_refused(changes):
    assert _request().active_manifest is None
    with pytest.raises(ValueError):
        _request(**changes)


def test_adapter_interface_can_be_checked():
    from maid_runner.orchestration.agent_session import AgentAdapter

    adapter = ScriptedAgent()
    command = adapter.command(_request(model="big"), Path("s.json"))
    reply = adapter.read_reply(0, "", "")

    assert isinstance(adapter, AgentAdapter)
    both = (adapter, ScriptedAgent(can_resume=False))
    assert [each.can_resume for each in both] == [True, False]
    assert not isinstance("scripted", AgentAdapter)
    assert command.arguments[-2:] == ("--model", "big")
    assert reply.outcome is AgentOutcome.INVALID_RESULT


def test_outcomes_and_reply_defaults_are_fixed():
    from maid_runner.orchestration.agent_session import AgentReply

    reply = AgentReply(AgentOutcome.FAILED)

    assert (reply.outcome, reply.result) == (AgentOutcome.FAILED, None)
    assert (reply.session_id, reply.reported_model) == (None, None)
    assert (reply.turns, reply.reported_cost, reply.error) == (None, None, None)
    assert {
        AgentOutcome.COMPLETED,
        AgentOutcome.INVALID_RESULT,
        AgentOutcome.TIMED_OUT,
        AgentOutcome.STOPPED,
        AgentOutcome.USAGE_LIMIT,
        AgentOutcome.UNAVAILABLE,
        AgentOutcome.UNPROVEN,
        AgentOutcome.FAILED,
    } == set(AgentOutcome)
