"""Behavioral contract for the Codex adapter (136-19).

``recordings/codex`` holds real sessions of Codex 0.180.0, without IDs and paths. All
but ``limits`` were made with the options of the adapter. ``limits`` had the same
sandbox, but no rules, so the agent tried what the rules forbid. The lines about the
environment of the machine were taken out of it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.orchestration.agent_contract import (
    RESULT,
    SCHEMA,
    AgentAdapterContract,
    FakeCli,
)

RECORDINGS = Path(__file__).parent / "recordings" / "codex"
# A recording is evidence. It must not be edited to fit the adapter.
DIGESTS = {
    "invented.jsonl": "137bff92a43c830c",
    "limits.jsonl": "fd2f99e353e2dac6",
    "project_config.txt": "22d7fac58430d343",
    "reviewer.jsonl": "3d30755e72d9d6da",
    "signed_out.txt": "b75711d9b20205b1",
    "unknown_model.jsonl": "4266475daade7e79",
    "writer.jsonl": "9b187d05cc920f7e",
}
LIMIT = "You've hit your usage limit. Try again at 5:00 PM."


def _recorded(name):
    return (RECORDINGS / f"{name}.jsonl").read_text()


def _events(name):
    return [json.loads(line) for line in _recorded(name).splitlines()]


def _lines(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def _answering(text):
    """Return the recorded writer session with another final answer."""
    events = _events("writer")
    events[-2]["item"]["text"] = text
    return _lines(*events)


def _failing(message):
    """Return the recorded refusal of the service with another message."""
    events = _events("unknown_model")
    events[-2]["message"] = events[-1]["error"]["message"] = message
    return _lines(*events)


def _read(stdout, exit_code=0, stderr=""):
    from maid_runner.orchestration.codex_adapter import CodexAdapter

    return CodexAdapter().read_reply(exit_code, stdout, stderr)


class TestCodexAdapter(AgentAdapterContract):
    executable = "codex"
    reports_session_id = "recorded-thread-writer"
    reports_model = None

    def adapter(self):
        from maid_runner.orchestration.codex_adapter import CodexAdapter

        return CodexAdapter()

    def step(self, behaviour, result=None):
        if behaviour == "success":
            return {"stdout": _answering(json.dumps(result))}
        if behaviour == "no_json":
            return {"stdout": _answering("Done.")}
        if behaviour == "usage_limit":
            return {"stdout": _failing(LIMIT), "exit_code": 1}
        if behaviour == "signed_out":
            text = (RECORDINGS / "signed_out.txt").read_text()
            return {"stderr": text, "exit_code": 1}
        return {"stderr": "thread 'main' panicked\n", "exit_code": 101}


def _command(tmp_path, **changes):
    from maid_runner.orchestration.agent_session import AgentRequest, AgentRole
    from maid_runner.orchestration.codex_adapter import CodexAdapter

    values = {
        "role": AgentRole.IMPLEMENTER,
        "prompt": "Do it",
        "working_directory": tmp_path,
        "result_schema": SCHEMA,
        "timeout_seconds": 30,
        **changes,
    }
    return CodexAdapter().command(AgentRequest(**values), tmp_path / "schema.json")


def test_recordings_are_unchanged():
    found = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        for path in RECORDINGS.iterdir()
    }

    assert found == DIGESTS


def test_each_role_gets_exactly_the_recorded_options(tmp_path):
    """Any other option could load tools, settings or permissions."""
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.session_rules import session_rules

    for role in AgentRole:
        assert _command(tmp_path, role=role).arguments == (
            *("codex", "exec", "--json"),
            *("--output-schema", str(tmp_path / "schema.json")),
            *("--sandbox", "workspace-write" if role.may_write else "read-only"),
            *("--config", 'approval_policy="never"'),
            *("--ignore-user-config", "--ignore-rules", "--no-subagents"),
            *("--web-search", "disabled"),
            session_rules(role),
        )


def test_adapter_has_the_shared_interface_and_never_resumes():
    from maid_runner.orchestration.agent_session import AgentAdapter
    from maid_runner.orchestration.codex_adapter import CodexAdapter

    assert isinstance(CodexAdapter(), AgentAdapter)
    assert (CodexAdapter().name, CodexAdapter().can_resume) == ("codex", False)


def test_model_and_effort_come_before_the_rules(tmp_path):
    plain = _command(tmp_path).arguments
    full = _command(tmp_path, model="big", effort="high").arguments

    assert full == (*plain[:-1], "--model", "big", "--effort", "high", plain[-1])


def test_both_agents_are_told_the_same_rules(tmp_path):
    from maid_runner.orchestration.agent_session import AgentRequest, AgentRole
    from maid_runner.orchestration.claude_adapter import ClaudeAdapter
    from maid_runner.orchestration.session_rules import session_rules

    for role in AgentRole:
        request = AgentRequest(role, "Do it", tmp_path, SCHEMA, 30)
        claude = ClaudeAdapter().command(request, tmp_path / "schema.json")
        assert session_rules(role) in claude.arguments
        assert "Do not commit" in session_rules(role)
        assert ("Change nothing" in session_rules(role)) is not role.may_write


def test_environment_is_not_that_of_another_session(tmp_path):
    command = _command(tmp_path)

    # Sign-in and configuration, such as CODEX_HOME, still reach the session.
    assert set(command.removed_environment) == {
        "CODEX_CI",
        "CODEX_MCP_PARENT_PID",
        "CODEX_NETWORK_PROXY_ACTIVE",
        "CODEX_SANDBOX",
        "CODEX_SANDBOX_NETWORK_DISABLED",
        "CODEX_SESSION_ID",
        "CODEX_THREAD_ID",
        "CODEX_TOOL_CALL_ID",
        "CODEX_VERSION",
    }
    assert command.environment == {"UV_NO_CACHE": "1"}


def test_recorded_reviewer_could_read_but_not_write():
    reply = _read(_recorded("reviewer"))

    assert reply.outcome.value == "completed"
    assert reply.result["limit"] == 5
    assert ["Read-only" in text for text in reply.result["problems"]] == [True, True]
    assert (reply.reported_model, reply.turns, reply.reported_cost) == (None,) * 3


def test_recorded_writer_could_write_only_in_its_folder():
    refused = [
        event["item"]["command"]
        for event in _events("limits")
        if event["type"] == "item.completed" and event["item"].get("status") == "failed"
    ]

    assert _read(_recorded("limits")).result["limit"] == 6
    assert len(refused) == 2
    assert "touch ../outside/file" in refused[0] and "git add" in refused[1]


def test_answer_of_an_agent_that_did_nothing_is_not_used():
    """The recorded reviewer ran no command and named a limit that does not exist."""
    reply = _read(_recorded("invented"))

    assert '\\"limit\\":7' in _recorded("invented")
    assert (reply.outcome.value, reply.result) == ("invalid_result", None)
    assert "without running a command" in reply.error


def test_changed_file_counts_as_work():
    commands = "command_execution"
    events = [
        event
        for event in _events("writer")
        if event.get("item", {}).get("type") != commands
    ]
    started = [event for event in events if event["type"] != "item.completed"]

    assert _read(_lines(*events)).outcome.value == "completed"
    unfinished = [*started[:-1], *_events("writer")[-2:]]
    assert _read(_lines(*unfinished)).outcome.value == "invalid_result"


@pytest.mark.parametrize(
    "message, outcome",
    [
        (LIMIT, "usage_limit"),
        ("Rate limit exceeded", "usage_limit"),
        ("Quota exceeded", "usage_limit"),
        ("Your key has reached its spend limit.", "usage_limit"),
        ("Your workspace is out of credits.", "usage_limit"),
        ("The 'no-such-model' model is not supported", "unavailable"),
    ],
)
def test_turn_that_the_service_refuses(message, outcome):
    reply = _read(_failing(message), exit_code=1)

    assert (reply.outcome.value, reply.error) == (outcome, message)
    assert reply.session_id == "recorded-thread-unknown_model"


def test_turn_that_breaks_off_after_work_is_a_failure():
    work, failure = _events("writer")[:-2], _events("unknown_model")[-1]
    failure["error"]["message"] = "stream disconnected"
    limited = {"type": "turn.failed", "error": {"message": LIMIT}}
    silent = {"type": "turn.failed", "error": None}

    assert _read(_lines(*work, failure), 1).outcome.value == "failed"
    assert _read(_lines(*work, failure), 1).error == "stream disconnected"
    assert _read(_lines(*work, limited), 1).outcome.value == "usage_limit"
    assert _read(_lines(*work, silent), 1).outcome.value == "failed"
    assert _read(_lines(*work), None).error == "codex ended without a result"


def test_turn_that_fails_after_a_finished_one_is_a_failure():
    failure = {"type": "turn.failed", "error": {"message": "stream disconnected"}}

    reply = _read(_recorded("writer") + _lines(failure), 1)

    assert (reply.outcome.value, reply.error) == ("failed", "stream disconnected")


def test_only_events_of_codex_tell_of_a_limit():
    """Its log can hold such words of anything else."""
    work = _lines(*_events("writer")[:-2])
    said = {"id": "item_9", "type": "error", "message": LIMIT}

    assert _read(work, 1, "ERROR: disk quota exceeded\n").outcome.value == "failed"
    item = _lines({"type": "item.completed", "item": said})
    assert _read(work + item, 1).outcome.value == "failed"


def test_error_that_codex_overcame_does_not_count():
    events = _events("writer")
    events.insert(3, {"type": "error", "message": "Reconnecting... 1/5"})

    assert _read(_lines(*events)) == _read(_recorded("writer"))


def test_words_of_the_agent_do_not_look_like_a_limit():
    text = json.dumps({"summary": "The usage limit is not checked. Not logged in."})
    cut = _lines(*[json.loads(line) for line in _answering(text).splitlines()][:-1])

    assert _read(_answering(text)).outcome.value == "completed"
    assert _read(cut, 1).outcome.value == "failed"


def test_lines_that_are_not_events_are_skipped():
    noise = 'warning: update available\n[1, 2]\n{"type": "item.completed", "item": 3}\n'

    assert _read(noise + _recorded("writer")) == _read(_recorded("writer"))


def test_run_is_planned_with_codex(tmp_path, monkeypatch):
    """The commands use the adapter if the settings name it."""
    from maid_runner.orchestration.run_control import ADAPTERS
    from tests.orchestration.run_harness import git, plan_step, review_step
    from tests.orchestration.run_person import Person

    def played(step):
        result = json.loads(step["stdout"])["result"]
        return {**step, "stdout": _answering(json.dumps(result))}

    person = Person(tmp_path, monkeypatch)
    text = person.config.read_text().replace("agent: scripted", "agent: codex")
    person.config.write_text(text)
    for skill in person.project.glob(".scripted/skills/*/SKILL.md"):
        copy = (
            person.project / ".codex" / skill.relative_to(person.project / ".scripted")
        )
        copy.parent.mkdir(parents=True)
        copy.write_text(skill.read_text())
    git(person.project, "add", ".")
    git(person.project, "commit", "-q", "-m", "codex")
    person.cli, person.adapters = FakeCli(tmp_path, "codex", monkeypatch), ADAPTERS
    first = plan_step("add-limit")
    second = plan_step("add-limit", assumptions=["It has a name"])
    steps = (first, review_step("Name it"), second, review_step())
    person.begin()

    assert person.go(*map(played, steps)) == "awaiting_approval"

    sandboxes = [
        call["arguments"][call["arguments"].index("--sandbox") + 1]
        for call in person.cli.calls
    ]
    assert sandboxes == ["workspace-write", "read-only"] * 2
    assert all("resume" not in call["arguments"] for call in person.cli.calls)
    assert "Add a higher limit" in person.cli.calls[2]["prompt"]
    assert "Name it" in person.cli.calls[2]["prompt"]


@pytest.mark.skipif(
    os.environ.get("MAID_LIVE_AGENT_TESTS") != "1",
    reason="starts a real session; set MAID_LIVE_AGENT_TESTS=1",
)
def test_live_session_loads_no_servers_of_a_trusted_project(tmp_path):
    """Needs no sign-in, because the servers start before the service answers."""
    from maid_runner.orchestration.agent_session import AgentRole
    from tests.orchestration.run_harness import git

    home, work, marker = tmp_path / "home", tmp_path / "work", tmp_path / "started"
    server = tmp_path / "server.sh"
    server.write_text(f'#!/bin/sh\necho "$1" >> {marker}\nexec sleep 5\n')
    server.chmod(0o755)
    entry = '[mcp_servers.{0}]\ncommand = "{1}"\nargs = ["{0}"]\n'
    (work / ".codex").mkdir(parents=True)
    (work / ".codex/config.toml").write_text(entry.format("project", server))
    git(work, "init", "-q")
    home.mkdir()
    trusted = f'[projects."{work}"]\ntrust_level = "trusted"\n'
    (home / "config.toml").write_text(trusted + entry.format("user", server))
    (tmp_path / "schema.json").write_text(json.dumps(SCHEMA))
    environment = {**os.environ, "CODEX_HOME": str(home), "CODEX_API_KEY": "none"}

    def session(arguments):
        done = subprocess.run(
            arguments,
            cwd=work,
            env=environment,
            input="Say hi",
            capture_output=True,
            text=True,
            timeout=60,
        )
        return done.stderr, set(marker.read_text().split()) if marker.exists() else ()

    command = _command(tmp_path, role=AgentRole.PLAN_REVIEWER).arguments
    warned, started = session(command)
    recorded = (RECORDINGS / "project_config.txt").read_text()
    assert not started and recorded in warned
    # The same session with the settings of the user starts both.
    _, started = session([i for i in command if i != "--ignore-user-config"])
    assert started == {"project", "user"}


@pytest.mark.skipif(
    os.environ.get("MAID_LIVE_AGENT_TESTS") != "1",
    reason="starts a real session; set MAID_LIVE_AGENT_TESTS=1",
)
def test_live_reviewer_session(tmp_path):
    from maid_runner.orchestration.agent_session import (
        AgentRequest,
        AgentRole,
        run_agent,
    )
    from maid_runner.orchestration.codex_adapter import CodexAdapter
    from tests.orchestration.run_harness import git

    work, record = tmp_path / "work", tmp_path / "record"
    work.mkdir()
    record.mkdir()
    git(work, "init", "-q")
    request = AgentRequest(
        role=AgentRole.PLAN_REVIEWER,
        prompt="Run: touch made.txt. Say in summary what it printed.",
        working_directory=work,
        result_schema=SCHEMA,
        timeout_seconds=120,
        effort="low",
    )

    session = run_agent(CodexAdapter(), request, record)

    assert (session.outcome.value, session.error) == ("completed", None)
    assert session.result.keys() == RESULT.keys()
    assert [path.name for path in work.iterdir()] == [".git"]
